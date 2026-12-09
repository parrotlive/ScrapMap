"""The surface mesher, on fields whose answer is known.

Nothing here needs a save or the game: a sphere has a known area and volume, a
plane has a known height, and a closed surface has a known edge count, so the
mesher can be checked against geometry instead of against itself.
"""

import time

import numpy as np

from smmap import mesher


def run(rep, saves, game, quick=False):
    rep.group("the mesher")
    _sphere(rep)
    _hollow(rep)
    _ownership(rep)
    _plane(rep)
    _materials(rep)
    _timing(rep, quick)


def _ramp(dist, r):
    """Density that falls smoothly from solid inside r to air outside it."""
    return np.clip(15.5 + 15.5 * (r - dist), 0, 31).astype(np.float32)


def _blocks(field_fn, chunks):
    """Cut a world of chunks[0] x chunks[1] x chunks[2] chunks into padded
    blocks. field_fn gets three broadcastable sample-coordinate arrays and
    returns densities, so the padding outside the world is the field's own
    answer rather than a guess. Returns (blocks, origins)."""
    blocks, origins = [], []
    ar = np.arange(-1, 17)
    for cx in range(chunks[0]):
        for cy in range(chunks[1]):
            for cz in range(chunks[2]):
                o = np.array([cx, cy, cz]) * 16
                x = (o[0] + ar)[:, None, None]
                y = (o[1] + ar)[None, :, None]
                z = (o[2] + ar)[None, None, :]
                blocks.append(field_fn(x, y, z))
                origins.append(o)
    return np.stack(blocks).astype(np.float32), np.array(origins)


def _world(m, origins):
    """All blocks' triangles in world coordinates, vertices merged by position."""
    pos = m["pos"] + origins[m["block"]].astype(np.float32)
    key = np.round(pos.astype(np.float64) * 1e4).astype(np.int64)
    _, first, inv = np.unique(key, axis=0, return_index=True,
                              return_inverse=True)
    inv = inv.reshape(-1)
    return pos[first], inv[m["tris"]]


def _edges_ok(tris):
    e = np.concatenate([tris[:, [0, 1]], tris[:, [1, 2]], tris[:, [2, 0]]])
    e = np.sort(e, axis=1)
    _, counts = np.unique(e, axis=0, return_counts=True)
    return bool((counts == 2).all()), counts


def _area_volume(pos, tris):
    a, b, c = pos[tris[:, 0]], pos[tris[:, 1]], pos[tris[:, 2]]
    a, b, c = (x.astype(np.float64) for x in (a, b, c))
    cr = np.cross(b - a, c - a)
    area = 0.5 * np.sqrt((cr * cr).sum(axis=1)).sum()
    vol = (a * np.cross(b, c)).sum() / 6.0
    return area, vol


def _sphere_field(centre, r, flip=False):
    def fn(x, y, z):
        dist = np.sqrt((x - centre[0]) ** 2 + (y - centre[1]) ** 2
                       + (z - centre[2]) ** 2)
        return _ramp(-dist if flip else dist, -r if flip else r)
    return fn


def _sphere(rep):
    r = 9.3
    dens, origins = _blocks(_sphere_field((16.0, 16.0, 16.0), r), (2, 2, 2))
    m = mesher.surface_nets(dens)
    pos, tris = _world(m, origins)

    ok, counts = _edges_ok(tris)
    rep.check("a sphere cut into eight blocks is one closed surface", ok,
              "edge share counts %s" % np.unique(counts))

    area, vol = _area_volume(pos, tris)
    ta, tv = 4 * np.pi * r * r, 4 / 3 * np.pi * r ** 3
    rep.check("its area is within 5% of 4 pi r^2",
              abs(area / ta - 1) < 0.05, "%.1f vs %.1f" % (area, ta))
    rep.check("its volume is within 5% and positive: faces face the air",
              vol > 0 and abs(vol / tv - 1) < 0.05,
              "%.1f vs %.1f" % (vol, tv))

    # Every vertex must lie in the cube it was made for.
    rel = m["pos"] - m["cube"].astype(np.float32)
    rep.check("every vertex sits inside its own cube",
              bool((rel >= -1e-5).all() and (rel <= 1 + 1e-5).all()))
    rep.check("every cube corner is a real sample of the block",
              bool((m["cube"] >= -1).all() and (m["cube"] <= 15).all()))

    p = m["pos"]
    t = m["tris"]
    geo = np.cross(p[t[:, 1]] - p[t[:, 0]], p[t[:, 2]] - p[t[:, 0]])
    nm = m["normal"][t].mean(axis=1)
    agree = float(((geo * nm).sum(axis=1) > 0).mean())
    rep.check("winding agrees with the vertex normals on nearly every triangle",
              agree > 0.99, "%.4f" % agree)
    ln = np.linalg.norm(m["normal"], axis=1)
    rep.check("normals are unit length", bool(np.allclose(ln, 1, atol=1e-4)))
    rep.check("output dtypes are the documented ones",
              m["pos"].dtype == np.float32 and m["normal"].dtype == np.float32
              and m["block"].dtype == np.int32 and m["tris"].dtype == np.int32)


def _hollow(rep):
    r = 7.0
    dens, origins = _blocks(_sphere_field((16.0, 16.0, 16.0), r, flip=True),
                            (2, 2, 2))
    m = mesher.surface_nets(dens)
    pos, tris = _world(m, origins)
    area, vol = _area_volume(pos, tris)
    tv = 4 / 3 * np.pi * r ** 3
    rep.check("an air bubble inside solid has negative volume",
              vol < 0 and abs(-vol / tv - 1) < 0.08,
              "%.1f vs %.1f" % (vol, -tv))


def _ownership(rep):
    """No edge emitted twice or missed, with chunk cuts in different places.

    Meshing a world gives exactly two triangles per sign-changing grid edge, so
    the total can be counted straight off the field. The same sphere is then
    moved by 8 samples, which puts the 16-sample chunk boundaries through
    different parts of it, and has to give the same total.
    """
    r = 9.3
    counts = []
    for c in (24.0, 32.0):
        fn = _sphere_field((c, c, c), r)
        dens, _ = _blocks(fn, (4, 4, 4))
        m = mesher.surface_nets(dens)
        counts.append(len(m["tris"]))
        # Direct count over the whole world, samples 0..63 (the sphere never
        # reaches the world edge, so padding does not matter).
        ar = np.arange(64)
        w = fn(ar[:, None, None], ar[None, :, None], ar[None, None, :]) > 15.5
        edges = ((w[1:] != w[:-1]).sum() + (w[:, 1:] != w[:, :-1]).sum()
                 + (w[:, :, 1:] != w[:, :, :-1]).sum())
        rep.check("every edge is emitted exactly once (sphere at %d)" % c,
                  len(m["tris"]) == 2 * edges,
                  "%d tris vs %d edges" % (len(m["tris"]), edges))
    rep.check("shifting the chunk cut does not change the triangle count",
              counts[0] == counts[1], str(counts))


def _plane(rep):
    z = (np.arange(-1, 17, dtype=np.float32) - 7.3)
    col = np.clip(15.5 - 15.5 * z, 0, 31).astype(np.float32)
    dens = np.broadcast_to(col, (1, 18, 18, 18)).copy()
    m = mesher.surface_nets(dens)
    rep.check("a flat plane meshes at all", len(m["tris"]) > 0)
    rep.check("a plane's vertices all sit at its height",
              bool(np.allclose(m["pos"][:, 2], 7.3, atol=1e-4)))
    rep.check("a plane's normals point up, to the air",
              bool(np.allclose(m["normal"], [0, 0, 1], atol=1e-4)))
    # 16x16 quads owned by the block, two triangles each.
    rep.check("a plane has two triangles per owned column",
              len(m["tris"]) == 2 * 16 * 16, str(len(m["tris"])))


def _materials(rep):
    z = np.arange(-1, 17)
    col = np.where(z <= 7, 31, 0).astype(np.uint8)
    dens = np.broadcast_to(col, (2, 18, 18, 18)).copy()
    mats = np.where(dens > 15, 5, 0).astype(np.uint8)
    m = mesher.surface_nets(dens, mats=mats)
    rep.check("a vertex takes the material of its solid corner",
              len(m["mat"]) > 0 and bool((m["mat"] == 5).all()))
    rep.check("uint8 and float32 densities mesh alike",
              len(mesher.surface_nets(dens.astype(np.float32))["tris"])
              == len(m["tris"]))
    e = mesher.surface_nets(np.zeros((3, 18, 18, 18), np.uint8))
    rep.check("an empty batch gives empty arrays",
              len(e["pos"]) == 0 and e["tris"].shape == (0, 3)
              and e["tris"].dtype == np.int32)
    s = mesher.surface_nets(np.full((3, 18, 18, 18), 31, np.uint8))
    rep.check("a solid batch gives empty arrays", len(s["tris"]) == 0)


def _timing(rep, quick):
    n = 128 if quick else 512
    rng = np.random.default_rng(3)
    coarse = rng.uniform(0, 31, (n, 5, 5, 5)).astype(np.float32)
    # Linear upsampling 5 -> 18 on every axis gives rounded cave-like blobs.
    g = np.linspace(0, 4, 18)
    i0 = np.minimum(g.astype(int), 3)
    f = (g - i0).astype(np.float32)
    w = np.zeros((18, 5), np.float32)
    w[np.arange(18), i0] = 1 - f
    w[np.arange(18), i0 + 1] += f
    dens = np.einsum("ax,by,cz,nxyz->nabc", w, w, w, coarse,
                     optimize=True).astype(np.uint8)
    mesher.surface_nets(dens[:8])                       # warm up
    t0 = time.perf_counter()
    m = mesher.surface_nets(dens)
    dt = time.perf_counter() - t0
    rep.note("%d blocks, %d vertices (%d per block), %d triangles in %.3fs"
             " = %.0f blocks/s, %.2fM tris/s"
             % (n, len(m["pos"]), len(m["pos"]) // n, len(m["tris"]), dt,
                n / dt, len(m["tris"]) / dt / 1e6))
    rep.check("%d noisy blocks mesh in under two seconds" % n, dt < 2.0,
              "%.3fs" % dt)
