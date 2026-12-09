"""The underground as a surface you can fly through.

:mod:`voxels` gives a floor's rock; this turns it into what the game itself
draws, the surface where the rock meets the air (:mod:`mesher`), and makes that
surface worth looking at: every vertex gets the colour its material is drawn in
on a floor, a wall or a ceiling (:mod:`voxelmats`), how shut in it is (a corner
of a tunnel is darker than the middle of a cavern floor), and whether the
player's own digging made it.

The mesh is oriented the way the mesher leaves it, every triangle facing the
air. That is the whole of the cutaway: drawn with back faces culled, a cave
seen from above has no lid -- its roof faces down, away from the eye, and
vanishes -- so the floors show through rock that was never cut, and lowering a
cut plane through the floor uncovers the caves under the caves.

A floor is meshed a 16 m column at a time, so the most it ever holds at once is
one column's slab of rock however big the floor is. ``step`` meshes at two or
four metres a sample rather than one, which is how a page with a triangle
budget gets a whole Mining Hub into it: a quarter of the triangles for each
doubling, at the cost of the smallest workings.
"""

import numpy as np

from . import mesher
from .voxelmats import pretty
from .voxels import CHUNK, FULL, ISO

B = 16                       # samples along a block's edge, as the mesher wants
PART = 65535                 # vertices in a run that 16-bit indices can reach

# How the openness of a vertex is judged: the share of air in a box around a
# point a little way out from the surface along its normal, at two sizes. The
# field is kept in cells of AO_CELL metres, which is plenty for something
# this soft and keeps a whole floor's worth of it small.
AO_CELL = 4
AO_NEAR = (1, 2.5)           # box radius in cells, metres out along the normal
AO_FAR = (3, 7.0)


class CaveMesh(object):
    """A floor's surface. Positions are world metres -- x east, y north, z up,
    the voxel at index i of chunk c standing at 16 c + i -- and every run in
    ``parts`` is (first vertex, vertices, first triangle, triangles) with fewer
    than 65536 vertices, so a run can be drawn with 16-bit indices."""

    def __init__(self, step):
        self.step = step
        self.pos = np.zeros((0, 3), np.float32)
        self.normal = np.zeros((0, 3), np.float32)
        self.rgb = np.zeros((0, 3), np.uint8)
        self.ao = np.zeros(0, np.uint8)
        self.mine = np.zeros(0, bool)
        self.mat = np.zeros(0, np.uint8)
        self.tris = np.zeros((0, 3), np.uint32)
        self.parts = []
        self.blocks = 0

    @property
    def vertices(self):
        return len(self.pos)

    @property
    def triangles(self):
        return len(self.tris)

    def bounds(self):
        if not len(self.pos):
            return np.zeros(3, np.float32), np.zeros(3, np.float32)
        return self.pos.min(axis=0), self.pos.max(axis=0)


def _state(v):
    """0 all air, 1 all solid, 2 both, for one stored chunk."""
    if isinstance(v, int):
        return 1 if (v & FULL) > ISO else 0
    s = (v & FULL) > ISO
    if s.all():
        return 1
    return 2 if s.any() else 0


def block_states(rock, step):
    """{block key: state} for the blocks a floor's stored chunks fall in, a
    block being ``step`` chunks along each edge; anything not listed is the
    floor's default all through."""
    default = 1 if (rock.default & FULL) > ISO else 0
    out = {}
    for (x, y, z), v in rock.chunks.items():
        k = (x // step, y // step, z // step)
        s = _state(v)
        was = out.get(k)
        if was is None:
            # A block of several chunks is only uniform if every chunk in it
            # is, the unstored ones being the default.
            was = default if step > 1 else s
        out[k] = s if was == s else 2
    return out, default


def _wanted(states, default):
    """The blocks worth meshing: mixed ones, and uniform ones with a
    neighbour that differs -- the surface between them is drawn by whichever
    block holds the lower end of the edges it crosses, so both sides of every
    face between two kinds of block have to be looked at."""
    want = set()
    for k, s in states.items():
        if s == 2:
            want.add(k)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    n = (k[0] + dx, k[1] + dy, k[2] + dz)
                    t = states.get(n, default)
                    if t != s or t == 2:
                        want.add(n)
                        want.add(k)
    return want


def _slab(rock, by_x, x_lo, x_hi, y_lo, y_hi, z_lo, z_hi, mine_by_x):
    """Fine voxels for x in [x_lo, x_hi) etc. (metres), as voxel bytes, and
    which of them the player changed."""
    shape = (x_hi - x_lo, y_hi - y_lo, z_hi - z_lo)
    vox = np.full(shape, rock.default, np.uint8)
    mine = np.zeros(shape, bool)
    for cx in range(x_lo // CHUNK, (x_hi - 1) // CHUNK + 1):
        for (cy, cz), v in by_x.get(cx, {}).items():
            _put(vox, v, cx, cy, cz, x_lo, y_lo, z_lo)
        for (cy, cz), m in mine_by_x.get(cx, {}).items():
            _put(mine, m, cx, cy, cz, x_lo, y_lo, z_lo)
    return vox, mine


def _put(dst, v, cx, cy, cz, x_lo, y_lo, z_lo):
    o = (cx * CHUNK - x_lo, cy * CHUNK - y_lo, cz * CHUNK - z_lo)
    a = [max(0, -o[i]) for i in range(3)]
    b = [min(CHUNK, dst.shape[i] - o[i]) for i in range(3)]
    if any(b[i] <= a[i] for i in range(3)):
        return
    sl = tuple(slice(o[i] + a[i], o[i] + b[i]) for i in range(3))
    if isinstance(v, (int, bool, np.integer, np.bool_)):
        dst[sl] = v
    else:
        dst[sl] = v[a[0]:b[0], a[1]:b[1], a[2]:b[2]]


def _coarsen(vox, mine, s):
    """Density as the mean over s x s x s, material that of the densest voxel
    in it, and changed if any of it was."""
    if s == 1:
        return (vox & FULL), (vox >> 5), mine
    X, Y, Z = (n // s for n in vox.shape)
    d = (vox & FULL).reshape(X, s, Y, s, Z, s).transpose(0, 2, 4, 1, 3, 5) \
        .reshape(X, Y, Z, s ** 3)
    m = (vox >> 5).reshape(X, s, Y, s, Z, s).transpose(0, 2, 4, 1, 3, 5) \
        .reshape(X, Y, Z, s ** 3)
    pick = d.argmax(axis=3)[..., None]
    mat = np.take_along_axis(m, pick, axis=3)[..., 0]
    dens = d.mean(axis=3, dtype=np.float32)
    mn = mine.reshape(X, s, Y, s, Z, s).any(axis=(1, 3, 5))
    return dens, mat, mn


def openness_field(rock):
    """The share of air in each AO_CELL-metre cell of the floor, and where the
    field starts (metres). Rock that was never stored counts as the default."""
    ext = rock.extent()
    if ext is None:
        return None, None
    lo, hi = ext
    lo = lo - 1
    hi = hi + 1
    per = CHUNK // AO_CELL
    shape = tuple(int(n) * per for n in (hi - lo))
    air0 = 0.0 if (rock.default & FULL) > ISO else 1.0
    f = np.full(shape, air0, np.float32)
    for (x, y, z), v in rock.chunks.items():
        o = [(int(c) - int(l)) * per for c, l in zip((x, y, z), lo)]
        if isinstance(v, int):
            val = 0.0 if (v & FULL) > ISO else 1.0
            f[o[0]:o[0] + per, o[1]:o[1] + per, o[2]:o[2] + per] = val
        else:
            a = ((v & FULL) <= ISO).reshape(per, AO_CELL, per, AO_CELL,
                                            per, AO_CELL)
            f[o[0]:o[0] + per, o[1]:o[1] + per, o[2]:o[2] + per] = \
                a.mean(axis=(1, 3, 5))
    return f, lo.astype(np.float64) * CHUNK


def _box(f, r):
    """Mean over a (2r+1)^3 box, edges clamped, by running sums per axis."""
    out = f
    for ax in range(3):
        pad = [(0, 0)] * 3
        pad[ax] = (r + 1, r)
        p = np.pad(out, pad, mode="edge")
        c = np.cumsum(p, axis=ax, dtype=np.float64)
        n = out.shape[ax]
        hi = np.take(c, np.arange(2 * r + 1, 2 * r + 1 + n), axis=ax)
        lo = np.take(c, np.arange(0, n), axis=ax)
        out = ((hi - lo) / (2 * r + 1)).astype(np.float32)
    return out


def _sample(f, origin, pts):
    """Trilinear lookup of field f (cells of AO_CELL m from origin) at pts."""
    g = (pts - origin) / AO_CELL - 0.5
    i = np.floor(g).astype(np.int64)
    t = (g - i).astype(np.float32)
    hi = np.array(f.shape) - 1
    out = np.zeros(len(pts), np.float32)
    for dx in (0, 1):
        for dy in (0, 1):
            for dz in (0, 1):
                ix = np.clip(i[:, 0] + dx, 0, hi[0])
                iy = np.clip(i[:, 1] + dy, 0, hi[1])
                iz = np.clip(i[:, 2] + dz, 0, hi[2])
                w = ((t[:, 0] if dx else 1 - t[:, 0])
                     * (t[:, 1] if dy else 1 - t[:, 1])
                     * (t[:, 2] if dz else 1 - t[:, 2]))
                out += w * f[ix, iy, iz]
    return out


def occlusion(rock, pos, normal):
    """Per vertex, 0 (shut in) to 255 (open air all round)."""
    if not len(pos):
        return np.zeros(0, np.uint8)
    f, origin = openness_field(rock)
    near = _box(f, AO_NEAR[0])
    far = _box(f, AO_FAR[0])
    p = pos.astype(np.float64)
    n = normal.astype(np.float64)
    a = _sample(near, origin, p + n * AO_NEAR[1])
    b = _sample(far, origin, p + n * AO_FAR[1])
    # Open floor in a big cavern sits around 0.6; a crack in a wall near 0.1.
    o = np.clip((0.45 * a + 0.55 * b - 0.04) / 0.56, 0.0, 1.0)
    o = o * o * (3.0 - 2.0 * o)
    return np.round(o * 255.0).astype(np.uint8)


# Triangles per block meshed, at any step, the blocks being the step's own:
# 283 to 386 over the Mining Hub and the onboarding floor at one, two and four
# metres a sample.
PER_BLOCK = 360


def estimate(rock, step=1):
    """Roughly how many triangles meshing at ``step`` would give."""
    states, default = block_states(rock, step)
    return len(_wanted(states, default)) * PER_BLOCK


def choose_step(rock, budget):
    """The finest step whose mesh should fit in ``budget`` triangles."""
    for step in (1, 2, 4):
        if budget is None or estimate(rock, step) <= budget:
            return step
    return 8


def build(rock, materials, step=1, progress=None):
    """Mesh a floor's rock. ``materials`` is a voxelmats.Materials."""
    out = CaveMesh(step)
    if not rock.chunks:
        return out
    s = int(step)
    states, default = block_states(rock, s)
    want = sorted(_wanted(states, default))
    if not want:
        return out
    keys = np.array(want, np.int64)
    blo, bhi = keys.min(axis=0), keys.max(axis=0) + 1
    span = B * s                                   # metres a block covers

    by_x, mine_by_x = {}, {}
    for (x, y, z), v in rock.chunks.items():
        by_x.setdefault(x, {})[(y, z)] = v
    for (x, y, z), m in rock.mine.items():
        mine_by_x.setdefault(x, {})[(y, z)] = m

    columns = {}
    for k in want:
        columns.setdefault(k[0], []).append(k)

    y_lo, y_hi = int(blo[1]) * span - s, int(bhi[1]) * span + s
    z_lo, z_hi = int(blo[2]) * span - s, int(bhi[2]) * span + s

    pos, nrm, mat, mine, tris, parts = [], [], [], [], [], []
    nv = nt = 0
    run_v = run_t = 0
    run_first_v = run_first_t = 0
    done = 0
    for bx in sorted(columns):
        x_lo = bx * span - s
        vox, mn = _slab(rock, by_x, x_lo, x_lo + span + 2 * s, y_lo, y_hi,
                        z_lo, z_hi, mine_by_x)
        dens, mats, mn = _coarsen(vox, mn, s)
        col = columns[bx]
        for a in range(0, len(col), 256):
            batch = col[a:a + 256]
            sl = [(slice(0, B + 2),
                   slice((by - int(blo[1])) * B, (by - int(blo[1])) * B + B + 2),
                   slice((bz - int(blo[2])) * B, (bz - int(blo[2])) * B + B + 2))
                  for _bx, by, bz in batch]
            d = np.stack([dens[q] for q in sl])
            m = np.stack([mats[q] for q in sl])
            res = mesher.surface_nets(d, ISO, m)
            if not len(res["tris"]):
                continue
            # The mesher makes a vertex for every cell that has a surface in
            # it, a ring of the neighbours' cells included; only the ones some
            # triangle of this block uses are kept.
            used = np.zeros(len(res["pos"]), bool)
            used[res["tris"].ravel()] = True
            remap = np.cumsum(used) - 1
            blk = res["block"][used]
            p = res["pos"][used]
            origin = np.array([[bx, by, bz] for _bx, by, bz in batch],
                              np.float32)[blk] * B
            # A coarse sample is the mean of s fine ones, so it stands in the
            # middle of them.
            world = (origin + p) * s + (s - 1) * 0.5
            # Which sample is nearest: was it one the player changed?
            q = np.clip(np.round(p).astype(np.int64) + 1, 0, B + 1)
            mb = np.stack([mn[c] for c in sl])
            flag = mb[blk, q[:, 0], q[:, 1], q[:, 2]]
            # Every triangle belongs to one block, and the vertices come out
            # block by block; ordering the triangles the same way lets a run
            # be cut between any two blocks and stay under 65536 vertices.
            t = remap[res["tris"]].astype(np.int64)
            tb = blk[t[:, 0]]
            order = np.argsort(tb, kind="stable")
            t, tb = t[order], tb[order]
            ids = np.arange(len(batch))
            v_n = (np.searchsorted(blk, ids, side="right")
                   - np.searchsorted(blk, ids))
            t_n = (np.searchsorted(tb, ids, side="right")
                   - np.searchsorted(tb, ids))
            for k, tn in zip(v_n.tolist(), t_n.tolist()):
                if not k:
                    continue
                if run_v + k > PART and run_v:
                    parts.append((run_first_v, run_v, run_first_t, run_t))
                    run_first_v, run_first_t = nv, nt
                    run_v = run_t = 0
                run_v += k
                run_t += tn
                nv += k
                nt += tn
            pos.append(world.astype(np.float32))
            nrm.append(res["normal"][used])
            mat.append(res["mat"][used])
            mine.append(flag)
            tris.append((t + (nv - len(p))).astype(np.uint32))
        done += 1
        if progress:
            progress(done, len(columns))
    if run_v:
        parts.append((run_first_v, run_v, run_first_t, run_t))
    if not pos:
        return out
    out.pos = np.concatenate(pos)
    out.normal = np.concatenate(nrm)
    out.mat = np.concatenate(mat)
    out.mine = np.concatenate(mine)
    out.tris = np.concatenate(tris)
    out.parts = parts
    out.blocks = len(want)
    out.rgb = np.clip(materials.facing(out.mat, out.normal[:, 2]), 0, 255) \
        .astype(np.uint8)
    out.ao = occlusion(rock, out.pos, out.normal)
    return out


# -- for a page and a window --------------------------------------------------

# How the page is handed a mesh: one zlib stream of six arrays, each starting
# on a four-byte boundary so the page can view it in place.
#
#     pos     int16 x 3 a vertex   the change from the vertex before, of a
#                                  position quantised to 16 bits over the
#                                  mesh's box; summed, modulo 65536, it is the
#                                  position again
#     normal  int8 x 3             a unit normal times 127, pointing into air
#     ao      uint8                0 shut in .. 255 open
#     rgb     uint8 x 3            the colour of the material, facing included
#     flags   uint8                bit 0: the player's own digging made it
#     index   int32 x 3 a triangle the change from the index before; summed,
#                                  the vertex indices, wound anticlockwise as
#                                  seen from the air
#
# Delta-coding is for the compressor's sake: neighbouring vertices sit close
# together and neighbouring triangles share vertices, so the differences are
# small numbers that repeat, and the deflated page comes out half the size it
# would be otherwise.
SECTIONS = ("pos", "normal", "ao", "rgb", "flags", "index")


def to_viewer(pos, left, top):
    """World metres to the viewers' frame: x east, y up, z south, measured
    from the middle of the map (the frame output._placed puts places in)."""
    pos = np.asarray(pos, np.float32)
    out = np.empty(pos.shape, np.float32)
    out[:, 0] = pos[:, 0] - left
    out[:, 1] = pos[:, 2]
    out[:, 2] = top - pos[:, 1]
    return out


def _normals_to_viewer(n):
    n = np.asarray(n, np.float32)
    return np.stack([n[:, 0], n[:, 2], -n[:, 1]], axis=1)


def legend(mesh, materials):
    """The materials the surface is made of, most of it first: (name, rgb,
    share of the vertices) for each one that is more than a trace."""
    if not mesh.vertices:
        return []
    n = np.bincount(mesh.mat.astype(np.intp), minlength=8)[:8]
    out = []
    for m in np.argsort(-n):
        share = n[m] / float(mesh.vertices)
        if share < 0.002:
            break
        rgb = [int(round(c)) for c in materials.rgb[m, 1]]
        out.append((pretty(materials.names[m]), rgb, round(float(share), 4)))
    return out


def page_payload(mesh, left, top, materials=None):
    """{"blob": deflated bytes, "meta": what the page needs to read them}, or
    None for a floor with no surface at all."""
    import zlib

    if not mesh.triangles:
        return None
    v = to_viewer(mesh.pos, left, top)
    lo = v.min(axis=0)
    span = np.maximum(v.max(axis=0) - lo, 1e-3)
    q = np.clip(np.round((v - lo) / span * 65535.0), 0, 65535).astype(np.int64)
    dq = np.diff(q, axis=0, prepend=np.zeros((1, 3), np.int64))
    arrays = {
        "pos": dq.astype(np.int16),
        "normal": np.clip(np.round(_normals_to_viewer(mesh.normal) * 127.0),
                          -127, 127).astype(np.int8),
        "ao": mesh.ao.astype(np.uint8),
        "rgb": mesh.rgb.astype(np.uint8),
        "flags": mesh.mine.astype(np.uint8),
        "index": np.diff(mesh.tris.astype(np.int64).ravel(),
                         prepend=0).astype(np.int32),
    }
    offsets, chunks, at = {}, [], 0
    for name in SECTIONS:
        raw = np.ascontiguousarray(arrays[name]).tobytes()
        offsets[name] = at
        pad = (-len(raw)) % 4
        chunks.append(raw + b"\0" * pad)
        at += len(raw) + pad
    # Level 6: within two percent of the smallest, in a tenth of the time.
    blob = zlib.compress(b"".join(chunks), 6)
    meta = {"vertices": int(mesh.vertices),
            "triangles": int(mesh.triangles),
            "lo": [round(float(c), 3) for c in lo],
            "span": [round(float(c), 3) for c in span],
            "offsets": offsets,
            "bytes": at,
            "step": int(mesh.step),
            "low": round(float(lo[1]), 2),
            "high": round(float(lo[1] + span[1]), 2)}
    if materials is not None:
        meta["materials"] = legend(mesh, materials)
    return {"blob": blob, "meta": meta}


def read_payload(blob, meta):
    """The page's decoding, in numpy: what a test checks the format with."""
    import zlib

    raw = zlib.decompress(blob)
    off, n, t = meta["offsets"], meta["vertices"], meta["triangles"]

    def view(name, dtype, count):
        return np.frombuffer(raw, dtype, count, off[name])

    dq = view("pos", np.int16, 3 * n).reshape(n, 3).astype(np.int64)
    q = np.cumsum(dq, axis=0) & 0xFFFF
    pos = (np.asarray(meta["lo"], np.float64)
           + q / 65535.0 * np.asarray(meta["span"], np.float64))
    index = np.cumsum(view("index", np.int32, 3 * t).astype(np.int64))
    return {"pos": pos.astype(np.float32),
            "normal": view("normal", np.int8, 3 * n).reshape(n, 3) / 127.0,
            "ao": view("ao", np.uint8, n),
            "rgb": view("rgb", np.uint8, 3 * n).reshape(n, 3),
            "flags": view("flags", np.uint8, n),
            "tris": index.reshape(t, 3).astype(np.uint32)}


def window_arrays(mesh, left, top):
    """The mesh for the window, which takes it whole: float positions and
    normals in the viewers' frame, colours, openness, flags and 32-bit
    triangles, all ready for a vertex buffer."""
    if not mesh.triangles:
        return None
    return {"pos": to_viewer(mesh.pos, left, top),
            "normal": _normals_to_viewer(mesh.normal).astype(np.float32),
            "rgb": np.ascontiguousarray(mesh.rgb, np.uint8),
            "ao": np.ascontiguousarray(mesh.ao, np.uint8),
            "flags": mesh.mine.astype(np.uint8),
            "tris": np.ascontiguousarray(mesh.tris, np.uint32),
            "step": int(mesh.step)}
