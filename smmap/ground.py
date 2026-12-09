"""How high the ground is at one point of a world.

The map draws the terrain by composing every cell of it at once, which is the
right way round when the answer is a picture. Putting something down needs the
opposite: one point, now, without rendering nine square kilometres to find out
where the ground is.

The height comes from the same two places the map takes it from, and follows
the same rules so that the two agree:

  * the tile filling the cell carries the shape of the ground inside it, as a
    33x33 grid of heights every 64 m cell -- two metres a sample -- turned by
    the quarter turn the save records for that cell;
  * the save's own corner elevations and cliff levels carry the large scale of
    the world, the way the game's terrain script turns them into ground (see
    :mod:`elevation`) -- the same object the map reads them through.

Sampled rather than averaged, which is the one difference from the map: the map
box-averages each cell down to its pixels, so it answers "how high is this
pixel" and this answers "how high is this point".
"""

import math

import numpy as np

from .elevation import Elevation
from .smlua import Uuid

CELL = 64.0


def _rot_frac(u, v, rot):
    """Where in the tile's own grid a point of the world falls.

    ``u`` and ``v`` are how far east and north into the cell the point is, as
    fractions; the answer is how far north and east into the tile's grid to
    read, as fractions. The tile's rows run south to north and the map's run
    north to south, so the map flips the block before turning it -- this is the
    same mapping read backwards, from a point to the sample under it, rather
    than from a whole block to a whole block.
    """
    if rot == 1:
        return 1.0 - u, v
    if rot == 2:
        return 1.0 - v, 1.0 - u
    if rot == 3:
        return u, 1.0 - v
    return v, u


def _bilinear(grid, row, col):
    """``grid`` read at a fractional row and column, in samples."""
    n = grid.shape[0] - 1
    m = grid.shape[1] - 1
    row = min(max(row, 0.0), float(n))
    col = min(max(col, 0.0), float(m))
    r0, c0 = int(math.floor(row)), int(math.floor(col))
    r1, c1 = min(r0 + 1, n), min(c0 + 1, m)
    fr, fc = row - r0, col - c0
    a = float(grid[r0, c0]) * (1.0 - fc) + float(grid[r0, c1]) * fc
    b = float(grid[r1, c0]) * (1.0 - fc) + float(grid[r1, c1]) * fc
    v = a * (1.0 - fr) + b * fr
    return 0.0 if v != v else v          # a tile with a NaN in it reads as flat


class Ground(object):
    """The terrain of one world, asked one point at a time.

    Tiles are decoded as they are wanted and kept, so walking a creation's
    corners costs one tile decode however many corners there are.
    """

    __slots__ = ("cd", "tiles", "x0", "x1", "y0", "y1", "uid", "rot",
                 "xoff", "yoff", "relief", "_grid", "missing")

    def __init__(self, cell_data, tile_index):
        self.cd = cell_data
        self.tiles = tile_index
        b = cell_data["bounds"]
        self.x0, self.x1 = int(b["xMin"]), int(b["xMax"])
        self.y0, self.y1 = int(b["yMin"]), int(b["yMax"])
        self.uid = cell_data.get("uid") or {}
        self.rot = cell_data.get("rotation") or {}
        self.xoff = cell_data.get("xOffset") or {}
        self.yoff = cell_data.get("yOffset") or {}
        self.relief = Elevation(cell_data, tile_index)
        self._grid = {}
        self.missing = set()

    @classmethod
    def of(cls, save, world_id, tile_index):
        """The ground of one world of a save, or None if it has no terrain."""
        cd = save.terrain_data(world_id)
        if not cd or "bounds" not in cd:
            return None
        return cls(cd, tile_index)

    # -- the save's own relief ---------------------------------------------

    def base(self, x, y):
        """What the save lifts the ground at (x, y) by, in metres."""
        return float(self.relief.lift(x, y)[0])

    # -- the tile's own shape ----------------------------------------------

    def _samples(self, tile, ox, oy):
        """The height grid for one 64 m cell of a tile, and what it spans.

        Returns (grid, span) where ``span`` is how many cells of the tile the
        grid covers: 1 for the per-cell grid a .tileson carries, and the whole
        tile for the single coarse grid a .tile falls back on.
        """
        key = (tile.uuid, ox, oy)
        got = self._grid.get(key)
        if got is None:
            cell = tile.surface(ox, oy)
            if cell is not None:
                got = (np.asarray(cell[0], np.float32), 1)
            else:
                lod = tile.lod(0)
                got = ((np.asarray(lod[0], np.float32), tile.size)
                       if lod is not None else (None, 0))
            self._grid[key] = got
        return got

    # -- the answer ---------------------------------------------------------

    def at(self, x, y):
        """The height of the ground at (x, y) in metres, or None.

        None means the save has no terrain there: a cell outside the world, or
        one with no tile in it, which is the open sea beyond the map.
        """
        cx = int(math.floor(x / CELL))
        cy = int(math.floor(y / CELL))
        if not (self.x0 <= cx <= self.x1 and self.y0 <= cy <= self.y1):
            return None
        u = (x - cx * CELL) / CELL           # east across the cell, 0 to 1
        v = (y - cy * CELL) / CELL           # north up the cell, 0 to 1

        u = min(max(u, 0.0), 1.0)
        v = min(max(v, 0.0), 1.0)
        uid = (self.uid.get(cy) or {}).get(cx)
        if not isinstance(uid, Uuid) or uid.is_nil():
            return None
        tile = self.tiles.get(uid)
        if tile is None:
            self.missing.add(str(uid))
            return None
        ox = int((self.xoff.get(cy) or {}).get(cx, 0) or 0)
        oy = int((self.yoff.get(cy) or {}).get(cx, 0) or 0)
        rot = int((self.rot.get(cy) or {}).get(cx, 0) or 0) & 3
        grid, span = self._samples(tile, ox, oy)
        if grid is None:
            return None
        north, east = _rot_frac(u, v, rot)
        if span > 1:
            # The tile has no grid per cell, only one coarse one for the whole
            # of it, so the cell is a square somewhere inside that.
            north = (oy + north) / float(span)
            east = (ox + east) / float(span)
        h = _bilinear(grid, north * (grid.shape[0] - 1), east * (grid.shape[1] - 1))
        return h + self.base(x, y)

    def under(self, points):
        """The highest ground under any of ``points``, or None if none has any.

        What a creation rests on is not the ground under its middle -- put a
        long bridge down that way and one end is buried -- so a placement asks
        about every corner it covers and takes the highest.
        """
        best = None
        for p in points:
            h = self.at(p[0], p[1])
            if h is not None and (best is None or h > best):
                best = h
        return best
