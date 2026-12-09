"""The cave surface, on a sphere of air cut out of solid rock."""

import numpy as np

from smmap import caves3d, voxelmats, voxels


def run(rep, saves, game, quick=False):
    rep.group("the cave mesh")
    rock = _sphere()
    mats = voxelmats.fallback()
    mesh = caves3d.build(rock, mats, step=1)
    _mesh(rep, rock, mesh)
    _mine(rep, mats)
    _steps(rep, rock, mats)
    _payload(rep, mesh, mats)
    _window(rep, mesh)
    _empty(rep, mats)


def _sphere(radius=9.0):
    rock = voxels.Rock()
    ar = np.arange(32)
    x, y, z = np.meshgrid(ar, ar, ar, indexing="ij")
    dist = np.sqrt((x - 15.5) ** 2 + (y - 15.5) ** 2 + (z - 15.5) ** 2)
    density = np.clip(np.round(15.5 + 15.5 * (dist - radius)), 0, 31)
    vox = ((3 << voxels.DENSITY_BITS) | density.astype(np.int64)).astype(np.uint8)
    for cx in range(2):
        for cy in range(2):
            for cz in range(2):
                rock.put((cx, cy, cz), vox[cx * 16:cx * 16 + 16,
                                           cy * 16:cy * 16 + 16,
                                           cz * 16:cz * 16 + 16])
    return rock


def _is_air(rock, p):
    p = np.round(p).astype(np.int64)
    v = rock.at(p[:, 0], p[:, 1], p[:, 2])
    return (v & voxels.FULL) <= voxels.ISO


def _mesh(rep, rock, mesh):
    rep.check("the sphere has a surface", mesh.triangles > 0 and mesh.vertices > 0,
              "%d triangles" % mesh.triangles)
    n, t = mesh.vertices, mesh.triangles
    rep.check("every array is one row a vertex",
              mesh.normal.shape == (n, 3) and mesh.rgb.shape == (n, 3)
              and len(mesh.ao) == n and len(mesh.mine) == n
              and len(mesh.mat) == n and mesh.tris.shape == (t, 3))
    rep.check("indices stay inside the vertices",
              mesh.tris.max() < n and mesh.tris.dtype == np.uint32)
    rep.check("runs cover every vertex and triangle, each under 65536",
              sum(p[1] for p in mesh.parts) == n
              and sum(p[3] for p in mesh.parts) == t
              and all(p[1] < 65536 for p in mesh.parts))
    lo, hi = mesh.bounds()
    c = 15.5
    rep.check("the surface sits around the sphere's radius",
              (np.abs(lo - (c - 9.0)) < 1.5).all()
              and (np.abs(hi - (c + 9.0)) < 1.5).all(),
              "%s .. %s" % (np.round(lo, 1), np.round(hi, 1)))
    ln = np.linalg.norm(mesh.normal, axis=1)
    rep.check("normals are unit length", np.abs(ln - 1).max() < 0.05,
              "%.3f" % np.abs(ln - 1).max())
    out = _is_air(rock, mesh.pos + mesh.normal * 1.5)
    inn = _is_air(rock, mesh.pos - mesh.normal * 1.5)
    rep.check("normals point into the air",
              out.mean() > 0.97 and inn.mean() < 0.03,
              "%.1f%% air out, %.1f%% air in" % (100 * out.mean(), 100 * inn.mean()))
    rep.check("colours are bytes and openness is set",
              mesh.rgb.dtype == np.uint8 and mesh.ao.dtype == np.uint8
              and mesh.ao.max() > 0)
    rep.check("an untouched cave flags no vertex", not mesh.mine.any())


def _mine(rep, mats):
    rock = _sphere()
    mask = np.zeros((16, 16, 16), bool)
    mask[:] = True
    rock.mine[(0, 0, 0)] = mask
    mesh = caves3d.build(rock, mats, step=1)
    k = int(mesh.mine.sum())
    rep.check("a cave with digging set has flagged vertices",
              0 < k < mesh.vertices, "%d of %d" % (k, mesh.vertices))
    flagged = mesh.pos[mesh.mine]
    rep.check("flagged vertices are in the marked chunk",
              (flagged.max(axis=0) < 17.5).all(), str(flagged.max(axis=0)))


def _steps(rep, rock, mats):
    est = caves3d.estimate(rock, 1)
    rep.check("the estimate is a positive number of triangles", est > 0, str(est))
    rep.check("a coarser step estimates fewer",
              caves3d.estimate(rock, 4) <= caves3d.estimate(rock, 1))
    rep.check("with no budget the finest step is chosen",
              caves3d.choose_step(rock, None) == 1)
    rep.check("a roomy budget chooses step 1",
              caves3d.choose_step(rock, est * 10) == 1)
    rep.check("a tiny budget falls back to the coarsest step",
              caves3d.choose_step(rock, 1) == 8)
    m2 = caves3d.build(rock, mats, step=2)
    m1 = caves3d.build(rock, mats, step=1)
    rep.check("step 2 gives a surface with fewer triangles",
              0 < m2.triangles < m1.triangles,
              "%d vs %d" % (m2.triangles, m1.triangles))
    rep.check("step 2 keeps the sphere's size",
              abs(float(m2.bounds()[1][0] - m2.bounds()[0][0]) - 18.0) < 3.0)


def _payload(rep, mesh, mats):
    left, top = 4.0, 40.0
    pl = caves3d.page_payload(mesh, left, top, mats)
    rep.check("a payload has a blob and meta", pl is not None and pl["blob"]
              and pl["meta"]["vertices"] == mesh.vertices
              and pl["meta"]["triangles"] == mesh.triangles)
    if pl is None:
        return
    got = caves3d.read_payload(pl["blob"], pl["meta"])
    ref = caves3d.to_viewer(mesh.pos, left, top)
    err = np.abs(got["pos"] - ref).max()
    rep.check("positions come back within a few cm", err < 0.03, "%.4f m" % err)
    rep.check("triangle indices round-trip exactly",
              np.array_equal(got["tris"], mesh.tris))
    rep.check("colours, openness and flags round-trip exactly",
              np.array_equal(got["rgb"], mesh.rgb)
              and np.array_equal(got["ao"], mesh.ao)
              and np.array_equal(got["flags"], mesh.mine.astype(np.uint8)))
    nref = caves3d._normals_to_viewer(mesh.normal)
    nerr = np.abs(got["normal"] - nref).max()
    rep.check("normals come back within 8-bit quantisation", nerr < 0.01,
              "%.4f" % nerr)
    rep.check("the payload says how many bytes it inflates to",
              len(__import__("zlib").decompress(pl["blob"])) == pl["meta"]["bytes"])
    rep.check("the legend names the material", bool(pl["meta"]["materials"]))
    rep.check("a mesh with no surface has no payload",
              caves3d.page_payload(caves3d.CaveMesh(1), 0, 0) is None)

    rock = _sphere()
    mask = np.ones((16, 16, 16), bool)
    rock.mine[(0, 0, 0)] = mask
    mm = caves3d.build(rock, mats, step=1)
    p2 = caves3d.page_payload(mm, 0.0, 0.0)
    g2 = caves3d.read_payload(p2["blob"], p2["meta"])
    rep.check("flagged vertices survive the round trip",
              g2["flags"].sum() == mm.mine.sum() > 0)


def _window(rep, mesh):
    w = caves3d.window_arrays(mesh, 4.0, 40.0)
    n, t = mesh.vertices, mesh.triangles
    rep.check("the window gets float positions and normals",
              w["pos"].dtype == np.float32 and w["pos"].shape == (n, 3)
              and w["normal"].dtype == np.float32 and w["normal"].shape == (n, 3))
    rep.check("the window gets 32-bit triangles and byte attributes",
              w["tris"].dtype == np.uint32 and w["tris"].shape == (t, 3)
              and w["rgb"].dtype == np.uint8 and w["ao"].dtype == np.uint8
              and w["flags"].dtype == np.uint8 and w["step"] == 1)
    rep.check("the window's frame is x east, y up, z south",
              np.allclose(w["pos"][:, 0], mesh.pos[:, 0] - 4.0)
              and np.allclose(w["pos"][:, 1], mesh.pos[:, 2])
              and np.allclose(w["pos"][:, 2], 40.0 - mesh.pos[:, 1]))
    rep.check("a mesh with no surface gives the window nothing",
              caves3d.window_arrays(caves3d.CaveMesh(1), 0, 0) is None)


def _empty(rep, mats):
    m = caves3d.build(voxels.Rock(), mats, step=1)
    rep.check("a floor of nothing but bedrock has no mesh",
              m.triangles == 0 and m.vertices == 0
              and not len(m.bounds()[0].nonzero()[0]))
