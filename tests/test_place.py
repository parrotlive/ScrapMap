"""The body record: taken apart, put back, slid and turned.

Every check here runs over every RigidBody row on this machine. The counts are
the point: a codec that round-trips one row proves nothing, and one that
round-trips all of them proves that an edited save differs only where the edit
is.
"""

import math
import os
import shutil
import sqlite3
import struct
import tempfile

from smmap import creations, place, savefile, smlua

# The three fields a placement writes, and the speed it clears. Nothing else in
# a row may move.
PLACEMENT = (set(range(9, 25)) | set(range(27, 43)) | set(range(43, 55))
             | set(range(55, 79)))


def _rows(saves):
    for s in saves:
        con = sqlite3.connect("file:%s?mode=ro&immutable=1" % s.path, uri=True)
        try:
            got = con.execute("SELECT id, worldId, data FROM RigidBody "
                              "WHERE data IS NOT NULL").fetchall()
        except sqlite3.Error:
            con.close()
            continue
        yield s, [(i, w, bytes(d)) for i, w, d in got]
        con.close()


def _alike(a, b):
    """Equal, counting NaN as equal to NaN: a body the physics lost is written
    as NaN in every float it has, and NaN is not equal to itself."""
    return all(x == y or (x != y and x != x and y != y) for x, y in zip(a, b))


def codec(rep, saves):
    rep.group("the record codec")
    n = same = fields = 0
    wrong = []
    for s, rows in _rows(saves):
        for i, w, raw in rows:
            n += 1
            r = place.Record(raw)
            if r.pack() == raw:
                same += 1
            elif len(wrong) < 5:
                wrong.append((s.name, i))
            maxy, miny, maxx, minx = struct.unpack_from(">4f", raw, 9)
            q = struct.unpack_from(">4f", raw, 27)
            fields += (r.id == i and r.world == w and r.kind == raw[1]
                       and r.version == raw[2]
                       and _alike(r.box, (minx, maxx, miny, maxy))
                       and _alike(r.pos, struct.unpack_from(">3f", raw, 43))
                       and _alike(r.quat, q if raw[1] == place.MOVING else q[::-1]))
    if not n:
        rep.skip("every row re-encodes byte for byte", "no bodies found")
        return
    rep.check("every row re-encodes byte for byte", same == n, "%d/%d" % (same, n))
    rep.check("every row parses to the fields the bytes hold",
              fields == n, "%d/%d" % (fields, n))
    if wrong:
        rep.note("first failures: %s" % (wrong,))


def storage_codec(rep, saves):
    """The other half of an edit: the script storage a mark lives in.

    A body record is patched field by field, but a storage row is decoded to
    Lua values, changed, and written back whole -- through the value codec, the
    LZ4 encoder and the envelope. So the row that comes back has to be the row
    that went in, byte for byte, whenever nothing was changed.
    """
    rep.group("the script storage codec")
    n = same = 0
    bad = []
    for s in saves:
        con = sqlite3.connect("file:%s?mode=ro&immutable=1" % s.path, uri=True)
        for table in ("ScriptData", "GenericData"):
            try:
                rows = con.execute("SELECT data FROM %s WHERE data IS NOT NULL"
                                   % table).fetchall()
            except sqlite3.Error:
                continue
            for (blob,) in rows:
                blob = bytes(blob)
                raw = savefile.unpack_blob(blob)
                if not raw or raw[:3] != smlua.MAGIC:
                    continue
                n += 1
                try:
                    out = smlua.dumps(smlua.loads(raw, lossless=True))
                    same += savefile.repack_blob(blob, out) == blob
                except Exception as e:                       # noqa: BLE001
                    if len(bad) < 4:
                        bad.append((s.name, repr(e)[:60]))
        con.close()
    if not n:
        rep.skip("every stored value re-encodes to the same blob", "none found")
        return
    rep.check("every stored value re-encodes to the same blob", same == n,
              "%d/%d" % (same, n))
    if bad:
        rep.note("failures: %s" % (bad,))


def slide(rep, saves):
    rep.group("sliding a body")
    dx, dy, dz = 137.25, -12.5, 4.0
    n = landed = boxed = clean = 0
    for _s, rows in _rows(saves):
        for _i, _w, raw in rows:
            r = place.Record(raw)
            if not all(math.isfinite(v) for v in r.pos + r.box):
                continue                      # the body the physics lost
            n += 1
            was_pos, was_box = r.pos, r.box
            r.move(dx, dy, dz)
            landed += r.pos == tuple(place._f32(a + b) for a, b in
                                     zip(was_pos, (dx, dy, dz)))
            ax, ay = r.pos[0] - was_pos[0], r.pos[1] - was_pos[1]
            boxed += r.box == (place._f32(was_box[0] + ax),
                               place._f32(was_box[1] + ax),
                               place._f32(was_box[2] + ay),
                               place._f32(was_box[3] + ay))
            out = r.pack()
            clean += {o for o in range(len(raw)) if raw[o] != out[o]} <= PLACEMENT
    if not n:
        rep.skip("a slide lands on the float32 nearest the target", "no bodies")
        return
    rep.check("a slide lands on the float32 nearest the target",
              landed == n, "%d/%d" % (landed, n))
    rep.check("the footprint follows the distance applied", boxed == n,
              "%d/%d" % (boxed, n))
    rep.check("no byte outside the placement fields moves", clean == n,
              "%d/%d" % (clean, n))

    # A step a float32 holds exactly has to come out exact, or "put it here"
    # is not what the tool does.
    buf = bytearray(b"\x00\x01\x01" + b"\x00" * 57)
    struct.pack_into(">3f", buf, 43, 100.0, -200.0, 12.5)
    struct.pack_into(">4f", buf, 9, -199.0, -200.0, 101.0, 100.0)
    r = place.Record(bytes(buf)).move(0.25, -0.75, 1.0)
    rep.check("a quarter-metre step is exact",
              r.pos == (100.25, -200.75, 13.5), str(r.pos))
    rep.check("and the footprint takes the same step",
              r.box == (100.25, 101.25, -200.75, -199.75), str(r.box))


def spin(rep, saves):
    rep.group("turning a body")
    q90 = place.about_z(90.0)
    n = pos = box = rot = 0
    for _s, rows in _rows(saves):
        for _i, _w, raw in rows:
            r = place.Record(raw)
            if not all(math.isfinite(v) for v in r.pos + r.box + r.quat):
                continue
            n += 1
            p0, b0, q0 = r.pos, r.box, r.quat
            middle = place.centre([r])
            pivot = (middle[0], middle[1], r.pos[2])
            for _ in range(4):
                r.turn(q90, pivot)
            tol = 1e-3 + 1e-6 * max(abs(v) for v in p0)
            pos += all(abs(a - b) <= tol for a, b in zip(r.pos, p0))
            box += all(abs(a - b) <= tol for a, b in zip(r.box, b0))
            # q and -q are the same rotation
            rot += abs(abs(sum(a * b for a, b in zip(r.quat, q0))) - 1.0) < 1e-4
    if not n:
        rep.skip("four quarter turns come back to the start", "no bodies")
        return
    rep.check("four quarter turns return the position", pos == n, "%d/%d" % (pos, n))
    rep.check("four quarter turns return the footprint", box == n, "%d/%d" % (box, n))
    rep.check("four quarter turns return the rotation", rot == n, "%d/%d" % (rot, n))

    buf = bytearray(b"\x00\x02\x01" + b"\x00" * 77)
    struct.pack_into(">3f", buf, 43, 10.0, 20.0, 0.0)
    struct.pack_into(">4f", buf, 9, 21.0, 20.0, 12.0, 10.0)   # maxY miny maxX minX
    struct.pack_into(">4f", buf, 27, 0.0, 0.0, 0.0, 1.0)
    r = place.Record(bytes(buf)).turn(place.about_z(90.0), (10.0, 20.0, 0.0))
    rep.check("a quarter turn about the origin is exact",
              r.box == (9.0, 10.0, 20.0, 22.0), str(r.box))

    # A turn that tips a body changes a footprint the record cannot work out.
    r = place.Record(bytes(buf))
    try:
        r.turn(place.about((1, 0, 0), 90), (10.0, 20.0, 0.0))
        rep.check("a turn that tips without geometry is refused", False, "allowed")
    except ValueError:
        rep.check("a turn that tips without geometry is refused", True)


def edit(rep, saves, game):
    """One creation moved in a real save, and the file checked afterwards."""
    rep.group("editing a save on disk")
    src = max(saves, key=lambda s: os.path.getsize(s.path))
    cat = creations.Catalogue(game) if game else None
    sf = savefile.SaveFile(src.path)
    world = sf.overworld_id()
    builds = creations.read(sf, world, cat) if world is not None else []
    sf.close()
    if not builds:
        rep.skip("a creation moves and reads back where it was put",
                 "no creations in %s" % src.name)
        return
    made = max(builds, key=lambda c: len(c.bodies))
    ids = [b.id for b in made.bodies]
    ref = (made.cx, made.cy, made.z0)
    target = (made.cx + 250.0, made.cy - 175.0, made.z0 + 3.0)
    rep.note("%s: %r, %d bodies, %d blocks"
             % (src.name, made.what, len(ids), made.blocks))

    tmp = tempfile.mkdtemp(prefix="smmap-test-")
    out = os.path.join(tmp, "edited.db")
    try:
        with savefile.SaveEditor(src.path, out) as ed:
            recs = ed.records(ids=ids)
            place.put(list(recs.values()), target[0], target[1], target[2], ref)
            wrote = ed.write_all(recs.values())
        rep.check("every body of the creation was written", wrote == len(ids),
                  "%d/%d" % (wrote, len(ids)))

        sf = savefile.SaveFile(out)
        after = next(c for c in creations.read(sf, world, cat)
                     if any(b.id == ids[0] for b in c.bodies))
        sf.close()
        off = (after.cx - target[0], after.cy - target[1], after.z0 - target[2])
        rep.check("it reads back where it was put",
                  max(abs(v) for v in off) < 1e-3,
                  "off by (%.5f, %.5f, %.5f) m" % off)
        rep.check("it is still one creation of the same size",
                  len(after.bodies) == len(ids) and after.blocks == made.blocks,
                  "%d bodies, %d blocks" % (len(after.bodies), after.blocks))
        rep.check("it kept its shape",
                  abs((after.x1 - after.x0) - (made.x1 - made.x0)) < 1e-3
                  and abs((after.y1 - after.y0) - (made.y1 - made.y0)) < 1e-3,
                  "%.3f x %.3f" % (after.x1 - after.x0, after.y1 - after.y0))
        _compare(rep, src.path, out, ids)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _compare(rep, before, after, ids):
    """What actually changed in the file, table by table."""
    a = sqlite3.connect("file:%s?mode=ro&immutable=1" % before, uri=True)
    b = sqlite3.connect("file:%s?mode=ro&immutable=1" % after, uri=True)
    try:
        da = {i: bytes(d) for i, d in a.execute(
            "SELECT id, data FROM RigidBody WHERE data IS NOT NULL")}
        db = {i: bytes(d) for i, d in b.execute(
            "SELECT id, data FROM RigidBody WHERE data IS NOT NULL")}
        moved = sorted(k for k in da if da[k] != db.get(k))
        rep.check("only the creation's own rows changed in RigidBody",
                  moved == sorted(ids), "%d rows" % len(moved))
        stray = set()
        for i in moved:
            stray |= {o for o in range(len(da[i]))
                      if da[i][o] != db[i][o]} - PLACEMENT
        rep.check("and in those rows only the placement fields",
                  not stray, str(sorted(stray)))

        rt = {r[0]: r[1:] for r in b.execute(
            "SELECT id, minX, maxX, minY, maxY FROM RigidBodyBounds")}
        agree = total = 0
        for i, d in db.items():
            e = rt.get(i)
            if e is None or any(v is None for v in e):
                continue                      # a body written as NaN has none
            maxy, miny, maxx, minx = struct.unpack_from(">4f", d, 9)
            total += 1
            agree += (minx, maxx, miny, maxy) == tuple(e)
        rep.check("the r-tree agrees with every record in the file",
                  agree == total, "%d/%d" % (agree, total))
        rb = {r[0]: r[1:] for r in a.execute(
            "SELECT id, minX, maxX, minY, maxY FROM RigidBodyBounds")}
        rep.check("only the creation's own rows changed in the r-tree",
                  sorted(k for k in rb if rb[k] != rt.get(k)) == sorted(ids))

        tables = [r[0] for r in a.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'")]
        changed = [t for t in tables if not t.startswith("RigidBody")
                   and a.execute("SELECT * FROM %s" % t).fetchall()
                   != b.execute("SELECT * FROM %s" % t).fetchall()]
        rep.check("no other table in the save changed", not changed, str(changed))
        rep.check("the edited save is a sound database",
                  b.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
    finally:
        a.close()
        b.close()


def run(rep, saves, game, quick=False):
    use = saves[:1] if quick else saves
    codec(rep, use)
    storage_codec(rep, use)
    slide(rep, use)
    spin(rep, use)
    edit(rep, saves, game)
