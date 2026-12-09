"""Move what is standing in a world, and have the game find it there.

Everything built or dragged into a world is a RigidBody row: a plain
big-endian record, one per body, uncompressed and unscripted. Where a body is
takes three fields of it, and the game keeps a second copy of one of them in an
r-tree beside the table:

    0   u8    tag, always 0
    1   u8    kind: 1 welded to the world, 2 free to move
    2   u8    version, always 1
    3   u32   body id
    7   u16   world id
    9   4f    the footprint the game indexes by: maxY, minY, maxX, minX
   25   u16   flags, 1 to 7
   27   4f    the rotation -- w, z, y, x for a welded body, x, y, z, w for one
              that moves, which is two pieces of code writing one field
   43   3f    where the body is: east, north, up, in metres
   55        a welded body ends in five bytes we cannot name; a moving one
              carries its speed here, six floats of it, and then one more byte

Those offsets hold across 7,500 bodies in 20 saves: 2,831 welded records of 60
bytes and 4,669 moving ones of 80, every one of them tag 0 and version 1.

What a move has to touch
------------------------
Two snapshots of the same world, taken hours apart, say it plainly: of the
bodies that had moved between them, the bytes that differ are the footprint,
the rotation, the position and -- for a moving body -- its speed. Nothing else
in the record changes, and nothing outside it does either. A joint holds its
two shapes in body-local blocks, so a joined machine travels whole without a
joint being touched; a child shape sits in its body's own frame; containers,
controllers and tools carry no position at all.

So a move is those three fields and the r-tree row. The r-tree is not optional:
it is how the game asks what is near a cell it is loading, and it holds exactly
the record's own four floats -- bit for bit in 7,499 of 7,500 bodies, the one
exception being a body whose every float is NaN, which the game's own physics
lost and whose r-tree row is four NULLs.

Why a slide is exact and a turn is not
--------------------------------------
The footprint the game stores is not the shape of the body: it is the physics
broadphase box, which sits about 1/256 m inside the blocks for a body at rest
and about 10/256 m outside them for one the broadphase is still tracking.
Neither margin is anything we can derive -- rebuilding the box from the blocks
lands within half a millimetre on four fifths of the welded bodies made of
plain blocks, and less often than that on the rest.

That measurement decides the design. A body that only slides carries its own
box along with it: whatever margin the game chose stays chosen, and the move is
exact to the last bit a float32 holds. A body that turns needs a new box, so
:func:`turn` rotates the old one and takes what contains it -- exact for a
quarter turn, which maps a box onto a box, and roomier than it needs to be at
any other angle. Roomier is the safe direction: the game finds the body there
and writes its own tight box the next time it saves.
"""

import math
import struct

from .smlua import Quat, Vec3

TAG = 0
WELDED = 1                 # kind 1: welded to the world, cannot move
MOVING = 2                 # kind 2: free to move, and carrying its speed

_BOX = 9                   # maxY, minY, maxX, minX
_FLAGS = 25
_QUAT = 27
_POS = 43
_VEL = 55                  # moving bodies only: linear then angular, 3 floats each
_MIN = 55                  # the shortest record we can read

# What the game's broadphase leaves around a body it is still tracking, and the
# margin a rebuilt box is given so that it can only ever be too big.
MARGIN = 10.0 / 256.0


def _f32(v):
    """``v`` as the float32 the record will actually hold.

    Every number in the record is a float32, so a value is rounded to one the
    moment it is set rather than at the moment it is written. That way the
    position a caller reads back is the position the game will read, and the
    distance a slide applies is the distance the footprint gets.
    """
    return struct.unpack(">f", struct.pack(">f", v))[0]


class Record(object):
    """One RigidBody row, taken apart and put back together byte for byte.

    Only the fields you change are written back. The rest of the row -- the
    flags, the five bytes at the end of a welded body, the NaN a lost body is
    written as -- travels verbatim, which is what makes a save diffable after
    an edit: every byte that moved is a byte you meant to move.
    """

    __slots__ = ("raw", "kind", "version", "id", "world", "flags",
                 "box", "quat", "pos", "dirty")

    def __init__(self, raw):
        raw = bytes(raw)
        if len(raw) < _MIN:
            raise ValueError("RigidBody record is %d bytes, want at least %d"
                             % (len(raw), _MIN))
        if raw[0] != TAG:
            raise ValueError("not a RigidBody record (tag %d)" % raw[0])
        self.raw = raw
        self.kind = raw[1]
        self.version = raw[2]
        self.id = struct.unpack_from(">I", raw, 3)[0]
        self.world = struct.unpack_from(">H", raw, 7)[0]
        maxy, miny, maxx, minx = struct.unpack_from(">4f", raw, _BOX)
        self.box = (minx, maxx, miny, maxy)
        self.flags = struct.unpack_from(">H", raw, _FLAGS)[0]
        q = struct.unpack_from(">4f", raw, _QUAT)
        # A welded body writes its rotation back to front, the way this format
        # writes everything else; a moving one writes it the way a physics
        # engine holds it. Kept forward -- x, y, z, w -- either way.
        self.quat = q if self.kind == MOVING else q[::-1]
        self.pos = struct.unpack_from(">3f", raw, _POS)
        self.dirty = set()

    @classmethod
    def parse(cls, blob):
        return cls(blob)

    # -- what it says ------------------------------------------------------

    @property
    def moving(self):
        return self.kind == MOVING

    @property
    def speed(self):
        """(linear, angular) for a moving body, or None for a welded one.

        Read as velocity because it measures like velocity: exactly zero on
        three out of four moving bodies, a median of 2 mm/s on the rest, and a
        maximum of 27.8 m/s -- a car at a hundred kilometres an hour.
        """
        if not self.moving or len(self.raw) < _VEL + 24:
            return None
        if "vel" in self.dirty:
            return (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)
        v = struct.unpack_from(">6f", self.raw, _VEL)
        return v[:3], v[3:]

    def __repr__(self):
        return "<Record %d %s (%.2f, %.2f, %.2f)>" % (
            self.id, "moving" if self.moving else "welded",
            self.pos[0], self.pos[1], self.pos[2])

    # -- moving it ---------------------------------------------------------

    def move(self, dx, dy, dz=0.0, stop=True):
        """Slide the body, and its footprint with it.

        The footprint follows the distance actually applied rather than the one
        asked for: the position is a float32, so the two differ by up to an ulp
        -- a quarter of a millimetre two kilometres out -- and the box has to
        follow the body rather than the intention.

        A body carrying speed into a teleport arrives still carrying it, which
        is rarely what anyone means, so the speed is cleared unless you say
        otherwise.
        """
        x, y, z = self.pos
        nx, ny, nz = _f32(x + dx), _f32(y + dy), _f32(z + dz)
        ax, ay = nx - x, ny - y
        self.pos = (nx, ny, nz)
        minx, maxx, miny, maxy = self.box
        self.box = (_f32(minx + ax), _f32(maxx + ax),
                    _f32(miny + ay), _f32(maxy + ay))
        self.dirty.add("pos")
        self.dirty.add("box")
        if stop:
            self.stop()
        return self

    def turn(self, quat, pivot, points=None, margin=MARGIN, stop=True):
        """Rotate the body about a point in the world.

        ``quat`` is applied on top of the rotation the body already has, and
        the body swings about ``pivot`` rather than about itself, so a whole
        creation turns as one thing when every one of its bodies is given the
        same quaternion and the same pivot.

        The new footprint comes from the old one, turned: for a quarter turn
        that is exact, and for anything else it is the box that contains the
        turned box, which is larger than the body needs. Pass ``points`` --
        the body's corners in world metres, as they stand before the turn -- to
        get a box cut to the body instead, with ``margin`` standing in for the
        broadphase margin the game would have left around it.

        As with a slide, a body carrying speed is stopped: turning a car that
        was doing 20 m/s east leaves it doing 20 m/s east, which is now
        sideways.
        """
        px, py, pz = pivot
        if points is None:
            # The footprint is two-dimensional, so it can be turned about up
            # and nothing else: tip a body on its side and how far it now
            # reaches depends on how tall it was, which the record does not
            # say. Rather than write a box that is quietly too small -- a body
            # the game then loads short of, or not at all -- say so.
            if abs(quat[0]) > 1e-6 or abs(quat[1]) > 1e-6:
                raise ValueError(
                    "a turn that tips body %d changes a footprint the record "
                    "cannot work out on its own; pass its corners as points"
                    % self.id)
            minx, maxx, miny, maxy = self.box
            points = [(minx, miny, pz), (maxx, miny, pz),
                      (minx, maxy, pz), (maxx, maxy, pz)]
            margin = 0.0
        turned = []
        for p in points:
            rx, ry, _ = _spin(quat, (p[0] - px, p[1] - py, p[2] - pz))
            turned.append((px + rx, py + ry))
        self.box = _bounds(turned, margin)
        x, y, z = self.pos
        rx, ry, rz = _spin(quat, (x - px, y - py, z - pz))
        self.pos = (_f32(px + rx), _f32(py + ry), _f32(pz + rz))
        self.quat = _norm(_mul(quat, self.quat))
        self.dirty.add("pos")
        self.dirty.add("box")
        self.dirty.add("quat")
        if stop:
            self.stop()
        return self

    def stop(self):
        """Take a moving body's speed away, so a teleport does not throw it."""
        if self.moving and len(self.raw) >= _VEL + 24:
            self.dirty.add("vel")
        return self

    # -- writing it back ---------------------------------------------------

    def pack(self):
        """The row as bytes: the original, with the fields you changed in it."""
        if not self.dirty:
            return self.raw
        out = bytearray(self.raw)
        if "box" in self.dirty:
            minx, maxx, miny, maxy = self.box
            struct.pack_into(">4f", out, _BOX, maxy, miny, maxx, minx)
        if "quat" in self.dirty:
            q = self.quat if self.kind == MOVING else self.quat[::-1]
            struct.pack_into(">4f", out, _QUAT, *q)
        if "pos" in self.dirty:
            struct.pack_into(">3f", out, _POS, *self.pos)
        if "vel" in self.dirty:
            struct.pack_into(">6f", out, _VEL, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
        return bytes(out)


# -- quaternions -----------------------------------------------------------
#
# Four floats, x, y, z, w, the way the record holds them for a moving body.
# Small enough to do by hand, and doing it by hand keeps this module free of
# numpy, so that moving something needs none of the map machinery loaded.


def about_z(degrees):
    """The turn almost everyone wants: so many degrees about up."""
    h = math.radians(degrees) * 0.5
    return (0.0, 0.0, math.sin(h), math.cos(h))


def about(axis, degrees):
    """``degrees`` about an arbitrary axis, which need not be a unit vector."""
    x, y, z = axis
    n = math.sqrt(x * x + y * y + z * z)
    if n < 1e-12:
        raise ValueError("cannot turn about a zero axis")
    h = math.radians(degrees) * 0.5
    s = math.sin(h) / n
    return (x * s, y * s, z * s, math.cos(h))


def _mul(a, b):
    """``a`` applied on top of ``b``."""
    ax, ay, az, aw = a
    bx, by, bz, bw = b
    return (aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx,
            aw * bz + ax * by - ay * bx + az * bw,
            aw * bw - ax * bx - ay * by - az * bz)


def _norm(q):
    n = math.sqrt(sum(c * c for c in q))
    if n < 1e-12:
        return (0.0, 0.0, 0.0, 1.0)
    return tuple(_f32(c / n) for c in q)


def _spin(q, v):
    """``v`` turned by ``q``, the usual cross-product form."""
    x, y, z, w = q
    vx, vy, vz = v
    tx = 2.0 * (y * vz - z * vy)
    ty = 2.0 * (z * vx - x * vz)
    tz = 2.0 * (x * vy - y * vx)
    return (vx + w * tx + y * tz - z * ty,
            vy + w * ty + z * tx - x * tz,
            vz + w * tz + x * ty - y * tx)


def _bounds(points, margin=0.0):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return (_f32(min(xs) - margin), _f32(max(xs) + margin),
            _f32(min(ys) - margin), _f32(max(ys) + margin))


# -- a creation is more than one body --------------------------------------


def move(records, dx, dy, dz=0.0, stop=True):
    """Slide every body of a creation by the same distance.

    A car is not one body -- the chassis is one and every wheel behind a
    bearing is another -- so moving a creation means moving all of them
    together. Each body rounds the distance to its own float32, which can leave
    two of them a quarter of a millimetre apart at the far end of a world; the
    joints between them are rigid constraints and take that up on the first
    tick.
    """
    for r in records:
        r.move(dx, dy, dz, stop)
    return records


def put(records, x, y, z, ref, stop=True):
    """Move a creation so that ``ref`` lands exactly on (x, y, z).

    ``ref`` is a point you have measured on the creation itself --
    ``(c.cx, c.cy, c.z0)`` from :mod:`smmap.creations` is the middle of its
    footprint and the underside of its lowest block. Naming the reference
    rather than guessing one is the difference between placing a house by its
    doorstep and placing it by whichever block the physics engine happened to
    call the origin.
    """
    return move(records, x - ref[0], y - ref[1], z - ref[2], stop)


def turn(records, quat, pivot, points=None, margin=MARGIN, stop=True):
    """Turn a creation about one point, keeping it in one piece.

    ``points`` maps body id to that body's corners in world metres before the
    turn, and is worth passing for anything but a quarter turn: without it each
    body gets the box that contains its old box turned, which is bigger than
    the body.
    """
    for r in records:
        r.turn(quat, pivot, None if points is None else points.get(r.id),
               margin, stop)
    return records


def footprint(records):
    """The (minx, maxx, miny, maxy) a whole group covers, from its own boxes."""
    boxes = [r.box for r in records]
    if not boxes:
        raise ValueError("no bodies to measure")
    return (min(b[0] for b in boxes), max(b[1] for b in boxes),
            min(b[2] for b in boxes), max(b[3] for b in boxes))


def centre(records):
    """The middle of that footprint: the pivot a creation turns about."""
    minx, maxx, miny, maxy = footprint(records)
    return ((minx + maxx) * 0.5, (miny + maxy) * 0.5)


# -- what the save remembers about a thing, apart from the thing -----------


def marks(value, on_shape, found=None):
    """Every record in a storage value that stands on one of those shapes.

    The game writes a bed, a beacon and their like down twice: once as the
    block, and once as a record of its own on one of sm.storage's channels.
    Such a record carries the id of the very child shape it is -- so which
    creation it belongs to is not a matter of measuring how close it is to one,
    it is a lookup. ``on_shape`` is asked about that id.

    A record is a table with a ``shape`` and a ``position`` in it, at whatever
    depth the channel happens to nest things.
    """
    if found is None:
        found = []
    if isinstance(value, dict):
        shape = value.get("shape")
        if (shape is not None and "position" in value
                and isinstance(shape, int) and on_shape(int(shape))):
            found.append(value)
        else:
            for v in value.values():
                marks(v, on_shape, found)
    return found


def shift(records, dx, dy, dz=0.0, quat=None, pivot=None):
    """Move those records the same way their bodies were moved.

    The position is a place in the world and the rotation is the body's own --
    a bed on a welded body carries exactly the quaternion the body record
    carries -- so both take the same turn and the same slide the body took, and
    the game still wakes you where the bed is.

    What the record says is where the thing was when the game last wrote it
    down, which for a bed you slept in on a vehicle can be a long way from
    where the vehicle is now. That staleness is the game's, and moving the
    record keeps it exactly as stale as it was rather than inventing a
    correction.
    """
    n = 0
    for rec in records:
        pos = rec.get("position")
        if pos is None or len(pos) < 3:
            continue
        x, y, z = float(pos[0]), float(pos[1]), float(pos[2])
        if quat is not None and pivot is not None:
            rx, ry, rz = _spin(quat, (x - pivot[0], y - pivot[1], z - pivot[2]))
            x, y, z = pivot[0] + rx, pivot[1] + ry, pivot[2] + rz
            rot = rec.get("rotation")
            if rot is not None and len(rot) == 4:
                rec["rotation"] = Quat(_norm(_mul(quat, tuple(
                    float(c) for c in rot))))
        rec["position"] = Vec3((_f32(x + dx), _f32(y + dy), _f32(z + dz)))
        n += 1
    return n
