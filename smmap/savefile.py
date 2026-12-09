"""Read what we need out of a Scrap Mechanic survival save (.db).

A save is a SQLite database whose BLOB columns share one envelope:

    uid[16] | keyLen[u16 BE] | key | worldId[u16 BE] | flags[u8]
           | compressedSize[u32 BE] | LZ4 block

The overworld cell grid is a 'LUA' value blob stored in ScriptData -- it is what
sm.terrainData.save() writes, and it holds the tile UUID, rotation, tile offset,
elevation and flags of every cell in the world.

A save holds more than one world. Every world the player has been to -- the
overworld, each warehouse, each floor of the underground -- gets its own id, its
own rows in every table, and its own cell grid, because they are all written by
the same sm.terrainData.save(). Which world is which is not guessed: GenericData
carries a descriptor per world naming the script that generates it and the JSON
it was created with, so the overworld says so and an underground floor says
which floor it is.
"""

import json
import os
import shutil
import sqlite3
import struct

from . import lz4
from . import place
from . import smlua

CELL_SIZE = 64.0          # metres per cell
CHUNK_SIZE = 16.0         # metres per chunk; four of them to a cell
CHUNKS_PER_CELL = int(CELL_SIZE // CHUNK_SIZE)

# Script data that belongs to the game rather than to any one world is filed
# under a world id of its own, which is what sm.storage's global channels are.
GLOBAL_WORLD = 65534


def _parse_envelope(blob):
    if len(blob) < 25:
        return None
    klen = struct.unpack_from(">H", blob, 16)[0]
    o = 18 + klen
    if o + 7 > len(blob):
        return None
    world_id, flags = struct.unpack_from(">HB", blob, o)
    csize = struct.unpack_from(">I", blob, o + 3)[0]
    o += 7
    if csize > len(blob) - o:
        return None
    return {
        "uid": blob[0:16],
        "key": blob[18:18 + klen],
        "worldId": world_id,
        "flags": flags,
        "payload": blob[o:o + csize],
    }


envelope = _parse_envelope     # the same thing, under a name callers may use


def build_envelope(uid, key, world_id, flags, payload):
    """The five envelope fields and an LZ4 block back into a stored blob.

    Nothing here is derived from the payload except its length, so a blob read
    with :func:`envelope` and rebuilt with this function is byte-identical: uid,
    key, worldId and flags all travel verbatim. That matters because flags is
    not something we can compute -- it is constant per (uid, key) across every
    row of 20 saves, so it belongs to whichever script wrote the row, and the
    only safe thing to do with it is put back what was there.
    """
    if len(uid) != 16:
        raise ValueError("uid must be 16 bytes, got %d" % len(uid))
    if len(key) > 0xFFFF:
        raise ValueError("key too long")
    return b"".join((
        bytes(uid),
        struct.pack(">H", len(key)),
        bytes(key),
        struct.pack(">HBI", world_id, flags, len(payload)),
        bytes(payload),
    ))


def pack_blob(raw, uid, key, world_id, flags, store=False):
    """Raw bytes -> LZ4 -> envelope, ready to go back into a BLOB column.

    ``store`` picks the literal-only encoder, which produces a valid block that
    compresses nothing. Both are accepted by a decompressor that works from the
    compressed size, which is all the envelope records.
    """
    payload = lz4.compress_store(raw) if store else lz4.compress(raw)
    return build_envelope(uid, key, world_id, flags, payload)


def repack_blob(blob, raw, store=False):
    """Replace the contents of an existing blob, keeping its envelope.

    This is the safe way to edit a row: everything the game filed the row under
    stays exactly as it was, and only the bytes inside change.
    """
    env = _parse_envelope(blob)
    if env is None:
        raise ValueError("not an enveloped blob")
    return pack_blob(raw, env["uid"], env["key"], env["worldId"],
                     env["flags"], store)


def unpack_blob(blob):
    """Envelope + LZ4 -> raw bytes, or None if this blob is not one of ours."""
    env = _parse_envelope(blob)
    if env is None:
        return None
    try:
        return lz4.decompress(env["payload"])
    except Exception:
        return None


def _strings(raw, n=3):
    """The length-prefixed strings out of a world descriptor.

    The descriptor is one 32-bit word, then n strings each written as a
    big-endian 16-bit length and that many bytes. The last of them is JSON with
    a newline on the end, which json.loads does not mind.
    """
    out = []
    o = 4
    for _ in range(n):
        if o + 2 > len(raw):
            return None
        ln = struct.unpack_from(">H", raw, o)[0]
        o += 2
        if o + ln > len(raw):
            return None
        out.append(raw[o:o + ln].decode("utf-8", "replace"))
        o += ln
    return out


class World(object):
    """One world inside a save: what generates it and what it was created with."""

    __slots__ = ("id", "script", "cls", "data")

    def __init__(self, world_id, script, cls, data):
        self.id = world_id
        self.script = script
        self.cls = cls
        self.data = data

    @property
    def script_name(self):
        return os.path.splitext(os.path.basename(
            self.script.replace("/", os.sep)))[0]

    def __repr__(self):
        return "<World %d %s %r>" % (self.id, self.cls, self.data)


class SaveFile(object):
    def __init__(self, path):
        self.path = path
        self.name = os.path.splitext(os.path.basename(path))[0]
        # Open read-only and immutable so an open game session cannot block us
        # and we can never write to the player's save.
        uri = "file:%s?mode=ro&immutable=1" % path.replace("?", "%3f").replace("#", "%23")
        self.con = sqlite3.connect(uri, uri=True)
        self._tables = {r[0] for r in self.con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}

    def close(self):
        try:
            self.con.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()

    # -- metadata ---------------------------------------------------------

    def game_info(self):
        if "Game" not in self._tables:
            return {}
        cols = [r[1] for r in self.con.execute("PRAGMA table_info(Game)")]
        row = self.con.execute("SELECT * FROM Game").fetchone()
        return dict(zip(cols, row)) if row else {}

    # -- the worlds in the save -------------------------------------------

    _worlds = None

    def worlds(self):
        """world id -> World, for every world this save has ever created.

        Read from the descriptor GenericData keeps beside each world rather than
        from any convention about which id means what: a save numbers its worlds
        in the order the player happened to open them.
        """
        if self._worlds is not None:
            return self._worlds
        out = {}
        if "GenericData" in self._tables:
            for wid, blob in self.con.execute(
                    "SELECT worldId, data FROM GenericData "
                    "WHERE data IS NOT NULL"):
                raw = unpack_blob(blob)
                if not raw or len(raw) < 8:
                    continue
                parts = _strings(raw)
                if not parts or not parts[0].lower().endswith(".lua"):
                    continue
                try:
                    data = json.loads(parts[2])
                except ValueError:
                    data = None
                out[wid] = World(wid, parts[0], parts[1],
                                 data if isinstance(data, dict) else {})
        self._worlds = out
        return out

    def overworld_id(self):
        """The id of the world the save itself calls the overworld, or None."""
        for wid, w in sorted(self.worlds().items()):
            if w.script_name.lower() == "overworld":
                return wid
        return None

    # -- cell grids --------------------------------------------------------

    def _scan_grids(self, world_id=None):
        """The first blob that decodes to a cell grid, biggest first.

        A grid is only recognised by decoding it and finding the keys
        sm.terrainData.save writes, so the search stops at the first hit rather
        than decoding every blob in a save that may hold tens of thousands.
        """
        where = "" if world_id is None else " WHERE worldId = %d" % world_id
        for table in ("ScriptData", "GenericData"):
            if table not in self._tables:
                continue
            rows = self.con.execute(
                "SELECT data FROM %s%s ORDER BY length(data) DESC"
                % (table, where))
            for (blob,) in rows:
                if blob is None or len(blob) < 512:
                    continue
                raw = unpack_blob(blob)
                if not raw or raw[:3] != smlua.MAGIC:
                    continue
                try:
                    val = smlua.loads(raw)
                except Exception:
                    continue
                if isinstance(val, dict) and "uid" in val and "bounds" in val:
                    return val
        return None

    _cell_cache = False

    def cell_data(self):
        """The decoded g_cellData table, or None if this save has no overworld."""
        if self._cell_cache is not False:
            return self._cell_cache
        wid = self.overworld_id()
        val = None if wid is None else self._scan_grids(wid)
        # A save from before the descriptors existed, or one whose overworld was
        # never written: fall back to the biggest grid in the file, which is what
        # the overworld's has always been.
        self._cell_cache = val if val is not None else self._scan_grids()
        return self._cell_cache

    _grid_cache = None

    def terrain_data(self, world_id):
        """The decoded g_cellData for one world, or None."""
        if self._grid_cache is None:
            self._grid_cache = {}
        if world_id not in self._grid_cache:
            self._grid_cache[world_id] = self._scan_grids(world_id)
        return self._grid_cache[world_id]

    # -- what is standing in the world -------------------------------------

    def rigid_bodies(self, world_id):
        """(id, blob) for every rigid body in one world."""
        if "RigidBody" not in self._tables:
            return []
        return self.con.execute(
            "SELECT id, data FROM RigidBody WHERE worldId = ? "
            "AND data IS NOT NULL", (world_id,)).fetchall()

    def child_shapes(self, world_id):
        """(bodyId, blob) for every block and part of that world's bodies.

        Joined against the bodies rather than filtered on its own: a child shape
        row says which body it belongs to and nothing about which world that is.
        """
        if "ChildShape" not in self._tables:
            return []
        return self.con.execute(
            "SELECT c.bodyId, c.data FROM ChildShape c "
            "JOIN RigidBody b ON b.id = c.bodyId "
            "WHERE b.worldId = ? AND c.data IS NOT NULL", (world_id,)).fetchall()

    def joint_bodies(self):
        """(bodyA, bodyB) for every joint, as the bodies it holds together."""
        if "Joint" not in self._tables or "ChildShape" not in self._tables:
            return []
        return self.con.execute(
            "SELECT a.bodyId, b.bodyId FROM Joint j "
            "JOIN ChildShape a ON a.id = j.childShapeIdA "
            "JOIN ChildShape b ON b.id = j.childShapeIdB").fetchall()

    # -- script storage -----------------------------------------------------

    def storage(self, world_id, channels=None):
        """channel -> the values saved on it, for one world of the save.

        This is what sm.storage writes: the game's own managers keep their state
        on numbered channels, and survival_constants.lua is where the numbers
        are named. A channel key is itself a serialised value rather than a
        string, so which channel a row belongs to is read by decoding its key.
        """
        out = {}
        if "ScriptData" not in self._tables:
            return out
        for key, blob in self.con.execute(
                "SELECT key, data FROM ScriptData "
                "WHERE worldId = ? AND data IS NOT NULL", (world_id,)):
            key = bytes(key)
            if key[:3] != smlua.MAGIC:
                continue
            try:
                channel = smlua.loads(key)
            except Exception:
                continue
            if not isinstance(channel, int) or (
                    channels is not None and channel not in channels):
                continue
            raw = unpack_blob(blob)
            if not raw:
                continue
            try:
                out.setdefault(channel, []).append(smlua.loads(raw))
            except Exception:
                continue
        return out


# -- editing a save ---------------------------------------------------------

# The sidecars SQLite may have left beside a save. A save the game has closed
# cleanly has none of them, and then the copy this class works on is byte for
# byte the file the player has; a save caught mid-write has a -wal, and copying
# it along keeps the copy consistent instead of a few seconds stale.
_SIDECARS = ("-wal", "-shm", "-journal")


class SaveEditor(object):
    """A save opened for writing -- on a copy, never on the player's own file.

    A save is the only record of a world someone has played, and the game keeps
    it open while it runs, so this makes a copy first and edits that. The copy
    is where the edited world lives; the original is never opened for writing
    unless ``in_place`` says so in as many words, which is a thing to ask a
    person about rather than to decide for them.

    Copy the file with the game running and you may catch a save mid-write, so
    the game should be closed, or at least out of that world, before an edit.

    Used as a context manager it commits on the way out and rolls back if
    anything raised, so a failed edit leaves the copy as it found it.
    """

    def __init__(self, path, out=None, in_place=False):
        if in_place:
            if out is not None and os.path.abspath(out) != os.path.abspath(path):
                raise ValueError("in_place edits %r; do not also name an out" % path)
            self.path = path
        else:
            if not out:
                raise ValueError(
                    "name the file to write, or pass in_place=True to edit "
                    "the save itself")
            if os.path.abspath(out) == os.path.abspath(path):
                raise ValueError("out is the save itself; pass in_place=True "
                                 "if that is what you mean")
            d = os.path.dirname(os.path.abspath(out))
            if d and not os.path.isdir(d):
                os.makedirs(d)
            shutil.copyfile(path, out)
            for tail in _SIDECARS:
                if os.path.exists(path + tail):
                    shutil.copyfile(path + tail, out + tail)
            self.path = out
        self.source = path
        uri = "file:%s?mode=rw" % self.path.replace("?", "%3f").replace("#", "%23")
        self.con = sqlite3.connect(uri, uri=True)
        self._tables = {r[0] for r in self.con.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        self.written = 0

    # -- the bodies in it --------------------------------------------------

    def records(self, world_id=None, ids=None):
        """id -> :class:`smmap.place.Record` for the bodies you name.

        With neither argument, every body in the save; with ``world_id``, one
        world of it; with ``ids``, exactly those bodies, which is what moving
        one creation wants.
        """
        if "RigidBody" not in self._tables:
            return {}
        sql = "SELECT id, data FROM RigidBody WHERE data IS NOT NULL"
        args = []
        if world_id is not None:
            sql += " AND worldId = ?"
            args.append(world_id)
        if ids is not None:
            ids = list(ids)
            if not ids:
                return {}
            sql += " AND id IN (%s)" % ",".join("?" * len(ids))
            args.extend(ids)
        out = {}
        for body_id, blob in self.con.execute(sql, args):
            try:
                out[body_id] = place.Record(blob)
            except ValueError:
                continue
        return out

    def write(self, record):
        """Put a record back, and move its r-tree row with it.

        The two have to agree: the record is what the body is, and the r-tree
        is how the game finds it. A body written to one and not the other is a
        body that either loads in the wrong place or never loads at all.
        """
        if not record.dirty:
            return False
        if not all(v == v and abs(v) != float("inf") for v in record.box):
            raise ValueError("body %d has a footprint that is not a number; "
                             "writing it would poison the r-tree" % record.id)
        self.con.execute("UPDATE RigidBody SET data = ? WHERE id = ?",
                         (sqlite3.Binary(record.pack()), record.id))
        minx, maxx, miny, maxy = record.box
        if "RigidBodyBounds" in self._tables:
            cur = self.con.execute(
                "UPDATE RigidBodyBounds SET minX = ?, maxX = ?, minY = ?, "
                "maxY = ? WHERE id = ?", (minx, maxx, miny, maxy, record.id))
            if not cur.rowcount:
                self.con.execute(
                    "INSERT INTO RigidBodyBounds (id, minX, maxX, minY, maxY) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (record.id, minx, maxx, miny, maxy))
        self.written += 1
        return True

    def write_all(self, records):
        """Write every record that has something to write. Returns how many."""
        return sum(1 for r in records if self.write(r))

    def shape_ids(self, body_ids):
        """Every child shape id belonging to those bodies.

        What a storage record points at is a child shape, not a body, so this
        is what turns "these bodies are moving" into "these records move with
        them".
        """
        ids = list(body_ids)
        if not ids or "ChildShape" not in self._tables:
            return set()
        out = set()
        for lo in range(0, len(ids), 500):        # SQLite has a variable limit
            part = ids[lo:lo + 500]
            out.update(r[0] for r in self.con.execute(
                "SELECT id FROM ChildShape WHERE bodyId IN (%s)"
                % ",".join("?" * len(part)), part))
        return out

    # -- script storage ----------------------------------------------------

    def script_values(self, world_id=None, channels=None):
        """(uid, key, channel, value) for the storage rows you name.

        Decoded losslessly, because these are read in order to be written
        again: every value carries the tag and the width it was written with,
        so a row that comes back out unedited comes back out byte for byte.
        """
        out = []
        if "ScriptData" not in self._tables:
            return out
        sql = "SELECT uid, key, data FROM ScriptData WHERE data IS NOT NULL"
        args = []
        if world_id is not None:
            sql += " AND worldId = ?"
            args.append(world_id)
        for uid, key, blob in self.con.execute(sql, args):
            key = bytes(key)
            if key[:3] != smlua.MAGIC:
                continue
            try:
                channel = smlua.loads(key)
            except Exception:
                continue
            if not isinstance(channel, int) or (
                    channels is not None and channel not in channels):
                continue
            raw = unpack_blob(blob)
            if not raw:
                continue
            try:
                out.append((bytes(uid), key, int(channel),
                            smlua.loads(raw, lossless=True)))
            except Exception:
                continue
        return out

    def write_script(self, uid, key, value):
        """Put a storage value back, inside the envelope the row already has.

        The envelope is the row's identity to the game -- its uid, its key, the
        world it belongs to and flags that are not ours to compute -- so it is
        kept and only what is inside it changes.
        """
        row = self.con.execute(
            "SELECT data FROM ScriptData WHERE uid = ? AND key = ?",
            (sqlite3.Binary(uid), sqlite3.Binary(key))).fetchone()
        if not row or row[0] is None:
            raise ValueError("no script row under that uid and key")
        blob = repack_blob(bytes(row[0]), smlua.dumps(value))
        self.con.execute(
            "UPDATE ScriptData SET data = ? WHERE uid = ? AND key = ?",
            (sqlite3.Binary(blob), sqlite3.Binary(uid), sqlite3.Binary(key)))
        self.written += 1
        return True

    # -- housekeeping ------------------------------------------------------

    def commit(self):
        self.con.commit()

    def rollback(self):
        self.con.rollback()

    def close(self):
        try:
            self.con.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            self.commit()
        else:
            self.rollback()
        self.close()
        return False
