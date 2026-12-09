"""Change a world, and keep the one it came from.

    ScrapMap.exe edit --list
    ScrapMap.exe edit --move 3 --to -1520 -1690
    ScrapMap.exe edit --move 3 --to -1520 -1690 --turn 90 --ground
    ScrapMap.exe edit --move 3 --by 0 0 20

From the source that is ``smmap edit ...``, and this module runs on its own as
``python -m smmap.edit ...`` as well; all three reach the same place.

The map side of this tool reads a save and never touches it. This side writes,
so it works on a copy: the edited world is written beside the original as
another save, which is a world the game will list and let you play, and the
save you have played stays exactly as it was. ``--in-place`` edits the original
instead and wants ``--yes`` alongside it, because that one cannot be undone.

Close the game first. A save the game has open is a file being written to, and
copying one mid-write is how a world gets a torn page in it.
"""

import argparse
import math
import os
import sys

import numpy as np

from . import __version__
from . import creations
from . import discover
from . import ground as ground_mod
from . import place
from . import poi
from . import savefile
from . import tiles


def _numbers(words, flag):
    """``["-1520", "-1690"]`` or ``["-1520,-1690"]`` -> (-1520.0, -1690.0).

    Both spellings, because a world is mostly at negative coordinates and
    argparse reads a lone ``-1520,-1690`` as another flag. Spaced out it is
    fine, and joined it needs the ``--to=`` form, which is worth saying in the
    error rather than leaving someone to find out.
    """
    parts = [p for w in words for p in str(w).replace(" ", "").split(",") if p]
    try:
        got = tuple(float(p) for p in parts)
    except ValueError:
        raise ValueError("%s wants numbers, not %r" % (flag, " ".join(words)))
    if not 2 <= len(got) <= 3:
        raise ValueError("%s wants two or three numbers, got %d" % (flag, len(got)))
    return got


def _worlds(known):
    """The worlds a save has, named the way the save names them."""
    got = ["%d (%s)" % (wid, w.script_name or w.cls)
           for wid, w in sorted(known.items())]
    if not got:
        return "none that it says so"
    if len(got) == 1:
        return got[0]
    return ", ".join(got[:-1]) + " and " + got[-1]


def _pick_world(save, wanted):
    if wanted is not None:
        return wanted
    wid = save.overworld_id()
    if wid is not None:
        return wid
    worlds = sorted(save.worlds())
    return worlds[0] if worlds else 1


def _table(builds):
    rows = []
    for n, c in enumerate(builds, 1):
        rows.append((str(n), c.kind, c.what, "%d" % c.blocks,
                     "%.1f, %.1f, %.1f" % (c.cx, c.cy, c.z0),
                     "%d" % len(c.bodies)))
    head = ("#", "kind", "what", "blocks", "where", "bodies")
    width = [max(len(r[i]) for r in rows + [head]) for i in range(len(head))]
    out = ["  ".join(h.ljust(w) for h, w in zip(head, width)).rstrip(),
           "  ".join("-" * w for w in width)]
    for r in rows:
        out.append("  ".join(v.ljust(w) for v, w in zip(r, width)).rstrip())
    return "\n".join(out)


def _choose(builds, wanted, body):
    """The creation the flags name, or None with a reason printed."""
    if body is not None:
        for c in builds:
            if any(b.id == body for b in c.bodies):
                return c
        print("  no body %d in this world" % body)
        return None
    if wanted < 1 or wanted > len(builds):
        print("  --move takes a number from --list, 1 to %d" % len(builds))
        return None
    return builds[wanted - 1]


# The channels holding something the game wrote down twice: once as the block
# it is, and once as a record of its own. Each such record names the very child
# shape it is, so it can be followed exactly rather than guessed at by how
# close it stands. Beacons are filed under the save's global world rather than
# under the world they are in.
_MARKS = {poi.CH_BEDS: "the bed you slept in",
          poi.CH_PERMANENT_BEDS: "the bed you respawn at",
          poi.CH_BEACONS: "a beacon"}

# What is written down with no shape to hang it on: a place in the world rather
# than a thing standing in it. Nothing can follow these, so anything of the kind
# inside what is being moved is worth saying out loud.
_STAYS_PUT = ("Quest marker", "Lift down", "Spawn point")


def _carry_marks(ed, world, ids, dx, dy, dz, quat=None, pivot=None):
    """Move what the save remembers about anything standing on those bodies.

    Returns what it moved, as a list of (what it is, how many).
    """
    shapes = ed.shape_ids(ids)
    if not shapes:
        return []
    done = {}
    for scope in (world, savefile.GLOBAL_WORLD):
        for uid, key, channel, value in ed.script_values(scope, tuple(_MARKS)):
            found = place.marks(value, shapes.__contains__)
            n = place.shift(found, dx, dy, dz, quat, pivot)
            if n:
                ed.write_script(uid, key, value)
                done[channel] = done.get(channel, 0) + n
    return [(_MARKS[c], n) for c, n in sorted(done.items())]


def _left_behind(save, world_id, made, tick=0):
    """What is written down inside this creation that nothing can follow.

    A quest marker or a lift is a place the game remembers, not a thing bolted
    to a body, so moving the blocks around it leaves it exactly where it was.
    Said out loud rather than left to be discovered.
    """
    try:
        marks = poi.marks(save, world_id, tick, creations.bags([made]))
    except Exception:
        return []
    out = []
    for m in marks:
        if m["kind"] not in _STAYS_PUT:
            continue
        x = (m["cx"] + 0.5) * creations.CELL
        y = (m["cy"] + 0.5) * creations.CELL
        if (made.x0 <= x <= made.x1 and made.y0 <= y <= made.y1
                and made.z0 - 1.0 <= m["h"] <= made.z1 + 1.0):
            out.append("%s%s" % (m["kind"], (" -- " + m["what"]) if m["what"] else ""))
    return out


def _corners(made):
    """Every corner of every block of a creation, in world metres."""
    return np.concatenate([b.corners().reshape(-1, 3) for b in made.bodies])


def _spun(pts, degrees, pivot):
    """``pts`` turned about the vertical through ``pivot``."""
    a = math.radians(degrees)
    cos, sin = math.cos(a), math.sin(a)
    dx, dy = pts[:, 0] - pivot[0], pts[:, 1] - pivot[1]
    out = np.empty_like(pts)
    out[:, 0] = pivot[0] + cos * dx - sin * dy
    out[:, 1] = pivot[1] + sin * dx + cos * dy
    out[:, 2] = pts[:, 2]
    return out


def _middle(pts):
    """The middle of the footprint a cloud of corners covers, and its underside.

    Measured on the creation's own blocks rather than on the physics boxes the
    records carry, so it is where the thing is rather than where the broadphase
    says it roughly is.
    """
    return (float(pts[:, 0].min() + pts[:, 0].max()) * 0.5,
            float(pts[:, 1].min() + pts[:, 1].max()) * 0.5,
            float(pts[:, 2].min()))


def _ground_under(g, pts, dx, dy, most=4000):
    """The highest ground under a creation once it has been moved.

    Under all of it, not under its middle: set a bridge down by its middle and
    one end is in the hillside. Big builds are sampled rather than walked --
    every corner of a hundred thousand blocks says nothing a few thousand of
    them spread across the same footprint does not.
    """
    n = len(pts)
    step = 1 if n <= most else n // most + 1
    best = None
    for k in range(0, n, step):
        h = g.at(float(pts[k, 0]) + dx, float(pts[k, 1]) + dy)
        if h is not None and (best is None or h > best):
            best = h
    return best


def _default_out(path):
    root, ext = os.path.splitext(path)
    return "%s (edited)%s" % (root, ext)


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog="smmap edit",
        description="Move what is standing in a Scrap Mechanic world. Writes "
                    "a copy and leaves the save you played alone.")
    ap.add_argument("save", nargs="?",
                    help="save name or .db path (default: the one you played last)")
    ap.add_argument("--list", action="store_true",
                    help="number everything standing in the world and stop")
    ap.add_argument("--world", type=int, help="which world (default: the overworld)")
    ap.add_argument("--move", type=int, metavar="N",
                    help="the number of the creation to move, from --list")
    ap.add_argument("--body", type=int, metavar="ID",
                    help="move the creation this body belongs to")
    ap.add_argument("--to", nargs="+", metavar="METRES",
                    help="put it here: metres east, north and up. Leave Z off "
                         "and it keeps the height it has")
    ap.add_argument("--by", nargs="+", metavar="METRES",
                    help="move it this far instead")
    ap.add_argument("--turn", type=float, metavar="DEGREES",
                    help="turn it about its own middle, anticlockwise from above")
    ap.add_argument("--ground", nargs="?", type=float, const=0.0,
                    metavar="CLEARANCE",
                    help="set it down on the terrain where it ends up, rather "
                         "than keeping the height it has. Takes a clearance in "
                         "metres, none by default")
    ap.add_argument("--keep-speed", action="store_true",
                    help="leave a moving body its speed; by default a teleport "
                         "arrives at rest")
    ap.add_argument("-o", "--out", help="where to write the edited save")
    ap.add_argument("--force", action="store_true",
                    help="write over the output file if it is already there")
    ap.add_argument("--in-place", action="store_true",
                    help="edit the save itself. Needs --yes, and cannot be undone")
    ap.add_argument("--yes", action="store_true", help="say yes to --in-place")
    ap.add_argument("--game", help="path to the Scrap Mechanic folder")
    ap.add_argument("--version", action="version",
                    version="Scrap Mechanic map %s" % __version__)
    args = ap.parse_args(argv)
    try:
        if args.to is not None:
            args.to = _numbers(args.to, "--to")
        if args.by is not None:
            args.by = _numbers(args.by, "--by")
    except ValueError as e:
        print("\n  %s" % e)
        return 2

    saves = discover.find_saves()
    if not saves:
        print("\n  No saves found.")
        return 2
    from .__main__ import pick_save
    chosen = pick_save(saves, args.save)
    if chosen is None:
        print("\n  No save called %r." % args.save)
        return 2

    game = args.game or discover.find_game()
    cat = creations.Catalogue(game) if game else None
    save = savefile.SaveFile(chosen.path)
    known = save.worlds()
    if args.world is not None and args.world not in known:
        print("\n  %s has no world %d. It has %s."
              % (chosen.name, args.world, _worlds(known)))
        save.close()
        return 2
    world = _pick_world(save, args.world)
    builds = creations.read(save, world, cat)
    print("\n  %s, world %d: %d creations" % (chosen.name, world, len(builds)))
    if not builds:
        print("  Nothing is standing in it, so there is nothing to move.")
        save.close()
        return 2
    if args.list or (args.move is None and args.body is None):
        print()
        print(_table(builds))
        if args.list:
            save.close()
            return 0
        print("\n  Say --move N (or --body ID) and one of --to, --by, --turn, "
              "--ground.")
        save.close()
        return 2

    made = _choose(builds, args.move if args.move is not None else 0, args.body)
    if made is None:
        save.close()
        return 2
    # A turn of nothing -- zero, or a whole number of full circles -- is not a
    # turn. Dropping it here rather than at the point of writing means it does
    # not count as something to do, so `--turn 0` on its own says so instead of
    # copying a save in order to change nothing in it.
    if args.turn is not None and not args.turn % 360.0:
        args.turn = None
    if (args.to is None and args.by is None and args.turn is None
            and args.ground is None):
        print("  nothing to do: say --to, --by, --turn or --ground")
        save.close()
        return 2
    if args.to is not None and args.by is not None:
        print("  --to and --by say two different things; pick one")
        save.close()
        return 2
    if args.ground is not None and args.to is not None and len(args.to) == 3:
        print("  --to names a height and --ground works one out; pick one")
        save.close()
        return 2
    if (args.ground is not None and args.by is not None
            and len(args.by) == 3 and args.by[2]):
        print("  --by names a height and --ground works one out; pick one")
        save.close()
        return 2

    ids = [b.id for b in made.bodies]
    # Every corner of every block, which is what the creation really covers.
    # Measured here, from the save that is only being read, so that the middle
    # a move works from and the ground it is set on come off the same points.
    cloud = _corners(made)
    ref = _middle(cloud)
    g = None
    if args.ground is not None:
        if not game:
            print("\n  --ground reads the game's own tiles, and this PC has "
                  "no Scrap Mechanic that I can find. Say where with --game.")
            save.close()
            return 2
        g = ground_mod.Ground.of(save, world, tiles.TileIndex(game))
        if g is None:
            print("  world %d has no terrain to set anything on" % world)
            save.close()
            return 2
    warn = _left_behind(save, world, made, save.game_info().get("gametick", 0))
    save.close()

    if args.in_place and not args.yes:
        print("\n  --in-place rewrites %s itself, and there is no undo.\n"
              "  Add --yes if that is what you mean." % chosen.path)
        return 2
    out = None if args.in_place else (args.out or _default_out(chosen.path))
    if out and os.path.exists(out) and not args.force:
        print("\n  %s is already there. Name another with -o, or --force to "
              "write over it." % out)
        return 2

    with savefile.SaveEditor(chosen.path, out, in_place=args.in_place) as ed:
        recs = ed.records(ids=ids)
        if len(recs) != len(ids):
            print("  only %d of %d bodies are in the save" % (len(recs), len(ids)))
            return 2
        order = [recs[i] for i in ids]
        stop = not args.keep_speed
        now = ref

        if args.turn:
            # A turn about the middle of the creation leaves that point where
            # it is, but not the middle of what the creation now covers: turn
            # a long thing 90 degrees and its footprint is a different
            # rectangle. Everything after this works from where it is once it
            # has been turned, because that is where a person sees it.
            points = {b.id: b.corners().reshape(-1, 3) for b in made.bodies}
            place.turn(order, place.about_z(args.turn), ref, points, stop=stop)
            cloud = _spun(cloud, args.turn, ref)
            now = _middle(cloud)

        # Where it is going, worked out before anything is written, because the
        # ground it lands on depends on where it lands.
        if args.by is not None:
            d = args.by + (0.0,) * (3 - len(args.by))
            dx, dy, dz = d
        elif args.to is not None:
            dx, dy = args.to[0] - now[0], args.to[1] - now[1]
            dz = (args.to[2] - now[2]) if len(args.to) == 3 else 0.0
        else:
            dx = dy = dz = 0.0
        if args.ground is not None:
            h = _ground_under(g, cloud, dx, dy)
            if h is None:
                print("  there is no terrain where that lands, so --ground has "
                      "nothing to set it on")
                return 2
            dz = (h + args.ground) - now[2]

        if dx or dy or dz:
            place.move(order, dx, dy, dz, stop=stop)
        now = (now[0] + dx, now[1] + dy, now[2] + dz)
        wrote = ed.write_all(order)
        # A bed is a block and also a place the game remembers; both are the
        # same bed, so both move.
        carried = _carry_marks(
            ed, world, ids, dx, dy, dz,
            place.about_z(args.turn) if args.turn else None,
            ref if args.turn else None)

    print("  moved %s (%d blocks, %d bodies)" % (made.what, made.blocks, len(ids)))
    if args.turn:
        print("    turned  %g degrees about its own middle" % args.turn)
    print("      from  %.2f, %.2f, %.2f" % ref)
    print("        to  %.2f, %.2f, %.2f" % now)
    if args.ground is not None:
        print("            set on the ground%s, which is %.2f m up there"
              % ("" if not args.ground else " %g m clear of it" % args.ground,
                 now[2] - args.ground))
    for what, n in carried:
        print("    and with it  %s%s"
              % (what, "" if n == 1 else " (%d of them)" % n))
    print("  %d rows written to %s" % (wrote, out or chosen.path))
    if warn:
        print("\n  These are places the save remembers rather than things "
              "bolted to it,\n  so they stay where they were:")
        for w in warn:
            print("     %s" % w)
    return 0


if __name__ == "__main__":
    sys.exit(main())
