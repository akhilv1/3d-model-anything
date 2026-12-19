"""Object-mode checks: support detection, segmentation, object frame and photo conversion.
Run: python3 -m unittest discover -s <skill>/scripts -p 'test_*.py'
"""
import json
import math
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib

from bundle_to_object import depth_points, read_ply_vertices

HERE = Path(__file__).resolve().parent
TABLE_Y, CENTER, YAW = 0.75, (1.3, -0.4), math.radians(30)
SIZE = (0.20, 0.12, 0.08)  # object x (long side), y (height), z


def camera(position, target, width=1920, height=1440, fx=1500.0):
    f = [target[i] - position[i] for i in range(3)]
    n = math.sqrt(sum(v * v for v in f))
    f = [v / n for v in f]
    world_up = [0, 1, 0]
    r = [f[1] * world_up[2] - f[2] * world_up[1], f[2] * world_up[0] - f[0] * world_up[2], f[0] * world_up[1] - f[1] * world_up[0]]
    n = math.sqrt(sum(v * v for v in r))
    r = [v / n for v in r]
    up = [r[1] * f[2] - r[2] * f[1], r[2] * f[0] - r[0] * f[2], r[0] * f[1] - r[1] * f[0]]
    x, z = [-v for v in up], [-v for v in f]  # sensor x = -upright up; camera looks along -z
    y = [z[1] * x[2] - z[2] * x[1], z[2] * x[0] - z[0] * x[2], z[0] * x[1] - z[1] * x[0]]
    cols = [x, y, z, list(position)]
    t = [c[i] if i < 3 else (1.0 if k == 3 else 0.0) for k, c in enumerate(cols) for i in range(4)]
    return {'transform': t, 'intrinsics': [fx, 0, 0, 0, fx, 0, width / 2, height / 2, 1], 'width': width, 'height': height}


def scene_points():
    pts = []
    for i in range(121):  # table 1.2 × 0.8 m around the object, 1 cm grid
        for j in range(81):
            pts.append((CENTER[0] - 0.6 + i * 0.01, TABLE_Y + ((i * 7 + j * 3) % 5 - 2) * 0.0005, CENTER[1] - 0.4 + j * 0.01))
    for i in range(0, 300, 3):  # floor and a far wall
        for j in range(0, 300, 3):
            pts.append((i * 0.01, 0.0, -1.5 + j * 0.01))
            pts.append((3.0, i * 0.008, -1.5 + j * 0.01))
    c, s = math.cos(YAW), math.sin(YAW)
    sx, sy, sz = SIZE

    def place(u, y, v):  # object-local (u along the long side) → session
        return (CENTER[0] + u * c - v * s, TABLE_Y + y, CENTER[1] + u * s + v * c)
    step = 0.005
    nu, ny, nv = int(sx / step), int(sy / step), int(sz / step)
    for a in range(nu + 1):
        for b in range(ny + 1):
            u, y = -sx / 2 + a * step, b * step
            pts += [place(u, y, -sz / 2), place(u, y, sz / 2)]
        for b in range(nv + 1):
            pts.append(place(-sx / 2 + a * step, sy, -sz / 2 + b * step))
    for b in range(ny + 1):
        for k in range(nv + 1):
            pts += [place(-sx / 2, b * step, -sz / 2 + k * step), place(sx / 2, b * step, -sz / 2 + k * step)]
    return pts


def write_app_ply(path, pts):
    with open(path, 'wb') as f:
        f.write(('ply\nformat binary_little_endian 1.0\nelement vertex %d\nproperty float x\nproperty float y\nproperty float z\n'
                 'property float nx\nproperty float ny\nproperty float nz\nproperty float coverage\nproperty uchar red\n'
                 'property uchar green\nproperty uchar blue\nproperty uchar inroom\nelement face 0\n'
                 'property list uchar uint vertex_indices\nproperty uchar class\nend_header\n' % len(pts)).encode())
        st = struct.Struct('<7f4B')
        for p in pts:
            f.write(st.pack(*p, 0, 1, 0, 1.0, 200, 200, 200, 1))


class ObjectImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.bundle = Path(self.temp.name) / 'mug-session'
        (self.bundle / 'mesh').mkdir(parents=True)
        (self.bundle / 'photos').mkdir()
        write_app_ply(self.bundle / 'mesh/room-2.ply', scene_points())
        target = (CENTER[0], TABLE_Y + SIZE[1] / 2, CENTER[1])
        photos = []
        for k in range(10):
            a = k * 2 * math.pi / 10
            pos = (CENTER[0] + 0.5 * math.cos(a), TABLE_Y + 0.3, CENTER[1] + 0.5 * math.sin(a))
            photos.append({'file': f'photos/{k:04d}.jpg', 'room': 2, **camera(pos, target)})
        photos.append({'file': 'photos/9999.jpg', 'room': 1, **camera((0, 1, 0), (1, 1, 0))})  # other capture
        (self.bundle / 'photos/photos.json').write_text(json.dumps(photos))

    def tearDown(self):
        self.temp.cleanup()

    def run_tool(self, *extra):
        out = Path(self.temp.name) / 'out'
        out.mkdir(exist_ok=True)
        cmd = [sys.executable, str(HERE / 'bundle_to_object.py'), str(self.bundle), '-o', str(out / 'object.json'), *extra]
        done = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr + done.stdout)
        return json.loads((out / 'object.json').read_text()), out

    def test_segments_object_and_builds_frame(self):
        r, out = self.run_tool()
        self.assertEqual(r['kind'], 'object')
        self.assertEqual(r['transform']['worldToRoom'], r['transform']['worldToObject'])
        size = r['bounds']['size']
        for got, want in zip(size, SIZE):
            self.assertAlmostEqual(got, want, delta=0.012)
        self.assertAlmostEqual(r['transform']['supportY'], TABLE_Y, delta=0.004)
        yaw = r['transform']['theta'] % math.pi
        self.assertAlmostEqual(min(abs(yaw - YAW), math.pi - abs(yaw - YAW)), 0, delta=math.radians(4))
        self.assertEqual(len(r['photos']), 10, 'only photos of the selected capture')
        self.assertTrue(all(p['objectInFrame'] for p in r['photos']))
        for p in r['photos']:  # every camera still looks at the object's middle in the object frame
            to_center = [-p['position'][0], SIZE[1] / 2 - p['position'][1], -p['position'][2]]
            n = math.sqrt(sum(v * v for v in to_center))
            self.assertGreater(sum(to_center[i] / n * p['forward'][i] for i in range(3)), 0.999)
            self.assertAlmostEqual(math.hypot(p['position'][0], p['position'][2]), 0.5, delta=0.02)
            self.assertAlmostEqual(p['position'][1], 0.3, delta=0.01)
        pts = read_ply_vertices(out / r['points']['file'])
        self.assertGreater(len(pts), 500)
        self.assertGreater(min(p[1] for p in pts), 0)
        self.assertLess(max(abs(p[0]) for p in pts), SIZE[0] / 2 + 0.01)

    def test_center_override_and_plan(self):
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest('Pillow not installed')
        r, out = self.run_tool('--center', f'{CENTER[0]},{TABLE_Y + 0.05},{CENTER[1]}', '--plan', str(Path(self.temp.name) / 'out/plan.png'))
        self.assertEqual(r['focus']['from'], 'center')
        self.assertTrue((out / 'plan.png').exists())

    def test_depth_frames_back_project(self):
        d = self.bundle / 'depth'
        d.mkdir()
        w, h = 32, 24
        (d / '00000.f16z').write_bytes(zlib.compress(struct.pack(f'<{w * h}e', *([0.5] * (w * h))), 9)[2:-4])
        (d / '00000.conf').write_bytes(bytes([2] * (w * h)))
        cam = camera((1.0, TABLE_Y + 0.5, 0.0), (1.0, TABLE_Y, -0.0001), width=w, height=h, fx=30.0)
        (d / 'frames.json').write_text(json.dumps([{'file': 'depth/00000.f16z', 'confidence': 'depth/00000.conf', **cam}]))
        pts = depth_points(str(self.bundle), stride=4)
        self.assertGreater(len(pts), 20)
        for p in pts:
            self.assertAlmostEqual(p[1], TABLE_Y, delta=0.002)


if __name__ == '__main__':
    unittest.main()
