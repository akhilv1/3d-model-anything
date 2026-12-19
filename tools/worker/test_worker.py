"""End-to-end worker check: start the server, upload a synthetic object capture with the
client, run bundle_to_object, download the outputs, and confirm auth and path checks.
Run: python3 -m unittest discover -s tools/worker -p 'test_*.py'
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / '.agents/skills/scan-to-threejs/scripts'
sys.path.insert(0, str(SCRIPTS))
import test_object_import as fixture  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


class WorkerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.temp.name)
        cls.port = free_port()
        cls.token = 'test-token-123'
        env = {**os.environ, 'NEO_WORKER_TOKEN': cls.token}
        cls.proc = subprocess.Popen([sys.executable, str(REPO / 'tools/worker/server.py'), '--port', str(cls.port),
                                     '--data', str(cls.base / 'worker')], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(50):
            try:
                socket.create_connection(('127.0.0.1', cls.port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        cls.url = f'http://127.0.0.1:{cls.port}'

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(5)
        cls.proc.stdout.close()
        cls.temp.cleanup()

    def client(self, *args, token=None):
        env = {**os.environ, 'MA_WORKER_URL': self.url, 'MA_WORKER_TOKEN': token or self.token, 'MA_PROJECT_ROOT': str(REPO)}
        env.pop('MA_COMPUTE_PROFILE', None)
        return subprocess.run([sys.executable, str(SCRIPTS / 'worker_client.py'), '--profile', 'local', *args],
                              capture_output=True, text=True, env=env, timeout=120)

    def make_bundle(self):
        case = fixture.ObjectImportTests('test_segments_object_and_builds_frame')
        case.setUp()
        self.addCleanup(case.tearDown)
        return case.bundle

    def test_health_requires_token(self):
        req = urllib.request.Request(self.url + '/v1/health')
        with self.assertRaises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req)
        self.assertEqual(err.exception.code, 401)
        done = self.client('health')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('bundle_to_object', done.stdout)

    def test_run_bundle_to_object_and_reuse_upload(self):
        bundle = self.make_bundle()
        out = self.base / 'result'
        done = self.client('run', 'bundle_to_object', '--input', str(bundle), '-o', str(out))
        self.assertEqual(done.returncode, 0, done.stderr)
        result = json.loads((out / 'object.json').read_text())
        self.assertAlmostEqual(result['bounds']['size'][1], fixture.SIZE[1], delta=0.012)
        self.assertTrue((out / 'object-points.ply').exists() and (out / 'plan.png').exists())
        again = self.client('run', 'bundle_to_object', '--input', str(bundle), '--opt', 'radius=0.5', '-o', str(self.base / 'again'))
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn('already on the worker', again.stderr)

    def test_rejects_paths_outside_upload_and_unknown_tasks(self):
        bundle = self.make_bundle()
        bad = self.client('run', 'bundle_to_object', '--input', str(bundle), '--opt', 'bundle=../../etc')
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn('escapes', bad.stderr)
        unknown = self.client('run', 'rm_everything', '--input', str(bundle))
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn('unknown task', unknown.stderr)

    def test_wrong_token(self):
        done = self.client('health', token='nope')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('401', done.stderr)


if __name__ == '__main__':
    unittest.main()
