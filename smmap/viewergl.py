"""Fly the world in a window instead of in a page.

The page and this are the same world. Both are built from what
``output.solid_payload`` returns -- the same terrain, the same instances, the
same colours -- so nothing here re-reads a save or the game, and what you see
in the window is what the page would have shown.

What the window can do that the page cannot is carry the whole of it. The page
has to fold every instance into itself as base64 text, which is why it ships
with a budget on how many objects it will take; here the instances go from
numpy straight into a GPU buffer, so the budget has no reason to exist and the
default is every object in the world.

    ScrapMap.exe fly                 the world you played last
    ScrapMap.exe fly --objects 0     every object, however many that is
    ScrapMap.exe fly --frames 600    fly nothing, report what it cost

Needs OpenGL 3.3, which is a lower bar than the game itself. Without moderngl
and pyglet installed it says so and stops rather than failing at an import.
"""

import math
import os
import sys
import time

import numpy as np

from . import terrain3d


# -- the look ----------------------------------------------------------------
# design.md, taken literally. The HUD is drawn on the CPU with real pixels, so
# a hairline is one pixel and 12px type is 12px type.

GROUND = (0, 0, 0)
PANEL = (22, 22, 20)
INK = (255, 255, 255)
DIM = (143, 143, 143)
ACCENT = (255, 0, 0)

PANEL_ALPHA = 224          # 88%, so terrain shows through without costing text
RULE_ALPHA = 20            # 8% of white
EDGE = 24                  # what the window keeps clear of its own edges
PAD_X, PAD_Y = 16, 12      # inside a block
GAP = 24                   # between blocks
LABEL_PX = 12
LEAD = 16                  # 12 * 1.3, rounded to the pixel grid
COLUMNS = 8
LEADER = "·"          # the dot a readout row is filled with

# How small a thing has to look before it is not worth any triangles. A
# world's worth of distant scrub is most of its geometry and none of its
# picture, and under about a pixel and a half nobody can tell.
LEAST_PIXELS = 1.5

# How many patches of ground the world is cut into, each way, for deciding
# what is worth drawing. Finer skips more and costs more commands; this is
# where the two stop paying each other back on a nine-kilometre world.
CHUNKS = 6

# Monospace, in the order a machine is likely to have one.
_MONO = ("JetBrainsMono-Regular.ttf", "CascadiaMono.ttf", "consola.ttf",
         "DejaVuSansMono.ttf", "LiberationMono-Regular.ttf", "cour.ttf",
         "Menlo.ttc", "SFNSMono.ttf")


def _font(size):
    from PIL import ImageFont
    for name in _MONO:
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            pass
    return ImageFont.load_default()


class Hud(object):
    """The overlay, drawn on the CPU and composited as one texture.

    Redrawn only when what it says changes, which for a readout of frame times
    is a few times a second, so what it costs does not show up in the frame it
    is reporting on.
    """

    def __init__(self):
        self.label = _font(LABEL_PX)
        self._key = None
        self.rgba = None

    def _width(self, text):
        return int(math.ceil(self.label.getlength(text)))

    def build(self, w, h, blocks, ticker=""):
        """Draw the HUD if it has changed. Returns True if it was redrawn.

        ``blocks`` are (corner, title, rows), where a row is either
        ("read", label, value) or ("pick", index, name, live).
        """
        key = (w, h, repr(blocks), ticker)
        if key == self._key:
            return False
        self._key = key

        from PIL import Image, ImageDraw
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)

        # The column grid, behind everything. It is what makes an empty view
        # read as an instrument rather than a void.
        for c in range(1, COLUMNS):
            x = int(round(w * c / float(COLUMNS))) + 0.5
            d.line([(x, 0), (x, h)], fill=INK + (RULE_ALPHA,), width=1)

        placed = {"tl": EDGE, "tr": EDGE, "bl": EDGE, "br": EDGE}
        for corner, title, rows in blocks:
            bw, bh = self._measure(title, rows)
            x = EDGE if corner[1] == "l" else w - EDGE - bw
            if corner[0] == "t":
                y = placed[corner]
                placed[corner] += bh + GAP
            else:
                y = h - EDGE - placed[corner] - bh
                placed[corner] += bh + GAP
            self._block(d, x, y, bw, bh, title, rows)

        if ticker:
            y = h - EDGE + 8
            d.line([(EDGE, y + 0.5), (w - EDGE, y + 0.5)],
                   fill=INK + (RULE_ALPHA,), width=1)
            d.text((EDGE, y + 6), ticker.upper(), font=self.label, fill=DIM + (255,))

        # A crosshair: one accent cross, nine across, one thick.
        cx, cy = w // 2, h // 2
        d.line([(cx - 4, cy), (cx + 5, cy)], fill=ACCENT + (255,), width=1)
        d.line([(cx, cy - 4), (cx, cy + 5)], fill=ACCENT + (255,), width=1)

        self.rgba = np.asarray(img, dtype=np.uint8)
        return True

    def _measure(self, title, rows):
        widest = self._width(title)
        for row in rows:
            if row[0] == "read":
                widest = max(widest, self._width(row[1] + "  " + row[2]) + 40)
            else:
                widest = max(widest, self._width("[%02d]  %s" % (row[1], row[2])) + 40)
        n = len(rows) + (2 if title else 0)
        return widest + PAD_X * 2, n * LEAD + PAD_Y * 2

    def _block(self, d, x, y, bw, bh, title, rows):
        d.rectangle([x, y, x + bw, y + bh], fill=PANEL + (PANEL_ALPHA,))
        tx, ty = x + PAD_X, y + PAD_Y
        inner = bw - PAD_X * 2
        if title:
            d.text((tx, ty), title.upper(), font=self.label, fill=INK + (255,))
            ty += LEAD
            d.line([(tx, ty + LEAD // 2 + 0.5), (tx + inner, ty + LEAD // 2 + 0.5)],
                   fill=INK + (RULE_ALPHA * 2,), width=1)
            ty += LEAD
        for row in rows:
            if row[0] == "read":
                left, right = row[1].upper(), str(row[2])
                lc, rc = DIM, INK
            else:
                live = row[3]
                left = "[%02d]" % row[1]
                right = row[2].upper()
                lc = rc = ACCENT if live else DIM
                if not live:
                    rc = INK
            lw, rw = self._width(left), self._width(right)
            d.text((tx, ty), left, font=self.label, fill=lc + (255,))
            d.text((tx + inner - rw, ty), right, font=self.label, fill=rc + (255,))
            # The dot leader is what turns a column of unrelated numbers into
            # one instrument.
            gap = inner - lw - rw - 12
            if gap > 8:
                one = self.label.getlength(LEADER) or 4.0
                fill = LEADER * int(gap // one)
                d.text((tx + lw + 6, ty), fill, font=self.label,
                       fill=DIM + (140,))
            ty += LEAD


# -- maths -------------------------------------------------------------------

def _norm(v):
    n = float(np.linalg.norm(v))
    return v / n if n else v


def _perspective(fovy, aspect, near, far):
    f = 1.0 / math.tan(fovy * 0.5)
    m = np.zeros((4, 4), np.float32)
    m[0, 0] = f / aspect
    m[1, 1] = f
    m[2, 2] = (far + near) / (near - far)
    m[2, 3] = (2.0 * far * near) / (near - far)
    m[3, 2] = -1.0
    return m


def _planes(mvp):
    """The six frustum planes of a view-projection, in world space.

    Rows added and subtracted, then normalised, so a plane test is one dot
    product: ``dot(n, p) + d`` is how far in front of the plane a point is, and
    a sphere is outside when that is less than minus its radius.
    """
    out = np.empty((6, 4), np.float32)
    for i, (row, sign) in enumerate(((0, 1), (0, -1), (1, 1), (1, -1),
                                     (2, 1), (2, -1))):
        p = mvp[3] + sign * mvp[row]
        n = float(np.linalg.norm(p[:3])) or 1.0
        out[i] = p / n
    return out


def _look(eye, fwd, up=(0.0, 1.0, 0.0)):
    f = _norm(np.asarray(fwd, np.float32))
    s = _norm(np.cross(f, np.asarray(up, np.float32)))
    u = np.cross(s, f)
    m = np.eye(4, dtype=np.float32)
    m[0, :3], m[1, :3], m[2, :3] = s, u, -f
    m[:3, 3] = -(m[:3, :3] @ np.asarray(eye, np.float32))
    return m


class Fly(object):
    """A camera you drive. Nothing here is smoothed onto a curve."""

    def __init__(self, span, height):
        # South of the world and above it, looking north across the whole of
        # it: the viewer's Z is south, so north is where forward points with no
        # yaw at all, and starting at pi looks out of the world instead of into
        # it.
        self.pos = np.array([0.0, height + span * 0.20, span * 0.40], np.float32)
        self.yaw = 0.0
        self.pitch = -0.42
        self.speed = 90.0                        # metres a second
        self.span = span

    @property
    def forward(self):
        cp = math.cos(self.pitch)
        return np.array([cp * math.sin(self.yaw), math.sin(self.pitch),
                         -cp * math.cos(self.yaw)], np.float32)

    def turn(self, dx, dy):
        self.yaw += dx * 0.0022
        self.pitch = max(-1.553, min(1.553, self.pitch + dy * 0.0022))

    def step(self, keys, dt):
        f = self.forward
        r = _norm(np.cross(f, np.array([0.0, 1.0, 0.0], np.float32)))
        move = np.zeros(3, np.float32)
        if keys.get("w"):
            move += f
        if keys.get("s"):
            move -= f
        if keys.get("d"):
            move += r
        if keys.get("a"):
            move -= r
        if keys.get("e"):
            move[1] += 1.0
        if keys.get("q"):
            move[1] -= 1.0
        if move.any():
            k = self.speed * (6.0 if keys.get("shift") else 1.0) * dt
            self.pos = self.pos + _norm(move) * k

    def mvp(self, aspect):
        near = 0.5
        far = max(self.span * 3.0, 4000.0)
        return _perspective(math.radians(62.0), aspect, near, far) @ \
            _look(self.pos, self.forward)


# -- the world, as buffers ---------------------------------------------------

def decode_height(height, meta):
    """The packed height texture back as metres, plus what is water and void.

    The page reads this in a shader on every fragment because an 8-bit RGBA
    texture is the only kind a browser guarantees. Here it is unpacked once,
    into float32, and never looked at again.
    """
    q = (height[:, :, 0].astype(np.uint32) << 8) | height[:, :, 1]
    packed = (height[:, :, 2].astype(np.uint32) << 8) | height[:, :, 3]
    lo, hi = float(meta["lo"]), float(meta["hi"])
    solid = (lo + q.astype(np.float32) * ((hi - lo) / 65535.0)).astype(np.float32)
    void = packed == terrain3d.VOID_MARK
    level = (packed >> terrain3d.KIND_BITS).astype(np.uint32)
    wet = (level > 0) & ~void
    water = np.zeros(solid.shape, np.float32)
    water[wet] = lo + (level[wet] - 1).astype(np.float32) * (
        (hi - lo) / float(terrain3d.LEVEL_SPAN))
    # Water, chemicals or oil: the bottom two bits, which the level gave up.
    kind = (packed & ((1 << terrain3d.KIND_BITS) - 1)).astype(np.uint8)
    kind[~wet] = 0
    return solid, water, wet, void, kind


def _grid(field, meta, keep=None, decimate=1, extra=None):
    """A heightfield as (interleaved vertices, indices).

    One vertex per texel, at the texel's own centre and its own height, which
    is as close to the render as a mesh can be. ``keep`` drops the quads that
    have a corner on something that is not there.

    A vertex is ``x, y, z`` and then either the two texture coordinates of its
    own texel, or the one number ``extra`` carries about it -- which for a
    liquid is how deep it is, because that is what decides its colour and how
    much of the bed shows through it.
    """
    f = field[::decimate, ::decimate]
    th, tw = f.shape
    mpt = float(meta["metresPerTexel"]) * decimate
    sx, sy = float(meta["spanX"]), float(meta["spanY"])
    xs = (np.arange(tw, dtype=np.float32) + 0.5) * mpt - sx * 0.5
    zs = (np.arange(th, dtype=np.float32) + 0.5) * mpt - sy * 0.5
    X = np.repeat(xs[None, :], th, axis=0)
    Z = np.repeat(zs[:, None], tw, axis=1)
    if extra is None:
        U = np.repeat(((np.arange(tw, dtype=np.float32) * decimate + 0.5)
                       / float(meta["texW"]))[None, :], th, axis=0)
        V = np.repeat(((np.arange(th, dtype=np.float32) * decimate + 0.5)
                       / float(meta["texH"]))[:, None], tw, axis=1)
        stack = [X, f, Z, U, V]
    else:
        stack = [X, f, Z, extra[::decimate, ::decimate]]
    verts = np.stack(stack, axis=-1).reshape(-1, len(stack)).astype(np.float32)

    i0 = (np.arange(th - 1, dtype=np.uint32)[:, None] * tw
          + np.arange(tw - 1, dtype=np.uint32)[None, :]).ravel()
    tris = np.stack([i0, i0 + tw, i0 + 1,
                     i0 + 1, i0 + tw, i0 + tw + 1], axis=1)
    if keep is not None:
        k = keep[::decimate, ::decimate]
        good = ~(k[:-1, :-1] | k[1:, :-1] | k[:-1, 1:] | k[1:, 1:]).ravel()
        tris = tris[good]
    return verts, tris.reshape(-1).astype(np.uint32)


# -- shaders -----------------------------------------------------------------

_LAND_VS = """
#version 330 core
in vec3 in_pos;
in vec2 in_uv;
uniform mat4 u_mvp;
out vec3 v_world;
out vec2 v_uv;
void main() {
    v_world = in_pos;
    v_uv = in_uv;
    gl_Position = u_mvp * vec4(in_pos, 1.0);
}
"""

_LAND_FS = """
#version 330 core
in vec3 v_world;
in vec2 v_uv;
uniform sampler2D u_colour;
uniform vec3 u_sun;
uniform vec3 u_eye;
uniform float u_fog;
uniform vec4 u_tint;
uniform float u_alpha;
uniform float u_cut;
out vec4 f_colour;
void main() {
    if (v_world.y > u_cut) discard;
    /* The land is a heightfield, so its normal is the one that points up. */
    vec3 n = normalize(cross(dFdx(v_world), dFdy(v_world)));
    if (n.y < 0.0) n = -n;
    float k = 0.45 + 0.55 * max(dot(n, u_sun), 0.0);
    vec3 c = mix(texture(u_colour, v_uv).rgb, u_tint.rgb, u_tint.a) * k;
    float d = length(v_world - u_eye) * u_fog;
    f_colour = vec4(mix(c, vec3(0.0), clamp(d * d, 0.0, 0.85)), u_alpha);
}
"""

_OBJ_VS = """
#version 330 core
in vec3 in_vert;
in vec3 in_off;
in vec3 in_m0;
in vec3 in_m1;
in vec3 in_m2;
in vec3 in_rgb;
uniform mat4 u_mvp;
out vec3 v_world;
out vec3 v_rgb;
void main() {
    /* Packed transposed, so a column-major mat3 rebuilds it as it stands. */
    mat3 m = mat3(in_m0, in_m1, in_m2);
    vec3 p = in_off + m * in_vert;
    v_world = p;
    v_rgb = in_rgb;
    gl_Position = u_mvp * vec4(p, 1.0);
}
"""


_WATER_VS = """
#version 330 core
in vec3 in_pos;
in float in_deep;
uniform mat4 u_mvp;
out vec3 v_world;
out float v_deep;
void main() {
    v_world = in_pos;
    v_deep = in_deep;
    gl_Position = u_mvp * vec4(in_pos, 1.0);
}
"""

_WATER_FS = """
#version 330 core
in vec3 v_world;
in float v_deep;
uniform vec3 u_shallow;
uniform vec3 u_deep;
uniform vec3 u_eye;
uniform float u_fog;
uniform float u_cut;
out vec4 f_colour;
void main() {
    if (v_world.y > u_cut) discard;
    /* How far down the bed is decides both the colour and how much of it you
       can see through: a shore reads as a shore, and open water does not. */
    float t = clamp(v_deep / 9.0, 0.0, 1.0);
    vec3 c = mix(u_shallow, u_deep, t);
    float d = length(v_world - u_eye) * u_fog;
    f_colour = vec4(mix(c, vec3(0.0), clamp(d * d, 0.0, 0.85)),
                    mix(0.42, 0.93, t));
}
"""

_OBJ_FS = """
#version 330 core
in vec3 v_world;
in vec3 v_rgb;
uniform vec3 u_sun;
uniform vec3 u_eye;
uniform float u_fog;
uniform float u_cut;
out vec4 f_colour;
void main() {
    if (v_world.y > u_cut) discard;
    vec3 n = normalize(cross(dFdx(v_world), dFdy(v_world)));
    float k = 0.34 + 0.66 * abs(dot(n, u_sun));
    float d = length(v_world - u_eye) * u_fog;
    f_colour = vec4(mix(v_rgb * k, vec3(0.0), clamp(d * d, 0.0, 0.85)), 1.0);
}
"""

# The rock of a floor, as caves3d meshed it: a surface between rock and air,
# wound counter-clockwise seen from the air, so culling its back faces takes
# away whatever rock stands between the eye and the open space beyond it --
# the roof, seen from above. Lit the way the page lights it.
_CAVE_VS = """
#version 330 core
in vec3 in_pos;
in vec3 in_nrm;
in vec3 in_rgb;
in float in_ao;
in float in_mine;
uniform mat4 u_mvp;
out vec3 v_world;
out vec3 v_nrm;
out vec3 v_rgb;
out float v_ao;
out float v_mine;
void main() {
    v_world = in_pos;
    v_nrm = in_nrm;
    v_rgb = in_rgb;
    v_ao = in_ao;
    v_mine = in_mine;
    gl_Position = u_mvp * vec4(in_pos, 1.0);
}
"""

_CAVE_FS = """
#version 330 core
in vec3 v_world;
in vec3 v_nrm;
in vec3 v_rgb;
in float v_ao;
in float v_mine;
uniform vec3 u_sun;
uniform vec3 u_eye;
uniform float u_fog;
uniform float u_cut;
uniform float u_mine;
uniform vec3 u_dug;
uniform vec2 u_hatch;
out vec4 f_colour;
void main() {
    if (v_world.y > u_cut) discard;
    vec3 albedo = v_rgb;
    if (u_mine > 0.5 && v_mine > 0.5) {
        /* Hatched as well as tinted, the same as the plan and the page. */
        float along = mod(v_world.x + v_world.z, u_hatch.y);
        albedo = mix(albedo, u_dug, along < u_hatch.x ? 0.7 : 0.35);
    }
    vec3 to = v_world - u_eye;
    float dist = length(to);
    vec3 c;
    if (!gl_FrontFacing) {
        /* The back of the rock, seen only with the cutaway off. */
        c = albedo * 0.15;
    } else {
        vec3 n = normalize(v_nrm);
        float key = max(dot(n, u_sun), 0.0);
        vec3 amb = mix(vec3(0.19, 0.18, 0.16), vec3(0.34, 0.40, 0.50),
                       0.5 + 0.5 * n.y);
        /* A lamp on the eye, so the wall in front of you is lit whichever way
           the sun is: underground it is the only light that reaches. */
        float lamp = max(dot(n, -to / max(dist, 1e-3)), 0.0)
                   / (1.0 + dist * dist * 0.000004);
        c = albedo * (amb * mix(0.35, 1.0, v_ao)
                      + vec3(1.05, 0.98, 0.86) * key * mix(0.6, 1.0, v_ao)
                      + vec3(0.95, 0.9, 0.8) * 0.28 * lamp);
    }
    float d = dist * u_fog;
    f_colour = vec4(mix(c, vec3(0.0), clamp(d * d, 0.0, 0.85)), 1.0);
}
"""

_HUD_VS = """
#version 330 core
in vec2 in_pos;
out vec2 v_uv;
void main() {
    v_uv = vec2(in_pos.x * 0.5 + 0.5, 0.5 - in_pos.y * 0.5);
    gl_Position = vec4(in_pos, 0.0, 1.0);
}
"""

_HUD_FS = """
#version 330 core
in vec2 v_uv;
uniform sampler2D u_hud;
out vec4 f_colour;
void main() { f_colour = texture(u_hud, v_uv); }
"""


# -- the window --------------------------------------------------------------

def _need():
    """Both libraries, or a sentence saying which one is missing."""
    try:
        import moderngl
    except ImportError:
        return None, ("The window needs moderngl, which this Python has not "
                      "got.\n  pip install moderngl pyglet")
    try:
        import pyglet
    except ImportError:
        return None, ("The window needs pyglet, which this Python has not "
                      "got.\n  pip install moderngl pyglet")
    return (moderngl, pyglet), None


class World(object):
    """What ``output.solid_payload`` returned, uploaded and ready to draw."""

    def __init__(self, ctx, payload, decimate=1):
        self.ctx = ctx
        meta = payload["meta"]
        self.meta = meta
        self.span = max(float(meta["spanX"]), float(meta["spanY"]))

        t0 = time.time()
        solid, water, wet, void, kind = decode_height(payload["height"], meta)
        live = solid[~void] if void.any() else solid
        self.floor = float(np.percentile(live, 5)) if live.size \
            else float(meta["lo"])
        verts, index = _grid(solid, meta, keep=void if void.any() else None,
                             decimate=decimate)
        # A floor whose rock is all mesh can have no open ground at all, and a
        # buffer cannot be made of nothing.
        self.land = self._mesh(ctx, verts, index) if len(index) else None
        self.land_tris = len(index) // 3

        # One surface per liquid, because a chemical pool is not a lake and the
        # world tells them apart. How deep it is rides along on each vertex.
        from .palette import LIQUID_RGB
        depth = np.maximum(water - solid, 0.0).astype(np.float32)
        self.water = []
        self.water_tris = 0
        for k in range(len(LIQUID_RGB)):
            here = wet & (kind == k)
            if not here.any():
                continue
            wv, wi = _grid(water, meta, keep=~here, decimate=decimate,
                           extra=depth)
            if not len(wi):
                continue
            shallow, deep = LIQUID_RGB[k]
            self.water.append({
                "mesh": self._mesh(ctx, wv, wi),
                "shallow": tuple(c / 255.0 for c in shallow),
                "deep": tuple(c / 255.0 for c in deep),
                "count": len(wi),
            })
            self.water_tris += len(wi) // 3
        self.cave = None
        self.cave_tris = 0
        self.cave_dug = False
        self.cave_step = 0
        self.cave_box = None
        caves = payload.get("caves")
        if caves is not None and len(caves["tris"]):
            self._caves(ctx, caves)
        self.t_terrain = time.time() - t0

        img = payload["colour"].convert("RGB")
        # The colour comes at the detail it was drawn at; a card that cannot
        # take that many texels on a side gets it brought down to what it can.
        side = int(ctx.info.get("GL_MAX_TEXTURE_SIZE", 8192) or 8192)
        if max(img.size) > side:
            from PIL import Image
            k = side / float(max(img.size))
            img = img.resize((max(1, int(img.width * k)),
                              max(1, int(img.height * k))), Image.LANCZOS)
        self.colour = ctx.texture(img.size, 3, img.tobytes())
        self.colour.build_mipmaps()
        self.colour.filter = (ctx.LINEAR_MIPMAP_LINEAR, ctx.LINEAR)
        self.colour.anisotropy = 8.0

        t0 = time.time()
        self.instances = 0
        self.triangles = 0
        self.groups = 0
        self.obj_inst = None
        self.by_mesh = None
        obj = payload["objects"]
        if obj:
            self._objects(ctx, obj)
        self.t_objects = time.time() - t0

    # The land and the water are the same kind of thing, so they are made the
    # same way and differ only in what they are drawn with.
    def _mesh(self, ctx, verts, index):
        return (ctx.buffer(verts.tobytes()), ctx.buffer(index.tobytes()))

    def _caves(self, ctx, c):
        """The rock's surface, one vertex buffer of everything a vertex says:
        where it is, which way it faces, its colour, how open it is and
        whether the player dug it."""
        n = len(c["pos"])
        verts = np.empty((n, 11), np.float32)
        verts[:, 0:3] = c["pos"]
        verts[:, 3:6] = c["normal"]
        verts[:, 6:9] = c["rgb"].astype(np.float32) / 255.0
        verts[:, 9] = c["ao"].astype(np.float32) / 255.0
        verts[:, 10] = (c["flags"] & 1).astype(np.float32)
        index = np.ascontiguousarray(c["tris"], np.uint32).reshape(-1)
        self.cave = self._mesh(ctx, verts, index)
        self.cave_tris = len(index) // 3
        self.cave_dug = bool((c["flags"] & 1).any())
        self.cave_step = int(c.get("step", 1))
        self.cave_box = (c["pos"].min(axis=0), c["pos"].max(axis=0))

    def _objects(self, ctx, obj, grid=CHUNKS):
        """The world's objects, grouped so that most of them can be skipped.

        A draw has to name one mesh, because that is one range of the index
        buffer -- so the page draws each mesh once, over the whole world, and
        then the whole world is drawn whatever you can see of it. Culling in a
        vertex shader does not help: the shader has already run by the time it
        can say no.

        So the instances are sorted by mesh and then by where they are, giving
        one group per mesh per patch of ground. Each group carries the ball it
        fits inside, which is a thing that can be tested against the view
        before a single vertex is fetched. What issues them is one indirect
        draw, whose commands say which instances to start at -- the only way to
        draw a slice of a shared buffer without a buffer of its own.
        """
        verts = np.asarray(obj["verts"], np.float32)
        index = np.asarray(obj["index"], np.uint32)
        inst = np.asarray(obj["instances"], np.uint8).reshape(-1, 36)
        n = len(inst)
        self.obj_verts = ctx.buffer(verts.tobytes())
        self.obj_index = ctx.buffer(index.tobytes())

        # Which mesh each instance is, and which part of the index buffer that
        # mesh occupies, spread out so it can be sorted alongside.
        mesh = np.zeros(n, np.int32)
        first = np.zeros(n, np.uint32)
        elems = np.zeros(n, np.uint32)
        for m, d in enumerate(obj["draws"]):
            sl = slice(d["start"], d["start"] + d["count"])
            mesh[sl] = m
            first[sl] = d["index"]
            elems[sl] = d["elems"]
        pos = np.ascontiguousarray(inst[:, 0:12]).view("<f4").reshape(-1, 3)
        rad = inst[:, 33].astype(np.float32)

        sx, sy = float(self.meta["spanX"]), float(self.meta["spanY"])
        cx = np.clip(((pos[:, 0] + sx * 0.5) / sx * grid).astype(np.int32),
                     0, grid - 1)
        cz = np.clip(((pos[:, 2] + sy * 0.5) / sy * grid).astype(np.int32),
                     0, grid - 1)
        patch = cz * grid + cx

        order = np.lexsort((patch, mesh))       # mesh first, then where it is
        inst, mesh, patch = inst[order], mesh[order], patch[order]
        pos, rad, first, elems = pos[order], rad[order], first[order], elems[order]
        self.obj_inst = ctx.buffer(np.ascontiguousarray(inst).tobytes())

        key = mesh.astype(np.int64) * (grid * grid) + patch
        at = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
        count = np.diff(np.r_[at, n]).astype(np.uint32)
        lo = np.minimum.reduceat(pos, at, axis=0)
        hi = np.maximum.reduceat(pos, at, axis=0)
        centre = ((lo + hi) * 0.5).astype(np.float32)
        # An instance is placed by its origin rather than its middle -- a silo
        # stands well above the point it is planted at -- so the ball is a
        # generous one. Drawing a few things that are off screen is cheaper
        # than losing one that is not.
        reach = np.maximum.reduceat(rad, at)
        self.g_centre = centre
        self.g_radius = (np.linalg.norm(hi - centre, axis=1)
                         + reach * 2.0).astype(np.float32)
        self.g_reach = reach.astype(np.float32)
        self.g_first = first[at].astype(np.uint32)
        self.g_elems = elems[at].astype(np.uint32)
        self.g_start = at.astype(np.uint32)
        self.g_count = count
        self.instances = n
        self.triangles = int((elems[at] // 3 * count.astype(np.int64)).sum())
        self.groups = len(at)
        # One command per group: count, instances, firstIndex, baseVertex,
        # baseInstance. Written afresh each frame with only what is worth
        # drawing in it.
        # And the same thing again by mesh alone, which is all a machine
        # without indirect draws can issue -- every mesh, every frame, exactly
        # as the page does it.
        m_at = np.flatnonzero(np.r_[True, mesh[1:] != mesh[:-1]])
        self.by_mesh = [{"first": int(first[i]), "elems": int(elems[i]),
                         "start": int(i), "count": int(c)}
                        for i, c in zip(m_at, np.diff(np.r_[m_at, n]))]
        self.indirect = ctx.buffer(reserve=max(20, self.groups * 20),
                                   dynamic=True)
        self.cmds = np.zeros((self.groups, 5), np.uint32)
        self.cmds[:, 3] = 0                     # indices are already rebased

    def visible(self, planes, eye, scale, least):
        """The commands for the groups worth drawing, as bytes and a count."""
        d = self.g_centre @ planes[:, :3].T + planes[:, 3]
        keep = (d >= -self.g_radius[:, None]).all(axis=1)
        if least > 0.0:
            far = np.linalg.norm(self.g_centre - np.asarray(eye, np.float32),
                                 axis=1)
            keep &= (self.g_reach * scale / np.maximum(far, 1.0)) >= least
        idx = np.flatnonzero(keep)
        c = self.cmds[:len(idx)]
        c[:, 0] = self.g_elems[idx]
        c[:, 1] = self.g_count[idx]
        c[:, 2] = self.g_first[idx]
        c[:, 4] = self.g_start[idx]
        return c, len(idx)

    def markers(self, ctx, places, tall):
        """A column standing at every place the world has a name for.

        The same instance layout the props use, so they go through the same
        program and the same culling; the mesh is one box and the transform is
        the size of it.
        """
        if not places:
            return None
        box = np.array([(x, y, z) for x in (-0.5, 0.5) for y in (0.0, 1.0)
                        for z in (-0.5, 0.5)], np.float32)
        tri = np.array([(0, 2, 1), (1, 2, 3), (4, 5, 6), (5, 7, 6),
                        (0, 1, 4), (1, 5, 4), (2, 6, 3), (3, 6, 7),
                        (0, 4, 2), (2, 4, 6), (1, 3, 5), (3, 7, 5)],
                       np.uint32).reshape(-1)
        n = len(places)
        buf = np.zeros((n, 36), np.uint8)
        pos = np.array([[p["x"], p["y"], p["z"]] for p in places], np.float32)
        buf[:, 0:12] = pos.astype("<f4").view(np.uint8).reshape(n, 12)
        wide = max(2.0, tall / 40.0)
        mat = np.zeros((n, 9), np.float32)
        mat[:, 0], mat[:, 4], mat[:, 8] = wide, tall, wide
        buf[:, 12:30] = mat.astype("<f2").view(np.uint8).reshape(n, 18)
        buf[:, 30:33] = np.array(INK, np.uint8)
        buf[:, 33] = min(255, max(1, int(tall)))
        return {"verts": ctx.buffer(box.tobytes()),
                "index": ctx.buffer(tri.tobytes()),
                "buf": ctx.buffer(buf.tobytes()),
                "count": n, "elems": len(tri)}


def _save_frame(ctx, w, h, path):
    """The frame that is on the screen, written out as it stands."""
    from PIL import Image
    raw = ctx.screen.read(components=3, alignment=1)
    Image.frombytes("RGB", (w, h), raw).transpose(
        Image.FLIP_TOP_BOTTOM).save(path)
    return path


def _shot_path(name, n):
    """Somewhere to put a frame that does not tread on the one before it."""
    safe = "".join(c if c.isalnum() or c in " -_" else "_" for c in name).strip()
    return os.path.join(os.getcwd(), "%s %02d.png" % (safe or "world", n))


def run(payload, name, decimate=1, frames=0, size=(1440, 900), vsync=False,
        shot=None, least=LEAST_PIXELS, start=None):
    """Open the window. Returns a dict of what it cost, or None if it could not.

    ``frames`` runs that many and closes, which is how the window gets measured
    without anyone sitting in front of it; ``shot`` writes the last of them to
    a file, which is how it gets looked at the same way.
    """
    libs, why = _need()
    if libs is None:
        print("\n  %s" % why)
        return None
    moderngl, pyglet = libs

    # 4.3 first, for the one call that can draw a chosen slice of a shared
    # instance buffer. Everything else here is 3.3, so a machine that cannot
    # give 4.3 still gets the world -- it just draws all of it, every frame.
    win = last = None
    for major, minor in ((4, 3), (3, 3)):
        try:
            win = pyglet.window.Window(
                width=size[0], height=size[1], resizable=True, vsync=vsync,
                caption="%s  --  Scrap Mechanic" % name,
                config=pyglet.gl.Config(
                    major_version=major, minor_version=minor,
                    forward_compatible=True, depth_size=24,
                    double_buffer=True, sample_buffers=1, samples=4))
            break
        except Exception as e:
            last = e
    if win is None:
        print("\n  Could not open an OpenGL 3.3 window: %s" % last)
        return None

    ctx = moderngl.create_context()
    ctx.enable(moderngl.DEPTH_TEST)

    t0 = time.time()
    world = World(ctx, payload, decimate=decimate)
    t_upload = time.time() - t0

    land = ctx.program(vertex_shader=_LAND_VS, fragment_shader=_LAND_FS)
    objs = ctx.program(vertex_shader=_OBJ_VS, fragment_shader=_OBJ_FS)
    wet = ctx.program(vertex_shader=_WATER_VS, fragment_shader=_WATER_FS)
    hudp = ctx.program(vertex_shader=_HUD_VS, fragment_shader=_HUD_FS)

    land_vao = None
    if world.land is not None:
        land_vao = ctx.vertex_array(
            land, [(world.land[0], "3f 2f", "in_pos", "in_uv")], world.land[1])
    rock = rock_vao = None
    if world.cave is not None:
        from .palette import DUG_PERIOD, DUG_RGB, DUG_STRIPE
        rock = ctx.program(vertex_shader=_CAVE_VS, fragment_shader=_CAVE_FS)
        rock_vao = ctx.vertex_array(rock, [
            (world.cave[0], "3f 3f 3f 1f 1f",
             "in_pos", "in_nrm", "in_rgb", "in_ao", "in_mine"),
        ], world.cave[1])
        rock["u_dug"].value = tuple(c / 255.0 for c in DUG_RGB)
        rock["u_hatch"].value = (float(DUG_STRIPE), float(DUG_PERIOD))
    for w in world.water:
        w["vao"] = ctx.vertex_array(
            wet, [(w["mesh"][0], "3f 1f", "in_pos", "in_deep")], w["mesh"][1])

    _INST = ("3f 3f2 3f2 3f2 3f1 3x1/i",
             "in_off", "in_m0", "in_m1", "in_m2", "in_rgb")
    obj_vao = None
    if world.obj_inst is not None:
        obj_vao = ctx.vertex_array(objs, [
            (world.obj_verts, "3f", "in_vert"),
            (world.obj_inst,) + _INST,
        ], world.obj_index)
    # Drawing a chosen slice of a shared instance buffer is an indirect draw,
    # and that is 4.3. Without it there is nothing to do but draw every mesh
    # every frame, which is what the page does too.
    culling = obj_vao is not None and ctx.version_code >= 430
    pins = world.markers(ctx, payload.get("places"), max(30.0, world.span / 120.0))
    if pins:
        pins["vao"] = ctx.vertex_array(objs, [
            (pins["verts"], "3f", "in_vert"),
            (pins["buf"],) + _INST,
        ], pins["index"])

    quad = ctx.buffer(np.array([-1, -1, 3, -1, -1, 3], np.float32).tobytes())
    hud_vao = ctx.vertex_array(hudp, [(quad, "2f", "in_pos")])
    hud_tex = None
    hud = Hud()

    cam = Fly(world.span, world.floor)
    if world.cave_box is not None:
        # A floor is mostly rock with the workings somewhere in the middle of
        # it, so start over the workings rather than over the floor's edge,
        # looking down into them through the roof the cutaway takes off.
        lo, hi = world.cave_box
        size = float(max(hi[0] - lo[0], hi[2] - lo[2], 50.0))
        cam.pos = np.array([(lo[0] + hi[0]) * 0.5, hi[1] + size * 0.35,
                            hi[2] + size * 0.25], np.float32)
        cam.yaw, cam.pitch = 0.0, -0.72
        cam.speed = max(20.0, size / 10.0)
    if start:                       # a fixed viewpoint, so a measurement repeats
        cam.pos = np.array(start[:3], np.float32)
        cam.yaw, cam.pitch = float(start[3]), float(start[4])
    keys = {}
    state = {"grab": True, "objects": True, "water": True, "places": False,
             "cull": least > 0.0, "n": 0, "t": time.time(), "fps": 0.0, "ms": 0.0,
             "last": time.time(), "shots": 0,
             # The caves: the roof off, no cut, the player's digging marked.
             "cutaway": True, "cut": None, "mine": True}
    win.set_exclusive_mouse(True)

    sun = _norm(np.array([0.42, 0.78, 0.28], np.float32))

    @win.event
    def on_mouse_motion(x, y, dx, dy):
        if state["grab"]:
            cam.turn(dx, dy)

    @win.event
    def on_mouse_drag(x, y, dx, dy, buttons, mods):
        if state["grab"]:
            cam.turn(dx, dy)

    @win.event
    def on_key_press(symbol, mods):
        k = pyglet.window.key
        names = {k.W: "w", k.A: "a", k.S: "s", k.D: "d", k.E: "e", k.Q: "q",
                 k.LSHIFT: "shift", k.RSHIFT: "shift",
                 k.BRACKETLEFT: "down", k.BRACKETRIGHT: "up",
                 k.PAGEDOWN: "down", k.PAGEUP: "up"}
        if symbol in names:
            keys[names[symbol]] = True
        elif symbol == k.K:
            state["cutaway"] = not state["cutaway"]
        elif symbol == k.G:
            state["mine"] = not state["mine"]
        elif symbol == k.TAB:
            state["grab"] = not state["grab"]
            win.set_exclusive_mouse(state["grab"])
        elif symbol == k.O:
            state["objects"] = not state["objects"]
        elif symbol == k.L:
            state["water"] = not state["water"]
        elif symbol == k.P:
            state["places"] = not state["places"]
        elif symbol == k.C:
            state["cull"] = not state["cull"]
        elif symbol == k.F12:
            state["shots"] += 1
            state["grab_shot"] = True
        elif symbol == k.ESCAPE:
            win.close()

    @win.event
    def on_mouse_scroll(x, y, sx, sy):
        # How fast you fly, on the wheel: a world is nine kilometres across and
        # a base is four metres, so one speed cannot serve both.
        cam.speed = max(4.0, min(4000.0, cam.speed * (1.2 ** sy)))

    @win.event
    def on_key_release(symbol, mods):
        k = pyglet.window.key
        names = {k.W: "w", k.A: "a", k.S: "s", k.D: "d", k.E: "e", k.Q: "q",
                 k.LSHIFT: "shift", k.RSHIFT: "shift",
                 k.BRACKETLEFT: "down", k.BRACKETRIGHT: "up",
                 k.PAGEDOWN: "down", k.PAGEUP: "up"}
        if symbol in names:
            keys[names[symbol]] = False

    @win.event
    def on_draw():
        nonlocal hud_tex
        now = time.time()
        dt = min(0.1, now - state["last"])
        state["last"] = now
        cam.step(keys, dt)
        if world.cave_box is not None:
            # The cut moves while its key is held, from the top of the rock
            # down to the bottom of it; all the way up is no cut at all.
            lo, hi = float(world.cave_box[0][1]), float(world.cave_box[1][1])
            move = (1.0 if keys.get("up") else 0.0) \
                - (1.0 if keys.get("down") else 0.0)
            if move:
                cur = hi + 1.0 if state["cut"] is None else state["cut"]
                rate = 30.0 * (4.0 if keys.get("shift") else 1.0)
                cur = min(hi + 1.0, max(lo, cur + move * rate * dt))
                state["cut"] = None if cur >= hi + 1.0 else cur
        cut = 1e9 if state["cut"] is None else float(state["cut"])

        w, h = win.get_framebuffer_size()
        ctx.viewport = (0, 0, w, h)
        ctx.clear(0.0, 0.0, 0.0, 1.0)
        ctx.enable(moderngl.DEPTH_TEST)
        ctx.disable(moderngl.BLEND)

        mvp = cam.mvp(max(1e-3, w / float(h)))
        packed = np.ascontiguousarray(mvp.T).tobytes()
        fog = 1.0 / (world.span * 1.35)
        eye = tuple(float(v) for v in cam.pos)
        progs = (land, objs, wet) + ((rock,) if rock is not None else ())
        for prog in progs:
            prog["u_mvp"].write(packed)
            prog["u_eye"].value = eye
            prog["u_fog"].value = fog
            prog["u_cut"].value = cut
        for prog in (land, objs) + ((rock,) if rock is not None else ()):
            prog["u_sun"].value = tuple(float(v) for v in sun)
        # What the frustum is, and how big a thing has to look before it is
        # worth any triangles. Both are worked out here and tested per instance
        # on the GPU, which is the only place that scales to a world's worth.
        scale = (h * 0.5) / math.tan(math.radians(62.0) * 0.5)

        world.colour.use(0)
        land["u_colour"].value = 0
        land["u_tint"].value = (0.0, 0.0, 0.0, 0.0)
        land["u_alpha"].value = 1.0
        if land_vao is not None:
            land_vao.render(moderngl.TRIANGLES)
        if rock_vao is not None:
            rock["u_mine"].value = 1.0 if state["mine"] else 0.0
            if state["cutaway"]:
                ctx.front_face = "ccw"
                ctx.cull_face = "back"
                ctx.enable(moderngl.CULL_FACE)
            rock_vao.render(moderngl.TRIANGLES)
            ctx.disable(moderngl.CULL_FACE)
        state["drawn"] = 0
        if state["objects"] and obj_vao is not None:
            if culling and state["cull"]:
                cmds, many = world.visible(_planes(mvp), eye, scale, least)
                if many:
                    world.indirect.write(cmds.tobytes())
                    obj_vao.render_indirect(world.indirect, moderngl.TRIANGLES,
                                            count=many)
                    state["drawn"] = int(cmds[:many, 1].sum())
            else:
                for d in world.by_mesh:
                    obj_vao.render(moderngl.TRIANGLES, vertices=d["elems"],
                                   first=d["first"], instances=d["count"])
                state["drawn"] = world.instances
        if pins and state["places"]:
            pins["vao"].render(moderngl.TRIANGLES, vertices=pins["elems"],
                               instances=pins["count"])
        # Liquid last, and see-through: it is a surface over the ground rather
        # than a lid on it, so what is under it has to be drawn first and has
        # to stay visible. Depth is read but not written, or the far side of a
        # lake would cut out the near side of it.
        if state["water"]:
            ctx.enable(moderngl.BLEND)
            ctx.depth_mask = False
            for wtr in world.water:
                wet["u_shallow"].value = wtr["shallow"]
                wet["u_deep"].value = wtr["deep"]
                wtr["vao"].render(moderngl.TRIANGLES)
            ctx.depth_mask = True
            ctx.disable(moderngl.BLEND)

        # -- the readout ----------------------------------------------------
        state["n"] += 1
        if now - state["t"] >= 0.25:
            state["fps"] = state["n"] / (now - state["t"])
            state["ms"] = 1000.0 * (now - state["t"]) / max(1, state["n"])
            state["n"], state["t"] = 0, now
        p = cam.pos
        about = [("read", "world", "scrap mechanic survival")]
        if world.meta.get("floor"):
            about = [("read", "floor", world.meta["floor"])]
        # A floor's heights are its rock's: the open ground is only a scrap.
        if world.cave_box is None:
            rise = (world.meta["lo"], world.meta["hi"])
        else:
            rise = (world.cave_box[0][1], world.cave_box[1][1])
        about += [
            ("read", "cells", "%d x %d" % (world.meta["cellsX"],
                                           world.meta["cellsY"])),
            ("read", "relief", "%d to %d m" % tuple(int(round(v))
                                                   for v in rise)),
        ]
        if world.cave is not None:
            about += [
                ("read", "rock", "%s triangles" % format(world.cave_tris, ",d")),
                ("read", "sample", "%d m" % world.cave_step),
                ("read", "cut", "off" if state["cut"] is None
                 else "%.0f m" % state["cut"]),
            ]
        controls = ["wasd  fly", "shift  faster", "wheel  speed",
                    "e / q  up, down", ("o  objects", state["objects"]),
                    ("l  water", state["water"]), ("p  places", state["places"]),
                    ("c  draw it all", not state["cull"])]
        if world.cave is not None:
            controls += [("k  cutaway", state["cutaway"]),
                         ("[ ]  cut", state["cut"] is not None)]
            if world.cave_dug:
                controls.append(("g  your digging", state["mine"]))
        controls += ["f12  save a frame", ("tab  mouse free", not state["grab"]),
                     "esc  close"]
        picks = [("pick", i + 1) + ((c, False) if isinstance(c, str) else c)
                 for i, c in enumerate(controls)]
        blocks = [
            ("tl", name, about),
            ("tr", "readout", [
                ("read", "frame", "%.1f ms" % state["ms"]),
                ("read", "fps", "%.0f" % state["fps"]),
                ("read", "drawn", "%s of %s"
                 % (format(state.get("drawn", 0), ",d"),
                    format(world.instances, ",d"))),
                ("read", "groups", format(world.groups, ",d")),
                ("read", "triangles", format(world.triangles + world.land_tris
                                             + world.cave_tris, ",d")),
                ("read", "speed", "%.0f m/s" % cam.speed),
                ("read", "east", "%.0f m" % p[0]),
                ("read", "south", "%.0f m" % p[2]),
                ("read", "height", "%.0f m" % p[1]),
            ]),
            # A legend, not a status: only the things that are actually on or
            # off read as live, so the block does not flicker under the hands
            # of whoever is flying.
            ("bl", "controls", picks),
        ]
        ticker = state.get("said") or (
            "terrain %.2f s  ·  objects %.2f s  ·  upload %.2f s"
            % (world.t_terrain, world.t_objects, t_upload))
        if hud.build(w, h, blocks, ticker):
            if hud_tex is None or hud_tex.size != (w, h):
                if hud_tex is not None:
                    hud_tex.release()
                hud_tex = ctx.texture((w, h), 4, hud.rgba.tobytes())
                hud_tex.filter = (moderngl.NEAREST, moderngl.NEAREST)
            else:
                hud_tex.write(hud.rgba.tobytes())
        if hud_tex is not None:
            ctx.disable(moderngl.DEPTH_TEST)
            ctx.enable(moderngl.BLEND)
            hud_tex.use(0)
            hudp["u_hud"].value = 0
            hud_vao.render(moderngl.TRIANGLES)

        if state.pop("grab_shot", False):
            where = _shot_path(name, state["shots"])
            _save_frame(ctx, w, h, where)
            state["said"] = "wrote %s" % os.path.basename(where)

        state["frames"] = state.get("frames", 0) + 1
        # Leave the loop rather than closing the window from inside a draw:
        # the frame still has to be shown, and a window closed mid-draw has no
        # context left to show it with.
        if frames and state["frames"] >= frames:
            if shot:
                _save_frame(ctx, w, h, shot)
                took["shot"] = shot
            pyglet.app.exit()

    took = {"terrain": world.t_terrain, "objects": world.t_objects,
            "upload": t_upload, "instances": world.instances,
            "draws": world.groups,
            "triangles": world.triangles + world.land_tris + world.cave_tris,
            "caves": world.cave_tris,
            "placed": (payload["objects"] or {}).get("stats", {}).get("placed", 0)}

    started = time.time()
    pyglet.clock.schedule_interval(lambda dt: None, 1.0 / 1000.0)
    pyglet.app.run(interval=0 if not vsync else None)
    if not win.has_exit:
        win.close()
    took["frames"] = state.get("frames", 0)
    took["seconds"] = time.time() - started
    took["fps"] = took["frames"] / took["seconds"] if took["seconds"] else 0.0
    return took
