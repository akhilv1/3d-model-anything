#!/usr/bin/env python3
"""Score a model render against the photo taken from the same camera, without a vision model.

Produces numbers and plain sentences a text-only model can act on: silhouette overlap and
where it differs (3×3 grid), relative width/height, edge agreement, color after exposure
matching, and, with a depth render, distance error against the LiDAR points. An optional
vision model (OpenAI-compatible: neo-Mac-pro, OpenAI, …) adds a written review.

  photo_metrics.py --photo data/web-assets/mug/photos/0003.jpg --render data/captures/ph-mug-3-model.png \\
      --depth data/captures/ph-mug-3-depth.png --capture data/demos/mug/object.json --photo-index 3 \\
      -o data/captures/ph-mug-3-metrics.json --heatmap data/captures/ph-mug-3-metrics.png [--vision]

Inputs
  --render   capture.html?src=model&photo=N (black background; for objects pass stage=0)
  --depth    capture.html?src=depth&photo=N (24-bit depth, 0.1 mm units, 0 = empty)
  --capture  object.json/room.json with the photo poses; with --points (default: the object's
             points file) the LiDAR points become the reference silhouette and depth
  --pose     instead of --capture: a JSON pose {position, forward, up, fovY, aspect}
Without a reference silhouette, the mask comparison is skipped and edges/color are scored
over the render's own coverage. Needs NumPy and Pillow.
"""
import argparse
import base64
import io
import json
import math
import os
import sys
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))

GRID_NAMES = [['top-left', 'top', 'top-right'], ['left', 'center', 'right'], ['bottom-left', 'bottom', 'bottom-right']]


# --- image helpers ------------------------------------------------------------------------

def load_rgb(path):
    return np.asarray(Image.open(path).convert('RGB'), dtype=np.float32)


def fit_photo(photo, shape):
    """Resize the photo to the render's size, center-cropping any aspect difference first."""
    h, w = shape
    ph, pw = photo.shape[:2]
    target = w / h
    if abs(pw / ph - target) > 0.01:
        if pw / ph > target:
            nw = int(round(ph * target)); x0 = (pw - nw) // 2
            photo = photo[:, x0:x0 + nw]
        else:
            nh = int(round(pw / target)); y0 = (ph - nh) // 2
            photo = photo[y0:y0 + nh]
    return np.asarray(Image.fromarray(photo.astype(np.uint8)).resize((w, h), Image.LANCZOS), dtype=np.float32)


def decode_depth(path, unit=0.0001):
    a = np.asarray(Image.open(path).convert('RGB'), dtype=np.int64)
    q = a[..., 0] * 65536 + a[..., 1] * 256 + a[..., 2]
    return q.astype(np.float64) * unit  # meters; 0 = nothing rendered


def shift_max(mask, r):
    out = mask.copy()
    for dy in range(-r, r + 1):
        for dx in range(-r, r + 1):
            if dy * dy + dx * dx > r * r:
                continue
            out |= np.roll(np.roll(mask, dy, 0), dx, 1)
    return out


def dilate(mask, r):
    return shift_max(mask, r) if r > 0 else mask


def erode(mask, r):
    return ~dilate(~mask, r) if r > 0 else mask


def box_blur(img, r):
    k = 2 * r + 1
    p = np.pad(img, r, mode='edge')
    c = p.cumsum(0).cumsum(1)
    c = np.pad(c, ((1, 0), (1, 0)))
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)


def gray(rgb):
    return rgb @ np.array([0.299, 0.587, 0.114], dtype=np.float32)


def sobel(g):
    p = np.pad(g, 1, mode='edge')
    gx = (p[:-2, 2:] + 2 * p[1:-1, 2:] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[1:-1, :-2] + p[2:, :-2])
    gy = (p[2:, :-2] + 2 * p[2:, 1:-1] + p[2:, 2:]) - (p[:-2, :-2] + 2 * p[:-2, 1:-1] + p[:-2, 2:])
    return np.hypot(gx, gy)


def srgb_to_lab(rgb):
    c = rgb / 255.0
    c = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    m = np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]])
    xyz = c @ m.T / np.array([0.95047, 1.0, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return np.stack([116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])], -1)


# --- geometry -------------------------------------------------------------------------------

def read_points(path):
    from bundle_to_object import read_ply_vertices
    return np.asarray(read_ply_vertices(path), dtype=np.float64)


def project_points(points, pose, shape):
    """Points (N,3) → pixel x, y and camera depth for a viewer-style pose; drops points behind."""
    h, w = shape
    f = np.asarray(pose['forward'], float); f /= np.linalg.norm(f)
    up = np.asarray(pose['up'], float); up /= np.linalg.norm(up)
    right = np.cross(f, up); right /= np.linalg.norm(right)
    d = points - np.asarray(pose['position'], float)
    z = d @ f
    ok = z > 1e-4
    d, z = d[ok], z[ok]
    t = math.tan(math.radians(pose['fovY']) / 2)
    aspect = pose.get('aspect') or w / h
    nx = (d @ right) / z / (t * aspect)
    ny = (d @ up) / z / t
    return (nx + 1) / 2 * w, (1 - ny) / 2 * h, z


def splat(px, py, z, shape, radius):
    h, w = shape
    mask = np.zeros(shape, bool)
    zbuf = np.full(shape, np.inf)
    xi, yi = np.round(px).astype(int), np.round(py).astype(int)
    inside = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
    xi, yi, z = xi[inside], yi[inside], z[inside]
    np.minimum.at(zbuf, (yi, xi), z)
    mask[yi, xi] = True
    mask = dilate(mask, radius)
    mask = erode(dilate(mask, radius * 3), radius * 3)  # close gaps between LiDAR samples
    return mask, zbuf, int(inside.sum())


# --- metrics -------------------------------------------------------------------------------

def grid_cells(shape, bbox):
    y0, y1, x0, x1 = bbox
    ys = np.linspace(y0, y1, 4).astype(int)
    xs = np.linspace(x0, x1, 4).astype(int)
    for i in range(3):
        for j in range(3):
            yield GRID_NAMES[i][j], (slice(ys[i], max(ys[i + 1], ys[i] + 1)), slice(xs[j], max(xs[j + 1], xs[j] + 1)))


def bbox_of(mask):
    ys, xs = np.nonzero(mask)
    if not len(ys):
        return None
    return int(ys.min()), int(ys.max()) + 1, int(xs.min()), int(xs.max()) + 1


def silhouette_metrics(render_mask, ref_mask):
    inter = (render_mask & ref_mask).sum()
    union = (render_mask | ref_mask).sum()
    out = {'iou': round(float(inter / union), 4) if union else None,
           'missingFraction': round(float((ref_mask & ~render_mask).sum() / max(1, ref_mask.sum())), 4),
           'extraFraction': round(float((render_mask & ~ref_mask).sum() / max(1, render_mask.sum())), 4)}
    rb, fb = bbox_of(render_mask), bbox_of(ref_mask)
    if rb and fb:
        out['widthRatio'] = round((rb[3] - rb[2]) / max(1, fb[3] - fb[2]), 4)
        out['heightRatio'] = round((rb[1] - rb[0]) / max(1, fb[1] - fb[0]), 4)
        ry, rx = np.nonzero(render_mask)
        fy, fx = np.nonzero(ref_mask)
        out['centroidOffsetPx'] = [round(float(rx.mean() - fx.mean()), 1), round(float(ry.mean() - fy.mean()), 1)]
        y0, y1 = min(rb[0], fb[0]), max(rb[1], fb[1])
        x0, x1 = min(rb[2], fb[2]), max(rb[3], fb[3])
        cells = {}
        for name, sl in grid_cells(render_mask.shape, (y0, y1, x0, x1)):
            ref, ren = ref_mask[sl], render_mask[sl]
            area = max(1, (ref | ren).sum())
            cells[name] = {'missing': round(float((ref & ~ren).sum() / area), 3), 'extra': round(float((ren & ~ref).sum() / area), 3)}
        out['cells'] = cells
    return out


def edge_metrics(photo_g, render_g, roi, tol=3, top=0.08):
    pe, re = sobel(photo_g), sobel(render_g)
    if roi.sum() < 50:
        return None
    pt = np.quantile(pe[roi], 1 - top)
    rt = np.quantile(re[roi], 1 - top)
    pm, rm = (pe > max(pt, 1e-3)) & roi, (re > max(rt, 1e-3)) & roi
    if not pm.any() or not rm.any():
        return None
    precision = float((rm & dilate(pm, tol)).sum() / rm.sum())
    recall = float((pm & dilate(rm, tol)).sum() / pm.sum())
    f = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {'fScore': round(f, 4), 'precision': round(precision, 4), 'recall': round(recall, 4), 'tolerancePx': tol}


def ssim(a, b, roi, r=4):
    a, b = a / 255.0, b / 255.0
    ma, mb = box_blur(a, r), box_blur(b, r)
    va = box_blur(a * a, r) - ma * ma
    vb = box_blur(b * b, r) - mb * mb
    cov = box_blur(a * b, r) - ma * mb
    c1, c2 = 0.01 ** 2, 0.03 ** 2
    s = ((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma * ma + mb * mb + c1) * (va + vb + c2))
    return round(float(s[roi].mean()), 4) if roi.any() else None


def color_metrics(photo, render, roi):
    if roi.sum() < 50:
        return None
    p, r = photo[roi], render[roi]
    # One brightness gain (exposure), not per channel: hue and white-balance differences must still count.
    gain = float(np.median(p @ np.array([0.299, 0.587, 0.114])) / max(np.median(r @ np.array([0.299, 0.587, 0.114])), 1.0))
    matched = np.clip(render * gain, 0, 255)
    de = np.linalg.norm(srgb_to_lab(photo[roi]) - srgb_to_lab(matched[roi]), axis=-1)
    lp, lr = srgb_to_lab(p).mean(0), srgb_to_lab(r).mean(0)
    return {'deltaEMedian': round(float(np.median(de)), 2), 'deltaE90': round(float(np.quantile(de, 0.9)), 2),
            'exposureGain': round(gain, 3),
            'meanLab': {'photo': [round(float(v), 1) for v in lp], 'render': [round(float(v), 1) for v in lr]}}


def depth_metrics(depth, zbuf):
    both = (depth > 0) & np.isfinite(zbuf)
    if both.sum() < 20:
        return None
    diff = depth[both] - zbuf[both]
    a = np.abs(diff)
    return {'pixels': int(both.sum()), 'medianAbsM': round(float(np.median(a)), 4), 'p90AbsM': round(float(np.quantile(a, 0.9)), 4),
            'medianSignedM': round(float(np.median(diff)), 4), 'within1cm': round(float((a <= 0.01).mean()), 4),
            'within2cm': round(float((a <= 0.02).mean()), 4)}


def summarize(r):
    lines, issues = [], []
    s = r.get('silhouette')
    if s and s.get('iou') is not None:
        lines.append(f"Silhouette overlap (IoU) is {s['iou']:.2f}: the model misses {s['missingFraction'] * 100:.0f}% of the scanned "
                     f"silhouette and adds {s['extraFraction'] * 100:.0f}% outside it.")
        for key, more, less in (('widthRatio', 'wider', 'narrower'), ('heightRatio', 'taller', 'shorter')):
            v = s.get(key)
            if v and abs(v - 1) > 0.04:
                issues.append((abs(v - 1) * 3, f"In this view the model is {abs(v - 1) * 100:.0f}% {more if v > 1 else less} than the scan."))
        cells = s.get('cells') or {}
        for key, text in (('missing', 'Missing geometry (scan covers it, model does not)'), ('extra', 'Extra geometry (model covers it, scan does not)')):
            hits = sorted(((c[key], name) for name, c in cells.items() if c[key] > 0.15), reverse=True)
            if hits:
                issues.append((hits[0][0], f"{text} in the {', '.join(n for _, n in hits[:4])} of the view."))
    d = r.get('depth')
    if d:
        lines.append(f"Depth error against LiDAR points: median {d['medianAbsM'] * 100:.1f} cm, 90% within {d['p90AbsM'] * 100:.1f} cm.")
        if abs(d['medianSignedM']) > 0.005:
            where = 'behind (model too small or set back)' if d['medianSignedM'] > 0 else 'in front of (model too large or too far forward)'
            issues.append((abs(d['medianSignedM']) * 20, f"Model surfaces sit {abs(d['medianSignedM']) * 100:.1f} cm {where} the scanned surface."))
    e = r.get('edges')
    if e:
        lines.append(f"Edge agreement F-score {e['fScore']:.2f} (precision {e['precision']:.2f}, recall {e['recall']:.2f}).")
        if e['recall'] < 0.5:
            issues.append((0.5 - e['recall'], 'Many photo edges have no counterpart in the render: missing detail, seams, graphics or wrong proportions.'))
    c = r.get('color')
    if c:
        lines.append(f"Color difference after exposure matching: median ΔE {c['deltaEMedian']:.1f} (90th percentile {c['deltaE90']:.1f}).")
        dl = c['meanLab']['photo'][0] - c['meanLab']['render'][0]
        if abs(dl) > 8:
            issues.append((min(0.4, abs(dl) / 40), f"The render is {'darker' if dl > 0 else 'brighter'} than the photo by {abs(dl):.0f} L* before exposure matching."))
        if c['deltaEMedian'] > 12:
            issues.append((min(0.4, c['deltaEMedian'] / 60), 'Material colors differ noticeably from the photo even after exposure matching.'))
    if r.get('ssim') is not None:
        lines.append(f"Structural similarity (SSIM) inside the object: {r['ssim']:.2f}.")
    issues.sort(key=lambda x: -x[0])
    return lines, [t for _, t in issues[:6]]


def vision_review(profile, photo, render, prompt=None):
    from compute_config import resolve
    ep = resolve(profile)['endpoints'].get('vision')
    if not ep or not ep.get('configured'):
        return {'skipped': 'no vision endpoint configured in the compute profile'}

    def data_url(a):
        buf = io.BytesIO()
        Image.fromarray(a.astype(np.uint8)).save(buf, 'JPEG', quality=88)
        return 'data:image/jpeg;base64,' + base64.b64encode(buf.getvalue()).decode()
    text = prompt or ('Image 1 is a photo of a real object or room. Image 2 is a 3D model rendered from the same camera. '
                      'List the most important concrete differences in shape, proportions, missing or extra parts, '
                      'materials and surface graphics, largest first, one per line, with where in the image each is. '
                      'Do not comment on lighting noise or background.')
    body = {'model': ep['model'], 'messages': [{'role': 'user', 'content': [
        {'type': 'text', 'text': text},
        {'type': 'image_url', 'image_url': {'url': data_url(photo)}},
        {'type': 'image_url', 'image_url': {'url': data_url(render)}}]}]}
    if 'api.openai.com' in ep['baseUrl']:
        body['max_completion_tokens'] = 1500
    else:
        body['max_tokens'] = 700
    headers = {'Content-Type': 'application/json'}
    if ep.get('secret'):
        headers['Authorization'] = f"Bearer {ep['secret']}"
    req = urllib.request.Request(ep['baseUrl'] + '/chat/completions', data=json.dumps(body).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=180) as res:
            out = json.loads(res.read())
        return {'model': ep['model'], 'review': out['choices'][0]['message']['content']}
    except Exception as error:  # the metrics stand on their own
        return {'error': str(error)[:300]}


def heatmap(path, photo, render, render_mask, ref_mask, roi):
    h, w = render_mask.shape
    g = np.repeat(gray(photo)[..., None] * 0.55, 3, -1)
    over = g.copy()
    if ref_mask is not None:
        over[render_mask & ref_mask] = [70, 200, 90]
        over[ref_mask & ~render_mask] = [230, 70, 60]
        over[render_mask & ~ref_mask] = [60, 120, 235]
    else:
        over[render_mask] = [70, 200, 90]
    diff = np.abs(photo - render).mean(-1)
    diff[~roi] = 0
    heat = np.stack([np.clip(diff * 3, 0, 255), np.clip(diff * 1.2, 0, 255), np.zeros_like(diff)], -1)
    top = np.concatenate([photo, np.full((h, 6, 3), 255), render], 1)
    bottom = np.concatenate([over, np.full((h, 6, 3), 255), heat], 1)
    Image.fromarray(np.concatenate([top, np.full((6, top.shape[1], 3), 255), bottom], 0).astype(np.uint8)).save(path)
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--photo', required=True)
    ap.add_argument('--render', required=True)
    ap.add_argument('--depth')
    ap.add_argument('--depth-unit', type=float, default=0.0001)
    ap.add_argument('--capture', help='object.json / room.json with photo poses')
    ap.add_argument('--photo-index', type=int)
    ap.add_argument('--pose', help='JSON pose {position, forward, up, fovY, aspect}')
    ap.add_argument('--points', help='reference points PLY in the same frame (default: object.json points file)')
    ap.add_argument('--splat', type=int, default=0, help='point radius in pixels (default: from image size)')
    ap.add_argument('-o', help='report JSON (default: print)')
    ap.add_argument('--heatmap', help='PNG: photo | render / silhouette overlap | color difference')
    ap.add_argument('--vision', action='store_true', help='also ask the profile\'s vision model for a written review')
    ap.add_argument('--profile', help='compute profile for --vision')
    a = ap.parse_args()

    render = load_rgb(a.render)
    shape = render.shape[:2]
    photo = fit_photo(load_rgb(a.photo), shape)
    report = {'photo': a.photo, 'render': a.render, 'size': [shape[1], shape[0]]}
    warnings = []

    depth = decode_depth(a.depth, a.depth_unit) if a.depth else None
    if depth is not None and depth.shape != shape:
        sys.exit(f'depth render is {depth.shape[1]}x{depth.shape[0]} but the color render is {shape[1]}x{shape[0]}; capture both at the same size')
    render_mask = depth > 0 if depth is not None else render.sum(-1) > 6
    if depth is None:
        warnings.append('no depth render: the render mask is every non-black pixel (pass --depth for an exact mask)')

    pose, points = None, None
    if a.pose:
        pose = json.loads(a.pose)
    elif a.capture and a.photo_index is not None:
        cap = json.loads(Path(a.capture).read_text())
        pose = cap['photos'][a.photo_index]
        if not a.points and cap.get('points', {}).get('file'):
            a.points = str(Path(a.capture).parent / cap['points']['file'])
    if a.points and pose:
        points = read_points(a.points)

    ref_mask, zbuf = None, None
    if points is not None and len(points):
        radius = a.splat or max(1, round(min(shape) / 220))
        px, py, z = project_points(points, pose, shape)
        ref_mask, zbuf, n = splat(px, py, z, shape, radius)
        report['reference'] = {'points': int(len(points)), 'inFrame': n, 'splatPx': radius}
        if n < 50:
            warnings.append('few reference points fall inside this photo; the pose or points may not match')
            ref_mask = None
        else:
            report['silhouette'] = silhouette_metrics(render_mask, ref_mask)
    elif not a.capture and not a.pose:
        warnings.append('no reference points: pass --capture/--photo-index (object.json) for silhouette and depth checks')

    roi = render_mask | (ref_mask if ref_mask is not None else False)
    roi = dilate(roi, max(2, round(min(shape) / 150)))
    report['edges'] = edge_metrics(gray(photo), gray(render), roi)
    report['color'] = color_metrics(photo, render, render_mask & (ref_mask if ref_mask is not None else True) & erode(render_mask, 2))
    report['ssim'] = ssim(gray(photo), gray(render), render_mask)
    if depth is not None and zbuf is not None:
        report['depth'] = depth_metrics(depth, zbuf)
    lines, issues = summarize(report)
    report['summary'] = lines
    report['largestIssues'] = issues
    report['warnings'] = warnings
    if a.vision:
        report['vision'] = vision_review(a.profile, photo, render)
    if a.heatmap:
        report['heatmap'] = heatmap(a.heatmap, photo, render, render_mask, ref_mask, roi)
    text = json.dumps(report, indent=1)
    if a.o:
        Path(a.o).write_text(text)
        print('\n'.join(lines + [f'- {t}' for t in issues] + [f'warning: {w}' for w in warnings] + [a.o]))
    else:
        print(text)


if __name__ == '__main__':
    main()
