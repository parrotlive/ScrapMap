"""The rock of the underground, voxel by voxel.

The overworld is a height field: one number per point of ground, and nothing
under it. The underground cannot be one. A floor is a block of rock with caves
in it, a cave can sit over another cave, and a tunnel can run under a bridge of
rock -- so the game keeps it as voxels, and so does this.

A voxel is one byte and one cubic metre:

    material << 5 | density

``density`` runs 0 (air) to 31 (solid); the surface is where it crosses the
middle, and the values in between are what make a cave wall a slope rather than
a staircase. ``material`` picks one of the eight rocks of the floor's voxel
material set (Clay, Rock1, ... Bedrock; see :mod:`voxelmats`). Every underground
world starts as nothing but its default voxel -- Bedrock at full density, from
UndergroundWorld.lua -- and everything else is cut into that.

Sixteen voxels to a 16 m chunk, four chunks to a 64 m cell. A tile carries its
voxels cell by cell (the cell header's words 93..96: chunk count, offset,
compressed and uncompressed size of one LZ4 block), and that block is a list
of chunks, each

    int32 x, y, z | 4096 voxels, index (x * 16 + y) * 16 + z

with x and y the chunk inside the tile cell (0..3) and z its layer, which runs
past the floor at both ends. The voxel order inside a chunk was settled by
continuity rather than assumed: assembled any other way, neighbouring chunks
disagree along their shared faces by an average of 1.9 to 15 density steps;
assembled this way, by 0.56.

The floor is then built the way terrain_underground.lua's
GetVoxelTerrainForCell builds it, in the same order:

1. the floor's own tile, copied whole into each cell that names one
   (copyTileCellVoxels);
2. caves -- one cell of a cave tile, some layers tall, dropped to a height --
   and pockets -- a few chunks of one -- copied "only air and masked": a voxel
   of material 0 in a cave tile means "the rock that is already here", so
   only air and the other seven materials are copied, and a part-dense voxel of
   material 0 only ever takes rock away (copyTileCellVoxelsOnlyAirAndMasked);
3. the shapes a few floors cut by hand, and the tunnels the generator dug
   (:mod:`tunnels`);
4. last, whatever the player changed, out of the save (:func:`apply_save`).
"""

import struct

import numpy as np

from . import lz4

CHUNK = 16                    # voxels along a chunk's edge: one per metre
CELL_CHUNKS = 4               # chunks along a cell's edge
CHUNK_VOXELS = CHUNK ** 3
_REC = 12 + CHUNK_VOXELS      # one chunk in a tile: x, y, z, then its voxels

# Where a tile's cell header describes the cell's voxels: four words, the
# number of chunks, the offset of the LZ4 block, its compressed size and its
# size once decompressed -- which is always count * _REC.
_HEADER_WORDS = 97
_VOXEL_WORDS = 93

DENSITY_BITS = 5
FULL = (1 << DENSITY_BITS) - 1          # 31
ISO = FULL / 2.0                        # where the surface is drawn
AIR = 0
_MATERIAL = 0xFF & ~FULL           # the top three bits of a voxel


def voxel(material, density):
    return (int(material) << DENSITY_BITS) | int(density)


def material_of(v):
    return v >> DENSITY_BITS


def density_of(v):
    return v & FULL


# What an underground world is made of before anything is cut into it, from
# UndergroundWorld.lua: defaultVoxelMaterial 7 (Bedrock) at defaultVoxelDensity
# 31. The final boss lobby is the one exception, and the opposite: empty.
BEDROCK = voxel(7, FULL)
DEFAULTS = {"UndergroundWorldFinalBossLobby": voxel(0, 0)}

# The mask a cave or a pocket is copied through: bit.bnot(material0), every
# material but the first.
CAVE_MASK = frozenset(range(1, 8))


# -- reading a tile's voxels ------------------------------------------------


class TileVoxels(object):
    """The voxel chunks of one .tile, decoded a cell at a time when asked for.

    A cell comes back as a dict of (x, y, z) -> chunk, where a chunk is either
    a (16, 16, 16) uint8 array indexed [x, y, z] or, when every voxel in it is
    the same, that one value as an int. Most chunks of a floor are one or the
    other kind of solid rock, and keeping them as a number is what lets a whole
    floor sit in memory.
    """

    def __init__(self, path):
        self.path = path
        with open(path, "rb") as f:
            head = f.read(0x30)
        if len(head) < 0x30 or head[:4] != b"TILE":
            raise ValueError("%s is not a .tile" % path)
        self.cells_x, self.cells_y, self._hoff, self._hsize = \
            struct.unpack_from("<4I", head, 0x20)
        self._index = None
        self._cache = {}

    def _read_index(self):
        n = self.cells_x * self.cells_y
        with open(self.path, "rb") as f:
            f.seek(self._hoff)
            heads = f.read(n * self._hsize)
        out = []
        for c in range(n):
            if (c + 1) * self._hsize > len(heads) or \
                    self._hsize < _HEADER_WORDS * 4:
                out.append((0, 0, 0, 0))
                continue
            out.append(struct.unpack_from(
                "<4I", heads, c * self._hsize + _VOXEL_WORDS * 4))
        self._index = out

    def cell(self, ox, oy):
        """The chunks of tile cell (ox, oy), or {} if it carries none."""
        key = (ox, oy)
        hit = self._cache.get(key)
        if hit is not None:
            return hit
        if self._index is None:
            self._read_index()
        if not (0 <= ox < self.cells_x and 0 <= oy < self.cells_y):
            return {}
        n, off, csize, usize = self._index[oy * self.cells_x + ox]
        out = {}
        if n and usize == n * _REC:
            with open(self.path, "rb") as f:
                f.seek(off)
                blob = f.read(csize)
            raw = lz4.decompress(blob, usize)
            if len(raw) == usize:
                out = _chunks(np.frombuffer(bytes(raw), np.uint8)
                              .reshape(n, _REC))
        self._cache[key] = out
        return out

    def forget(self):
        self._cache = {}


def _chunks(records):
    """(n, 4108) chunk records -> {(x, y, z): array or int}."""
    where = records[:, :12].copy().view("<i4").reshape(-1, 3)
    body = records[:, 12:]
    same = (body == body[:, :1]).all(axis=1)
    out = {}
    for i in range(len(records)):
        key = (int(where[i, 0]), int(where[i, 1]), int(where[i, 2]))
        if same[i]:
            out[key] = int(body[i, 0])
        else:
            out[key] = body[i].reshape(CHUNK, CHUNK, CHUNK)
    return out


_TILES = {}


def tile_voxels(tile):
    """The TileVoxels for a smmap.tiles.Tile, opened once per run."""
    tv = _TILES.get(tile.path)
    if tv is None:
        tv = _TILES[tile.path] = TileVoxels(tile.path)
    return tv


# -- the floor's rock ---------------------------------------------------------


class Rock(object):
    """One floor's voxels: the chunks that are not its default, and that default.

    Keys are world chunks (x, y, z): chunk x covers metres 16x .. 16x + 16, and
    the same for y and z, with the voxel at index i of a chunk standing for the
    metre from 16x + i to 16x + i + 1.
    """

    def __init__(self, default=BEDROCK):
        self.default = int(default)
        self.chunks = {}
        # What the player changed, out of the save: per chunk, which voxels.
        self.mine = {}
        self.changed = 0

    def get(self, key):
        return self.chunks.get(key, self.default)

    def dense(self, key):
        """A chunk as a writable array, whatever it is stored as."""
        v = self.chunks.get(key, self.default)
        if isinstance(v, int):
            return np.full((CHUNK, CHUNK, CHUNK), v, np.uint8)
        return v.copy()

    def put(self, key, value):
        """Store a chunk, as a number if it is all one voxel."""
        if not isinstance(value, int):
            first = int(value.flat[0])
            if (value == first).all():
                value = first
            else:
                value = np.ascontiguousarray(value, dtype=np.uint8)
        if isinstance(value, int) and value == self.default:
            self.chunks.pop(key, None)
        else:
            self.chunks[key] = value

    def at(self, x, y, z):
        """The voxel bytes at integer metres x, y, z (arrays of one shape)."""
        x, y, z = np.broadcast_arrays(*(np.asarray(a, np.int64)
                                         for a in (x, y, z)))
        shape = x.shape
        x, y, z = x.ravel(), y.ravel(), z.ravel()
        out = np.full(x.shape, self.default, np.uint8)
        if not out.size or not self.chunks:
            return out.reshape(shape)
        cx, cy, cz = x // CHUNK, y // CHUNK, z // CHUNK
        # One pass per chunk the points fall in, rather than one per point.
        key = (cx - cx.min()) * 0x100000000 + (cy - cy.min()) * 0x10000             + (cz - cz.min())
        order = np.argsort(key, kind="stable")
        ks = key[order]
        cuts = np.flatnonzero(np.diff(ks)) + 1
        for run in np.split(order, cuts):
            i = run[0]
            v = self.chunks.get((int(cx[i]), int(cy[i]), int(cz[i])))
            if v is None:
                continue
            if isinstance(v, int):
                out[run] = v
            else:
                out[run] = v[x[run] % CHUNK, y[run] % CHUNK, z[run] % CHUNK]
        return out.reshape(shape)

    def air(self):
        """How many voxels of the floor are open, a cubic metre each, or None
        for a floor whose default is air and so has no end to it."""
        if (self.default & FULL) <= ISO:
            return None
        n = 0
        for v in self.chunks.values():
            if isinstance(v, int):
                n += CHUNK ** 3 if (v & FULL) <= ISO else 0
            else:
                n += int(np.count_nonzero((v & FULL) <= ISO))
        return n

    def extent(self):
        """(lo, hi) chunk corners of everything not left at the default."""
        if not self.chunks:
            return None
        k = np.array(list(self.chunks), np.int64)
        return k.min(axis=0), k.max(axis=0) + 1

    # -- the two ways the game copies a tile in ---------------------------

    def copy(self, key, src):
        """copyTileCellVoxels: the tile's voxel replaces what was there."""
        self.put(key, src if isinstance(src, int) else src.copy())

    def carve(self, key, src, mask=CAVE_MASK):
        """copyTileCellVoxelsOnlyAirAndMasked.

        Air is copied, and so is any voxel whose material is in the mask. A
        voxel of any other material is not a voxel of the tile at all but a
        stand-in for the rock it is laid into -- except where it is only part
        dense, which is the tile's way of saying how far the rock reaches at a
        wall, and there it can only take rock away.
        """
        if isinstance(src, int):
            d, m = src & FULL, src >> DENSITY_BITS
            if d == 0 or m in mask:
                self.put(key, src)
                return
            if d == FULL:
                return
        dst = self.dense(key)
        s = np.asarray(src, np.uint8)
        if s.ndim == 0:
            s = np.full(dst.shape, int(s), np.uint8)
        sd = s & FULL
        take = (sd == 0) | _mask_lut(mask)[s >> DENSITY_BITS]
        out = np.where(take, s, dst)
        thin = ~take & (sd < FULL)
        if thin.any():
            dd = out & FULL
            out = np.where(thin, (out & _MATERIAL) | np.minimum(dd, sd), out)
        self.put(key, out.astype(np.uint8))

    def set_material(self, key, where, material, among):
        """Change the material, never the density, of the voxels ``where``
        whose material is one of ``among`` -- setMaterialConvexHull."""
        dst = self.dense(key)
        hit = where & _mask_lut(among)[dst >> DENSITY_BITS]
        if not hit.any():
            return
        dst[hit] = (dst[hit] & FULL) | (int(material) << DENSITY_BITS)
        self.put(key, dst)

    def set_density(self, key, where, density, among, material=None):
        """setDensityConvexHull, and setMaterialAndDensityConvexHull when a
        material is given: what a tunnel does to the rock it passes through."""
        dst = self.dense(key)
        hit = where & _mask_lut(among)[dst >> DENSITY_BITS]
        if not hit.any():
            return
        d = int(round(density * FULL)) if isinstance(density, float) \
            else int(density)
        if material is None:
            dst[hit] = (dst[hit] & _MATERIAL) | d
        else:
            dst[hit] = voxel(material, d)
        self.put(key, dst)


_LUTS = {}


def _mask_lut(mask):
    key = frozenset(mask)
    lut = _LUTS.get(key)
    if lut is None:
        lut = np.zeros(8, bool)
        for m in key:
            lut[m] = True
        _LUTS[key] = lut
    return lut


# -- laying tiles in ----------------------------------------------------------


def _turn(u, v, w, h, step):
    """Where chunk (u, v) of a w x h box lands once the box is turned.

    The same quarter turn the overworld turns a tile by (objects3d._place_xy),
    counted in whole chunks: the box turns about its own middle and its low
    corner stays where it was put.
    """
    if step == 1:
        return h - 1 - v, u
    if step == 2:
        return w - 1 - u, h - 1 - v
    if step == 3:
        return v, w - 1 - u
    return u, v


def _rotate(body, step):
    """A chunk's voxels turned by the same quarter turn as _turn."""
    if isinstance(body, int) or not step:
        return body
    return np.rot90(body, step, axes=(0, 1))


def lay(rock, tile, piece, x0, y0, whole=False):
    """Lay one Piece of underground.Floor into the rock.

    ``whole`` is the floor's own tile, which is copied outright; caves and
    pockets are copied through the cave mask. Either way only the tile's
    layers 0 .. piece.nz - 1 are taken, dropped to the height the save puts
    the piece at.

    That holds for a floor tile too, though such a tile carries more: every
    one the game lays whole -- the hub and its two entrances, the scrapyard,
    both stations -- is a band of sixteen layers of rock (0 to 256 m) with a
    layer of air above and below it, the editor's margin, and the hub has
    scraps of sculpting further out still. Taken whole, those margins would
    stand as two sheets of empty space the size of the floor, sealed off or
    opening into the bottom of the hub's great cavern, and from above the
    floor would be nothing but the top of its own slab.
    """
    tv = tile_voxels(tile)
    cx, cy = piece.sx // CELL_CHUNKS, piece.sy // CELL_CHUNKS
    sx, sy = piece.sx % CELL_CHUNKS, piece.sy % CELL_CHUNKS
    chunks = tv.cell(cx, cy)
    if not chunks:
        return 0
    bx = x0 * CELL_CHUNKS + piece.dx
    by = y0 * CELL_CHUNKS + piece.dy
    done = 0
    for (x, y, z), body in chunks.items():
        u, v = x - sx, y - sy
        if not (0 <= u < piece.sw and 0 <= v < piece.sh):
            continue
        if not (0 <= z < piece.nz):
            continue
        dz = piece.z0 + z
        p, q = _turn(u, v, piece.sw, piece.sh, piece.rot)
        key = (bx + p, by + q, dz)
        src = _rotate(body, piece.rot)
        if whole:
            rock.copy(key, src)
        else:
            rock.carve(key, src)
        done += 1
    return done


def build(floor, tile_index=None, save=None):
    """The rock of one floor, the way the game generates it.

    ``floor`` is an underground.Floor; its pieces already name their tiles.
    With ``save`` (a savefile.SaveFile) the player's own changes go on top.
    """
    from . import tunnels

    rock = Rock(DEFAULTS.get(floor.world.cls, BEDROCK))
    b = floor.grid["bounds"]
    x0, y0 = int(b["xMin"]), int(b["yMin"])
    # Before any tile: the shapes some floors cut by hand. They only ever
    # repaint bedrock, so a tile laid on top of them still wins.
    tunnels.hand_cut(rock, floor)
    for p in floor.pieces:
        if p.kind == "floor":
            lay(rock, p.tile, p, x0, y0, whole=True)
    for kind in ("cave", "pocket"):
        for p in floor.pieces:
            if p.kind == kind:
                lay(rock, p.tile, p, x0, y0)
    tunnels.carve(rock, floor)
    if save is not None:
        rock.changed = apply_save(rock, save, floor.world.id)
    for tv in _TILES.values():
        tv.forget()
    return rock


# -- what the player changed --------------------------------------------------
#
# The save keeps a row in VoxelTerrain for every chunk the player has touched.
# Its data is LZ4, and once decompressed is a 31-byte header and a change list,
# all of it big-endian:
#
#     u8 12 | u16 1 | u32 row id | i32 cell y | i32 cell x
#     u16 world | u16 world | i32 chunk z | i32 chunk y | i32 chunk x
#     u8 kind | u16 n | n bytes of changes
#
# The changes are by octant. One byte of flags says which of the chunk's eight
# 8 x 8 x 8 octants changed; for each of those a 512-bit mask (64 bytes) says
# which of its voxels did; then come the new values of those voxels, in the
# same order. Either way the value is a density and the material stays what
# it was: digging takes rock away, it does not turn it into another rock.
# Kind 5 packs five bits a change, most significant bit first, on the same
# 0 to 31 scale as the tiles. Kind 4 spends a byte a change on a finer scale,
# 0 to 255. It is not a material and a density side by side, which is what a
# byte of a tile is: its top three bits rise in step with the bottom five
# (36, 73, 109, 146, 182 and 219 are most of the values, 0 and 255 aside --
# a dig's eight levels, k x 255 / 7), so the whole byte is one number. A
# kind 5 row with no flags -- a single zero byte -- is a chunk that was
# touched and is back as it was. Every row of the saves this was worked out
# on is exactly as long as that says it should be.
#
# What the framing does not say is which voxel a bit is. It is Morton order:
# the index interleaves the bits of x, y and z, x lowest, so each run of eight
# bits is a 2 x 2 x 2 block, each 64 a 4 x 4 x 4, and the bits of a byte are
# read from the top. The flags count the octants x first, then z, then y.
# That was settled by trying every reading on a save with 455 changed chunks:
# read that way, what the player dug comes out in round lumps (0.95 faces
# between changed and unchanged voxels per changed voxel, against 2.0 for any
# row-by-row order), a lump that crosses into the next chunk carries on there
# (47% of changes at a chunk face are met by one across it, against 29% for
# the next best reading), and 76% of the changes were cut into rock the floor
# was generated with.

_ROW_HEAD = struct.Struct(">BHIiiHHiii")


def save_rows(save, world_id):
    """(chunk key, kind, change bytes) for every changed chunk of one world."""
    if save is None or "VoxelTerrain" not in getattr(save, "_tables", ()):
        return []
    out = []
    for (blob,) in save.con.execute(
            "SELECT data FROM VoxelTerrain WHERE worldId = ? ORDER BY id",
            (world_id,)):
        if not blob:
            continue
        try:
            raw = bytes(lz4.decompress(blob))
        except (ValueError, IndexError):
            continue
        if len(raw) < _ROW_HEAD.size + 3:
            continue
        h = _ROW_HEAD.unpack_from(raw, 0)
        kind = raw[_ROW_HEAD.size]
        n = struct.unpack_from(">H", raw, _ROW_HEAD.size + 1)[0]
        body = raw[_ROW_HEAD.size + 3:_ROW_HEAD.size + 3 + n]
        out.append(((h[9], h[8], h[7]), kind, body))
    return out


def _morton(order, levels):
    """Index -> (x, y, z) for a Morton curve whose index takes one bit of each
    axis in turn, ``order[0]`` lowest."""
    i = np.arange(8 ** levels)
    out = {a: np.zeros_like(i) for a in "xyz"}
    for k in range(levels):
        for j, a in enumerate(order):
            out[a] |= ((i >> (3 * k + j)) & 1) << k
    return np.stack([out["x"], out["y"], out["z"]], axis=1)


_OCTANTS = _morton("xzy", 1) * 8          # (8, 3): where each octant starts
_IN_OCTANT = _morton("xyz", 3)            # (512, 3): voxel of each mask bit


def decode_changes(kind, body):
    """One row's change list -> (positions (k, 3) in the chunk, values).

    The values are densities, 0 to 31 for kind 5 and 0 to 255 for kind 4.
    A row cut short gives as many changes as it has values for.
    """
    if not body:
        return np.zeros((0, 3), np.int64), np.zeros(0, np.uint8)
    flags = body[0]
    at = 1
    pos = []
    for o in range(8):
        if not flags >> o & 1:
            continue
        bits = np.unpackbits(np.frombuffer(body[at:at + 64], np.uint8))
        at += 64
        pos.append(_OCTANTS[o] + _IN_OCTANT[np.nonzero(bits)[0]])
    pos = np.concatenate(pos) if pos else np.zeros((0, 3), np.int64)
    rest = np.frombuffer(body[at:], np.uint8)
    if kind == 5:
        total = min(len(pos), len(rest) * 8 // 5)
        bits = np.unpackbits(rest)[:total * 5].reshape(-1, 5)
        vals = bits.dot(1 << np.arange(4, -1, -1)).astype(np.uint8)
    else:
        total = min(len(pos), len(rest))
        vals = rest[:total].copy()
    return pos[:total], vals


def density_of_byte(vals):
    """A kind 4 change, 0 to 255, on the tiles' scale of 0 to 31."""
    v = np.asarray(vals, np.float32) * (FULL / 255.0)
    return np.round(v).astype(np.uint8)


def apply_save(rock, save, world_id):
    """Put the player's changes to one world into its rock. Returns how many
    voxels the player changed: the save rewrites more than that."""
    changed = 0
    for key, kind, body in save_rows(save, world_id):
        if kind not in (4, 5):
            continue
        pos, vals = decode_changes(kind, body)
        if not len(vals):
            continue
        dst = rock.dense(key)
        x, y, z = pos[:, 0], pos[:, 1], pos[:, 2]
        dens = (vals & FULL) if kind == 5 else density_of_byte(vals)
        # A save writes the voxels round a change as well as the change; the
        # ones it writes back as they were are not the player's doing.
        moved = (dst[x, y, z] & FULL) != dens
        dst[x, y, z] = (dst[x, y, z] & _MATERIAL) | dens
        rock.put(key, dst)
        if not moved.any():
            continue
        mask = rock.mine.get(key)
        if mask is None:
            mask = rock.mine[key] = np.zeros((CHUNK, CHUNK, CHUNK), bool)
        mask[x[moved], y[moved], z[moved]] = True
        changed += int(moved.sum())
    return changed
