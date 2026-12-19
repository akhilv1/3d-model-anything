#!/usr/bin/env python3
"""Reconstruction/render worker for 3D Model Anything, meant to run on the GPU server
(neo-Mac-pro) from a checkout of this repository. Standard library only.

It runs a fixed set of named tasks on capture bundles that clients upload. Clients never
send commands: built-in tasks are the scan-to-threejs helper scripts with validated
options, and extra tasks (COLMAP, Gaussian splatting, mesh extraction, …) are defined by
whoever runs the server, in worker.json. Every request needs the bearer token.

  NEO_WORKER_TOKEN=$(openssl rand -hex 24) \
  python3 tools/worker/server.py --host <tailscale-ip> --port 8765 --data /srv/3dma-worker \
      [--config tools/worker/worker.json]

API (JSON unless noted)
  GET  /v1/health                     tasks, GPU, queue length
  HEAD /v1/uploads/<sha256>           200 if that archive is already here
  PUT  /v1/uploads/<sha256>           body: .tar.gz of the input folder (checked against the hash)
  POST /v1/jobs                       {"task", "upload", "options"} → {"id"}
  GET  /v1/jobs                       recent jobs
  GET  /v1/jobs/<id>                  state, exit code, log tail
  GET  /v1/jobs/<id>/output.tar.gz    the job's output folder
"""
import argparse
import hashlib
import hmac
import io
import ipaddress
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = 1
REPO = Path(__file__).resolve().parents[2]
SKILL_SCRIPTS = REPO / '.agents/skills/scan-to-threejs/scripts'
SHA = re.compile(r'^[0-9a-f]{64}$')
JOB_ID = re.compile(r'^[0-9a-f]{32}$')
VEC3 = re.compile(r'^-?\d+(\.\d+)?,-?\d+(\.\d+)?,-?\d+(\.\d+)?$')


# --- option validation -----------------------------------------------------------------

class Invalid(ValueError):
    pass


def rel_path(inp, value, must_exist=True):
    if not isinstance(value, str) or not value or value.startswith(('/', '\\')) or '\x00' in value:
        raise Invalid(f'path option must be a relative path, got {value!r}')
    p = (inp / value).resolve()
    if p != inp and not p.is_relative_to(inp):
        raise Invalid(f'path escapes the upload: {value!r}')
    if must_exist and not p.exists():
        raise Invalid(f'not found in the upload: {value!r}')
    return p


def opt_int(v, lo=0, hi=10_000):
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise Invalid(f'expected an integer {lo}..{hi}, got {v!r}')
    return str(v)


def opt_float(v, lo=0.0, hi=1e4):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise Invalid(f'expected a number {lo}..{hi}, got {v!r}')
    return str(float(v))


def script(name):
    return [str(SKILL_SCRIPTS / name)]


def t_bundle_to_object(inp, out, o):
    argv = script('bundle_to_object.py') + [str(rel_path(inp, o.get('bundle', '.'))), '-o', str(out / 'object.json'),
                                            '--points', str(out / 'object-points.ply'), '--plan', str(out / 'plan.png')]
    if 'room' in o: argv += ['--room', opt_int(o['room'])]
    if 'radius' in o: argv += ['--radius', opt_float(o['radius'], 0.05, 10)]
    if 'center' in o:
        if not isinstance(o['center'], str) or not VEC3.match(o['center']):
            raise Invalid('center must look like "x,y,z"')
        argv += ['--center', o['center']]
    return argv


def t_bundle_to_room(inp, out, o):
    argv = script('bundle_to_room.py') + [str(rel_path(inp, o.get('bundle', '.'))), '-o', str(out / 'room.json'), '--plan', str(out / 'plan.png')]
    if 'room' in o: argv += ['--room', opt_int(o['room'])]
    return argv


def t_bundle_plan(inp, out, o):
    argv = script('bundle_plan.py') + [str(rel_path(inp, o.get('bundle', '.'))), '-o', str(out / 'plan.png')]
    if 'room' in o: argv += ['--room', opt_int(o['room'])]
    return argv


def t_prepare_photos(inp, out, o):
    if 'converted' not in o:
        raise Invalid('prepare_photos needs "converted": the room.json/object.json path inside the upload')
    argv = script('prepare_photos.py') + [str(rel_path(inp, o.get('bundle', '.'))), str(rel_path(inp, o['converted'])), str(out / 'photos')]
    if 'max_edge' in o: argv += ['--max-edge', opt_int(o['max_edge'], 64, 8192)]
    return argv


def t_reconstruct_bundle(inp, out, o):
    argv = script('reconstruct_bundle.py') + [str(rel_path(inp, o.get('bundle', '.'))), '-o', str(out / 'recon')]
    if 'room_json' in o: argv += ['--room', str(rel_path(inp, o['room_json']))]
    if 'mesh' in o: argv += ['--mesh', str(rel_path(inp, o['mesh']))]
    if 'voxel' in o: argv += ['--voxel', opt_float(o['voxel'], 0.002, 0.2)]
    if 'max_depth' in o: argv += ['--max-depth', opt_float(o['max_depth'], 0.1, 10)]
    return argv


def t_photo_metrics(inp, out, o):
    for k in ('photo', 'render'):
        if k not in o: raise Invalid(f'photo_metrics needs "{k}"')
    argv = script('photo_metrics.py') + ['--photo', str(rel_path(inp, o['photo'])), '--render', str(rel_path(inp, o['render'])),
                                         '-o', str(out / 'metrics.json'), '--heatmap', str(out / 'metrics.png')]
    for k, flag in (('depth', '--depth'), ('capture', '--capture'), ('points', '--points')):
        if k in o: argv += [flag, str(rel_path(inp, o[k]))]
    if 'index' in o: argv += ['--photo-index', opt_int(o['index'])]
    return argv


BUILTIN = {
    'bundle_to_object': (t_bundle_to_object, 'Segment the scanned object from its support surface; scale, bounds and object-frame photo poses'),
    'bundle_to_room': (t_bundle_to_room, 'Convert one RoomPlan room to room coordinates'),
    'bundle_plan': (t_bundle_plan, 'Plan image with walls, objects and photo positions'),
    'prepare_photos': (t_prepare_photos, 'Upright photos in converted order'),
    'reconstruct_bundle': (t_reconstruct_bundle, 'TSDF/mesh reconstruction with photo colors (needs NumPy, Open3D, Pillow)'),
    'photo_metrics': (t_photo_metrics, 'Render-vs-photo silhouette, edge, color and depth metrics'),
}


# --- jobs ----------------------------------------------------------------------------

class Worker:
    def __init__(self, data, config):
        self.data = Path(data).resolve()
        self.config = config
        (self.data / 'uploads').mkdir(parents=True, exist_ok=True)
        (self.data / 'jobs').mkdir(parents=True, exist_ok=True)
        self.custom = config.get('tasks', {})
        clash = set(self.custom) & set(BUILTIN)
        if clash:
            raise SystemExit(f'worker config redefines built-in tasks: {", ".join(sorted(clash))}')
        self.queue = queue.Queue()
        self.lock = threading.Lock()
        self.upload_locks = {}
        for _ in range(int(config.get('concurrency', 1))):
            threading.Thread(target=self.loop, daemon=True).start()

    def tasks(self):
        out = [{'name': k, 'description': v[1], 'builtin': True} for k, v in BUILTIN.items()]
        out += [{'name': k, 'description': v.get('description', ''), 'builtin': False, 'gpu': v.get('gpu')} for k, v in self.custom.items()]
        return out

    def job_dir(self, job_id):
        if not JOB_ID.match(job_id):
            raise Invalid('bad job id')
        return self.data / 'jobs' / job_id

    def read_job(self, job_id):
        path = self.job_dir(job_id) / 'job.json'
        return json.loads(path.read_text()) if path.exists() else None

    def write_job(self, job):
        d = self.job_dir(job['id'])
        tmp = d / 'job.json.tmp'
        tmp.write_text(json.dumps(job, indent=1))
        os.replace(tmp, d / 'job.json')

    def submit(self, task, upload, options):
        if not isinstance(options, dict):
            raise Invalid('options must be an object')
        if len(json.dumps(options)) > 64 * 1024:
            raise Invalid('options too large')
        if not isinstance(upload, str) or not SHA.match(upload):
            raise Invalid('upload must be a sha256 returned by PUT /v1/uploads')
        inp = self.data / 'uploads' / upload
        if not inp.is_dir():
            raise Invalid('unknown upload; PUT it first')
        job_id = uuid.uuid4().hex
        d = self.job_dir(job_id)
        (d / 'out').mkdir(parents=True)
        if task in BUILTIN:
            argv = [self.config.get('python', sys.executable)] + BUILTIN[task][0](inp, d / 'out', options)
            spec = {}
        elif task in self.custom:
            spec = self.custom[task]
            (d / 'options.json').write_text(json.dumps(options))
            subs = {'{input}': str(inp), '{output}': str(d / 'out'), '{options}': str(d / 'options.json'), '{repo}': str(REPO)}
            argv = [subs.get(a, a) for a in spec['argv']]
        else:
            raise Invalid(f'unknown task {task!r}; known: {", ".join(t["name"] for t in self.tasks())}')
        job = {'id': job_id, 'task': task, 'upload': upload, 'options': options, 'state': 'queued',
               'created': time.time(), 'argv': argv, 'gpu': spec.get('gpu', self.config.get('gpu')),
               'timeout': spec.get('timeout', self.config.get('timeout', 3 * 3600))}
        self.write_job(job)
        self.queue.put(job_id)
        return job

    def loop(self):
        while True:
            job_id = self.queue.get()
            job = self.read_job(job_id)
            d = self.job_dir(job_id)
            env = dict(os.environ)
            env.pop('NEO_WORKER_TOKEN', None)
            if job.get('gpu') is not None:
                env['CUDA_VISIBLE_DEVICES'] = str(job['gpu'])
            env.update({k: str(v) for k, v in self.config.get('env', {}).items()})
            job.update(state='running', started=time.time())
            self.write_job(job)
            with open(d / 'log.txt', 'wb') as log:
                try:
                    proc = subprocess.run(job['argv'], cwd=d / 'out', stdout=log, stderr=subprocess.STDOUT, env=env,
                                          timeout=job['timeout'], stdin=subprocess.DEVNULL)
                    job.update(exitCode=proc.returncode, state='done' if proc.returncode == 0 else 'failed')
                except subprocess.TimeoutExpired:
                    job.update(state='failed', error=f'timed out after {job["timeout"]} s')
                except OSError as e:
                    job.update(state='failed', error=str(e))
            job['finished'] = time.time()
            self.write_job(job)

    def public_job(self, job, tail=8192):
        out = {k: job.get(k) for k in ('id', 'task', 'state', 'options', 'exitCode', 'error', 'created', 'started', 'finished', 'gpu')}
        log = self.job_dir(job['id']) / 'log.txt'
        if log.exists():
            with open(log, 'rb') as f:
                f.seek(max(0, log.stat().st_size - tail))
                out['log'] = f.read().decode('utf-8', 'replace')
        return out


def safe_extract(archive, dest):
    """Extract regular files and folders only, never outside dest."""
    dest = Path(dest).resolve()
    with tarfile.open(archive, 'r:gz') as tar:
        for m in tar.getmembers():
            target = (dest / m.name).resolve()
            if m.name.startswith('/') or (target != dest and not target.is_relative_to(dest)):
                raise Invalid(f'archive member escapes: {m.name}')
            if not (m.isfile() or m.isdir()):
                raise Invalid(f'archive may hold only files and folders: {m.name}')
        for m in tar.getmembers():
            target = (dest / m.name).resolve()
            if m.isdir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(m) as src, open(target, 'wb') as out:
                    shutil.copyfileobj(src, out)


# --- HTTP ----------------------------------------------------------------------------

def make_handler(worker, token, max_upload):
    class Handler(BaseHTTPRequestHandler):
        server_version = f'3dma-worker/{VERSION}'

        def log_message(self, fmt, *args):
            sys.stderr.write(f'{self.address_string()} {fmt % args}\n')

        def reply(self, status, body=None):
            data = json.dumps(body if body is not None else {}).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)

        def authorized(self):
            if token is None:
                return True
            got = self.headers.get('Authorization', '')
            if hmac.compare_digest(got.encode(), f'Bearer {token}'.encode()):
                return True
            self.reply(401, {'error': 'missing or wrong bearer token'})
            return False

        def route(self):
            parts = [p for p in self.path.split('?')[0].split('/') if p]
            if parts[:1] != ['v1']:
                return None
            return parts[1:]

        def do_HEAD(self):
            p = self.route()
            if not self.authorized():
                return
            if p and len(p) == 2 and p[0] == 'uploads' and SHA.match(p[1]):
                return self.reply(200 if (worker.data / 'uploads' / p[1]).is_dir() else 404)
            self.reply(404)

        def do_GET(self):
            p = self.route()
            if not self.authorized():
                return
            try:
                if p == ['health']:
                    return self.reply(200, {'ok': True, 'version': VERSION, 'tasks': worker.tasks(), 'gpu': worker.config.get('gpu'),
                                            'queued': worker.queue.qsize()})
                if p == ['jobs']:
                    jobs = []
                    for d in sorted((worker.data / 'jobs').iterdir(), key=lambda d: d.stat().st_mtime, reverse=True)[:50]:
                        j = worker.read_job(d.name) if JOB_ID.match(d.name) else None
                        if j:
                            jobs.append({k: j.get(k) for k in ('id', 'task', 'state', 'created', 'finished')})
                    return self.reply(200, {'jobs': jobs})
                if p and p[0] == 'jobs' and len(p) in (2, 3):
                    job = worker.read_job(p[1])
                    if not job:
                        return self.reply(404, {'error': 'no such job'})
                    if len(p) == 2:
                        return self.reply(200, worker.public_job(job))
                    if p[2] == 'output.tar.gz':
                        if job['state'] not in ('done', 'failed'):
                            return self.reply(409, {'error': f'job is {job["state"]}'})
                        buf = tempfile.TemporaryFile()
                        with tarfile.open(fileobj=buf, mode='w:gz') as tar:
                            tar.add(worker.job_dir(job['id']) / 'out', arcname='.')
                            log = worker.job_dir(job['id']) / 'log.txt'
                            if log.exists():
                                tar.add(log, arcname='./worker-log.txt')
                        size = buf.tell()
                        buf.seek(0)
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/gzip')
                        self.send_header('Content-Length', str(size))
                        self.end_headers()
                        shutil.copyfileobj(buf, self.wfile)
                        return
                self.reply(404, {'error': 'not found'})
            except Invalid as e:
                self.reply(400, {'error': str(e)})

        def do_PUT(self):
            p = self.route()
            if not self.authorized():
                return
            if not (p and len(p) == 2 and p[0] == 'uploads' and SHA.match(p[1])):
                return self.reply(404, {'error': 'not found'})
            digest = p[1]
            final = worker.data / 'uploads' / digest
            length = int(self.headers.get('Content-Length') or -1)
            if length < 0:
                return self.reply(411, {'error': 'Content-Length required'})
            if length > max_upload:
                return self.reply(413, {'error': f'upload larger than {max_upload} bytes'})
            with worker.lock:
                lock = worker.upload_locks.setdefault(digest, threading.Lock())
            with lock:
                if final.is_dir():
                    # Drain the body so the connection stays usable.
                    remaining = length
                    while remaining > 0:
                        chunk = self.rfile.read(min(remaining, 1 << 20))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                    return self.reply(200, {'upload': digest, 'existing': True})
                tmpdir = Path(tempfile.mkdtemp(dir=worker.data / 'uploads', prefix='.incoming-'))
                try:
                    h = hashlib.sha256()
                    archive = tmpdir / 'in.tar.gz'
                    with open(archive, 'wb') as f:
                        remaining = length
                        while remaining > 0:
                            chunk = self.rfile.read(min(remaining, 1 << 20))
                            if not chunk:
                                return self.reply(400, {'error': 'upload ended early'})
                            h.update(chunk)
                            f.write(chunk)
                            remaining -= len(chunk)
                    if h.hexdigest() != digest:
                        return self.reply(400, {'error': 'sha256 does not match the body'})
                    stage = tmpdir / 'files'
                    stage.mkdir()
                    safe_extract(archive, stage)
                    os.replace(stage, final)
                    return self.reply(201, {'upload': digest})
                except (Invalid, tarfile.TarError) as e:
                    return self.reply(400, {'error': str(e)})
                finally:
                    shutil.rmtree(tmpdir, ignore_errors=True)

        def do_POST(self):
            p = self.route()
            if not self.authorized():
                return
            if p != ['jobs']:
                return self.reply(404, {'error': 'not found'})
            try:
                length = int(self.headers.get('Content-Length') or 0)
                if length > 128 * 1024:
                    raise Invalid('request too large')
                body = json.loads(self.rfile.read(length) or b'{}')
                job = worker.submit(body.get('task'), body.get('upload'), body.get('options') or {})
                self.reply(202, worker.public_job(job))
            except (Invalid, json.JSONDecodeError) as e:
                self.reply(400, {'error': str(e)})

    return Handler


def is_loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == 'localhost'


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--host', default='127.0.0.1', help='bind address (use the Tailscale/LAN address to serve other machines)')
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--data', default=str(Path.home() / '3dma-worker'), help='uploads and job outputs')
    ap.add_argument('--config', help='worker.json: gpu, python, concurrency, env, extra tasks')
    ap.add_argument('--token-env', default='NEO_WORKER_TOKEN', help='environment variable holding the bearer token')
    ap.add_argument('--allow-no-token', action='store_true', help='loopback only: run without a token')
    a = ap.parse_args()
    config = json.loads(Path(a.config).read_text()) if a.config else {}
    token = os.environ.get(a.token_env)
    if not token:
        if not (a.allow_no_token and is_loopback(a.host)):
            raise SystemExit(f'set {a.token_env} (e.g. `export {a.token_env}=$(openssl rand -hex 24)`); '
                             'only a loopback bind may use --allow-no-token')
        token = None
    worker = Worker(a.data, config)
    max_upload = int(float(config.get('maxUploadGB', 20)) * (1 << 30))
    httpd = ThreadingHTTPServer((a.host, a.port), make_handler(worker, token, max_upload))
    print(f'3dma worker on http://{a.host}:{httpd.server_address[1]}  data={worker.data}  gpu={config.get("gpu", "default")}  '
          f'tasks={", ".join(t["name"] for t in worker.tasks())}', flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
