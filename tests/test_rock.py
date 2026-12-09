"""The underground's rock, and the plan read off it, on rock made up here.

Nothing needs a save or the game: chunks are filled with synthetic voxels, and
the save's rows are stood in for by patching voxels.save_rows.
"""

import numpy as np

from smmap import cavemap, voxels
from smmap.voxels import FULL, voxel

SOLID = voxel(3, FULL)            # a made-up rock, not the default bedrock
AIR = voxel(3, 0)


def run(rep, saves, game, quick=False):
    rep.group("the rock")
    _bytes(rep)
    _rock(rep)
    _at(rep)
    _decode(rep)
    _apply(rep)
    rep.group("the plan")
    _plan(rep)


# -- density ------------------------------------------------------------------


def _bytes(rep):
    d = voxels.density_of_byte
    rep.check("the ends of the 8-bit scale map to the ends of 0..31",
              int(d(0)) == 0 and int(d(255)) == 31)
    fam = [int(d(round(k * 255 / 7.0))) for k in range(8)]
    want = [int(round(round(k * 255 / 7.0) * 31 / 255.0)) for k in range(8)]
    rep.check("a dig's eight levels land on the 31 scale", fam == want,
              str(fam))
    allv = d(np.arange(256))
    ref = np.round(np.arange(256) * 31 / 255.0).astype(np.uint8)
    rep.check("every 8-bit value rounds to the nearest of 0..31",
              (allv == ref).all() and (np.diff(allv.astype(int)) >= 0).all())


# -- the Rock class -----------------------------------------------------------


def _rock(rep):
    r = voxels.Rock()
    rep.check("a fresh rock is all default and has no air",
              r.get((5, 5, 5)) == voxels.BEDROCK and r.air() == 0
              and r.extent() is None)
    d = r.dense((0, 0, 0))
    d[0, 0, 0] = 0
    rep.check("dense hands back a copy, not the stored chunk",
              (r.dense((0, 0, 0)) == voxels.BEDROCK).all())
    r.put((0, 0, 0), np.full((16, 16, 16), 7, np.uint8))
    rep.check("a chunk that is all one voxel is stored as a number",
              r.chunks[(0, 0, 0)] == 7)
    r.put((0, 0, 0), voxels.BEDROCK)
    rep.check("putting the default back drops the chunk",
              (0, 0, 0) not in r.chunks)
    r.put((1, 0, 0), AIR)
    arr = np.full((16, 16, 16), SOLID, np.uint8)
    arr[:2, 0, 0] = AIR
    r.put((0, 1, 0), arr)
    rep.check("air counts whole air chunks and part-air chunks",
              r.air() == 4096 + 2, str(r.air()))
    # density exactly at the iso (15) is air, 16 is not
    r2 = voxels.Rock()
    a = np.full((16, 16, 16), voxel(3, 16), np.uint8)
    a[0, 0, :3] = voxel(3, 15)
    r2.put((0, 0, 0), a)
    rep.check("density 15 is air and 16 is rock", r2.air() == 3)
    rep.check("a floor whose default is air has no air count",
              voxels.Rock(default=AIR).air() is None)
    r3 = voxels.Rock()
    r3.put((0, 0, 0), AIR)
    r3.put((-2, 3, 1), SOLID)
    lo, hi = r3.extent()
    rep.check("extent spans the stored chunks",
              tuple(lo) == (-2, 0, 0) and tuple(hi) == (1, 4, 2))


def _scatter_rock(seed=1):
    rng = np.random.RandomState(seed)
    r = voxels.Rock()
    for key in [(0, 0, 0), (1, 0, 0), (0, -1, 2), (-1, 1, 0), (2, 2, 2)]:
        r.put(key, rng.randint(0, 256, (16, 16, 16)).astype(np.uint8))
    r.put((1, 1, 0), SOLID)                     # a chunk stored as a number
    return r


def _scalar_at(r, x, y, z):
    v = r.chunks.get((x // 16, y // 16, z // 16), r.default)
    if isinstance(v, int):
        return v
    return int(v[x % 16, y % 16, z % 16])


def _at(rep):
    r = _scatter_rock()
    rng = np.random.RandomState(2)
    x = rng.randint(-20, 50, (7, 9))
    y = rng.randint(-20, 50, (7, 9))
    z = rng.randint(-20, 50, (7, 9))
    got = r.at(x, y, z)
    ref = np.array([[_scalar_at(r, int(x[i, j]), int(y[i, j]), int(z[i, j]))
                     for j in range(9)] for i in range(7)], np.uint8)
    rep.check("at agrees with a scalar lookup over 2-D points",
              got.shape == (7, 9) and got.dtype == np.uint8
              and (got == ref).all(), "63 points")
    rep.check("at takes a lone point", int(r.at(17, 3, 0)) == _scalar_at(r, 17, 3, 0))
    g = r.at(np.arange(40)[:, None], np.arange(5)[None, :], 3)
    ref = np.array([[_scalar_at(r, i, j, 3) for j in range(5)]
                    for i in range(40)], np.uint8)
    rep.check("at broadcasts its inputs to one shape",
              g.shape == (40, 5) and (g == ref).all())
    rep.check("at of nothing is empty",
              r.at(np.zeros(0), np.zeros(0), np.zeros(0)).shape == (0,))
    far = r.at(1000, -1000, 500)
    rep.check("a point in no stored chunk is the default",
              int(far) == voxels.BEDROCK)


# -- the save's changes -------------------------------------------------------


def _body(octants, masks, values5=None, values8=None):
    """Build a change list: flags, then one 64-byte mask per octant (bit
    positions given, 0 the top bit of the first byte), then the values."""
    flags = 0
    out = bytearray()
    for o in octants:
        flags |= 1 << o
    out.append(flags)
    for bits in masks:
        m = bytearray(64)
        for b in bits:
            m[b // 8] |= 0x80 >> (b % 8)
        out += m
    if values5 is not None:
        s = "".join(format(v, "05b") for v in values5)
        s += "0" * (-len(s) % 8)
        out += int(s, 2).to_bytes(len(s) // 8, "big")
    if values8 is not None:
        out += bytes(values8)
    return bytes(out)


def _decode(rep):
    dc = voxels.decode_changes
    pos, vals = dc(5, b"")
    rep.check("an empty row changes nothing",
              pos.shape == (0, 3) and len(vals) == 0)
    pos, vals = dc(5, bytes([0]))
    rep.check("a row with no flags changes nothing", len(vals) == 0)
    body = _body([0], [[0, 1, 2, 8]], values5=[31, 10, 1, 17])
    pos, vals = dc(5, body)
    rep.check("kind 5 reads Morton positions and 5-bit values",
              pos.tolist() == [[0, 0, 0], [1, 0, 0], [0, 1, 0], [2, 0, 0]]
              and vals.tolist() == [31, 10, 1, 17], str(pos.tolist()))
    body = _body([0, 1, 2, 4], [[0], [0], [0], [0]], values5=[1, 2, 3, 4])
    pos, vals = dc(5, body)
    rep.check("octants run x first, then z, then y",
              pos.tolist() == [[0, 0, 0], [8, 0, 0], [0, 0, 8], [0, 8, 0]],
              str(pos.tolist()))
    body = _body([0], [[0, 4]], values8=[255, 109])
    pos, vals = dc(4, body)
    rep.check("kind 4 reads a byte a change",
              vals.tolist() == [255, 109] and pos.tolist() == [[0, 0, 0], [0, 0, 1]],
              str(pos.tolist()))
    body = _body([0], [[0, 1, 2]], values5=[31, 30])[:-1]
    pos, vals = dc(5, body)
    rep.check("a cut-short row gives as many changes as it has values",
              len(pos) == len(vals) and 0 < len(vals) < 3, str(len(vals)))


class _Patched(object):
    def __init__(self, rows):
        self.rows = rows

    def __enter__(self):
        self.old = voxels.save_rows
        voxels.save_rows = lambda save, world: list(self.rows)

    def __exit__(self, *a):
        voxels.save_rows = self.old


def _apply(rep):
    old_decode = voxels.decode_changes
    try:
        r = voxels.Rock()
        r.put((0, 0, 0), SOLID)
        r.put((1, 0, 0), SOLID)
        r.put((0, 1, 0), SOLID)
        # one voxel really dug (0,0,0), two written back as they were
        body = _body([0], [[0, 1, 2]], values5=[0, 31, 31])
        rows = [((0, 0, 0), 5, _body([0], [[0, 1, 2]], values5=[31, 31, 31]))]
        with _Patched(rows):
            n_rewrite = voxels.apply_save(r, None, 1)
        rep.check("rewriting voxels as they were marks none",
                  n_rewrite == 0 and not any(m.any() for m in r.mine.values()),
                  "%d changed, %d masks" % (n_rewrite, len(r.mine)))

        rows = [((0, 0, 0), 5, body), ((1, 0, 0), 5, _body([0], [[5]], values5=[31])),
                ((0, 1, 0), 3, b"\x00")]
        voxels.decode_changes = old_decode
        with _Patched(rows):
            n = voxels.apply_save(r, None, 1)
        # body marks positions (0,0,0),(1,0,0),(2,0,0): values 0,31,31
        m = r.mine.get((0, 0, 0))
        dug = [] if m is None else [tuple(int(c) for c in p)
                                    for p in np.argwhere(m)]
        rep.check("only the voxel whose density changed is marked",
                  n == 1 and dug == [(0, 0, 0)], "%d changed, %s" % (n, dug))
        v = int(r.at(0, 0, 0))
        rep.check("a dug voxel keeps its material and takes the new density",
                  v == voxel(3, 0), hex(v))
        m2 = r.mine.get((1, 0, 0))
        rep.check("a chunk rewritten without change has no marked voxel",
                  m2 is None or not m2.any())
        rep.check("a kind it does not know is left alone",
                  (0, 1, 0) not in r.mine
                  and int(r.at(0, 16, 0)) == SOLID)
        # kind 4: byte 255 -> density 31 on an air voxel is a change
        r2 = voxels.Rock()
        r2.put((0, 0, 0), AIR)
        rows = [((0, 0, 0), 4, _body([0], [[0, 1]], values8=[255, 0]))]
        with _Patched(rows):
            n2 = voxels.apply_save(r2, None, 1)
        m = r2.mine[(0, 0, 0)]
        rep.check("kind 4 bytes are scaled to densities before they are compared",
                  n2 == 1 and m.sum() == 1 and m[0, 0, 0]
                  and int(r2.at(0, 0, 0)) == voxel(3, 31), "%d changed" % n2)
        # two rows over one chunk accumulate
        r3 = voxels.Rock()
        r3.put((0, 0, 0), SOLID)
        rows = [((0, 0, 0), 5, _body([0], [[0]], values5=[0])),
                ((0, 0, 0), 5, _body([0], [[1]], values5=[0]))]
        with _Patched(rows):
            n3 = voxels.apply_save(r3, None, 1)
        rep.check("changes from several rows add up in one mask",
                  n3 == 2 and r3.mine[(0, 0, 0)].sum() == 2)
        with _Patched([]):
            rep.check("no rows, no changes",
                      voxels.apply_save(voxels.Rock(), None, 1) == 0)
    finally:
        voxels.decode_changes = old_decode


# -- the plan -----------------------------------------------------------------


def _room_rock():
    """Solid everywhere; in chunk (0, 0, 0) an air room at x 2..5, y 8..13,
    z 4..9, and over it, sealed, a sheet of air one metre thick at z 12."""
    r = voxels.Rock()
    c = np.full((16, 16, 16), SOLID, np.uint8)
    c[2:6, 8:14, 4:10] = AIR
    c[2:6, 8:14, 12] = AIR
    r.put((0, 0, 0), c)
    return r


def _plan(rep):
    rock = _room_rock()
    p = cavemap.plan(rock, 0, 0, 16, 16)
    # pixel (row, col) is x = col, y = 15 - row
    row, col = 15 - 10, 3
    f = float(p.floor[row, col])
    rep.check("the floor is at the bottom of the room, sub-voxel",
              abs(f - 4.0) <= 1.0 and 3.0 <= f <= 4.0, "%.2f m" % f)
    rep.check("a thin sealed sheet over a room does not take the floor",
              f < 8.0 and cavemap.HEADROOM > 1)
    rep.check("the room's columns count both floors",
              int(p.levels[row, col]) == 2, str(int(p.levels[row, col])))
    rep.check("solid columns have no floor",
              np.isnan(p.floor[15 - 0, 0]) and not p.dug[15, 0]
              and not p.dug[0, 15])
    want = np.zeros((16, 16), bool)
    for x in range(2, 6):
        for y in range(8, 14):
            want[15 - y, x] = True
    rep.check("dug marks exactly the room's columns",
              (p.dug == want).all(), "%d dug" % int(p.dug.sum()))
    rep.check("the floor material is the rock's",
              int(p.mat[row, col]) == 3)
    rep.check("open space is within 0..1 over a floor",
              (p.open[want] >= 0).all() and (p.open[want] <= 1).all())
    rep.check("nothing is marked mine before the player digs",
              not p.mine.any())

    # without headroom the sheet is the only floor: the top one is used
    thin = voxels.Rock()
    c = np.full((16, 16, 16), SOLID, np.uint8)
    c[2:6, 8:14, 12] = AIR
    thin.put((0, 0, 0), c)
    pt = cavemap.plan(thin, 0, 0, 16, 16)
    rep.check("a column with no roomy floor still shows its highest",
              abs(float(pt.floor[row, col]) - 11.5) < 1.0,
              "%.2f m" % float(pt.floor[row, col]))

    # mine follows the mask
    mask = np.zeros((16, 16, 16), bool)
    mask[2:4, 8:10, 3:5] = True
    rock.mine[(0, 0, 0)] = mask
    pm = cavemap.plan(rock, 0, 0, 16, 16)
    exp = np.zeros((16, 16), bool)
    for x in (2, 3):
        for y in (8, 9):
            exp[15 - y, x] = True
    rep.check("mine follows the mask set on the floor voxels",
              (pm.mine == exp).all(), "%d marked" % int(pm.mine.sum()))

    rep.check("a rock with nothing stored plans to nothing",
              not cavemap.plan(voxels.Rock(), 0, 0, 8, 8).dug.any())
    rep.check("an empty window plans to nothing",
              cavemap.plan(rock, 4, 4, 4, 4).floor.size == 0)
    # a window that is not the chunk: pixel columns follow west and north
    pw = cavemap.plan(rock, 2, 8, 6, 14)
    rep.check("a smaller window shows the same room",
              pw.floor.shape == (6, 4) and pw.dug.all(), str(pw.floor.shape))

    rs = p.resample(8, 8)
    rep.check("resample takes the metre under each pixel's middle",
              rs.floor.shape == (8, 8)
              and np.array_equal(np.isnan(rs.floor),
                                 np.isnan(p.floor[1::2, 1::2]))
              and rs.mine.shape == (8, 8))
    rep.check("resample to the same size is the plan itself",
              p.resample(16, 16) is p)
    up = p.resample(32, 32)
    rep.check("resample up repeats pixels",
              up.floor.shape == (32, 32)
              and np.array_equal(np.isnan(up.floor[::2, ::2]), np.isnan(p.floor)))
