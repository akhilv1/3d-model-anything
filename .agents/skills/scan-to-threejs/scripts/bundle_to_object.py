#!/usr/bin/env python3
"""Isolate a scanned object from its support surface (tabletop, floor, turntable) in a
3D Model Anything session bundle, and express it in an object frame for the three.js rebuild.

LiDAR is used for scale and extent: support height, footprint, height and orientation.
Fine silhouette and surface detail should come from the photos (see object-capture.md).

usage: bundle_to_object.py <bundle_dir> [--room N] [-o object.json] [--points object-points.ply]
                           [--plan plan.png] [--center x,y,z] [--radius 0.6]

Object frame: meters, +Y up, the support surface at y = 0, the footprint centered on the
origin and its longest side along X. The photos the session recorded are converted to this
frame with the same fields as bundle_to_room.py, so prepare_photos.py and the photo
comparison tools work unchanged.

Geometry comes from mesh/room-N.ply when it has vertices, otherwise from the depth frames.
The object is found where the photo directions converge (override with --center, in session
coordinates), the support is the densest level plane around it, and the object is the
connected cluster above that plane nearest the convergence point. Standard library only;
--plan needs Pillow.
"""
import argparse
import json
import math
import os
import struct
import sys
import zlib
from collections import defaultdict

PLY_TYPES = {'char': 'b', 'int8': 'b', 'uchar': 'B', 'uint8': 'B', 'short': 'h', 'int16': 'h', 'ushort': 'H',
             'uint16': 'H', 'int': 'i', 'int32': 'i', 'uint': 'I', 'uint32': 'I', 'float': 'f', 'float32': 'f',
             'double': 'd', 'float64': 'd'}


# --- small linear algebra (column-major 4x4 like the app) --------------------------------

def mat(t):
    return [[t[c * 4 + r] for c in range(4)] for r in range(4)]


def col(m, c):
    return [m[0][c], m[1][c], m[2][c]]


def mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)] for i in range(4)]


def apply(m, p, w=1.0):
    v = [p[0], p[1], p[2], w]
    return [sum(m[i][k] * v[k] for k in range(4)) for i in range(3)]


def solve3(a, b):
    """Solve a 3x3 system (Cramer's rule); None when singular."""
    def det(m):
        return (m[0][0] * (m[1][1] * m[2][2] - m[1][2] * m[2][1]) - m[0][1] * (m[1][0] * m[2][2] - m[1][2] * m[2][0])
                + m[0][2] * (m[1][0] * m[2][1] - m[1][1] * m[2][0]))
    d = det(a)
    if abs(d) < 1e-9:
        return None
    out = []
    for i in range(3):
        m = [row[:] for row in a]
        for r in range(3):
            m[r][i] = b[r]
        out.append(det(m) / d)
    return out


def percentile(values, q):
    s = sorted(values)
    if not s:
        return 0.0
    k = (len(s) - 1) * q
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


# --- inputs -------------------------------------------------------------------------------

def read_ply_vertices(path):
    """Vertex positions (and the app's `inroom` flag when present) from ASCII or binary PLY."""
    with open(path, 'rb') as f:
        if f.readline().strip() != b'ply':
            raise ValueError(f'{path} is not a PLY file')
        fmt, elements, current = None, [], None
        while True:
            line = f.readline()
            if not line:
                raise ValueError(f'{path}: header has no end_header')
            parts = line.decode('ascii', 'replace').split()
            if not parts:
                continue
            if parts[0] == 'format':
                fmt = parts[1]
            elif parts[0] == 'element':
                current = {'name': parts[1], 'count': int(parts[2]), 'props': []}
                elements.append(current)
            elif parts[0] == 'property':
                if parts[1] == 'list':
                    current['props'].append(('list', parts[-1]))
                else:
                    current['props'].append((parts[1], parts[2]))
            elif parts[0] == 'end_header':
                break
        if not elements or elements[0]['name'] != 'vertex':
            raise ValueError(f'{path}: expected the vertex element first')
        vert = elements[0]
        names = [p[1] for p in vert['props']]
        if any(p[0] == 'list' for p in vert['props']) or not {'x', 'y', 'z'} <= set(names):
            raise ValueError(f'{path}: unsupported vertex layout')
        ix, iy, iz = names.index('x'), names.index('y'), names.index('z')
        iroom = names.index('inroom') if 'inroom' in names else None
        n = vert['count']
        pts, inroom = [], []
        if fmt == 'ascii':
            for _ in range(n):
                v = f.readline().split()
                pts.append((float(v[ix]), float(v[iy]), float(v[iz])))
                if iroom is not None:
                    inroom.append(int(float(v[iroom])))
        else:
            endian = '<' if fmt == 'binary_little_endian' else '>'
            st = struct.Struct(endian + ''.join(PLY_TYPES[p[0]] for p in vert['props']))
            data = f.read(st.size * n)
            if len(data) < st.size * n:
                raise ValueError(f'{path}: truncated vertex data')
            for v in st.iter_unpack(data):
                pts.append((v[ix], v[iy], v[iz]))
                if iroom is not None:
                    inroom.append(v[iroom])
    if inroom and any(inroom) and not all(inroom):
        pts = [p for p, r in zip(pts, inroom) if r]
    return [p for p in pts if all(math.isfinite(c) for c in p)]


def depth_points(bundle, stride=4, max_depth=2.5, min_conf=1, max_frames=400):
    """Back-project depth frames to session coordinates (sparse, for segmentation only)."""
    path = os.path.join(bundle, 'depth/frames.json')
    if not os.path.exists(path):
        return []
    frames = json.load(open(path))
    step = max(1, len(frames) // max_frames)
    pts = []
    for fr in frames[::step]:
        w, h = fr['width'], fr['height']
        raw = open(os.path.join(bundle, fr['file']), 'rb').read()
        if fr['file'].endswith('.f16z'):
            raw = zlib.decompress(raw, -15)
        depth = struct.unpack(f'<{w * h}e', raw[:w * h * 2])
        conf = None
        cp = os.path.join(bundle, fr.get('confidence', ''))
        if fr.get('confidence') and os.path.exists(cp):
            conf = open(cp, 'rb').read()
        k = fr['intrinsics']
        fx, fy, cx, cy = k[0], k[4], k[6], k[7]
        m = mat(fr['transform'])
        for v in range(0, h, stride):
            for u in range(0, w, stride):
                i = v * w + u
                z = depth[i]
                if not (0 < z <= max_depth) or (conf is not None and conf[i] < min_conf):
                    continue
                # pixel → ARKit camera (+x right, +y up, -z forward)
                pts.append(tuple(apply(m, [(u - cx) * z / fx, -(v - cy) * z / fy, -z])))
    return pts


def load_photos(bundle, room):
    pj = os.path.join(bundle, 'photos/photos.json')
    if not os.path.exists(pj):
        return []
    return [p for p in json.load(open(pj)) if room is None or p.get('room') == room]


def focus_from_rays(photos):
    """Least-squares point closest to every photo's optical axis."""
    A = [[0.0] * 3 for _ in range(3)]
    b = [0.0] * 3
    rays = []
    for p in photos:
        m = mat(p['transform'])
        c, d = col(m, 3), [-v for v in col(m, 2)]
        n = math.sqrt(sum(v * v for v in d)) or 1
        d = [v / n for v in d]
        rays.append((c, d))
        for i in range(3):
            for j in range(3):
                pij = (1 if i == j else 0) - d[i] * d[j]
                A[i][j] += pij
                b[i] += pij * c[j]
    if len(rays) < 2:
        return None, None
    f = solve3(A, b)
    if f is None:
        return None, None
    res = []
    for c, d in rays:
        v = [f[i] - c[i] for i in range(3)]
        t = sum(v[i] * d[i] for i in range(3))
        res.append(math.sqrt(max(0.0, sum(x * x for x in v) - t * t)))
    return f, percentile(res, 0.5)


# --- segmentation ----------------------------------------------------------------------

def find_support(pts, F, radius, bin_m=0.004):
    """Height of the level surface the object stands on: the busiest level in an annulus
    around the object (the object itself rarely reaches the annulus; the table does)."""
    inner = radius * 0.55
    ring = [p for p in pts if p[1] < F[1] + 0.02 and inner <= math.hypot(p[0] - F[0], p[2] - F[2]) <= radius]
    if len(ring) < 30:
        ring = [p for p in pts if p[1] < F[1] + 0.02]
    if not ring:
        return None, 0
    hist = defaultdict(int)
    for p in ring:
        hist[math.floor(p[1] / bin_m)] += 1
    best = max(list(hist), key=lambda k: hist.get(k - 1, 0) + hist[k] + hist.get(k + 1, 0))
    y0 = (best + 0.5) * bin_m
    near = [p[1] for p in ring if abs(p[1] - y0) <= 0.008]
    return percentile(near, 0.5), len(near)


def components(pts, voxel):
    grid = defaultdict(list)
    for i, p in enumerate(pts):
        grid[(math.floor(p[0] / voxel), math.floor(p[1] / voxel), math.floor(p[2] / voxel))].append(i)
    seen, comps = set(), []
    for start in grid:
        if start in seen:
            continue
        stack, cells = [start], []
        seen.add(start)
        while stack:
            c = stack.pop()
            cells.append(c)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        nb = (c[0] + dx, c[1] + dy, c[2] + dz)
                        if nb in grid and nb not in seen:
                            seen.add(nb)
                            stack.append(nb)
        comps.append([i for c in cells for i in grid[c]])
    return comps


def segment(pts, F, support_y, radius, clearance, max_height, voxel, min_points=20):
    cand = [p for p in pts if support_y + clearance < p[1] < support_y + max_height
            and math.hypot(p[0] - F[0], p[2] - F[2]) <= radius]
    if not cand:
        return [], 0
    comps = [c for c in components(cand, voxel) if len(c) >= min_points]
    if not comps:
        return [], 0

    def score(c):
        d = min(math.hypot(cand[i][0] - F[0], cand[i][2] - F[2]) for i in c)
        return (round(d / voxel), -len(c))
    comps.sort(key=score)
    main = comps[0]
    xs, zs = [cand[i][0] for i in main], [cand[i][2] for i in main]
    box = (min(xs) - 0.01, max(xs) + 0.01, min(zs) - 0.01, max(zs) + 0.01)
    merged = list(main)
    for c in comps[1:]:  # detached parts above the same footprint (lids, handles seen edge-on)
        mx = sum(cand[i][0] for i in c) / len(c)
        mz = sum(cand[i][2] for i in c) / len(c)
        if box[0] <= mx <= box[1] and box[2] <= mz <= box[3]:
            merged += c
    return [cand[i] for i in merged], len(comps)


def oriented_box(obj, support_y):
    n = len(obj)
    mx = sum(p[0] for p in obj) / n
    mz = sum(p[2] for p in obj) / n
    sxx = sum((p[0] - mx) ** 2 for p in obj) / n
    szz = sum((p[2] - mz) ** 2 for p in obj) / n
    sxz = sum((p[0] - mx) * (p[2] - mz) for p in obj) / n
    theta = 0.5 * math.atan2(2 * sxz, sxx - szz)  # major axis angle in x/z (atan2(z, x))
    c, s = math.cos(theta), math.sin(theta)
    u = [p[0] * c + p[2] * s for p in obj]
    v = [-p[0] * s + p[2] * c for p in obj]
    u0, u1 = percentile(u, 0.01), percentile(u, 0.99)
    v0, v1 = percentile(v, 0.01), percentile(v, 0.99)
    top = percentile([p[1] for p in obj], 0.995)
    cu, cv = (u0 + u1) / 2, (v0 + v1) / 2
    center = [cu * c - cv * s, cu * s + cv * c]
    return theta, center, [u1 - u0, top - support_y, v1 - v0]


# --- outputs --------------------------------------------------------------------------

def write_points_ply(path, pts):
    with open(path, 'wb') as f:
        f.write(f'ply\nformat binary_little_endian 1.0\ncomment scan-object points, object frame (meters, +Y up, support y=0)\n'
                f'element vertex {len(pts)}\nproperty float x\nproperty float y\nproperty float z\nend_header\n'.encode())
        st = struct.Struct('<fff')
        for p in pts:
            f.write(st.pack(*p))


def project(ph, p):
    """Object-frame point → normalized device coords for an upright photo pose; None if behind."""
    f, up = ph['forward'], ph['up']
    r = [f[1] * up[2] - f[2] * up[1], f[2] * up[0] - f[0] * up[2], f[0] * up[1] - f[1] * up[0]]
    d = [p[i] - ph['position'][i] for i in range(3)]
    z = sum(d[i] * f[i] for i in range(3))
    if z <= 1e-6:
        return None
    t = math.tan(math.radians(ph['fovY']) / 2)
    return (sum(d[i] * r[i] for i in range(3)) / z / (t * ph['aspect']), sum(d[i] * up[i] for i in range(3)) / z / t, z)


def plan(result, near_pts, obj_pts, path, ppm=900):
    from PIL import Image, ImageDraw
    sx, sy, sz = result['bounds']['size']
    span = max(sx, sz, sy, 0.1) * 0.8 + 0.12
    W = H = int(2 * span * ppm)
    img = Image.new('RGB', (W * 2 + 10, H), (18, 18, 22))
    d = ImageDraw.Draw(img)
    for panel, (title, ax) in enumerate([('top (x right, z down)', 2), ('front (x right, y up)', 1)]):
        ox = panel * (W + 10)
        P = (lambda x, z: (ox + (x + span) * ppm, (z + span) * ppm)) if ax == 2 else (lambda x, y: (ox + (x + span) * ppm, H - (y + span * 0.3) * ppm))
        for g in range(-int(span / 0.05), int(span / 0.05) + 1):
            col_ = (60, 60, 75) if g % 2 == 0 else (32, 32, 40)
            d.line([P(g * 0.05, -span), P(g * 0.05, span * 2)], fill=col_)
            d.line([P(-span, g * 0.05), P(span, g * 0.05)], fill=col_)
        inside = lambda p: abs(p[0]) < span and -span < p[ax] < span * (2 if ax == 1 else 1)
        for p in near_pts:
            if inside(p):
                d.point(P(p[0], p[ax]), fill=(90, 90, 100))
        for p in obj_pts:
            if inside(p):
                d.point(P(p[0], p[ax]), fill=(255, 170, 60))
        hx, hz = sx / 2, sz / 2

        def rect(a, b):
            (x0, y0), (x1, y1) = P(*a), P(*b)
            d.rectangle([min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)], outline=(120, 220, 255), width=2)
        if ax == 2:
            rect((-hx, -hz), (hx, hz))
            for i, ph in enumerate(result['photos']):
                x, z = ph['position'][0], ph['position'][2]
                if abs(x) < span and abs(z) < span:
                    f = ph['forward']
                    n = math.hypot(f[0], f[2]) or 1
                    d.line([P(x, z), P(x + f[0] / n * 0.06, z + f[2] / n * 0.06)], fill=(255, 90, 160), width=2)
                    d.text(P(x, z), str(i), fill=(255, 150, 200))
        else:
            rect((-hx, 0), (hx, sy))
            d.line([P(-span, 0), P(span, 0)], fill=(120, 255, 160), width=2)
        d.text((ox + 6, 6), f'{title}   grid 5 cm   box {sx * 100:.1f} x {sy * 100:.1f} x {sz * 100:.1f} cm (x, y, z)', fill=(230, 230, 230))
    img.save(path)
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('bundle')
    ap.add_argument('--room', type=int, default=None, help='capture index in the session (rooms/room-N); default: the only one')
    ap.add_argument('-o', default=None, help='output JSON (default <bundle>/object.json)')
    ap.add_argument('--points', default=None, help='segmented object points PLY (default next to the JSON)')
    ap.add_argument('--plan', default=None, help='top/front diagnostic PNG (needs Pillow)')
    ap.add_argument('--center', default=None, help='object location x,y,z in session coordinates (default: where photos converge)')
    ap.add_argument('--radius', type=float, default=0.6, help='search radius around the object in meters (raise for large objects)')
    ap.add_argument('--clearance', type=float, default=0.008, help='ignore points this close above the support (LiDAR noise)')
    ap.add_argument('--max-height', type=float, default=1.5)
    ap.add_argument('--voxel', type=float, default=0.012, help='clustering cell size in meters')
    a = ap.parse_args()

    warnings = []
    room = a.room
    meshes = sorted(f for f in os.listdir(os.path.join(a.bundle, 'mesh')) if f.endswith('.ply')) if os.path.isdir(os.path.join(a.bundle, 'mesh')) else []
    if room is None and len(meshes) > 1:
        ap.error(f'several captures in this session ({", ".join(meshes)}); choose one with --room N')
    mesh_path = os.path.join(a.bundle, 'mesh', f'room-{room}.ply') if room is not None else (os.path.join(a.bundle, 'mesh', meshes[0]) if meshes else None)
    if room is None and meshes:
        try:
            room = int(meshes[0].split('-')[1].split('.')[0])
        except (IndexError, ValueError):
            pass

    pts, source = [], None
    if mesh_path and os.path.exists(mesh_path):
        pts, source = read_ply_vertices(mesh_path), os.path.relpath(mesh_path, a.bundle)
    if len(pts) < 200:
        dp = depth_points(a.bundle)
        if len(dp) > len(pts):
            pts, source = dp, 'depth/frames.json'
    if not pts:
        sys.exit('no LiDAR geometry in this bundle (no mesh vertices and no depth frames)')

    photos_raw = load_photos(a.bundle, room)
    if a.center:
        F, residual = [float(v) for v in a.center.split(',')], None
    else:
        F, residual = focus_from_rays(photos_raw)
        if F is None:
            sys.exit('cannot locate the object from the photos; pass --center x,y,z (session coordinates)')
        if residual > a.radius:
            warnings.append(f'photo directions do not converge well (median miss {residual:.2f} m); check the plan or pass --center')

    near = [p for p in pts if math.hypot(p[0] - F[0], p[2] - F[2]) <= a.radius and F[1] - 1.5 < p[1] < F[1] + 1.0]
    support_y, support_n = find_support(near, F, a.radius)
    if support_y is None:
        support_y = min(p[1] for p in near) if near else F[1]
        warnings.append('no level support surface found; using the lowest nearby point')
    obj, n_clusters = segment(near, F, support_y, a.radius, a.clearance, a.max_height, a.voxel)
    if len(obj) < 50:
        sys.exit(f'found only {len(obj)} object points above the support at y={support_y:.3f}; try --center, a larger '
                 '--radius or a smaller --clearance, and check the capture covered the object')
    theta, center, size = oriented_box(obj, support_y)
    if size[1] < 0.02:
        warnings.append('object is under 2 cm tall in the LiDAR data; small objects may need photo-based height')
    if max(size) > a.radius * 1.6:
        warnings.append('object fills the search radius; it may be clipped (raise --radius)')

    c, s = math.cos(-theta), math.sin(-theta)
    R = [[c, 0, -s, 0], [0, 1, 0, 0], [s, 0, c, 0], [0, 0, 0, 1]]
    rc = apply(R, [center[0], support_y, center[1]])
    T = [[1, 0, 0, -rc[0]], [0, 1, 0, -support_y], [0, 0, 1, -rc[2]], [0, 0, 0, 1]]
    W2O = mul(T, R)
    to_obj = lambda p: apply(W2O, p)
    dir_obj = lambda d: apply(W2O, d, 0.0)

    photos = []
    for p in photos_raw:
        pm = mat(p['transform'])
        fx = p['intrinsics'][0]
        ph = {'file': p['file'], 'position': [round(v, 4) for v in to_obj(col(pm, 3))],
              'forward': [round(v, 5) for v in dir_obj([-v for v in col(pm, 2)])],
              'up': [round(v, 5) for v in dir_obj([-v for v in col(pm, 0)])],
              'fovY': round(math.degrees(2 * math.atan(p['width'] / 2 / fx)), 3), 'aspect': round(p['height'] / p['width'], 5),
              'blurPixels': p.get('blurPixels')}
        ndc = project(ph, [0, size[1] / 2, 0])
        ph['distance'] = round(math.dist(ph['position'], [0, size[1] / 2, 0]), 3)
        ph['objectInFrame'] = bool(ndc and abs(ndc[0]) <= 1 and abs(ndc[1]) <= 1)
        photos.append(ph)

    obj_local = [tuple(round(v, 4) for v in to_obj(p)) for p in obj]
    step = max(1, len(obj_local) // 60000)
    obj_local = obj_local[::step]
    hx, hz = size[0] / 2, size[2] / 2
    out = a.o or os.path.join(a.bundle, 'object.json')
    pts_path = a.points or os.path.join(os.path.dirname(os.path.abspath(out)), 'object-points.ply')
    result = {
        'kind': 'object',
        'format': 'scan-object/1',
        'source': os.path.basename(os.path.normpath(a.bundle)) + ('' if room is None else f' capture {room}'),
        'transform': {'theta': theta, 'center': center, 'supportY': support_y,
                      'worldToObject': [W2O[r][cc] for cc in range(4) for r in range(4)],
                      # same matrix under the room name, so reconstruct_bundle.py --room accepts object.json
                      'worldToRoom': [W2O[r][cc] for cc in range(4) for r in range(4)]},
        'support': {'kind': 'level', 'pointsNear': support_n},
        'focus': {'session': [round(v, 4) for v in F], 'object': [round(v, 4) for v in to_obj(F)],
                  'rayMedianMiss': None if residual is None else round(residual, 4), 'from': 'center' if a.center else 'photos'},
        'bounds': {'size': [round(v, 4) for v in size], 'min': [round(-hx, 4), 0, round(-hz, 4)], 'max': [round(hx, 4), round(size[1], 4), round(hz, 4)]},
        'points': {'file': os.path.relpath(pts_path, os.path.dirname(os.path.abspath(out))), 'count': len(obj_local), 'source': source},
        'polygon': [[-hx, hz], [hx, hz], [hx, -hz], [-hx, -hz]],
        'walls': [], 'objects': [],
        'photos': photos,
        'warnings': warnings,
    }
    write_points_ply(pts_path, obj_local)
    json.dump(result, open(out, 'w'), indent=1)
    in_frame = sum(p['objectInFrame'] for p in photos)
    print(f'object {size[0] * 100:.1f} × {size[1] * 100:.1f} × {size[2] * 100:.1f} cm (x × y × z), support at session y={support_y:.3f}, '
          f'{len(obj):,} LiDAR points from {source} ({n_clusters} clusters), {in_frame}/{len(photos)} photos see it → {out}')
    for w in warnings:
        print('warning:', w)
    if a.plan:
        near_local = [to_obj(p) for p in near[::max(1, len(near) // 40000)]]
        print(plan(result, near_local, obj_local, a.plan))


if __name__ == '__main__':
    main()
