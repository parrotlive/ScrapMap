"""How the game turns the save's corner heights into the lie of the land.

A tile carries the shape of the ground inside its own cells. The large scale of
the world -- the hills a tile sits on, the plateaus -- comes from the save:
``elevation`` and ``cliffLevel``, both one number per cell corner. How those
become a height at a point is the game's, in
``Survival/Scripts/terrain/terrain_overworld.lua``, and this is that code
transcribed:

  * ``getElev``: the corner heights are not interpolated straight across a
    cell. Each cell gets control points -- the middle of each edge and the
    middle of the cell -- and the ground is a cubic Bezier patch running from
    the middle of one cell to the middle of the next, so the slope carries on
    smoothly over every cell border. Interpolating corner to corner instead
    leaves a crease along all of them, a 64 m grid printed over the world.
    Roads pull the curve flat towards themselves.
  * ``getElevationHeightAt``: a tile can mark places with FLATTEN nodes, and
    around one the ground eases onto a level terrace, a quarter-metre step,
    over twice the node's radius.
  * ``getCliffHeightAt``: eight metres for every cliff level, and a cell takes
    the lowest of its four corners. The cliff tiles carry the climb between
    levels in their own shape, so a cell is lifted as a block, not ramped.

What is not here is the game's random flattening of one plain cell in seven,
which hangs on ``sm.noise.intNoise2d``, a hash inside the engine that no file
holds. Those terraces are left out; they are sixteen metres across and ease
back over the next sixteen, on cells with nothing in them.
"""

import json
import math

import numpy as np

CELL = 64.0
CLIFF_STEP = 8.0

FLAG_ROAD_E = 0x0100
FLAG_ROAD_N = 0x0200
FLAG_ROAD_W = 0x0400
FLAG_ROAD_S = 0x0800
MASK_ROADS_SN = FLAG_ROAD_S | FLAG_ROAD_N
MASK_ROADS_WE = FLAG_ROAD_W | FLAG_ROAD_E
MASK_TERRAINTYPE = 0xF000
SHIFT_TERRAINTYPE = 12
TYPE_LAKE = 8

# Cells of zero kept round the world, so every neighbour the curves reach for
# is there to read; the game answers 0 for anything outside its bounds.
_PAD = 2


def bezier3(c0, c1, c2, c3, t):
    """sm.util.bezier3: the cubic Bezier through four control values."""
    s = 1.0 - t
    return (s * s * s) * c0 + (3.0 * s * s * t) * c1 \
        + (3.0 * s * t * t) * c2 + (t * t * t) * c3


def _lerp(a, b, t):
    return a + (b - a) * t


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _table(cd, name, nx, ny, x0, y0):
    """One of the save's per-corner or per-cell tables as an (ny, nx) array."""
    out = np.zeros((ny, nx), np.float64)
    t = cd.get(name) or {}
    for j in range(ny):
        row = t.get(y0 + j)
        if not row:
            continue
        for i in range(nx):
            v = row.get(x0 + i)
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                out[j, i] = float(v)
    return out


def _round(v):
    """The game's util.lua round(): halves go up, negatives included."""
    return math.floor(v + 0.5)


def _rotate_local(rot, x, y):
    """RotateLocal in terrain_util2.lua, for one 64 m cell."""
    if rot == 1:
        return CELL - y, x
    if rot == 2:
        return CELL - x, CELL - y
    if rot == 3:
        return y, CELL - x
    return x, y


def tile_flatten_nodes(path):
    """The FLATTEN nodes of one .tileson, by the tile cell they stand in.

    {(ox, oy): [(x, y, radius), ...]} with x and y in metres from that cell's
    own corner, which is what sm.terrainTile.getNodesForCell hands the game.
    """
    try:
        with open(path, "rb") as f:
            ents = json.load(f).get("entities") or {}
    except (OSError, ValueError, AttributeError):
        return {}
    out = {}
    for node in ents.get("nodes") or ():
        if not isinstance(node, dict) or node.get("exclude"):
            continue
        tags = node.get("tags") or ()
        if "FLATTEN" not in tags:
            continue
        t = node.get("transform") or {}
        pos, scale = t.get("position"), t.get("scale")
        if not pos or not scale:
            continue
        x, y = float(pos[0]), float(pos[1])
        ox, oy = int(math.floor(x / CELL)), int(math.floor(y / CELL))
        out.setdefault((ox, oy), []).append(
            (x - ox * CELL, y - oy * CELL, float(scale[0]) * 0.5))
    return out


class Elevation(object):
    """The save's relief for one world, asked at points or over a grid."""

    def __init__(self, cell_data, tile_index=None):
        b = cell_data["bounds"]
        self.x0, self.x1 = int(b["xMin"]), int(b["xMax"])
        self.y0, self.y1 = int(b["yMin"]), int(b["yMax"])
        nx, ny = self.x1 - self.x0 + 1, self.y1 - self.y0 + 1
        self.nx, self.ny = nx, ny

        # Corners run one past the last cell on each axis.
        e = _table(cell_data, "elevation", nx + 1, ny + 1, self.x0, self.y0)
        c = _table(cell_data, "cliffLevel", nx + 1, ny + 1, self.x0, self.y0)
        flags = _table(cell_data, "flags", nx, ny, self.x0, self.y0
                       ).astype(np.int64)

        # CreateControlPoints, then every per-cell getter, padded with the
        # zeros the game answers outside its bounds.
        def padded(a):
            out = np.zeros((ny + 2 * _PAD, nx + 2 * _PAD), np.float64)
            out[_PAD:_PAD + ny, _PAD:_PAD + nx] = a
            return out

        west = (e[:-1, :-1] + e[1:, :-1]) * 0.5
        east = (e[:-1, 1:] + e[1:, 1:]) * 0.5
        self.west = padded(west)
        self.south = padded((e[:-1, :-1] + e[:-1, 1:]) * 0.5)
        self.mid = padded((west + east) * 0.5)
        # getSouthWestElevation checks cell bounds, not corner bounds, so the
        # last row and column of corners read as nothing through it.
        self.sw = padded(e[:-1, :-1])
        self.flat_sn = padded(((flags & MASK_ROADS_SN) != 0).astype(np.float64))
        self.flat_we = padded(((flags & MASK_ROADS_WE) != 0).astype(np.float64))
        self.lake = ((flags & MASK_TERRAINTYPE) >> SHIFT_TERRAINTYPE) == TYPE_LAKE
        self.cliff = np.minimum(np.minimum(c[:-1, :-1], c[:-1, 1:]),
                                np.minimum(c[1:, :-1], c[1:, 1:])) * CLIFF_STEP

        self.flatten = self._flatten_lists(cell_data, tile_index)

    # -- FLATTEN nodes ----------------------------------------------------

    def _flatten_lists(self, cd, tile_index):
        """{(cellX, cellY): (k, 4) array of x, y, radius, terrace height}, for
        every cell with a node in it or next to it, in the game's order."""
        if tile_index is None:
            return {}
        uid = cd.get("uid") or {}
        xoff = cd.get("xOffset") or {}
        yoff = cd.get("yOffset") or {}
        rot = cd.get("rotation") or {}
        per_tile = {}
        own = {}
        for cy in range(self.y0, self.y1 + 1):
            urow = uid.get(cy) or {}
            for cx in range(self.x0, self.x1 + 1):
                u = urow.get(cx)
                if u is None or (hasattr(u, "is_nil") and u.is_nil()):
                    continue
                tile = tile_index.get(u)
                if tile is None:
                    continue
                nodes = per_tile.get(tile.path)
                if nodes is None:
                    nodes = per_tile[tile.path] = tile_flatten_nodes(tile.tileson)
                if not nodes:
                    continue
                ox = int((xoff.get(cy) or {}).get(cx, 0) or 0)
                oy = int((yoff.get(cy) or {}).get(cx, 0) or 0)
                here = nodes.get((ox, oy))
                if not here:
                    continue
                r = int((rot.get(cy) or {}).get(cx, 0) or 0) & 3
                pts = []
                for x, y, radius in here:
                    rx, ry = _rotate_local(r, _round(x), _round(y))
                    pts.append((rx + cx * CELL, ry + cy * CELL, radius))
                own[(cx, cy)] = pts
        if not own:
            return {}

        lists = {}
        near = {(cx + j, cy + i) for cx, cy in own
                for i in (-1, 0, 1) for j in (-1, 0, 1)}
        for cx, cy in near:
            pts = []
            for i in (-1, 0, 1):
                for j in (-1, 0, 1):
                    pts.extend(own.get((cx + j, cy + i), ()))
            if pts:
                a = np.array(pts, np.float64)
                terrace = np.floor(self.elev(a[:, 0], a[:, 1]) * 4.0 + 0.5) * 0.25
                lists[(cx, cy)] = np.column_stack([a, terrace])
        return lists

    def _flattened(self, x, y, a, nodes):
        """getElevationHeightAt's blend for points of one cell."""
        best = np.zeros(x.shape, np.float64)
        target = np.zeros(x.shape, np.float64)
        for fx, fy, r, terrace in nodes:
            dst = np.hypot(x - fx, y - fy) / r
            p = np.where(dst < 2.0, smoothstep(2.0, 1.0, dst), 0.0)
            # The first node to reach the highest pull wins, as in the game.
            take = p > best
            best = np.where(take, p, best)
            target = np.where(take, terrace, target)
        return a + (target - a) * best

    # -- getElev --------------------------------------------------------------

    def _x_terms(self, x, gy0):
        """The four control values of getElev's vertical curve along x, for
        one row of patches. They depend on x alone, which is what lets a grid
        be filled a row of patches at a time."""
        f = np.asarray(x, np.float64) / CELL
        cx = np.floor(f)
        fx = f - cx
        left = fx < 0.5
        x0 = np.where(left, cx - 1, cx).astype(np.int64)
        t = np.where(left, fx + 0.5, fx - 0.5)
        h, w = self.mid.shape
        ix = np.clip(x0 - self.x0 + _PAD, 0, w - 2)
        iy = np.clip(np.asarray(gy0, np.int64) - self.y0 + _PAD, 0, h - 2)

        mid, west, south, sw = self.mid, self.west, self.south, self.sw
        sn, we = self.flat_sn, self.flat_we

        def mid_x(r):                                   # getMidElevationX
            c0 = mid[r, ix]
            c3 = mid[r, ix + 1]
            c1 = np.where(sn[r, ix] == 1.0, c0, west[r, ix + 1])
            c2 = np.where(sn[r, ix + 1] == 1.0, c3, west[r, ix + 1])
            return bezier3(c0, c1, c2, c3, t)

        def south_x(r):                                 # getSouthElevationX
            flat_e = sn[r - 1, ix] * 0.5 + sn[r, ix] * 0.5
            flat_w = sn[r - 1, ix + 1] * 0.5 + sn[r, ix + 1] * 0.5
            c0 = south[r, ix]
            c3 = south[r, ix + 1]
            corner = sw[r, ix + 1]
            return bezier3(c0, _lerp(corner, c0, flat_e),
                           _lerp(corner, c3, flat_w), c3, t)

        flat_n = _lerp(we[iy, ix], we[iy, ix + 1], t)
        flat_s = _lerp(we[iy + 1, ix], we[iy + 1, ix + 1], t)
        m0 = mid_x(iy)
        m1 = mid_x(iy + 1)
        edge = south_x(iy + 1)
        return m0, _lerp(edge, m0, flat_n), _lerp(edge, m1, flat_s), m1

    def _y_split(self, y):
        f = np.asarray(y, np.float64) / CELL
        cy = np.floor(f)
        fy = f - cy
        low = fy < 0.5
        return (np.where(low, cy - 1, cy).astype(np.int64),
                np.where(low, fy + 0.5, fy - 0.5))

    def elev(self, x, y):
        """getElev at points: the save's relief, without terraces or cliffs."""
        x = np.atleast_1d(np.asarray(x, np.float64))
        y = np.atleast_1d(np.asarray(y, np.float64))
        y0, t = self._y_split(y)
        c0, c1, c2, c3 = self._x_terms(x, y0)
        return bezier3(c0, c1, c2, c3, t)

    # -- the game's getters ----------------------------------------------------

    def height(self, x, y):
        """getElevationHeightAt at points: the relief, terraces and all."""
        x = np.atleast_1d(np.asarray(x, np.float64))
        y = np.atleast_1d(np.asarray(y, np.float64))
        a = self.elev(x, y)
        if not self.flatten:
            return a
        cx = np.floor(x / CELL).astype(np.int64)
        cy = np.floor(y / CELL).astype(np.int64)
        for key in set(zip(cx.ravel().tolist(), cy.ravel().tolist())):
            nodes = self.flatten.get(key)
            if nodes is None:
                continue
            sel = (cx == key[0]) & (cy == key[1])
            a[sel] = self._flattened(x[sel], y[sel], a[sel], nodes)
        return a

    def cliff_at(self, x, y):
        """getCliffHeightAt at points: the cell's lowest corner, in metres."""
        cx = np.floor(np.atleast_1d(np.asarray(x, np.float64)) / CELL
                      ).astype(np.int64) - self.x0
        cy = np.floor(np.atleast_1d(np.asarray(y, np.float64)) / CELL
                      ).astype(np.int64) - self.y0
        inside = (cx >= 0) & (cx < self.nx) & (cy >= 0) & (cy < self.ny)
        return np.where(inside, self.cliff[np.clip(cy, 0, self.ny - 1),
                                           np.clip(cx, 0, self.nx - 1)], 0.0)

    def lift(self, x, y):
        """What the game adds to a tile's own height at a point: the relief
        and the cliff together (GetHeightAt, less the tile's detail)."""
        return self.height(x, y) + self.cliff_at(x, y)

    # -- a whole map at once ------------------------------------------------------

    def grid(self, xs, ys):
        """getElevationHeightAt over every (y, x) pair of two 1D axes.

        A row of patches shares its curves in x, so each is worked out once
        per row of patches rather than once per point; the terraces are then
        laid over the few cells that have one.
        """
        xs = np.asarray(xs, np.float64)
        ys = np.asarray(ys, np.float64)
        out = np.empty((len(ys), len(xs)), np.float64)
        y0, t = self._y_split(ys)
        for row in np.unique(y0):
            sel = np.flatnonzero(y0 == row)
            c0, c1, c2, c3 = self._x_terms(xs, row)
            out[sel] = bezier3(c0[None, :], c1[None, :], c2[None, :],
                               c3[None, :], t[sel][:, None])
        if self.flatten:
            cx = np.floor(xs / CELL).astype(np.int64)
            cy = np.floor(ys / CELL).astype(np.int64)
            for (kx, ky), nodes in self.flatten.items():
                cols = np.flatnonzero(cx == kx)
                rows = np.flatnonzero(cy == ky)
                if not len(cols) or not len(rows):
                    continue
                block = np.ix_(rows, cols)
                gx, gy = np.meshgrid(xs[cols], ys[rows])
                out[block] = self._flattened(gx, gy, out[block], nodes)
        return out
