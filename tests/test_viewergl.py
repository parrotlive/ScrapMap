"""The window's half of the work that does not need a window.

Everything the viewer does before a GPU is involved -- unpacking the height
texture, turning it into a mesh, drawing the overlay -- is numpy and PIL, and
can be checked on a machine with no display at all. What is left after that is
the drawing itself, which is checked by looking at it.
"""

import numpy as np

from smmap import terrain3d, viewergl


def run(rep, saves, game, quick=False):
    rep.group("the window")
    _height(rep)
    _mesh(rep)
    _hud(rep)


def _fake(th, tw, lo=-96.0, hi=205.0):
    """A height texture packed the way terrain3d packs one, and its truth."""
    rng = np.random.default_rng(7)
    solid = rng.uniform(lo + 1.0, hi - 1.0, (th, tw)).astype(np.float32)
    water = np.zeros((th, tw), np.float32)
    wet = rng.random((th, tw)) < 0.3
    water[wet] = rng.uniform(lo + 1.0, hi - 1.0, int(wet.sum()))
    void = rng.random((th, tw)) < 0.1
    void &= ~wet

    span = hi - lo
    q = np.round(np.clip((solid - lo) / span, 0, 1) * 65535.0).astype(np.uint32)
    level = np.zeros((th, tw), np.uint32)
    level[wet] = 1 + np.round(np.clip((water[wet] - lo) / span, 0, 1)
                              * terrain3d.LEVEL_SPAN).astype(np.uint32)
    # Water, chemicals or oil in the bottom bits, the way terrain3d puts them;
    # only a wet texel has one, so a dry texel's bottom bits stay zero.
    kind = np.zeros((th, tw), np.uint8)
    kind[wet] = rng.integers(0, 3, int(wet.sum()), dtype=np.uint8)
    packed = (level << terrain3d.KIND_BITS) | kind
    packed[void] = terrain3d.VOID_MARK

    tex = np.empty((th, tw, 4), np.uint8)
    tex[:, :, 0] = (q >> 8).astype(np.uint8)
    tex[:, :, 1] = (q & 255).astype(np.uint8)
    tex[:, :, 2] = (packed >> 8).astype(np.uint8)
    tex[:, :, 3] = (packed & 255).astype(np.uint8)
    meta = {"lo": lo, "hi": hi, "metresPerTexel": 12.0,
            "spanX": tw * 12.0, "spanY": th * 12.0, "texW": tw, "texH": th}
    return tex, meta, solid, water, wet, void, kind


def _height(rep):
    tex, meta, solid, water, wet, void, kind = _fake(64, 96)
    got, gotw, gotwet, gotvoid, gotkind = viewergl.decode_height(tex, meta)

    # A texel that is void carries no height, so it is not compared: what it
    # holds is the mark, not a number.
    live = ~void
    step = (meta["hi"] - meta["lo"]) / 65535.0
    worst = float(np.abs(got[live] - solid[live]).max())
    rep.check("a packed height comes back as the metres it went in as",
              worst <= step, "worst %.5f m, one step is %.5f m" % (worst, step))
    rep.check("what is void is marked void and nothing else is",
              np.array_equal(gotvoid, void),
              "%d of %d texels" % (int(void.sum()), void.size))
    rep.check("what is wet is marked wet and nothing else is",
              np.array_equal(gotwet, wet),
              "%d of %d texels" % (int(wet.sum()), wet.size))
    wstep = (meta["hi"] - meta["lo"]) / float(terrain3d.LEVEL_SPAN)
    ww = float(np.abs(gotw[wet] - water[wet]).max()) if wet.any() else 0.0
    rep.check("and the water surface comes back too",
              ww <= wstep, "worst %.5f m, one step is %.5f m" % (ww, wstep))
    rep.check("and what it is: water, chemicals or oil",
              np.array_equal(gotkind, kind),
              "%d wet texels, kinds %s" % (int(wet.sum()),
                                           np.bincount(kind[wet], minlength=3).tolist()))


def _mesh(rep):
    tex, meta, solid, water, wet, void, _kind = _fake(48, 72)
    field, _w, _wet, hole, _k = viewergl.decode_height(tex, meta)
    verts, index = viewergl._grid(field, meta, keep=hole)

    th, tw = field.shape
    rep.check("there is one vertex for every texel", len(verts) == th * tw,
              "%d for %d" % (len(verts), th * tw))
    rep.check("every vertex sits at the height of its own texel",
              np.allclose(verts[:, 1], field.ravel()))
    rep.check("no triangle points outside the vertices it has",
              index.max() < len(verts) and index.min() >= 0)
    rep.check("the mesh is whole triangles", len(index) % 3 == 0)

    # The world is laid out centred on the origin, which is the frame the
    # objects were placed in; if these disagree the props float off the ground.
    rep.check("it is centred on the origin, east and south",
              abs(verts[:, 0].min() + verts[:, 0].max()) < 1.0
              and abs(verts[:, 2].min() + verts[:, 2].max()) < 1.0,
              "x %.1f..%.1f, z %.1f..%.1f"
              % (verts[:, 0].min(), verts[:, 0].max(),
                 verts[:, 2].min(), verts[:, 2].max()))
    rep.check("and it covers the span the objects were placed against",
              abs((verts[:, 0].max() - verts[:, 0].min())
                  - (meta["spanX"] - meta["metresPerTexel"])) < 1e-3)

    # Nothing may be drawn where there is no ground: a quad with a corner in
    # the void is a lid over a hole.
    corner = hole.ravel()[index]
    rep.check("no triangle has a corner in the void", not corner.any(),
              "%d of %d corners" % (int(corner.sum()), len(index)))

    rep.check("without a void, every quad is kept",
              len(viewergl._grid(field, meta, keep=None)[1])
              == (th - 1) * (tw - 1) * 6)
    half = viewergl._grid(field, meta, keep=None, decimate=2)[0]
    rep.check("taking every other sample gives a quarter of the mesh",
              len(half) == len(range(0, th, 2)) * len(range(0, tw, 2)),
              "%d vertices" % len(half))


def _hud(rep):
    hud = viewergl.Hud()
    blocks = [("tl", "world", [("read", "cells", "144 x 112")]),
              ("tr", "readout", [("read", "frame", "4.1 ms"),
                                 ("read", "objects", "644,103")]),
              ("bl", "controls", [("pick", 1, "wasd  fly", False),
                                  ("pick", 4, "o  objects", True)])]
    drew = hud.build(1440, 900, blocks, "terrain 0.48 s")
    rep.check("the overlay is drawn", drew and hud.rgba is not None)
    if hud.rgba is None:
        return
    rep.check("it is the size of the window it goes over",
              hud.rgba.shape == (900, 1440, 4), str(hud.rgba.shape))
    rep.check("it is drawn again only when what it says changes",
              not hud.build(1440, 900, blocks, "terrain 0.48 s"))
    rep.check("and again when it does",
              hud.build(1440, 900, blocks, "terrain 0.49 s"))

    px = hud.rgba.reshape(-1, 4)
    lit = px[px[:, 3] > 0]
    rep.check("most of it is not there at all, so the world shows through",
              len(lit) < px.shape[0] * 0.35,
              "%.0f%% covered" % (100.0 * len(lit) / px.shape[0]))
    # The one colour that means something has to actually be on the screen:
    # the live toggle and the crosshair are both accent.
    red = np.all(px[:, :3] == np.array(viewergl.ACCENT, np.uint8), axis=1)
    rep.check("the live item is drawn in the one colour that means something",
              red.any(), "%d pixels" % int(red.sum()))
    rep.check("and very little of it is", int(red.sum()) < px.shape[0] * 0.002,
              "%.4f%% of the screen" % (100.0 * red.sum() / px.shape[0]))
