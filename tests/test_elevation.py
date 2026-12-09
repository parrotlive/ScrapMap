"""The save's relief, against the game's terrain script read line for line.

:mod:`smmap.elevation` is the game's getElev and its helpers, vectorised. The
reference here is the same Lua transcribed again the plain way -- one point at
a time, one function per function, with the game's names -- so the two can be
compared on made-up worlds with roads and cliffs in them. Then the properties
that are the point of it: no step and no crease where one cell meets the next,
the roads flat across, a terrace level at its node, a cliff lifted as a block.
"""

import json
import math
import os
import tempfile

import numpy as np

from smmap import elevation as el

CELL = 64.0


# -- the reference: terrain_overworld.lua, transcribed one point at a time ----

class _Lua(object):
    def __init__(self, cd):
        self.cd = cd
        b = cd["bounds"]
        self.b = b
        self.west, self.south, self.mid = {}, {}, {}
        for y in range(b["yMin"], b["yMax"] + 1):
            for x in range(b["xMin"], b["xMax"] + 1):
                w = (self.corner(x, y) + self.corner(x, y + 1)) / 2
                self.west[(x, y)] = w
                self.south[(x, y)] = (self.corner(x, y) + self.corner(x + 1, y)) / 2
                e = (self.corner(x + 1, y) + self.corner(x + 1, y + 1)) / 2
                self.mid[(x, y)] = (w + e) / 2

    def inside_cell(self, x, y):
        b = self.b
        return b["xMin"] <= x <= b["xMax"] and b["yMin"] <= y <= b["yMax"]

    def corner(self, x, y):                       # getCornerElevationLevel
        b = self.b
        if b["xMin"] <= x <= b["xMax"] + 1 and b["yMin"] <= y <= b["yMax"] + 1:
            return self.cd["elevation"][y][x]
        return 0

    def get_mid(self, x, y):
        return self.mid[(x, y)] if self.inside_cell(x, y) else 0

    def get_west(self, x, y):
        return self.west[(x, y)] if self.inside_cell(x, y) else 0

    def get_east(self, x, y):
        return self.get_west(x + 1, y)

    def get_south(self, x, y):
        return self.south[(x, y)] if self.inside_cell(x, y) else 0

    def get_sw(self, x, y):
        return self.cd["elevation"][y][x] if self.inside_cell(x, y) else 0

    def get_se(self, x, y):
        return self.get_sw(x + 1, y)

    def flags(self, x, y):
        return self.cd["flags"][y][x] & 0x0fff if self.inside_cell(x, y) else 0

    def flat_sn(self, x, y):                      # flatTowardsWest / East
        f = self.flags(x, y)
        if f & el.MASK_ROADS_SN == 0:
            return 0
        return 1 if f & 0x0f00 else 0

    def flat_we(self, x, y):                      # flatTowardsSouth / North
        f = self.flags(x, y)
        if f & el.MASK_ROADS_WE == 0:
            return 0
        return 1 if f & 0x0f00 else 0

    @staticmethod
    def bez(c0, c1, c2, c3, t):
        s = 1 - t
        return s ** 3 * c0 + 3 * s * s * t * c1 + 3 * s * t * t * c2 + t ** 3 * c3

    @staticmethod
    def lerp(a, b, t):
        return a + (b - a) * t

    def mid_x(self, x0, y0, t):                   # getMidElevationX
        x1 = x0 + 1
        c0 = self.get_mid(x0, y0)
        c1 = self.get_mid(x0, y0) if self.flat_sn(x0, y0) == 1 else self.get_east(x0, y0)
        c2 = self.get_mid(x1, y0) if self.flat_sn(x1, y0) == 1 else self.get_west(x1, y0)
        c3 = self.get_mid(x1, y0)
        return self.bez(c0, c1, c2, c3, t)

    def south_x(self, x0, y0, t):                 # getSouthElevationX
        x1 = x0 + 1
        fe = self.flat_sn(x0, y0 - 1) * 0.5 + self.flat_sn(x0, y0) * 0.5
        fw = self.flat_sn(x1, y0 - 1) * 0.5 + self.flat_sn(x1, y0) * 0.5
        c0 = self.get_south(x0, y0)
        c1 = self.lerp(self.get_se(x0, y0), self.get_south(x0, y0), fe)
        c2 = self.lerp(self.get_sw(x1, y0), self.get_south(x1, y0), fw)
        c3 = self.get_south(x1, y0)
        return self.bez(c0, c1, c2, c3, t)

    def elev(self, x, y):                         # getElev
        cx, cy = math.floor(x / CELL), math.floor(y / CELL)
        xf, yf = x / CELL - cx, y / CELL - cy
        if xf < 0.5:
            x0, xf2 = cx - 1, xf + 0.5
        else:
            x0, xf2 = cx, xf - 0.5
        if yf < 0.5:
            y0, yf2 = cy - 1, yf + 0.5
        else:
            y0, yf2 = cy, yf - 0.5
        fn = self.lerp(self.flat_we(x0, y0), self.flat_we(x0 + 1, y0), xf2)
        fs = self.lerp(self.flat_we(x0, y0 + 1), self.flat_we(x0 + 1, y0 + 1), xf2)
        c0 = self.mid_x(x0, y0, xf2)
        c1 = self.lerp(self.south_x(x0, y0 + 1, xf2), self.mid_x(x0, y0, xf2), fn)
        c2 = self.lerp(self.south_x(x0, y0 + 1, xf2), self.mid_x(x0, y0 + 1, xf2), fs)
        c3 = self.mid_x(x0, y0 + 1, xf2)
        return self.bez(c0, c1, c2, c3, yf2)

    def cliff(self, x, y):                        # getCliffHeightAt
        cx, cy = math.floor(x / CELL), math.floor(y / CELL)
        b = self.b

        def lvl(i, j):
            if b["xMin"] <= i <= b["xMax"] + 1 and b["yMin"] <= j <= b["yMax"] + 1:
                return self.cd["cliffLevel"][j][i]
            return 0
        return min(lvl(cx, cy), lvl(cx + 1, cy), lvl(cx, cy + 1),
                   lvl(cx + 1, cy + 1)) * 8


def _world(seed, nx=7, ny=6, roads=True):
    """A made-up world: random corner heights, cliffs and some roads."""
    rng = np.random.default_rng(seed)
    x0, y0 = -3, -2
    elev, cliff, flags = {}, {}, {}
    for y in range(y0, y0 + ny + 1):
        elev[y] = {x: float(rng.normal(0, 12)) for x in range(x0, x0 + nx + 1)}
        cliff[y] = {x: int(rng.integers(0, 3)) for x in range(x0, x0 + nx + 1)}
    road_bits = (0, el.MASK_ROADS_SN, el.MASK_ROADS_WE,
                 el.MASK_ROADS_SN | el.MASK_ROADS_WE, el.FLAG_ROAD_N)
    for y in range(y0, y0 + ny):
        flags[y] = {x: (int(rng.choice(road_bits)) if roads and rng.random() < 0.35
                        else 0) for x in range(x0, x0 + nx)}
    return {"bounds": {"xMin": x0, "xMax": x0 + nx - 1,
                       "yMin": y0, "yMax": y0 + ny - 1},
            "elevation": elev, "cliffLevel": cliff, "flags": flags}


def _points(cd, n, rng, margin=40.0):
    b = cd["bounds"]
    x = rng.uniform(b["xMin"] * CELL - margin, (b["xMax"] + 1) * CELL + margin, n)
    y = rng.uniform(b["yMin"] * CELL - margin, (b["yMax"] + 1) * CELL + margin, n)
    return x, y


def _against_lua(rep):
    rep.group("the relief against the game's script")
    worst = worst_c = 0.0
    count = 0
    for seed in range(6):
        cd = _world(seed)
        lua, e = _Lua(cd), el.Elevation(cd)
        x, y = _points(cd, 400, np.random.default_rng(100 + seed))
        mine = e.elev(x, y)
        cliff = e.cliff_at(x, y)
        for k in range(len(x)):
            worst = max(worst, abs(mine[k] - lua.elev(x[k], y[k])))
            inside = (cd["bounds"]["xMin"] * CELL <= x[k] < (cd["bounds"]["xMax"] + 1) * CELL
                      and cd["bounds"]["yMin"] * CELL <= y[k] < (cd["bounds"]["yMax"] + 1) * CELL)
            if inside:
                worst_c = max(worst_c, abs(cliff[k] - lua.cliff(x[k], y[k])))
            count += 1
    rep.check("getElev matches the script at every point, roads and edges too",
              worst < 1e-9, "worst %.1e m over %d points" % (worst, count))
    rep.check("getCliffHeightAt matches the script inside the world",
              worst_c == 0.0, "worst %.1e m" % worst_c)

    cd = _world(9)
    e = el.Elevation(cd)
    rng = np.random.default_rng(4)
    xs = np.sort(_points(cd, 160, rng)[0])
    ys = np.sort(_points(cd, 120, rng)[1])
    gx, gy = np.meshgrid(xs, ys)
    diff = np.abs(e.grid(xs, ys) - e.height(gx.ravel(), gy.ravel()).reshape(gx.shape))
    rep.check("the whole-map grid is the point answer, point for point",
              diff.max() < 1e-9, "worst %.1e m" % diff.max())


def _smooth(rep):
    rep.group("the relief across cell borders")
    cd = _world(21, roads=False)
    e = el.Elevation(cd)
    b = cd["bounds"]
    # Every cell border and every patch border (the middles of cells) inside
    # the world. Its outer edge is not smooth in the game either: past it the
    # script reads nothing, and the ground falls towards zero.
    lines = np.concatenate([np.arange(b["xMin"] + 1, b["xMax"] + 1),
                            np.arange(b["xMin"] + 1, b["xMax"]) + 0.5]) * CELL
    ys = np.linspace(b["yMin"] * CELL + 70, (b["yMax"] + 1) * CELL - 70, 300)
    gx, gy = np.meshgrid(lines, ys)
    h = 1e-4
    jump = np.abs(e.elev(gx + h, gy) - e.elev(gx - h, gy)).max()
    left = (e.elev(gx - h, gy) - e.elev(gx - 3 * h, gy)) / (2 * h)
    right = (e.elev(gx + 3 * h, gy) - e.elev(gx + h, gy)) / (2 * h)
    kink = np.abs(right - left).max()
    rep.check("no step where one cell or patch meets the next",
              jump < 1e-3, "largest %.1e m" % jump)
    rep.check("no crease either: the slope carries straight on",
              kink < 1e-2, "largest change of slope %.1e" % kink)

    # Corner to corner across a cell, which is what the map used to do, is
    # not what the game does: the middle of a cell is the mean of its edges.
    cx, cy = b["xMin"] + 2, b["yMin"] + 2
    got = float(e.elev((cx + 0.5) * CELL, (cy + 0.5) * CELL)[0])
    want = float(e.mid[cy - b["yMin"] + el._PAD, cx - b["xMin"] + el._PAD])
    rep.check("the middle of a cell is its control point", abs(got - want) < 1e-9,
              "%.4f against %.4f" % (got, want))

    flat = {"bounds": cd["bounds"], "elevation": {
        y: {x: 7.5 for x in row} for y, row in cd["elevation"].items()},
        "cliffLevel": {}, "flags": {}}
    f = el.Elevation(flat)
    x, y = _points(flat, 300, np.random.default_rng(2), margin=-70.0)
    rep.check("level corners give level ground", np.abs(f.elev(x, y) - 7.5).max() < 1e-9)


def _roads(rep):
    rep.group("roads and cliffs")
    cd = _world(5, roads=False)
    b = cd["bounds"]
    cx, cy = b["xMin"] + 3, b["yMin"] + 3
    cd["flags"][cy][cx] = el.MASK_ROADS_SN
    e = el.Elevation(cd)
    h = 1e-3
    xm, ym = (cx + 0.5) * CELL, (cy + 0.5) * CELL
    slope = abs(float(e.elev(xm + h, ym)[0] - e.elev(xm - h, ym)[0])) / (2 * h)
    plain = el.Elevation(_world(5, roads=False))
    before = abs(float(plain.elev(xm + h, ym)[0] - plain.elev(xm - h, ym)[0])) / (2 * h)
    rep.check("a north-south road lies flat across its width", slope < 1e-3,
              "slope %.2e across it, %.2e without the road" % (slope, before))

    for y in cd["cliffLevel"]:
        for x in cd["cliffLevel"][y]:
            cd["cliffLevel"][y][x] = 0
    cd["cliffLevel"][cy + 1][cx + 1] = 2          # the north-east corner only
    cd["cliffLevel"][cy + 1][cx] = 2
    cd["cliffLevel"][cy][cx + 1] = 2
    cd["cliffLevel"][cy][cx] = 1
    e = el.Elevation(cd)
    got = e.cliff_at(np.array([xm, (cx + 0.05) * CELL, (cx + 0.95) * CELL]),
                     np.array([ym, (cy + 0.05) * CELL, (cy + 0.95) * CELL]))
    rep.check("a cell is lifted by its lowest corner, as one block",
              np.allclose(got, 8.0), str(got.tolist()))


def _terraces(rep):
    rep.group("FLATTEN terraces")
    cd = _world(8, roads=False)
    b = cd["bounds"]
    cx, cy = b["xMin"] + 3, b["yMin"] + 2
    tmp = tempfile.mkdtemp()
    path = os.path.join(tmp, "t.tile")
    with open(os.path.splitext(path)[0] + ".tileson", "w") as f:
        json.dump({"entities": {"nodes": [{
            "tags": ["FLATTEN"],
            "transform": {"position": [20.0, 40.0, 0.5], "scale": [24.0, 0.25, 24.0]}}]}}, f)

    class _Tile(object):
        tileson = os.path.splitext(path)[0] + ".tileson"

    _Tile.path = path

    class _Index(object):
        def get(self, uid):
            return _Tile() if uid == "t" else None

    cd["uid"] = {y: {x: ("t" if (x, y) == (cx, cy) else None)
                     for x in range(b["xMin"], b["xMax"] + 1)}
                 for y in range(b["yMin"], b["yMax"] + 1)}
    cd["rotation"] = {cy: {cx: 1}}
    e = el.Elevation(cd, _Index())
    # RotateLocal turn 1: (x, y) -> (64 - y, x)
    nx, ny = cx * CELL + (CELL - 40.0), cy * CELL + 20.0
    plain = float(e.elev(nx, ny)[0])
    terrace = math.floor(plain * 4 + 0.5) * 0.25
    at = e.height(np.array([nx, nx + 11.0, nx + 30.0]), np.array([ny, ny, ny]))
    far = float(e.height(nx + 30.0, ny)[0]) - float(e.elev(nx + 30.0, ny)[0])
    rep.check("the ground at a FLATTEN node is its quarter-metre terrace",
              abs(at[0] - terrace) < 1e-9, "%.4f against %.4f" % (at[0], terrace))
    rep.check("and level out to the node's radius", abs(at[1] - terrace) < 1e-9)
    rep.check("and untouched past twice the radius", abs(far) < 1e-9)
    rep.check("a neighbouring cell feels the terrace too",
              (cx + 1, cy) in e.flatten and (cx - 1, cy - 1) in e.flatten)
    xs = np.linspace(cx * CELL - 30, (cx + 1) * CELL + 30, 90)
    ys = np.linspace(cy * CELL - 30, (cy + 1) * CELL + 30, 70)
    gx, gy = np.meshgrid(xs, ys)
    diff = np.abs(e.grid(xs, ys) - e.height(gx.ravel(), gy.ravel()).reshape(gx.shape))
    rep.check("the grid lays the terrace exactly as the points do",
              diff.max() < 1e-9, "worst %.1e m" % diff.max())


def run(rep, saves, game, quick=False):
    _against_lua(rep)
    _smooth(rep)
    _roads(rep)
    _terraces(rep)
