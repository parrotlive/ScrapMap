"""Codec for Scrap Mechanic's 'LUA' bit-packed value serializer.

The game persists Lua tables (notably the overworld cell grid written by
sm.terrainData.save) as a bit-packed value stream:

    "LUA" magic (3 bytes), u32 version, then one value.

A value is an 8-bit tag followed by a payload. Tables carry a count, a single
"is array" bit, and -- for arrays only -- a signed start index, which is how the
cell grids keep their negative world coordinates. Strings realign to a byte
boundary before their raw bytes; everything else stays packed, so values
routinely straddle byte boundaries.

Tag values were recovered by decoding a real survival save: the int32 tag was
confirmed against the seed stored separately in the Game table, and the UUID tag
against the 1070 .tile files shipped with the game.

Decoding is lossy on purpose
----------------------------
Several distinct encodings decode to the same Python value, so ``loads`` alone
is not enough to write a blob back:

  * an ARRAY table and a hash table with consecutive integer keys both become a
    ``dict`` keyed by int, and the array's signed start index disappears into
    those keys;
  * ``5`` may have been written as int8, int16 or int32;
  * ``1.0`` may have been written as float or double;
  * every handle userdata becomes a bare int, losing which of the ten handle
    kinds it was, and quaternions and colours are both four floats.

``loads(data, lossless=True)`` therefore returns values that still behave
exactly like ``int``/``float``/``dict``/``tuple`` -- they are subclasses, so
every reader in this package keeps working -- but carry the tag, the width and
the array provenance alongside. ``dumps`` uses that provenance when it is there
and falls back to documented guesses when it is not. Edit-then-write code should
always decode with ``lossless=True``; that is the difference between a blob that
is byte-identical apart from your edit and one that merely looks right.
"""

import struct

from .bitreader import BitReader
from .bitwriter import BitWriter

T_NIL = 0x00
T_NONE = 0x01
T_BOOL = 0x02
T_FLOAT = 0x03
T_STRING = 0x04
T_TABLE = 0x05
T_INT32 = 0x06
T_INT16 = 0x07
T_INT8 = 0x08
T_DOUBLE = 0x0B
T_USERDATA = 0x64

UD_UUID = 10001
UD_VEC3 = 10003
UD_QUAT = 10004
UD_COLOR = 10005

# How wide the rest of the game's userdata is. Everything below is a handle to
# something the save keeps elsewhere -- a world, a body, a unit -- written as one
# big-endian id, and the value only matters here in that skipping it by the wrong
# number of bits desynchronises everything after it.
#
# The widths were measured rather than guessed: a blob decodes to exactly its own
# length only if every value inside it was read at the right width, so trying
# candidate widths against 4,824 real blobs from six saves pins each one down.
# 10003 at twelve bytes reads back as world coordinates and 10004 at sixteen as
# unit quaternions, which is the check that they are a vector and a rotation
# rather than two runs of the right length.
_UD_BYTES = {
    UD_VEC3: 12,
    UD_QUAT: 16,
    UD_COLOR: 16,
    10021: 4, 10023: 4, 10024: 4, 10025: 4, 10027: 4,
    10028: 4, 10030: 4, 10036: 4, 10037: 4, 10039: 4,
    # One blob in twenty saves carries this one, and four bytes is the only
    # width of the six tried that lands its decode exactly on its own end. One
    # blob is thin evidence next to the thousands behind the rest, but the row
    # is unreadable without it and a handle is what every one of its neighbours
    # turned out to be.
    10031: 4,
}

MAGIC = b"LUA"
VERSION = 1


class Uuid(bytes):
    """A 16-byte tile UUID. Stored byte-reversed on disk; kept canonical here."""

    __slots__ = ()

    def __str__(self):
        h = self.hex()
        return "%s-%s-%s-%s-%s" % (h[0:8], h[8:12], h[12:16], h[16:20], h[20:32])

    __repr__ = __str__

    def is_nil(self):
        return self == b"\0" * 16


class Vec3(tuple):
    """A position or a size, as the game writes it: three big-endian floats."""

    __slots__ = ()

    @property
    def x(self):
        return self[0]

    @property
    def y(self):
        return self[1]

    @property
    def z(self):
        return self[2]

    def __repr__(self):
        return "(%.2f, %.2f, %.2f)" % self


class Quat(tuple):
    """A rotation: four big-endian floats under userdata kind 10004."""

    __slots__ = ()


class Color(tuple):
    """A colour: four big-endian floats under userdata kind 10005."""

    __slots__ = ()


# Provenance rides on the class rather than on the instance. CPython will not
# give an int subclass a non-empty __slots__, and a per-instance __dict__ on
# every integer in a cell grid costs more memory than the grid itself, so each
# width and each handle kind gets its own zero-overhead class instead.


class Handle(int):
    """An id standing in for something the save holds somewhere else.

    ``kind`` is the userdata tag it was written under. Ten of them appear in
    real saves and they are not interchangeable, so the kind has to survive a
    decode for the value to be writable again. ``Handle(v, kind)`` returns the
    subclass for that kind.
    """

    __slots__ = ()
    kind = 10021

    def __new__(cls, value, kind=None):
        if kind is not None and cls is Handle:
            cls = _handle_class(kind)
        return int.__new__(cls, value)

    def __repr__(self):
        return "Handle(%d, %d)" % (int(self), self.kind)


_HANDLE_CLS = {}


def _handle_class(kind):
    cls = _HANDLE_CLS.get(kind)
    if cls is None:
        cls = type("Handle%d" % kind, (Handle,), {"__slots__": (), "kind": kind})
        _HANDLE_CLS[kind] = cls
    return cls


class Int(int):
    """An integer that remembers whether it was written as int8, int16 or int32."""

    __slots__ = ()
    width = 4

    def __new__(cls, value, width=None):
        if width is not None and cls is Int:
            cls = _INT_CLS[width]
        return int.__new__(cls, value)


class Int8(Int):
    __slots__ = ()
    width = 1


class Int16(Int):
    __slots__ = ()
    width = 2


class Int32(Int):
    __slots__ = ()
    width = 4


_INT_CLS = {1: Int8, 2: Int16, 4: Int32}


class Real(float):
    """A number that remembers whether it was written as float (4) or double (8)."""

    __slots__ = ()
    width = 8

    def __new__(cls, value, width=None):
        if width is not None and cls is Real:
            cls = Float32 if width == 4 else Float64
        return float.__new__(cls, value)


class Float32(Real):
    __slots__ = ()
    width = 4


class Float64(Real):
    __slots__ = ()
    width = 8


class Table(dict):
    """A table that remembers whether it was written in array form.

    ``is_array`` is the single bit the format carries, and ``start`` the signed
    index the array counts from -- negative for the cell grids, which key
    themselves by world coordinate.
    """

    __slots__ = ("is_array", "start")

    def __init__(self, *a, **k):
        dict.__init__(self, *a, **k)
        self.is_array = False
        self.start = 0


class _None(object):
    """Tag 0x01, which carries no payload at all.

    It is not nil: nil has its own tag, 0x00. In 20 saves it turns up 3,938
    times and always as an entire 8-byte blob -- header plus this one byte,
    nothing else -- under sm.storage keys, never nested inside another value.
    That is what pins it down as payload-free; what the game means by it is not
    something the save says, and "a channel written empty" is a guess.
    """

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = object.__new__(cls)
        return cls._instance

    def __bool__(self):
        return False

    def __repr__(self):
        return "NONE"


NONE = _None()


class UnknownTag(Exception):
    def __init__(self, tag, bitpos):
        super().__init__("unknown LUA tag 0x%02x at bit %d" % (tag, bitpos))
        self.tag = tag
        self.bitpos = bitpos


# -- decoding --------------------------------------------------------------


def _value(r, keep):
    at = r.pos
    tag = r.u8()

    if tag == T_TABLE:
        count = r.u32()
        is_array = r.bit()
        if is_array:
            start = r.i32()
            out = Table() if keep else {}
            if keep:
                out.is_array = True
                out.start = start
            for i in range(count):
                out[start + i] = _value(r, keep)
            return out
        out = Table() if keep else {}
        for _ in range(count):
            k = _value(r, keep)
            out[k] = _value(r, keep)
        return out

    if tag == T_INT8:
        return Int(r.i8(), 1) if keep else r.i8()
    if tag == T_INT16:
        return Int(r.i16(), 2) if keep else r.i16()
    if tag == T_INT32:
        return Int(r.i32(), 4) if keep else r.i32()
    if tag == T_USERDATA:
        kind = r.u32()
        if kind == UD_UUID:
            return Uuid(r.bytes(16)[::-1])
        if kind == UD_VEC3:
            return Vec3((r.f32(), r.f32(), r.f32()))
        if kind == UD_QUAT:
            v = tuple(r.f32() for _ in range(4))
            return Quat(v) if keep else v
        if kind == UD_COLOR:
            v = tuple(r.f32() for _ in range(4))
            return Color(v) if keep else v
        n = _UD_BYTES.get(kind)
        if n == 4:
            return Handle(r.u32(), kind)
        if n is not None:
            return r.bytes(n)
        raise UnknownTag(0x64000000 | kind, at)
    if tag == T_STRING:
        n = r.u32()
        r.align()
        return r.bytes(n).decode("utf-8", "replace")
    if tag == T_BOOL:
        return bool(r.bit())
    if tag == T_NIL:
        return None
    if tag == T_NONE:
        return NONE
    if tag == T_FLOAT:
        return Real(r.f32(), 4) if keep else r.f32()
    if tag == T_DOUBLE:
        return Real(r.f64(), 8) if keep else r.f64()

    raise UnknownTag(tag, at)


def version(data):
    """The u32 version word out of a 'LUA' blob's header."""
    if data[:3] != MAGIC:
        raise ValueError("not a LUA blob (magic %r)" % (data[:3],))
    return struct.unpack_from(">I", data, 3)[0]


def loads(data, lossless=False):
    """Decode a 'LUA' blob into plain Python values.

    With ``lossless=True`` the values carry their tag, integer/float width and
    array provenance, which is what ``dumps`` needs to write the blob back
    byte for byte. They are subclasses of the plain types, so nothing that only
    reads them can tell the difference.
    """
    if data[:3] != MAGIC:
        raise ValueError("not a LUA blob (magic %r)" % (data[:3],))
    r = BitReader(data, 7 * 8)        # 3-byte magic + u32 version
    return _value(r, lossless)


# -- encoding --------------------------------------------------------------


def _int_width(v):
    """The narrowest width that holds ``v``, which is what the game appears to
    pick when nothing tells us otherwise."""
    if -0x80 <= v < 0x80:
        return 1
    if -0x8000 <= v < 0x8000:
        return 2
    if -0x80000000 <= v < 0x80000000:
        return 4
    raise ValueError("integer %d does not fit a LUA int32" % v)


def _float_width(v):
    """4 if the value survives a float32 round trip, else 8.

    A double that happens to be representable as a float32 -- every integer
    valued one, for instance -- is indistinguishable from a float32 once
    decoded, so this guess is wrong exactly as often as the game writes doubles
    with float-representable values. Decode with ``lossless=True`` to avoid it.
    """
    try:
        if struct.unpack(">f", struct.pack(">f", v))[0] == v:
            return 4
    except (OverflowError, ValueError):
        pass
    return 8


def _array_start(d):
    """The start index if ``d``'s keys are a run of consecutive ints in order.

    The decoder turns an array table into a dict keyed by ``start + i``, in that
    order, so an array is recoverable from a plain dict exactly when the keys
    still read back that way. A hash table that happens to be keyed 1..n is
    indistinguishable and will be re-encoded as an array; the two describe the
    same Lua table, so this costs byte-exactness rather than meaning.
    """
    it = iter(d)
    try:
        first = next(it)
    except StopIteration:
        return None                      # empty: the bit is unrecoverable
    if first.__class__ is bool or not isinstance(first, int):
        return None
    prev = first
    for k in it:
        if k.__class__ is bool or not isinstance(k, int) or k != prev + 1:
            return None
        prev = k
    if not (-0x80000000 <= first < 0x80000000):
        return None
    return int(first)


def _write(w, v):
    if v is None:
        w.u8(T_NIL)
        return
    if v is NONE:
        w.u8(T_NONE)
        return
    if v.__class__ is bool or isinstance(v, bool):
        w.u8(T_BOOL)
        w.bit(v)
        return
    if isinstance(v, Uuid):
        w.u8(T_USERDATA)
        w.u32(UD_UUID)
        w.bytes(bytes(v)[::-1])
        return
    if isinstance(v, Handle):
        w.u8(T_USERDATA)
        w.u32(v.kind)
        w.u32(int(v) & 0xFFFFFFFF)
        return
    if isinstance(v, int):
        width = v.width if isinstance(v, Int) else _int_width(v)
        if width == 1:
            w.u8(T_INT8)
            w.i8(v)
        elif width == 2:
            w.u8(T_INT16)
            w.i16(v)
        else:
            w.u8(T_INT32)
            w.i32(v)
        return
    if isinstance(v, float):
        width = v.width if isinstance(v, Real) else _float_width(v)
        if width == 4:
            w.u8(T_FLOAT)
            w.f32(v)
        else:
            w.u8(T_DOUBLE)
            w.f64(v)
        return
    if isinstance(v, str):
        b = v.encode("utf-8")
        w.u8(T_STRING)
        w.u32(len(b))
        w.align()
        w.bytes(b)
        return
    if isinstance(v, dict):
        if isinstance(v, Table) and v.is_array:
            start, is_array = v.start, True
        elif isinstance(v, Table):
            start, is_array = 0, False
        else:
            start = _array_start(v)
            is_array = start is not None
        w.u8(T_TABLE)
        w.u32(len(v))
        w.bit(is_array)
        if is_array:
            w.i32(start)
            expect = start
            for k, item in v.items():
                if k != expect:
                    raise ValueError(
                        "array table is not consecutive: expected key %d, got %r"
                        % (expect, k))
                _write(w, item)
                expect += 1
        else:
            for k, item in v.items():
                _write(w, k)
                _write(w, item)
        return
    if isinstance(v, tuple):
        if isinstance(v, Vec3) or (len(v) == 3 and not isinstance(v, (Quat, Color))):
            w.u8(T_USERDATA)
            w.u32(UD_VEC3)
            for c in v:
                w.f32(c)
            return
        if len(v) == 4:
            # A plain 4-tuple could be either; quaternions outnumber colours in
            # every save measured, so that is the guess. Decode with
            # lossless=True and it is not a guess.
            w.u8(T_USERDATA)
            w.u32(UD_COLOR if isinstance(v, Color) else UD_QUAT)
            for c in v:
                w.f32(c)
            return
    if isinstance(v, (bytes, bytearray)):
        raise ValueError(
            "raw userdata bytes carry no kind; wrap them in a typed value")
    raise TypeError("cannot serialise %r" % (type(v),))


def dumps(value, ver=VERSION):
    """Encode a Python value as a 'LUA' blob.

    The writer is seeded with the header so its idea of a byte boundary is the
    same as a reader's over the finished blob, which is what keeps the string
    alignment in step.
    """
    w = BitWriter(MAGIC + struct.pack(">I", ver))
    _write(w, value)
    return w.getvalue()
