"""The ground under a point, against the ground the map draws.

The map composes the whole world at once and :mod:`smmap.ground` answers one
point at a time, so the two have to be shown to agree. The save's relief is one
object both read (:mod:`smmap.elevation`), so that half is checked for being the
same answer from either side; the tile's shape is checked at the very samples
the renderer keeps, with the relief taken off each side where that side put it.
"""

import random

import numpy as np

from smmap import ground, savefile, tiles
from smmap.render import MapRenderer, _orient

PX = 32


def orientation(rep):
    """The point-to-sample mapping is the inverse of the map's own turn."""
    rep.group("the point-to-sample mapping")
    rng = np.random.default_rng(7)
    v = 33
    wrong = 0
    for rot in range(4):
        grid = rng.random((v, v)).astype(np.float32)
        turned = _orient(grid, rot)
        for rr in range(v):
            for cc in range(v):
                east, north = cc / (v - 1.0), 1.0 - rr / (v - 1.0)
                sn, se = ground._rot_frac(east, north, rot)
                if grid[int(round(sn * (v - 1))), int(round(se * (v - 1)))] \
                        != turned[rr, cc]:
                    wrong += 1
    rep.check("every sample of every quarter turn lands on the same value",
              not wrong, "%d of %d wrong" % (wrong, 4 * v * v))

    g = np.zeros((v, v), np.float32)
    g[0, 0], g[0, 1] = 0.0, 10.0
    rep.check("a point halfway between two samples reads halfway",
              abs(ground._bilinear(g, 0.0, 0.5) - 5.0) < 1e-6)


def against_map(rep, save, index, samples=3000):
    """One world, sampled against the height map the renderer composes."""
    world = save.overworld_id()
    cd = None if world is None else save.terrain_data(world)
    if not cd or "bounds" not in cd:
        rep.skip("%s: the ground matches the map" % save.name, "no terrain")
        return
    r = MapRenderer(cd, index, px=PX)
    r.render(hillshade=False, water=False, fields=True)
    hmap = r.height_map
    g = ground.Ground(cd, index)

    # the save's relief: the map's and the point's are the same answer
    rnd = random.Random(3)
    pts = [(rnd.uniform(r.x0 * 64.0, (r.x1 + 1) * 64.0),
            rnd.uniform(r.y0 * 64.0, (r.y1 + 1) * 64.0)) for _ in range(500)]
    worst = max(abs(g.base(x, y) - float(r.elevation.lift(x, y)[0]))
                for x, y in pts)
    rep.check("%s: the relief under a point is the map's" % save.name,
              worst < 1e-9, "worst %.1e m over %d points" % (worst, len(pts)))

    # the tile's shape, at the very samples the map keeps
    step = 64.0 / PX
    rnd = random.Random(5)
    last = PX - 1
    diffs, seam, empty = [], 0, 0
    for _ in range(samples):
        cx, cy = rnd.randint(r.x0, r.x1), rnd.randint(r.y0, r.y1)
        rr, cc = rnd.randrange(PX), rnd.randrange(PX)
        rot = int((g.rot.get(cy) or {}).get(cx, 0) or 0) & 3
        row, col = ((last - rr, cc), (last - cc, last - rr),
                    (rr, last - cc), (cc, rr))[rot]
        # That sample is in the tile's own frame; the cell is turned, so where
        # it lies in the world is the turn read backwards.
        nt, et = row / float(PX), col / float(PX)
        east, north = ((et, nt), (1.0 - nt, et), (1.0 - et, 1.0 - nt),
                       (nt, 1.0 - et))[rot]
        if east >= 1.0 or north >= 1.0:
            # Exactly on the seam between two cells, which by the floor rule
            # belongs to the next one along. Both cells claim the point and
            # their tiles need not agree there, so it says nothing about either.
            seam += 1
            continue
        x, y = cx * 64.0 + east * 64.0, cy * 64.0 + north * 64.0
        got = g.at(x, y)
        if got is None:
            empty += 1
            continue
        # The map lifts a pixel by the relief at its middle.
        base = float(r.elevation.lift(cx * 64.0 + (cc + 0.5) * step,
                                      cy * 64.0 + (PX - rr - 0.5) * step)[0])
        mine = got - g.base(x, y)
        theirs = float(hmap[(r.y1 - cy) * PX + rr, (cx - r.x0) * PX + cc]) - base
        diffs.append(abs(mine - theirs))
    if not diffs:
        rep.skip("%s: the tile's shape matches sample for sample" % save.name,
                 "nothing sampled")
        return
    rep.check("%s: the tile's shape matches sample for sample" % save.name,
              max(diffs) < 5e-3,
              "worst %.1e m over %d samples (%d on a seam, %d with no tile)"
              % (max(diffs), len(diffs), seam, empty))

    # and no drift over the world as a whole, where the map is read the way a
    # person would read it: the middle of the pixel
    rnd = random.Random(11)
    off = []
    for _ in range(samples):
        cx, cy = rnd.randint(r.x0, r.x1), rnd.randint(r.y0, r.y1)
        rr, cc = rnd.randrange(PX), rnd.randrange(PX)
        got = g.at(cx * 64.0 + (cc + 0.5) * step,
                   cy * 64.0 + (PX - rr - 0.5) * step)
        if got is None:
            continue
        off.append(got - float(hmap[(r.y1 - cy) * PX + rr, (cx - r.x0) * PX + cc]))
    if off:
        a = np.array(off)
        rep.check("%s: no drift against the map over the whole world" % save.name,
                  abs(a.mean()) < 0.05,
                  "mean %+.4f m, median gap %.3f m over %d points"
                  % (a.mean(), np.median(np.abs(a)), len(a)))


def run(rep, saves, game, quick=False):
    orientation(rep)
    if not game:
        rep.skip("the ground matches the map", "no game install found")
        return
    index = tiles.TileIndex(game)
    rep.group("the ground under a point")
    picked = []
    for s in sorted(saves, key=lambda s: -s.size):
        if len(picked) >= (1 if quick else 2):
            break
        picked.append(s)
    for s in picked:
        sf = savefile.SaveFile(s.path)
        try:
            against_map(rep, sf, index, samples=800 if quick else 3000)
        finally:
            sf.close()
