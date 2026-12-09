"""MSB-first bit writer: the exact inverse of :mod:`smmap.bitreader`.

Every method here is paired with the reader method of the same name, and the
pairing is meant literally -- ``BitWriter().u32(v)`` produces the bits that
``BitReader.u32()`` reads back as ``v``, at the same bit offsets, including the
byte alignment strings get and the sign conventions of the integer widths.

Bits accumulate in a small integer and drain into a bytearray a byte at a time,
so a write costs the same whatever has been written before it. Building the
overworld cell grid means several million bit writes, and the obvious
implementation -- shifting one growing Python integer -- is quadratic and takes
minutes where this takes a second.
"""

import struct


class BitWriter(object):
    """Absolute bit position counts from the start of ``buf``.

    A writer may be seeded with bytes already in place (``BitWriter(b"LUA...")``)
    so that its notion of "byte aligned" is the same as a reader's over the
    finished buffer, which is what makes string alignment agree.
    """

    __slots__ = ("buf", "acc", "nbits")

    def __init__(self, data=b""):
        self.buf = bytearray(data)
        self.acc = 0        # bits written but not yet a whole byte
        self.nbits = 0      # how many of them there are, always 0..7

    @property
    def pos(self):
        return (len(self.buf) << 3) + self.nbits

    def bits(self, n, v):
        if n:
            acc = (self.acc << n) | (v & ((1 << n) - 1))
            nb = self.nbits + n
            buf = self.buf
            while nb >= 8:
                nb -= 8
                buf.append((acc >> nb) & 0xFF)
            self.acc = acc & ((1 << nb) - 1)
            self.nbits = nb

    def bit(self, v):
        self.bits(1, 1 if v else 0)

    def u8(self, v):
        self.bits(8, v)

    def u32(self, v):
        self.bits(32, v)

    def i8(self, v):
        self.bits(8, v & 0xFF)

    def i16(self, v):
        self.bits(16, v & 0xFFFF)

    def i32(self, v):
        self.bits(32, v & 0xFFFFFFFF)

    def f32(self, v):
        self.bits(32, int.from_bytes(struct.pack(">f", v), "big"))

    def f64(self, v):
        self.bits(64, int.from_bytes(struct.pack(">d", v), "big"))

    def align(self):
        """Pad with zero bits to the next byte, as strings are written aligned.

        The padding is zeros because that is what the game writes; the reader
        skips it without looking, so only byte-for-byte round-tripping cares.
        """
        if self.nbits:
            self.bits(8 - self.nbits, 0)

    def bytes(self, b):
        if self.nbits == 0:
            self.buf += b
        else:
            for c in b:
                self.bits(8, c)

    def getvalue(self):
        """The finished buffer, zero padded up to a whole byte."""
        if self.nbits:
            out = bytearray(self.buf)
            out.append((self.acc << (8 - self.nbits)) & 0xFF)
            return bytes(out)
        return bytes(self.buf)
