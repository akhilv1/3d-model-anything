"""Render-vs-photo metric checks on synthetic images (NumPy + Pillow).
Run: python3 -m unittest discover -s <skill>/scripts -p 'test_*.py'
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

try:
    import numpy as np
    from PIL import Image
except ImportError:  # pragma: no cover
    np = None

HERE = Path(__file__).resolve().parent
W, H = 300, 400
POSE = {'position': [0.25, 0.15, 0.3], 'fovY': 60.0, 'aspect': W / H}


def look(pose, target=(0, 0.05, 0)):
    p = np.array(pose['position'], float)
    f = np.array(target) - p; f /= np.linalg.norm(f)
    r = np.cross(f, [0, 1, 0]); r /= np.linalg.norm(r)
    up = np.cross(r, f)
    return {**pose, 'forward': f.tolist(), 'up': up.tolist()}


def box_points(sx, sy, sz, step=0.002):
    g = lambda a: np.arange(-a / 2, a / 2 + 1e-9, step)
    pts = []
    for x in g(sx):
        for z in g(sz):
            pts += [(x, 0, z), (x, sy, z)]
    for y in np.arange(0, sy + 1e-9, step):
        for x in g(sx):
            pts += [(x, y, -sz / 2), (x, y, sz / 2)]
        for z in g(sz):
            pts += [(-sx / 2, y, z), (sx / 2, y, z)]
    return np.array(pts)


class MetricsTests(unittest.TestCase):
    def setUp(self):
        if np is None:
            self.skipTest('NumPy/Pillow not installed')
        sys.path.insert(0, str(HERE))
        from photo_metrics import project_points, splat
        self.project, self.splat = project_points, splat
        self.temp = tempfile.TemporaryDirectory()
        self.dir = Path(self.temp.name)
        self.pose = look(POSE)
        (self.dir / 'pose.json').write_text(json.dumps(self.pose))
        self.write_ply(self.dir / 'scan.ply', box_points(0.1, 0.1, 0.06, 0.004))

    def tearDown(self):
        self.temp.cleanup()

    def write_ply(self, path, pts):
        with open(path, 'wb') as f:
            f.write(f'ply\nformat binary_little_endian 1.0\nelement vertex {len(pts)}\nproperty float x\nproperty float y\nproperty float z\nend_header\n'.encode())
            f.write(pts.astype('<f4').tobytes())

    def render(self, name, sx, color):
        """Fake model render + depth: a box drawn by projecting dense surface points."""
        px, py, z = self.project(box_points(sx, 0.1, 0.06, 0.0015), self.pose, (H, W))
        mask, zbuf, _ = self.splat(px, py, z, (H, W), 1)
        rgb = np.zeros((H, W, 3), np.uint8)
        rgb[mask] = color
        q = np.where(np.isfinite(zbuf) & mask, np.round(np.where(np.isfinite(zbuf), zbuf, 0) * 10000), 0).astype(np.int64)
        # fill splat holes in depth the way a rasterizer would: nearest valid value
        depth = np.stack([q // 65536, (q // 256) % 256, q % 256], -1).astype(np.uint8)
        depth[~mask] = 0
        Image.fromarray(rgb).save(self.dir / f'{name}.png')
        Image.fromarray(depth).save(self.dir / f'{name}-depth.png')
        return mask

    def metrics(self, name):
        out = self.dir / f'{name}.json'
        cmd = [sys.executable, str(HERE / 'photo_metrics.py'), '--photo', str(self.dir / 'photo.png'), '--render', str(self.dir / f'{name}.png'),
               '--depth', str(self.dir / f'{name}-depth.png'), '--pose', json.dumps(self.pose), '--points', str(self.dir / 'scan.ply'),
               '-o', str(out), '--heatmap', str(self.dir / f'{name}-heat.png')]
        done = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return json.loads(out.read_text())

    def test_matching_and_too_wide_models(self):
        self.render('photo', 0.1, (180, 120, 60))
        self.render('good', 0.1, (170, 115, 58))
        good = self.metrics('good')
        self.assertGreater(good['silhouette']['iou'], 0.85)
        self.assertLess(good['depth']['medianAbsM'], 0.003)
        self.assertGreater(good['edges']['fScore'], 0.6)
        self.assertLess(good['color']['deltaEMedian'], 3)
        self.render('wide', 0.13, (90, 140, 200))
        wide = self.metrics('wide')
        self.assertLess(wide['silhouette']['iou'], good['silhouette']['iou'])
        self.assertGreater(wide['silhouette']['widthRatio'], 1.1)
        self.assertTrue(any('wider' in t for t in wide['largestIssues']), wide['largestIssues'])
        self.assertGreater(wide['color']['deltaEMedian'], good['color']['deltaEMedian'])
        self.assertTrue((self.dir / 'wide-heat.png').exists())


if __name__ == '__main__':
    unittest.main()
