#!/usr/bin/env python3
"""Run scan-to-threejs helper tasks on a remote worker (tools/worker/server.py), e.g. neo-Mac-pro.

The worker comes from the active compute profile (compute_config.py) or MA_WORKER_URL, and
its token from the profile's tokenEnv or MA_WORKER_TOKEN. Inputs are uploaded once
(content-addressed), so re-running a task on the same capture does not upload it again.

  worker_client.py health
  worker_client.py run bundle_to_object --input data/captures-in/mug --opt room=0 -o data/demos/mug-object
  worker_client.py run prepare_photos --input data/captures-in/mug --extra data/demos/mug-object/object.json \\
      --opt converted=extra/object.json -o data/web-assets/mug
  worker_client.py run reconstruct_bundle --input data/captures-in/mug --extra data/demos/mug-object/object.json \\
      --opt room_json=extra/object.json -o data/scans/mug-recon
  worker_client.py status <job-id> | fetch <job-id> -o <new-dir> | jobs

--opt values are JSON when they parse as JSON (numbers, true/false), otherwise strings.
Paths in options are relative to the upload: the --input folder's contents, plus extra/<name>
for each --extra file. Output directories must be new. Standard library only.
"""
import argparse
import hashlib
import http.client
import json
import os
import sys
import tarfile
import tempfile
import time
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from compute_config import resolve  # noqa: E402


class Worker:
    def __init__(self, base, token, timeout=60):
        u = urlsplit(base)
        if u.scheme not in ('http', 'https') or not u.hostname:
            raise SystemExit(f'worker URL must be http(s)://host:port, got {base!r}')
        self.u, self.token, self.timeout = u, token, timeout
        self.prefix = u.path.rstrip('/')

    def conn(self, timeout=None):
        cls = http.client.HTTPSConnection if self.u.scheme == 'https' else http.client.HTTPConnection
        return cls(self.u.hostname, self.u.port, timeout=timeout or self.timeout)

    def request(self, method, path, body=None, headers=None, stream_to=None, timeout=None):
        h = dict(headers or {})
        if self.token:
            h['Authorization'] = f'Bearer {self.token}'
        c = self.conn(timeout)
        c.request(method, self.prefix + path, body=body, headers=h)
        r = c.getresponse()
        if stream_to is not None and r.status == 200:
            while chunk := r.read(1 << 20):
                stream_to.write(chunk)
            return r.status, None
        data = r.read()
        try:
            payload = json.loads(data) if data else {}
        except json.JSONDecodeError:
            payload = {'raw': data[:500].decode('utf-8', 'replace')}
        return r.status, payload

    def ok(self, status, payload, what):
        if status >= 400:
            hint = ' (check the worker token)' if status == 401 else ''
            raise SystemExit(f'{what} failed: HTTP {status} {payload.get("error", payload)}{hint}')
        return payload


def pack(input_dir, extras):
    """tar.gz of the input folder's contents (+ extra/<name>), with stable ordering for dedupe."""
    tmp = tempfile.NamedTemporaryFile(suffix='.tar.gz', delete=False)
    root = Path(input_dir).resolve()

    def clean(info):
        info.uid = info.gid = 0
        info.uname = info.gname = ''
        info.mtime = 0
        return info if (info.isfile() or info.isdir()) else None

    import gzip
    with gzip.GzipFile(filename='', fileobj=tmp, mode='wb', mtime=0) as gz, tarfile.open(fileobj=gz, mode='w') as tar:
        for path in sorted(root.rglob('*')):
            if path.name == '.DS_Store' or path.is_symlink():
                continue
            tar.add(path, arcname=str(path.relative_to(root)), recursive=False, filter=clean)
        for extra in extras:
            tar.add(Path(extra), arcname=f'extra/{Path(extra).name}', recursive=False, filter=clean)
    tmp.close()
    h = hashlib.sha256()
    with open(tmp.name, 'rb') as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return Path(tmp.name), h.hexdigest()


def upload(w, input_dir, extras):
    archive, digest = pack(input_dir, extras)
    try:
        size = archive.stat().st_size
        status, _ = w.request('HEAD', f'/v1/uploads/{digest}')
        if status == 200:
            print(f'input already on the worker ({size / 1e6:.1f} MB, {digest[:12]})', file=sys.stderr)
            return digest
        if status == 401:
            raise SystemExit('worker refused the token (HTTP 401)')
        print(f'uploading {size / 1e6:.1f} MB …', file=sys.stderr)
        with open(archive, 'rb') as f:
            w.ok(*w.request('PUT', f'/v1/uploads/{digest}', body=f, headers={'Content-Length': str(size),
                 'Content-Type': 'application/gzip'}, timeout=3600), 'upload')
        return digest
    finally:
        archive.unlink(missing_ok=True)


def safe_extract(archive, dest):
    dest = Path(dest).resolve()
    with tarfile.open(archive, 'r:gz') as tar:
        members = tar.getmembers()
        for m in members:
            t = (dest / m.name).resolve()
            if m.name.startswith('/') or (t != dest and not t.is_relative_to(dest)) or not (m.isfile() or m.isdir()):
                raise SystemExit(f'refusing unsafe archive member {m.name!r}')
        for m in members:
            t = (dest / m.name).resolve()
            if m.isdir():
                t.mkdir(parents=True, exist_ok=True)
            else:
                t.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(m) as src, open(t, 'wb') as out:
                    while chunk := src.read(1 << 20):
                        out.write(chunk)


def fetch(w, job_id, out):
    out = Path(out)
    if out.exists():
        raise SystemExit(f'{out} exists; choose a new output directory')
    with tempfile.NamedTemporaryFile(suffix='.tar.gz') as tmp:
        status, payload = w.request('GET', f'/v1/jobs/{job_id}/output.tar.gz', stream_to=tmp, timeout=3600)
        if status != 200:
            w.ok(status, payload or {}, 'download')
        tmp.flush()
        stage = Path(tempfile.mkdtemp(dir=out.parent if out.parent.exists() else None, prefix='.fetch-'))
        safe_extract(tmp.name, stage)
        out.parent.mkdir(parents=True, exist_ok=True)
        os.replace(stage, out)
    return out


def wait(w, job_id, poll=2.0):
    last = ''
    while True:
        job = w.ok(*w.request('GET', f'/v1/jobs/{job_id}'), 'status')
        if job['state'] != last:
            print(f'job {job_id[:8]} {job["state"]}', file=sys.stderr)
            last = job['state']
        if job['state'] in ('done', 'failed'):
            return job
        time.sleep(poll)


def parse_opts(items):
    opts = {}
    for item in items or []:
        if '=' not in item:
            raise SystemExit(f'--opt expects key=value, got {item!r}')
        k, v = item.split('=', 1)
        try:
            opts[k] = json.loads(v)
        except json.JSONDecodeError:
            opts[k] = v
    return opts


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--profile', help='compute profile (default: active profile)')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('health')
    sub.add_parser('jobs')
    r = sub.add_parser('run')
    r.add_argument('task')
    r.add_argument('--input', required=True, help='folder to upload (usually the capture bundle)')
    r.add_argument('--extra', action='append', default=[], help='extra file, available as extra/<name>')
    r.add_argument('--opt', action='append', help='task option key=value')
    r.add_argument('-o', help='new directory for the outputs')
    r.add_argument('--no-wait', action='store_true')
    s = sub.add_parser('status')
    s.add_argument('job')
    f = sub.add_parser('fetch')
    f.add_argument('job')
    f.add_argument('-o', required=True)
    a = ap.parse_args()

    ep = resolve(a.profile)['endpoints'].get('worker')
    if not ep or not ep.get('configured'):
        raise SystemExit('no worker configured: set MA_WORKER_URL, or fill in the worker of the active compute profile')
    w = Worker(ep['baseUrl'], ep.get('secret'))

    if a.cmd == 'health':
        print(json.dumps(w.ok(*w.request('GET', '/v1/health'), 'health'), indent=1))
    elif a.cmd == 'jobs':
        for j in w.ok(*w.request('GET', '/v1/jobs'), 'jobs')['jobs']:
            print(f"{j['id']}  {j['task']:20s} {j['state']}")
    elif a.cmd == 'status':
        print(json.dumps(w.ok(*w.request('GET', f'/v1/jobs/{a.job}'), 'status'), indent=1))
    elif a.cmd == 'fetch':
        print(fetch(w, a.job, a.o))
    elif a.cmd == 'run':
        if a.o and Path(a.o).exists():
            raise SystemExit(f'{a.o} exists; choose a new output directory')
        if not Path(a.input).is_dir():
            raise SystemExit(f'{a.input} is not a folder')
        opts = parse_opts(a.opt)
        digest = upload(w, a.input, a.extra)
        job = w.ok(*w.request('POST', '/v1/jobs', body=json.dumps({'task': a.task, 'upload': digest, 'options': opts}),
                              headers={'Content-Type': 'application/json'}), 'submit')
        print(f'job {job["id"]} queued', file=sys.stderr)
        if a.no_wait:
            print(job['id'])
            return
        job = wait(w, job['id'])
        if job.get('log'):
            sys.stderr.write(job['log'][-3000:] + ('\n' if not job['log'].endswith('\n') else ''))
        if a.o:
            print(fetch(w, job['id'], a.o))
        if job['state'] != 'done':
            raise SystemExit(f'task failed: {job.get("error") or "exit code " + str(job.get("exitCode"))}')


if __name__ == '__main__':
    main()
