"""The plan of a floor, read off its rock.

A plan of a cave system is what you would see looking straight down with the
roof taken off: at every point, the highest floor there is. In the rock that is
the highest voxel that is solid with air on top of it -- every such pair is a
floor someone could stand on, and the top one is the floor the plan shows. How
many of them a column holds is how many floors are stacked there, which is the
one thing a plan cannot draw and so is kept alongside it.

Everything here works a metre to the pixel, a 16 m strip of the floor at a time,
with the floor's height found to a fraction of a metre between the two voxels
that bracket it, the same way the mesh finds it.
"""

import numpy as np

from . import caves3d
from .voxels import CHUNK, FULL, ISO


# How much air a floor needs over it to count, in metres. A sheet of air a
# metre thick sealed in the roof of the Mining Hub is a floor to the voxels and
# to nobody else, and from above it would hide the cavern floor two hundred
# metres under it. Where a column has no floor this roomy -- the edge of a
# tunnel, where the roof comes down to meet the floor -- its highest floor of
# any height is shown, so nothing dug ever drops out of the plan.
HEADROOM = 2


class Plan(object):
    """A floor seen from above, a metre to the pixel, north at the top.

    ``floor`` is the height of the highest floor in metres (NaN where the
    column is rock all the way), ``mat`` the material it is made of, ``levels``
    how many floors the column holds, ``mine`` whether the player's digging
    made the top one and ``open`` how much open space is above it (0 to 1).
    Pixel (row, col) is the metre column at x = west + col, y = north - row.
    """

    def __init__(self, west, north, w, h):
        self.west = west
        self.north = north
        self.floor = np.full((h, w), np.nan, np.float32)
        self.mat = np.zeros((h, w), np.uint8)
        self.levels = np.zeros((h, w), np.uint8)
        self.mine = np.zeros((h, w), bool)
        self.open = np.zeros((h, w), np.float32)

    @property
    def dug(self):
        return ~np.isnan(self.floor)

    def resample(self, rows, cols):
        """The plan at another resolution, covering the same ground: each
        pixel takes the metre under its middle."""
        h, w = self.floor.shape
        if (rows, cols) == (h, w):
            return self
        iy = np.minimum(((np.arange(rows) + 0.5) * h / rows).astype(np.intp), h - 1)
        ix = np.minimum(((np.arange(cols) + 0.5) * w / cols).astype(np.intp), w - 1)
        out = Plan(self.west, self.north, cols, rows)
        for name in ("floor", "mat", "levels", "mine", "open"):
            setattr(out, name, getattr(self, name)[iy[:, None], ix[None, :]])
        return out


def plan(rock, west, south, east, north):
    """The Plan of ``rock`` over x in [west, east), y in [south, north),
    metres; whatever lies outside the rock's stored chunks is its default."""
    w, h = int(east - west), int(north - south)
    out = Plan(west, north, w, h)
    ext = rock.extent()
    if ext is None or w <= 0 or h <= 0:
        return out
    lo, hi = ext
    # A chunk of the default above and below whatever is stored, so a floor
    # on the top layer still has its air -- or its rock -- to be judged by.
    z_lo = int(lo[2] - 1) * CHUNK
    z_hi = int(hi[2] + 1) * CHUNK
    Z = z_hi - z_lo

    by_x, mine_by_x = {}, {}
    for (x, y, z), v in rock.chunks.items():
        by_x.setdefault(x, {})[(y, z)] = v
    for (x, y, z), m in rock.mine.items():
        mine_by_x.setdefault(x, {})[(y, z)] = m

    x_from = max(int(west), int(lo[0]) * CHUNK)
    x_to = min(int(east), int(hi[0]) * CHUNK)
    for x0 in range((x_from // CHUNK) * CHUNK, x_to, CHUNK):
        if not (x0 // CHUNK) in by_x:
            continue
        vox, mn = caves3d._slab(rock, by_x, x0, x0 + CHUNK, int(south),
                                int(north), z_lo, z_hi, mine_by_x)
        dens = vox & FULL
        solid = dens > ISO
        up = solid[:, :, :-1] & ~solid[:, :, 1:]
        levels = up.sum(axis=2)
        has = levels > 0
        if not has.any():
            continue
        # How much air stands over each floor: the next solid voxel above it,
        # less where it is.
        z_idx = np.arange(Z, dtype=np.int32)
        nxt = np.minimum.accumulate(
            np.where(solid, z_idx, Z)[:, :, ::-1], axis=2)[:, :, ::-1]
        room = nxt[:, :, 1:] - z_idx[None, None, 1:]
        stand = up & (room >= HEADROOM)
        top_any = (Z - 2) - up[:, :, ::-1].argmax(axis=2)
        top_stand = (Z - 2) - stand[:, :, ::-1].argmax(axis=2)
        k = np.where(stand.any(axis=2), top_stand, top_any)
        xi, yi = np.nonzero(has)
        kk = k[xi, yi]
        d0 = dens[xi, yi, kk].astype(np.float32)
        d1 = dens[xi, yi, kk + 1].astype(np.float32)
        t = (d0 - ISO) / np.maximum(d0 - d1, 1e-3)
        z = z_lo + kk + np.clip(t, 0.0, 1.0)
        cols = x0 + xi - int(west)
        rows = int(north) - 1 - (int(south) + yi)
        keep = (cols >= 0) & (cols < w)
        cols, rows = cols[keep], rows[keep]
        out.floor[rows, cols] = z[keep]
        out.mat[rows, cols] = (vox[xi, yi, kk] >> 5)[keep]
        out.levels[rows, cols] = np.minimum(levels[xi, yi], 255)[keep]
        out.mine[rows, cols] = (mn[xi, yi, kk] | mn[xi, yi, kk + 1])[keep]
    _openness(rock, out)
    return out


def _openness(rock, out):
    """How much of the space just above each floor is open, near and far."""
    have = out.dug
    if not have.any():
        return
    f, origin = caves3d.openness_field(rock)
    if f is None:
        return
    near = caves3d._box(f, caves3d.AO_NEAR[0])
    far = caves3d._box(f, caves3d.AO_FAR[0])
    rows, cols = np.nonzero(have)
    p = np.stack([out.west + cols, out.north - 1 - rows,
                  out.floor[rows, cols]], axis=1).astype(np.float64)
    up = np.array([0.0, 0.0, 1.0])
    a = caves3d._sample(near, origin, p + up * caves3d.AO_NEAR[1])
    b = caves3d._sample(far, origin, p + up * caves3d.AO_FAR[1])
    out.open[rows, cols] = np.clip(0.45 * a + 0.55 * b, 0.0, 1.0)


def colour(p, materials):
    """The plan's colour before any light: the material each floor is made
    of, as it is drawn on a floor or, where the floor is steep enough to be a
    wall seen from above, as it is drawn on a wall."""
    h, w = p.floor.shape
    rgb = np.zeros((h, w, 3), np.float32)
    have = p.dug
    if not have.any():
        return rgb
    g = np.where(have, p.floor, np.nan)
    # The slope from the plan itself; a floor next to a wall leans the way
    # the wall does, which is what makes the foot of a wall read as one.
    gy, gx = np.gradient(np.nan_to_num(g, nan=np.nanmin(g)))
    flat = 1.0 / np.sqrt(1.0 + gx * gx + gy * gy)
    flat = np.where(have, flat, 1.0)
    rgb[have] = materials.facing(p.mat[have], flat[have])
    return rgb
