"""The parts of a floor that are not laid from tiles but cut by a script.

Two kinds, both from terrain_underground.lua and carve_tunnels.lua, and both
done the game's way: as convex hulls swept through the rock.

**Shapes cut by hand.** A few floors repaint part of their bedrock as a rock
you can dig before any tile goes in: the onboarding floor three boxes of it
along the way out, the two drill floors a great slab with the lift standing in
a cone of bedrock left in the middle of it. Only the material changes; the
rock stays solid until a tunnel or the player goes through it.

**Tunnels.** The generator paths corridors between the caves and saves each as
a list of points and a type. CarveTunnel then runs a spline through the
points, stands a cross-section across it at every step, and fills the convex
hull of each pair of neighbouring sections. What that hull does depends on the
type: a plain tunnel empties it, a vein first lays ore and rock along its
middle and then clears part of that again.

What is not reproduced is the engine's noise. Its convex hull operations take
a noise frequency and intensity that roughen a wall by up to a couple of
metres, and the vein widths come from sm.noise.simplexNoise1d; both are engine
functions with no source on disk. Here the walls are smooth and the widths come
from a stand-in noise of the same range, so a tunnel runs exactly where the
game dug it and is about as wide, but not bump for bump the same.
"""

import itertools
import math

import numpy as np

from . import voxels
from .voxels import CHUNK, CELL_CHUNKS, FULL

ALL = frozenset(range(8))


def _only(*materials):
    return frozenset(materials)


# -- convex hulls -------------------------------------------------------------


class Hull(object):
    """The convex hull of a handful of points, as the planes that bound it."""

    def __init__(self, points):
        p = np.asarray(points, np.float64)
        self.lo = p.min(axis=0)
        self.hi = p.max(axis=0)
        normals, offsets = [], []
        n = len(p)
        if n >= 4:
            tri = np.array(list(itertools.combinations(range(n), 3)))
            a, b, c = p[tri[:, 0]], p[tri[:, 1]], p[tri[:, 2]]
            nrm = np.cross(b - a, c - a)
            length = np.linalg.norm(nrm, axis=1)
            ok = length > 1e-9
            nrm, a = nrm[ok] / length[ok, None], a[ok]
            d = (nrm * a).sum(axis=1)
            side = p.dot(nrm.T) - d                     # (points, planes)
            eps = 1e-6 * max(1.0, float(np.abs(p).max()))
            out = (side <= eps).all(axis=0)
            inn = (side >= -eps).all(axis=0)
            nrm = np.concatenate([nrm[out], -nrm[inn & ~out]])
            d = np.concatenate([d[out], -d[inn & ~out]])
            # The same face turns up once for every triple of points on it.
            key = np.round(np.concatenate([nrm, d[:, None]], axis=1), 5)
            _u, first = np.unique(key, axis=0, return_index=True)
            normals, offsets = nrm[first], d[first]
        self.normals = np.asarray(normals, np.float64).reshape(-1, 3)
        self.offsets = np.asarray(offsets, np.float64).reshape(-1)

    def distance(self, pts):
        """How far outside the hull each point is: negative inside. Exact
        inside; outside, the distance to the farthest face plane, which is a
        lower bound and as good as exact a metre from the wall."""
        if not len(self.offsets):
            return np.full(len(pts), np.inf)
        return (pts.dot(self.normals.T) - self.offsets).max(axis=1)


def _cells(hull, pad=1.0):
    """The voxels the hull can touch: per chunk, the slice of it to test.

    Yields (chunk key, (slice x, slice y, slice z), centres (n, 3)) with the
    voxel centres of that slice in metres, so a small hull costs a small
    number of voxels however many chunks it straddles.
    """
    lo = np.floor(hull.lo - pad).astype(int)
    hi = np.ceil(hull.hi + pad).astype(int)
    c0 = np.floor_divide(lo, CHUNK)
    c1 = np.floor_divide(hi - 1, CHUNK)
    for kx in range(c0[0], c1[0] + 1):
        for ky in range(c0[1], c1[1] + 1):
            for kz in range(c0[2], c1[2] + 1):
                base = np.array([kx, ky, kz]) * CHUNK
                a = np.clip(lo - base, 0, CHUNK)
                b = np.clip(hi - base, 0, CHUNK)
                if (b <= a).any():
                    continue
                g = np.mgrid[a[0]:b[0], a[1]:b[1], a[2]:b[2]].reshape(3, -1).T
                yield ((kx, ky, kz),
                       (slice(a[0], b[0]), slice(a[1], b[1]), slice(a[2], b[2])),
                       g + base + 0.5)


def set_material(rock, points, material, among):
    """setMaterialConvexHull: repaint the hull's voxels of the given
    materials, density untouched."""
    hull = Hull(points)
    for key, cut, centres in _cells(hull, pad=0.0):
        inside = hull.distance(centres) <= 0
        if not inside.any():
            continue
        where = np.zeros((CHUNK, CHUNK, CHUNK), bool)
        where[cut] = inside.reshape(
            cut[0].stop - cut[0].start, cut[1].stop - cut[1].start,
            cut[2].stop - cut[2].start)
        rock.set_material(key, where, material, among)


def set_density(rock, points, density, among, material=None):
    """setDensityConvexHull, or setMaterialAndDensityConvexHull with a
    material.

    The density is ramped across the last metre of the wall rather than
    switched, the way every surface the game builds is: a hull emptied of rock
    leaves a wall that slopes from solid to air over one voxel, which is what
    lets it come out smooth instead of in steps.
    """
    hull = Hull(points)
    target = int(round(float(density) * FULL))
    lut = voxels._mask_lut(among)
    for key, cut, centres in _cells(hull):
        sd = hull.distance(centres)
        if not (sd < 0.5).any():
            continue
        shape = (cut[0].stop - cut[0].start, cut[1].stop - cut[1].start,
                 cut[2].stop - cut[2].start)
        sd = sd.reshape(shape)
        dst = rock.dense(key)
        part = dst[cut]
        mat = part >> 5
        den = (part & FULL).astype(np.int16)
        ok = lut[mat]
        # How much of the voxel the hull covers, as a density.
        cover = np.clip(0.5 - sd, 0.0, 1.0)
        if target == 0:
            new = np.minimum(den, np.round((1.0 - cover) * FULL)
                             .astype(np.int16))
        else:
            new = np.maximum(den, np.round(cover * target).astype(np.int16))
        hit = ok & (new != den)
        if material is not None:
            paint = ok & (sd <= 0)
            mat = np.where(paint, int(material), mat)
            hit |= paint
        if not hit.any():
            continue
        part[...] = np.where(hit, (mat << 5) | new, part).astype(np.uint8)
        dst[cut] = part
        rock.put(key, dst)


def _box(lo, hi, margin_lo=0.0, margin_hi=0.0):
    """addHullBox: the eight corners of a box given in chunks, in metres."""
    a = [v + margin_lo for v in lo]
    b = [v + margin_hi for v in hi]
    return [(x * CHUNK, y * CHUNK, z * CHUNK)
            for z in (a[2], b[2]) for y in (a[1], b[1]) for x in (a[0], b[0])]


# -- the shapes cut by hand -------------------------------------------------


def hand_cut(rock, floor):
    """The material-only cuts GetVoxelTerrainForCell makes before any tile."""
    depth = floor.depth
    if depth == 2:
        # The onboarding floor: three boxes of diggable rock (material 2)
        # along the way from the lift to the first cave.
        for lo, hi in (((-4, -16, 4), (8, 4, 6)),
                       ((-4, -24, 2), (12, -16, 6)),
                       ((-4, -48, 2), (8, -24, 6))):
            set_material(rock, _box(lo, hi), 2, _only(7))
    elif depth in (4, 6):
        b = floor.grid["bounds"]
        x_min = int(b["xMin"]) * CELL_CHUNKS
        x_max = (int(b["xMax"]) + 1) * CELL_CHUNKS
        y_min = int(b["yMin"]) * CELL_CHUNKS
        y_max = (int(b["yMax"]) + 1) * CELL_CHUNKS
        margin = (1 + 2) / 16.0
        pts = (_box((x_min, -24, 0), (x_max, -4, 8), margin, -margin)
               + _box((-4, y_min, 0), (8, y_max - 4, 8), margin, -margin))
        set_material(rock, pts, 2, _only(7))
        # The lift stands in a cone of bedrock left where it was.
        top_lo, top_hi, height = -2, 6, 4
        bot_lo, bot_hi = top_lo - height, top_hi + height
        cone = [(top_lo, top_lo, height), (top_hi, top_lo, height),
                (top_hi, top_hi, height), (top_lo, top_hi, height),
                (bot_lo, bot_lo, 0), (bot_hi, bot_lo, 0),
                (bot_hi, bot_hi, 0), (bot_lo, bot_hi, 0)]
        set_material(rock, [(x * CHUNK, y * CHUNK, z * CHUNK - 1)
                            for x, y, z in cone], 7, _only(2))


# -- tunnels ------------------------------------------------------------------


def _spline_distances(points):
    out = [0.0]
    for a, b in zip(points, points[1:]):
        out.append(out[-1] + float(np.linalg.norm(np.subtract(b, a))))
    return out


def _lerp(a, b, t):
    return a + (b - a) * t


def spline(points, p, distances):
    """util.lua's spline, line for line: a non-uniform Catmull-Rom through
    ``points`` (1-based parameter ``p``), knots spaced by arc length."""
    n = len(points)
    i0 = int(math.floor(p))
    if i0 < 1:
        i0, p = 1, 1.0
    elif i0 >= n:
        i0, p = n - 1, float(n)
    inv = 1.0 / distances[-1] if distances[-1] else 0.0
    u = ((p - i0) * (distances[i0] - distances[i0 - 1]) + distances[i0 - 1]) * inv

    def ui(o):
        i = min(max(i0 + o, 1), n)
        return distances[i - 1] * inv

    pts = [np.asarray(points[max(i0 - 1, 1) - 1], np.float64),
           np.asarray(points[i0 - 1], np.float64),
           np.asarray(points[i0], np.float64),
           np.asarray(points[min(i0 + 2, n) - 1], np.float64)]

    def t(num, den):
        v = num / den if den else float("inf")
        return v if math.isfinite(v) else 0.0

    p11 = _lerp(pts[0], pts[1], t(u - ui(-2), ui(1) - ui(-2)))
    p21 = _lerp(pts[1], pts[2], t(u - ui(-1), ui(2) - ui(-1)))
    p31 = _lerp(pts[2], pts[3], t(u - ui(0), ui(3) - ui(0)))
    p12 = _lerp(p11, p21, t(u - ui(-1), ui(1) - ui(-1)))
    p22 = _lerp(p21, p31, t(u - ui(0), ui(2) - ui(0)))
    return _lerp(p12, p22, t(u - ui(0), ui(1) - ui(0)))


def _frame(direction, up_hint):
    d = direction / (np.linalg.norm(direction) or 1.0)
    up = np.array([0.0, 0.0, 1.0])
    if np.linalg.norm(d - up) < 1e-2 or np.linalg.norm(-d - up) < 1e-2:
        up = up_hint if up_hint is not None else np.array([1.0, 0.0, 0.0])
    right = np.cross(d, up)
    right /= np.linalg.norm(right) or 1.0
    up = np.cross(right, d)
    up /= np.linalg.norm(up) or 1.0
    return right, up


def prepare(points, detail):
    """prepareSpline: positions along the spline with a frame at each."""
    distances = _spline_distances(points)
    if distances[-1] <= 0:
        return []
    steps = (len(points) - 1) * detail
    pos = [spline(points, 1 + k / float(detail), distances)
           for k in range(steps + 1)]
    out = []
    up = None
    for k, here in enumerate(pos):
        a = pos[max(k - 1, 0)]
        b = pos[min(k + 1, len(pos) - 1)]
        right, up = _frame(b - a, up)
        out.append((here, right, up))
    return out


def _noise(x):
    """A smooth noise in -1..1 standing in for sm.noise.simplexNoise1d."""
    i = math.floor(x)
    f = x - i

    def grad(n):
        n = (int(n) * 374761393 + 668265263) & 0xFFFFFFFF
        n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
        return ((n & 0xFFFF) / 32767.5) - 1.0

    s = f * f * (3 - 2 * f)
    return max(-1.0, min(1.0, 2.0 * (grad(i) * f * (1 - s)
                                     + grad(i + 1) * (f - 1) * s)))


def _clamp(v, lo, hi):
    return lo if v < lo else hi if v > hi else v


def _size(idx, shape, i, count):
    """selectSize, with the stand-in noise."""
    def signed(seed_c, seed_m, div):
        return _noise(seed_c + idx * seed_m + i / div)

    def absn(seed_c, seed_m, div):
        return abs(_noise(seed_c + idx * seed_m + i / div))

    def wave(period, shift=0.0, scale=1.0):
        return math.sqrt(_clamp((math.sin(math.pi * (i / period - 0.5)) + shift)
                                * scale, 0, 1))

    fn = {
        "vein_rich": lambda: _clamp(5 * signed(2672, 2, 1.7) + 1, 2, 4),
        "vein_t1_t1": lambda: wave(3) * 3,
        "vein_t1_rock1": lambda: max(_clamp(4 * absn(2791, 131, 1.7) + 2, 2, 5),
                                     wave(3, 0.5, 1 / 1.5) * 4.5),
        "vein_t1_clear": lambda: _clamp(4 * absn(2791, 131, 1.7) + 1, 1, 2),
        "vein_t4_rock1": lambda: 2.0,
        "vein_t4_t4": lambda: wave(6) * 4.5,
        "vein_t4_clear": lambda: wave(6, -0.5, 2.0) * 3,
    }.get(shape, lambda: 4.0)
    ends = {"vein_rich": 1.0, "vein_t1_rock1": 2.0, "vein_t1_clear": 0.0}
    start = end = ends.get(shape)
    if start is None:
        start, end = fn(), fn()
    if i == 1:
        return start
    if i == count:
        return end
    if count == 3 and i == 2:
        return (start + end) * 0.25 + fn() * 0.5
    if i == 2:
        return (start + fn()) * 0.5
    if i == count - 1:
        return (end + fn()) * 0.5
    return fn()


_SECTION = [(-0.5, -1.0), (0.5, -1.0), (1.0, -0.5), (1.0, 0.5),
            (0.5, 1.0), (-0.5, 1.0), (-1.0, 0.5), (-1.0, -0.5)]

# carve_tunnels.lua's TunnelConfig: what each kind of tunnel does to the rock,
# in order. (operation material, density, shape, materials it acts on, detail)
TUNNELS = {
    "TtDefault": [(None, 0, "", ALL - {7}, 1)],
    "TtVeinT1": [(5, 1, "vein_t1_t1", _only(2), 3),
                 (1, 1, "vein_t1_rock1", _only(2), 3),
                 (None, 0, "vein_t1_clear", _only(1), 3)],
    "TtVeinT4": [(5, 1, "vein_t4_t4", _only(2), 3),
                 (1, 1, "vein_t4_rock1", _only(2), 1),
                 (None, 0, "vein_t4_clear", _only(5), 3)],
    "TtVeinRich": [(4, 1, "vein_rich", _only(2), 1)],
    "TtVeinSparkstone": [],
}


def carve_one(rock, idx, points, kind):
    """CarveTunnel for one tunnel."""
    if len(points) < 2:
        return 0
    frames = {}
    cut = 0
    for material, density, shape, among, detail in TUNNELS.get(kind, []):
        if detail not in frames:
            frames[detail] = prepare(points, detail)
        line = frames[detail]
        count = len(line)
        if count < 2:
            continue
        sizes = [_size(idx, shape, i + 1, count) for i in range(count)]
        for i in range(1, count):
            hull = []
            for k in (i - 1, i):
                here, right, up = line[k]
                s = sizes[k]
                if s <= 0:
                    continue
                for a, b in _SECTION:
                    hull.append(here + right * (a * s) + up * (b * s))
            a_pos, b_pos = line[i - 1][0], line[i][0]
            prev = line[i - 2][0] if i >= 2 else a_pos - (b_pos - a_pos)
            nxt = line[i + 1][0] if i + 1 < count else b_pos + (b_pos - a_pos)
            hull.append((prev + a_pos) / 2.0)
            hull.append((b_pos + nxt) / 2.0)
            if len(hull) < 4:
                continue
            set_density(rock, hull, density, among, material)
            cut += 1
    return cut


def carve(rock, floor):
    """Every tunnel the generator saved for this floor."""
    raw = (floor.grid.get("tunnels") or {})
    items = sorted(raw.items(), key=lambda kv: kv[0]) \
        if isinstance(raw, dict) else list(enumerate(raw, 1))
    done = 0
    for idx, t in items:
        if not isinstance(t, dict):
            continue
        pos = t.get("positions") or {}
        if isinstance(pos, dict):
            pos = [pos[k] for k in sorted(pos)]
        pts = [(float(p[0]), float(p[1]), float(p[2])) for p in pos]
        done += carve_one(rock, int(idx), pts, t.get("tunnelType"))
    return done
