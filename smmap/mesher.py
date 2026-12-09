"""Turn blocks of voxel density into a smooth triangle surface, many at once.

A voxel world drawn as cubes looks like a world drawn as cubes. Scrap Mechanic
stores a density per sample (0 air .. 31 solid), and the surface the game draws
is the place where that density crosses the middle, so that is what this meshes:
Naive Surface Nets. Every grid cell the surface passes through gets one vertex,
placed where the cell's edges cross the iso level; every grid edge the surface
cuts gets one quad joining the four cells around it. It is the same idea as
marching cubes with none of the lookup tables, and it gives fewer, rounder
triangles.

It is written for a caller that has a lot of small chunks and wants to mesh
hundreds of them per call. Each chunk arrives as a padded 18x18x18 block (the 16
samples it owns plus one on every side), and everything below is whole-array
numpy over the batch -- the only loops are over the three axes, the eight cube
corners and the twelve cube edges, never over cells or vertices.

Padding is what lets chunks be meshed independently and still join up. A cell
needs its eight corners, so the 17 cells a block can see start at sample -1. A
quad needs the four cells around an edge, which reach down to sample -1 as well.
To make sure every edge of the world is emitted by exactly one chunk, a chunk
only emits the quads of edges whose lower end is one of its own 16 samples; the
vertices those quads touch are always inside the padded block, and a neighbour
that also computes the shared cell computes the identical vertex from the
identical numbers.
"""

import numpy as np

P = 18                  # samples per axis in a padded block
C = P - 1               # cells per axis in a block
CELLS = C * C * C       # cells per block

# Corner k of a cell is offset (k & 1, k >> 1 & 1, k >> 2 & 1) from its low
# corner. Flat offsets into a block, for gathering the eight densities.
_CORNER = np.array([[k & 1, (k >> 1) & 1, (k >> 2) & 1] for k in range(8)],
                   np.int32)
_CORNER_OFF = (_CORNER[:, 0] * P * P + _CORNER[:, 1] * P
               + _CORNER[:, 2]).astype(np.int64)


def _empty(with_mats):
    out = {"pos": np.zeros((0, 3), np.float32),
           "normal": np.zeros((0, 3), np.float32),
           "block": np.zeros(0, np.int32),
           "cube": np.zeros((0, 3), np.int32),
           "tris": np.zeros((0, 3), np.int32)}
    if with_mats:
        out["mat"] = np.zeros(0, np.uint8)
    return out


def _vertices(flat, cube_idx, iso):
    """Position and normal of every active cell, from its eight corner densities.

    flat is the whole batch as one 1-D float32 array and cube_idx the flat index
    of each cell's low corner. The corners are gathered once into (A, 8) and
    every edge is then a column pair, so nothing bigger than that is made.
    """
    dc = flat[cube_idx[:, None] + _CORNER_OFF[None, :]]           # (A, 8)
    a = len(cube_idx)
    acc = np.zeros((a, 3), np.float32)      # sum of crossing points
    cnt = np.zeros(a, np.float32)           # how many edges crossed
    grad = np.zeros((a, 3), np.float32)     # sum of forward differences
    for ax in range(3):
        bit = 1 << ax
        for k0 in range(8):
            if k0 & bit:
                continue
            da, db = dc[:, k0], dc[:, k0 | bit]
            cross = (da > iso) != (db > iso)
            diff = db - da
            # Only crossing edges are used, and those never have diff == 0, but
            # the others must not divide by it on the way past.
            t = np.where(cross, (iso - da) / np.where(cross, diff, 1.0), 0.0)
            cf = cross.astype(np.float32)
            for o in range(3):
                if o == ax:
                    acc[:, o] += t
                else:
                    acc[:, o] += cf * _CORNER[k0, o]
            cnt += cf
            grad[:, ax] += diff
    pos = acc / cnt[:, None]
    # Density rises towards solid, and the normal must point at the air, so it
    # is the gradient turned round. A flat-density cell has no direction at all;
    # up is as good a guess as any and is what a terrain wants.
    n = -grad
    ln = np.sqrt((n * n).sum(axis=1))
    ok = ln > 1e-9
    n = np.where(ok[:, None], n / np.where(ok, ln, 1.0)[:, None],
                 np.array([0.0, 0.0, 1.0], np.float32))
    return dc, pos, n.astype(np.float32)


def _facing(n, ref):
    """How squarely each face normal n points along ref: the cosine."""
    num = (n * ref).sum(axis=1)
    den = np.sqrt((n * n).sum(axis=1) * (ref * ref).sum(axis=1))
    return num / np.maximum(den, 1e-12)


def surface_nets(dens, iso=15.5, mats=None):
    """Mesh a batch of padded chunk blocks.

    dens : (N, 18, 18, 18) uint8 or float32 density, axes (x, y, z), z up.
           Padded index p on an axis is chunk-local sample p - 1.
    iso  : surface level; a sample is solid when its density is above it.
    mats : optional (N, 18, 18, 18) uint8 material ids.

    Returns a dict of numpy arrays:
      'pos'    float32 (V, 3)  vertex in chunk-local sample units; the vertex of
                               the cell whose low corner is sample c lies in
                               [c, c+1] on every axis.
      'normal' float32 (V, 3)  unit normal pointing from solid towards air.
      'block'  int32   (V,)    which input block the vertex belongs to.
      'cube'   int32   (V, 3)  the cell's low corner, chunk-local (-1..15).
      'tris'   int32   (T, 3)  indices into the vertices, counter-clockwise seen
                               from the air side.
      'mat'    uint8   (V,)    only with mats: the material of the cell corner
                               with the highest density.
    """
    dens = np.asarray(dens)
    if dens.ndim != 4 or dens.shape[1:] != (P, P, P):
        raise ValueError("dens must be (N, %d, %d, %d)" % (P, P, P))
    n_blocks = dens.shape[0]
    with_mats = mats is not None
    if n_blocks == 0:
        return _empty(with_mats)
    d = dens.astype(np.float32, copy=False)
    solid = d > iso

    # A cell is active when its corners are a mix of solid and air. Counting
    # solid corners with eight shifted views avoids building an (N,17,17,17,8).
    s = np.zeros((n_blocks, C, C, C), np.uint8)
    for dx, dy, dz in _CORNER:
        s += solid[:, dx:dx + C, dy:dy + C, dz:dz + C]
    active = np.flatnonzero((s > 0) & (s < 8))          # flat over (N,17,17,17)
    if len(active) == 0:
        return _empty(with_mats)

    blk, r = np.divmod(active, CELLS)
    cx, r = np.divmod(r, C * C)
    cy, cz = np.divmod(r, C)
    flat = d.reshape(-1)
    cube_idx = blk.astype(np.int64) * (P ** 3) + cx * (P * P) + cy * P + cz

    dc, pos, normal = _vertices(flat, cube_idx, np.float32(iso))
    # Cell c (padded) has chunk-local low corner c - 1.
    cube = np.stack([cx, cy, cz], axis=1).astype(np.int32) - 1
    pos += cube.astype(np.float32)

    out = {"pos": pos, "normal": normal, "block": blk.astype(np.int32),
           "cube": cube}
    if with_mats:
        m = np.asarray(mats, np.uint8).reshape(-1)
        best = np.argmax(dc, axis=1)
        out["mat"] = m[cube_idx + _CORNER_OFF[best]]

    # Where each cell's vertex is, by flat cell index; -1 means no vertex.
    vid = np.full(n_blocks * CELLS, -1, np.int32)
    vid[active] = np.arange(len(active), dtype=np.int32)

    tris = []
    for ax in range(3):
        u, v = (ax + 1) % 3, (ax + 2) % 3
        sl_lo = [slice(None)] + [slice(1, P - 1)] * 3
        sl_hi = list(sl_lo)
        sl_hi[1 + ax] = slice(2, P)
        lo, hi = solid[tuple(sl_lo)], solid[tuple(sl_hi)]
        n, i, j, k = np.nonzero(lo != hi)
        if len(n) == 0:
            continue
        p = [i + 1, j + 1, k + 1]                       # padded low sample
        lo_solid = lo[n, i, j, k]
        # The four cells around the edge, counter-clockwise in the (u, v)
        # plane, which is counter-clockwise seen from +axis because u x v = axis.
        quad = []
        for du, dv in ((-1, -1), (0, -1), (0, 0), (-1, 0)):
            c = list(p)
            c[u] = c[u] + du
            c[v] = c[v] + dv
            quad.append(vid[n * CELLS + c[0] * (C * C) + c[1] * C + c[2]])
        q = np.stack(quad, axis=1)                      # (E, 4)
        # Solid on the low end means the air is on +axis, which is the way the
        # quad now faces. Air on the low end needs it turned over.
        q = np.where(lo_solid[:, None], q, q[:, ::-1])
        pq = pos[q]                                     # (E, 4, 3)
        # A bent quad can be split two ways, and one of them may fold a
        # triangle over so that it faces the rock. Drawn with back faces
        # culled -- which is how the caves are drawn -- that triangle is a hole.
        # So the split taken is the one whose worse triangle faces the air
        # best, judged against the surface's own normal at the four corners;
        # where the two are as good as each other, the shorter diagonal.
        # Both choices keep the winding.
        ref = normal[q].sum(axis=1)                     # (E, 3)
        e1, e2, e3 = pq[:, 1] - pq[:, 0], pq[:, 2] - pq[:, 0], pq[:, 3] - pq[:, 0]
        f1, f2, f3 = pq[:, 2] - pq[:, 1], pq[:, 3] - pq[:, 1], pq[:, 0] - pq[:, 1]
        a02 = np.minimum(_facing(np.cross(e1, e2), ref),
                         _facing(np.cross(e2, e3), ref))
        a13 = np.minimum(_facing(np.cross(f1, f2), ref),
                         _facing(np.cross(f2, f3), ref))
        d02 = ((pq[:, 0] - pq[:, 2]) ** 2).sum(axis=1)
        d13 = ((pq[:, 1] - pq[:, 3]) ** 2).sum(axis=1)
        short02 = (d02 <= d13)
        split02 = np.where(np.abs(a02 - a13) > 1e-3, a02 > a13, short02)[:, None]
        t1 = np.where(split02, q[:, [0, 1, 2]], q[:, [1, 2, 3]])
        t2 = np.where(split02, q[:, [0, 2, 3]], q[:, [1, 3, 0]])
        tris.append(t1)
        tris.append(t2)
    out["tris"] = (np.concatenate(tris).astype(np.int32) if tris
                   else np.zeros((0, 3), np.int32))
    return out
