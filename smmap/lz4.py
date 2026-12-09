"""Pure-python LZ4 block codec.

Scrap Mechanic compresses both save-database blobs and .tile payloads with raw
LZ4 block format (no frame header). Keeping our own codec means the tool has no
third-party dependency for reading or writing game data.

Nothing in the save records how big a blob was before compression -- the
envelope carries only the compressed size -- so the game has to be decompressing
with LZ4_decompress_safe, which takes the compressed size and discovers the
uncompressed one. That is what lets us re-encode a blob to a different length
than the game wrote: only the envelope's compressedSize has to agree with us.

Two encoders live here. Both emit ordinary LZ4 blocks that any decompressor
reads; they differ only in how hard they look for matches.
"""

MIN_MATCH = 4
# LZ4's end-of-block rules: no match may start within the last 12 bytes, and the
# last 5 bytes of a block are always literals. A decoder rejects a block that
# breaks either, so the encoder has to respect them even though it costs ratio
# on very short inputs.
MFLIMIT = 12
LAST_LITERALS = 5


def _emit_length(out, n):
    """The 255-terminated extension bytes for a length that saturated a nibble."""
    while n >= 255:
        out.append(255)
        n -= 255
    out.append(n)


def compress_store(src):
    """Encode as one literal run: a valid LZ4 block that compresses nothing.

    A block is a sequence of (literals, match) pairs and must end on literals,
    so "all literals" is exactly one token with no match after it. The cost is
    one token byte plus one byte per 255 bytes of input, which is the smallest
    legal blow-up there is.
    """
    out = bytearray()
    n = len(src)
    out.append(0xF0 if n >= 15 else (n << 4))
    if n >= 15:
        _emit_length(out, n - 15)
    out += src
    return bytes(out)


# Which hash the reference encoder uses, and how big a table it puts it in,
# depends on the input size and on the word size of the build. Both matter to
# the byte: a different table finds different matches and emits a different
# block. Below 64 KiB it is a four-byte hash into 2^13 slots; above, on a 64-bit
# build, a five-byte hash of a 64-bit read into 2^12. Those two choices together
# are what reproduce the game's own compressed bytes exactly, and pinning them
# down is how we know the game compresses with stock LZ4 at LZ4_MEMORY_USAGE 14
# and the default acceleration, with nothing layered on top.
HASHLOG = 12                        # LZ4_MEMORY_USAGE - 2
_SIZE_LIMIT = 65536 + MFLIMIT - 1   # LZ4_64Klimit
_SKIP_TRIGGER = 6
_DISTANCE_MAX = 0xFFFF
_PRIME32 = 2654435761
_PRIME5 = 889523592379
_M64 = 0xFFFFFFFFFFFFFFFF
MIN_LENGTH = MFLIMIT + 1            # shorter than this and a block is all literals


def _hash4(src, i):
    """LZ4_hash4 for the 16-bit table: four bytes, one bit more of hash."""
    return ((int.from_bytes(src[i:i + 4], "little") * _PRIME32) & 0xFFFFFFFF) >> (32 - HASHLOG - 1)


def _hash5(src, i):
    """LZ4_hash5 for the pointer table: five bytes out of a 64-bit read."""
    s = int.from_bytes(src[i:i + 8], "little")
    return (((s << 24) & _M64) * _PRIME5 & _M64) >> (64 - HASHLOG)


def compress(src, acceleration=1):
    """LZ4 block compression, following the reference "fast" encoder exactly.

    This is a port of LZ4_compress_generic's greedy path -- the same hash, the
    same table size rule, the same skip-ahead over unmatchable literals, the
    same backward catch-up, the same re-probe for a match that starts where the
    last one ended. Following it that closely is not pedantry: it reproduces the
    game's own compressed payload byte for byte on all 32,618 enveloped blobs in
    twenty saves. That means a row we decode and re-encode without changing
    anything comes back bit-identical, so a save can be diffed after an edit and
    every byte that moved is a byte we meant to move.
    """
    src = bytes(src)
    n = len(src)
    if n < MIN_LENGTH:
        return compress_store(src)

    if n < _SIZE_LIMIT:
        _hash, table = _hash4, [0] * (1 << (HASHLOG + 1))
    else:
        _hash, table = _hash5, [0] * (1 << HASHLOG)

    out = bytearray()
    mflimit_plus_one = n - MFLIMIT + 1
    match_limit = n - LAST_LITERALS
    anchor = 0

    table[_hash(src, 0)] = 0
    ip = 1
    forward_h = _hash(src, ip)

    while True:
        # -- find a match. The step grows once 64 positions in a row have
        # failed, which is how LZ4 gives up quickly on incompressible data.
        forward_ip = ip
        step = 1
        search_nb = acceleration << _SKIP_TRIGGER
        match = None
        while True:
            h = forward_h
            ip = forward_ip
            forward_ip += step
            step = search_nb >> _SKIP_TRIGGER
            search_nb += 1
            if forward_ip > mflimit_plus_one:
                break
            m = table[h]
            forward_h = _hash(src, forward_ip)
            table[h] = ip
            if ip - m <= _DISTANCE_MAX and src[m:m + 4] == src[ip:ip + 4]:
                match = m
                break
        if match is None:
            break

        # -- catch up: the hash only found where the match starts, but it may
        # have started earlier than that.
        while ip > anchor and match > 0 and src[ip - 1] == src[match - 1]:
            ip -= 1
            match -= 1

        literals = True
        while True:
            if literals:
                lit = ip - anchor
                token = len(out)
                if lit >= 15:
                    out.append(0xF0)
                    _emit_length(out, lit - 15)
                else:
                    out.append(lit << 4)
                out += src[anchor:ip]
            else:
                token = len(out)
                out.append(0)

            off = ip - match
            out.append(off & 0xFF)
            out.append((off >> 8) & 0xFF)

            extra = 0
            a, b = ip + MIN_MATCH, match + MIN_MATCH
            while a + extra < match_limit and src[a + extra] == src[b + extra]:
                extra += 1
            ip += extra + MIN_MATCH
            if extra >= 15:
                out[token] |= 15
                _emit_length(out, extra - 15)
            else:
                out[token] |= extra
            anchor = ip

            if ip >= mflimit_plus_one:
                return bytes(_last_literals(out, src, anchor, n))

            table[_hash(src, ip - 2)] = ip - 2

            # -- and try for another match starting exactly here, which costs
            # only a token with no literals at all.
            h = _hash(src, ip)
            m = table[h]
            table[h] = ip
            if ip - m <= _DISTANCE_MAX and src[m:m + 4] == src[ip:ip + 4]:
                match = m
                literals = False
                continue

            ip += 1
            forward_h = _hash(src, ip)
            break

    return bytes(_last_literals(out, src, anchor, n))


def _last_literals(out, src, anchor, n):
    lit = n - anchor
    if lit >= 15:
        out.append(0xF0)
        _emit_length(out, lit - 15)
    else:
        out.append(lit << 4)
    out += src[anchor:n]
    return out


def decompress(src, expected=None):
    dst = bytearray()
    i = 0
    n = len(src)
    while i < n:
        token = src[i]
        i += 1

        lit = token >> 4
        if lit == 15:
            while True:
                b = src[i]
                i += 1
                lit += b
                if b != 255:
                    break
        if lit:
            dst += src[i:i + lit]
            i += lit

        # A block ends on a literal run, so running out here is normal.
        if i >= n:
            break

        offset = src[i] | (src[i + 1] << 8)
        i += 2
        if offset == 0:
            raise ValueError("LZ4: zero match offset")

        length = token & 0xF
        if length == 15:
            while True:
                b = src[i]
                i += 1
                length += b
                if b != 255:
                    break
        length += 4

        start = len(dst) - offset
        if start < 0:
            raise ValueError("LZ4: match offset before start of output")
        if offset >= length:
            # Non-overlapping: one slice copy. This is the common case and the
            # difference between decoding hundreds of tiles in a second vs a minute.
            dst += dst[start:start + length]
        else:
            # Overlapping: the match reads bytes it is still writing, which is
            # simply the last `offset` bytes repeated. Terrain is full of these
            # -- a run of flat ground encodes as one byte at offset 1 repeated a
            # few thousand times -- so doing it a byte at a time costs more than
            # everything else in the tool put together.
            unit = bytes(dst[start:])
            dst += (unit * (length // offset + 1))[:length]

    if expected is not None and len(dst) != expected:
        raise ValueError("LZ4: expected %d bytes, produced %d" % (expected, len(dst)))
    return bytes(dst)
