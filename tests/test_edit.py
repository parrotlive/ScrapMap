"""The command line, run as a person runs it, and the save read back after.

These go through ``smmap.edit.main`` rather than around it, so what is checked
is what someone actually gets when they type the command: the file it writes,
where the creation is in it, and the things it refuses to do.
"""

import contextlib
import io
import os
import shutil
import sqlite3
import struct
import tempfile

import numpy as np

from smmap import creations, edit, ground, savefile, tiles


def _run(*args):
    """The tool, with its output caught. Returns (exit code, what it said)."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            code = edit.main(list(args))
        except SystemExit as e:                 # argparse on a bad flag
            code = e.code if isinstance(e.code, int) else 2
    return code, out.getvalue()


def _read(path, world, cat, body_id):
    """The creation holding ``body_id``, and every corner of it."""
    sf = savefile.SaveFile(path)
    try:
        made = next(c for c in creations.read(sf, world, cat)
                    if any(b.id == body_id for b in c.bodies))
        pts = np.concatenate([b.corners().reshape(-1, 3) for b in made.bodies])
    finally:
        sf.close()
    return made, pts


def run(rep, saves, game, quick=False):
    cat = creations.Catalogue(game) if game else None
    src = None
    for s in sorted(saves, key=lambda s: -s.size):
        sf = savefile.SaveFile(s.path)
        world = sf.overworld_id()
        builds = creations.read(sf, world, cat) if world is not None else []
        sf.close()
        # something with more than one body, so the check that a creation
        # travels whole has something to say
        pick = [n for n, c in enumerate(builds, 1) if len(c.bodies) > 1]
        if pick:
            src, chosen, made = s, pick[0], builds[pick[0] - 1]
            break
    if src is None:
        rep.group("the command line")
        rep.skip("a creation moves and reads back where it was put",
                 "no jointed creation in any save")
        return

    ids = sorted(b.id for b in made.bodies)
    tmp = tempfile.mkdtemp(prefix="smmap-test-")
    out = os.path.join(tmp, "edited.db")
    args = [src.path, "--move", str(chosen), "-o", out, "--force"]
    if game:
        args += ["--game", game]
    try:
        rep.group("the command line")
        rep.note("%s: %r, %d bodies, %d blocks"
                 % (src.name, made.what, len(ids), made.blocks))

        code, said = _run(src.path, "--list")
        rep.check("--list lists what is standing in the world",
                  code == 0 and "blocks" in said)

        # -- a turn and a move together ---------------------------------
        target = (made.cx - 120.0, made.cy + 90.0)
        code, said = _run(*(args + ["--turn", "90", "--to",
                                    str(target[0]), str(target[1])]))
        rep.check("a turn and a move are written", code == 0,
                  said.strip().splitlines()[-1] if code else "")
        if code == 0:
            after, _pts = _read(out, world, cat, ids[0])
            rep.check("it is at the coordinates asked for",
                      abs(after.cx - target[0]) < 1e-3
                      and abs(after.cy - target[1]) < 1e-3,
                      "(%.3f, %.3f)" % (after.cx, after.cy))
            rep.check("a quarter turn swapped its footprint",
                      abs((after.x1 - after.x0) - (made.y1 - made.y0)) < 1e-3
                      and abs((after.y1 - after.y0) - (made.x1 - made.x0)) < 1e-3,
                      "%.2f x %.2f -> %.2f x %.2f"
                      % (made.x1 - made.x0, made.y1 - made.y0,
                         after.x1 - after.x0, after.y1 - after.y0))
            rep.check("its height did not change",
                      abs(after.z0 - made.z0) < 1e-3)
            rep.check("it is still one creation of the same size",
                      len(after.bodies) == len(ids)
                      and after.blocks == made.blocks)
            _only_ours(rep, src.path, out, ids)

        # -- set down on the terrain ------------------------------------
        if not game:
            rep.skip("--ground sets it on the terrain", "no game install found")
        else:
            index = tiles.TileIndex(game)
            for clear in (0.0, 2.5):
                flag = ["--ground"] + ([] if not clear else [str(clear)])
                code, said = _run(*(args + ["--to", str(target[0]),
                                            str(target[1])] + flag))
                if not rep.check("--ground %g sets it on the terrain" % clear,
                                 code == 0,
                                 said.strip().splitlines()[-1] if code else ""):
                    continue
                after, pts = _read(out, world, cat, ids[0])
                sf = savefile.SaveFile(out)
                g = ground.Ground.of(sf, world, index)
                sf.close()
                hs = [g.at(float(p[0]), float(p[1])) for p in pts[::max(1, len(pts) // 2000)]]
                hs = [h for h in hs if h is not None]
                top = max(hs)
                rep.check("it rests on the ground, %g m clear" % clear,
                          abs(after.z0 - (top + clear)) < 0.02,
                          "underside %.3f m, ground %.3f m" % (after.z0, top))
                rep.check("no part of it is under the ground, %g m clear" % clear,
                          after.z0 >= top - 1e-6)

            code, said = _run(*(args + ["--to", "-90000", "-90000", "--ground"]))
            rep.check("out beyond the world, --ground refuses",
                      code == 2 and "no terrain" in said)
            code, said = _run(*(args + ["--to", "0", "0", "-20", "--ground"]))
            rep.check("a height and --ground together are refused",
                      code == 2 and "pick one" in said)

        # -- what it will not do ----------------------------------------
        code, said = _run(src.path, "--move", str(chosen), "--by", "1", "0",
                          "--in-place")
        rep.check("--in-place without --yes refuses", code == 2 and "undo" in said)
        code, said = _run(src.path, "--move", str(chosen), "--by", "1", "0",
                          "-o", out)
        rep.check("it will not write over a file without --force",
                  code == 2 and "already there" in said)
        code, said = _run(src.path, "--move", str(chosen), "-o", out, "--force")
        rep.check("with nowhere to go it does nothing", code == 2
                  and "nothing to do" in said)
        code, said = _run(src.path, "--move", str(chosen), "--to", "1", "2",
                          "--by", "1", "2", "-o", out, "--force")
        rep.check("--to and --by together are refused",
                  code == 2 and "pick one" in said)
        code, said = _run(src.path, "--move", str(chosen), "--by", "0", "0",
                          "20", "--ground", "-o", out, "--force")
        rep.check("a height on --by and --ground together are refused",
                  code == 2 and "pick one" in said)
        never = os.path.join(tmp, "never-written.db")
        code, said = _run(src.path, "--move", str(chosen), "--turn", "0",
                          "-o", never, "--force")
        rep.check("a turn of nothing is nothing to do",
                  code == 2 and "nothing to do" in said)
        rep.check("and no save was copied in order to change nothing in it",
                  not os.path.exists(never))
        code, said = _run(src.path, "--world", "999999", "--list")
        rep.check("a world that is not there is said to not be there, "
                  "and the ones that are get named",
                  code == 2 and "no world 999999" in said and "(" in said,
                  said.strip().splitlines()[-1] if said.strip() else "")

        # The route people actually have: the packaged program takes `edit` as
        # its first word, so what the README tells them to type is what runs.
        from smmap import app
        out2 = io.StringIO()
        with contextlib.redirect_stdout(out2):
            code = app.main(["edit", src.path, "--list"])
        rep.check("`ScrapMap.exe edit` reaches the editor",
                  code == 0 and "blocks" in out2.getvalue())
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    marks(rep, saves, game)


def _mark_rows(path):
    """channel -> the mark records in it, for one save's overworld.

    Read through the reader rather than the editor, so what is checked is what
    the game would find in the file.
    """
    from smmap import poi

    sf = savefile.SaveFile(path)
    out = {}
    try:
        for scope in (sf.overworld_id(), savefile.GLOBAL_WORLD):
            for ch, values in sf.storage(
                    scope, (poi.CH_BEDS, poi.CH_PERMANENT_BEDS,
                            poi.CH_BEACONS)).items():
                for value in values:
                    for row in value.values():
                        if isinstance(row, dict) and "shape" in row:
                            out.setdefault(ch, {})[int(row["shape"])] = row
    finally:
        sf.close()
    return out


def marks(rep, saves, game):
    """A bed is a block and a place the game remembers. Both are the same bed."""
    rep.group("what the save remembers about what moved")
    cat = creations.Catalogue(game) if game else None
    found = None
    for s in sorted(saves, key=lambda s: -s.size):
        rows = _mark_rows(s.path)
        if not rows:
            continue
        sf = savefile.SaveFile(s.path)
        world = sf.overworld_id()
        owner = {}
        for ch, byshape in rows.items():
            for shape in byshape:
                got = sf.con.execute(
                    "SELECT bodyId FROM ChildShape WHERE id = ?",
                    (shape,)).fetchone()
                if got:
                    owner[got[0]] = (ch, shape)
        builds = creations.read(sf, world, cat) if world is not None else []
        sf.close()
        for n, c in enumerate(builds, 1):
            hit = [b.id for b in c.bodies if b.id in owner]
            if hit:
                found = (s, n, c, owner[hit[0]], world)
                break
        if found:
            break
    if not found:
        rep.skip("a bed moves with the body it is bolted to",
                 "no save has one on a creation")
        return

    s, number, made, (channel, shape), world = found
    rep.note("%s: %r carries the mark on channel %d" % (s.name, made.what, channel))
    tmp = tempfile.mkdtemp(prefix="smmap-test-")
    out = os.path.join(tmp, "marks.db")
    try:
        was = _mark_rows(s.path)[channel][shape]
        code, said = _run(s.path, "--move", str(number), "--by", "100", "50", "0",
                          "-o", out, "--force",
                          *(["--game", game] if game else []))
        if not rep.check("the move was written", code == 0,
                         said.strip().splitlines()[-1] if code else ""):
            return
        rep.check("the tool says the mark came too", "and with it" in said)
        now = _mark_rows(out)[channel][shape]
        moved = tuple(float(a) - float(b) for a, b in
                      zip(now["position"], was["position"]))
        rep.check("the mark moved exactly as far as the body did",
                  abs(moved[0] - 100.0) < 1e-3 and abs(moved[1] - 50.0) < 1e-3
                  and abs(moved[2]) < 1e-3,
                  "by (%.3f, %.3f, %.3f) m" % moved)
        rep.check("and nothing else about it changed",
                  all(now[k] == was[k] for k in was if k != "position"),
                  str([k for k in was if k != "position" and now[k] != was[k]]))

        a = sqlite3.connect("file:%s?mode=ro&immutable=1" % s.path, uri=True)
        b = sqlite3.connect("file:%s?mode=ro&immutable=1" % out, uri=True)
        try:
            da = {(bytes(u), bytes(k)): bytes(v) for u, k, v in a.execute(
                "SELECT uid, key, data FROM ScriptData WHERE data IS NOT NULL")}
            db = {(bytes(u), bytes(k)): bytes(v) for u, k, v in b.execute(
                "SELECT uid, key, data FROM ScriptData WHERE data IS NOT NULL")}
            changed = [k for k in da if da[k] != db.get(k)]
            rep.check("exactly one storage row in the save changed",
                      len(changed) == 1, "%d of %d" % (len(changed), len(da)))
            rep.check("the edited save is a sound database",
                      b.execute("PRAGMA integrity_check").fetchone()[0] == "ok")
        finally:
            a.close()
            b.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _only_ours(rep, before, after, ids):
    a = sqlite3.connect("file:%s?mode=ro&immutable=1" % before, uri=True)
    b = sqlite3.connect("file:%s?mode=ro&immutable=1" % after, uri=True)
    try:
        da = {i: bytes(d) for i, d in a.execute(
            "SELECT id, data FROM RigidBody WHERE data IS NOT NULL")}
        db = {i: bytes(d) for i, d in b.execute(
            "SELECT id, data FROM RigidBody WHERE data IS NOT NULL")}
        rep.check("only the creation's own bodies changed",
                  sorted(k for k in da if da[k] != db.get(k)) == ids)
        rt = {r[0]: r[1:] for r in b.execute(
            "SELECT id, minX, maxX, minY, maxY FROM RigidBodyBounds")}
        agree = total = 0
        for i, d in db.items():
            e = rt.get(i)
            if e is None or any(v is None for v in e):
                continue
            maxy, miny, maxx, minx = struct.unpack_from(">4f", d, 9)
            total += 1
            agree += (minx, maxx, miny, maxy) == tuple(e)
        rep.check("the r-tree agrees with every record", agree == total,
                  "%d/%d" % (agree, total))
        tables = [r[0] for r in a.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' "
            "AND name NOT LIKE 'sqlite_%'")]
        changed = [t for t in tables if not t.startswith("RigidBody")
                   and a.execute("SELECT * FROM %s" % t).fetchall()
                   != b.execute("SELECT * FROM %s" % t).fetchall()]
        rep.check("no other table in the save changed", not changed, str(changed))
    finally:
        a.close()
        b.close()
