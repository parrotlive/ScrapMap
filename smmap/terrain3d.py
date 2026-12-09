"""Turn a finished render into the handful of textures a 3D view needs.

The flat map and the solid one are made of the same three things: what colour
the ground is, how high it is, and where the water stands. render() folds the
last two into the first as shading; this takes them before that happens and
packs them for a GPU instead.

Colour keeps the resolution it was drawn at, because it is what you actually
look at. Height does not: a 9 km world at two metres per pixel is a sixteen
megapixel grid, and no browser wants thirty million triangles. It is reduced by
a whole-number factor to something a card can chew through, which is enough for
the shape of the land -- the detail that reduction would lose is in the colour
image, still at full resolution, draped over the top.

Ground is averaged as it shrinks and props are maxed. Averaging a warehouse
with the field it stands in leaves a bump a metre high, and the buildings
standing up is most of the point of looking at the world in 3D.
"""

import numpy as np

from .detail import NO_LIQUID

# Height is packed into an 8-bit RGBA texture, which is the only kind every
# WebGL2 device is guaranteed to be able to sample: red and green are the solid
# surface as a 16-bit fraction of the world's height range, blue and alpha are
# the liquid surface in the same range.
#
# The liquid half gives up its bottom two bits to the kind of liquid it is,
# leaving fourteen for the level. Over the couple of hundred metres a world
# spans that is still a centimetre, and water is flat.
KIND_BITS = 2
LEVEL_MAX = (1 << (16 - KIND_BITS)) - 1        # 16383
# Level 0 is not a low level, it is no liquid at all, so levels start at 1.
LEVEL_SPAN = LEVEL_MAX - 1                     # 16382

# "There is no ground here at all", which the overworld never says and the
# underground says about most of every floor. A liquid level of nothing and a
# liquid kind of three: there are three kinds of liquid, numbered from zero, so
# the fourth number the two kind bits can hold is not otherwise reachable.
VOID_MARK = 3

# Cap for the two textures, in texels on the long side. The height cap is what
# the shape of the land is worth: at this size a full 9 km world gets a height
# every twelve metres, which is enough for a warehouse to still be a box rather
# than a bump, and it costs a couple of megabytes in the page. The colour is
# what you see when you get close, so it goes up at the detail it was drawn at:
# a full world at fine is 9216 texels across, a metre each, and capping it at
# 4096 threw more than half of that away. The cap left is what WebP can hold;
# the page and the window bring it down themselves on a GPU that cannot take it.
HEIGHT_TEXELS = 1536
COLOUR_TEXELS = 16383

# What the detail setting is worth to the ground itself. A fixed cap makes the
# ground mesh the same at every setting -- asking for fine and asking for normal
# both land on 1536 and give the same land, and the extra time buys nothing you
# can see. The cap follows the resolution instead, so quick is cheaper, fine is
# finer, and the floor and ceiling keep either end sensible.
HEIGHT_TEXELS_MIN = 1024
HEIGHT_TEXELS_MAX = 3072
REFERENCE_PX = 32


def texel_target(r):
    """The height-texture cap for a render, from the resolution it was made at.

    Everything that lays the world out must agree on this -- the height, the
    prop heights, the colour's padding and the extent the objects are placed
    against -- or the ground and the things standing on it drift apart.
    """
    px = getattr(r, "px", REFERENCE_PX) or REFERENCE_PX
    scaled = int(round(HEIGHT_TEXELS * px / float(REFERENCE_PX)))
    return max(HEIGHT_TEXELS_MIN, min(HEIGHT_TEXELS_MAX, scaled))

# The relief finer than the height texture can hold. At fine a full world has
# a height every three metres and a colour every one, and what is in between --
# the lip of a crater, the ruts in a field -- is what makes the flat map look
# sharp, so it rides in the colour's alpha, which nothing else uses, and the
# page lights it with whatever sun it has. 160 is level with the coarse surface;
# each step of alpha is RELIEF_RANGE / RELIEF_SCALE metres, so it reaches a
# metre up and 1.7 down, which holds all but the last percent of it. Anything
# further off is a cliff, which the coarse surface carries itself.
RELIEF_ZERO = 160
RELIEF_SCALE = 95.0
RELIEF_RANGE = 1.0
RELIEF_CLIFF = 3.0

# The tallest prop the shadow texture can describe. Nothing the world generator
# places comes near it -- the silo is the tallest thing in a survival world and
# it is well under forty metres.
PROP_CEILING = 64.0


def _blocks(h, w, target):
    """Reduction factor and result shape for shrinking (h, w) to <= target.

    The factor is whole and shared by both axes so that texels stay square, and
    it is rounded up rather than to nearest, so that the target is a cap the
    result cannot go over -- a world a little larger than the cap must come
    down to half of it, not sit above it. The shape is then rounded up in turn,
    so the reduced grid covers the map and a little over rather than cropping
    it.
    """
    f = max(1, -(-max(h, w) // target))
    return f, -(-h // f), -(-w // f)


def _pad(a, f, dh, dw):
    """Edge-extend an array so a f x f block reduction divides it exactly.

    At most f - 1 rows and columns are added -- three, on the world this is
    tuned for -- so the world the viewer lays out is a fraction of a percent
    wider than the one that was rendered. Both textures are padded the same
    way, so they still line up with each other exactly, which is what matters.
    """
    pad = [(0, dh * f - a.shape[0]), (0, dw * f - a.shape[1])]
    pad += [(0, 0)] * (a.ndim - 2)
    if not any(p[1] for p in pad):
        return a
    return np.pad(a, pad, mode="edge")


def _reduce(a, f, dh, dw, how):
    """Block-reduce a padded 2D array by f, taking the mean or the max."""
    b = _pad(a, f, dh, dw).reshape(dh, f, dw, f)
    return b.mean(axis=(1, 3)) if how == "mean" else b.max(axis=(1, 3))


def _sea_level(water):
    """The level most of the world's water stands at, or None if it has none.

    Only used to place the camera and to draw the sky's reflection, so a rough
    answer from rounded metres is plenty.
    """
    wet = water[water > NO_LIQUID]
    if not wet.size:
        return None
    vals, n = np.unique(np.round(wet, 1), return_counts=True)
    return float(vals[int(np.argmax(n))])


def extent(r, target=None):
    """What the textures will cover on the ground, in metres, padding included.

    The same answer height_texture gives, without packing a texture to get it,
    for callers that only need to know how big the world is laid out.
    """
    target = target or texel_target(r)
    f, dh, dw = _blocks(r.height_map.shape[0], r.height_map.shape[1], target)
    mpp = 64.0 / r.px
    return dw * f * mpp, dh * f * mpp


def _ground(r):
    return np.nan_to_num(r.height_map.astype(np.float32), nan=0.0,
                         posinf=0.0, neginf=0.0)


def _top(r):
    return (np.zeros(r.height_map.shape, np.float32) if r.top_map is None
            else np.maximum(r.top_map.astype(np.float32), 0.0))


def prop_texture(r, target=None):
    """How far the props stand above the ground, a byte a texel.

    Only the shadow pass wants this. When the props are drawn as real meshes
    they are no longer part of the ground, so the ground mesh must not have
    their bumps in it -- but their shadows should still fall across the land,
    and a shadow does not need a millimetre. A byte over sixty-four metres is a
    quarter of a metre, and over most of a world it is zero, which is why the
    whole thing costs a few tens of kilobytes.
    """
    target = target or texel_target(r)
    f, dh, dw = _blocks(r.height_map.shape[0], r.height_map.shape[1], target)
    top = _reduce(_top(r), f, dh, dw, "max")
    return np.round(np.clip(top / PROP_CEILING, 0.0, 1.0) * 255.0).astype(np.uint8)


def _spread(a, into, passes=3):
    """Push the values at the edge of a region a little way into the empty part.

    Only the texels immediately beside real ground are ever looked at -- the
    viewer throws the rest away -- but they are looked at through a bilinear
    filter, so if they hold the bottom of the world the ground slumps into the
    hole over its last texel. Filling them with the ground beside them keeps the
    surface flat right up to where it stops.
    """
    out = np.where(into, np.nan, a)
    for _ in range(passes):
        gaps = np.isnan(out)
        if not gaps.any():
            break
        total = np.zeros_like(out)
        count = np.zeros_like(out)
        for shift, axis in ((1, 0), (-1, 0), (1, 1), (-1, 1)):
            n = np.roll(out, shift, axis)
            ok = ~np.isnan(n)
            total += np.where(ok, n, 0.0)
            count += ok
        fill = np.divide(total, count, out=np.zeros_like(out), where=count > 0)
        out = np.where(gaps & (count > 0), fill, out)
    return np.where(np.isnan(out), a, out)


# How far ground the rock's mesh stands on is let down, so the mesh is what
# is seen and the land under it is not. A metre and a half clears the mesh's
# own rounding at the coarsest step a floor is meshed at.
SINK = 1.5


def height_texture(r, target=None, props=True, void=None, sink=None):
    """Pack the render's height fields into an (dh, dw, 4) uint8 array.

    Returns the array and the numbers needed to read it back: the world height
    the texture's 0 and 1 stand for, how many metres a texel covers, and how
    much of the map the padding added.

    ``props`` puts what stands on the ground into the ground, which is what the
    map does and what a viewer with no other way to show a building wants. Turn
    it off when the buildings are going in as real geometry, or the world gets
    each of them twice: once as a mesh and once as a lump under it.

    ``void`` is a mask of where there is no ground to draw. The overworld has
    none: every one of its cells is somewhere, even if that somewhere is the
    sea. A floor of the underground is mostly rock that was never dug, and rock
    is not a surface -- so it is marked, and the viewer cuts it out rather than
    drawing a lid over the workings.
    """
    target = target or texel_target(r)
    ground = _ground(r)
    if sink is not None and sink.any():
        ground = np.where(sink, ground - SINK, ground)
    top = _top(r) if props else np.zeros(ground.shape, np.float32)
    water = r.water_level.astype(np.float32)
    kind = r.water_kind

    h, w = ground.shape
    f, dh, dw = _blocks(h, w, target)

    # The land keeps its average height and whatever stands on it keeps its
    # full height: see the module docstring.
    solid = _reduce(ground, f, dh, dw, "mean") + _reduce(top, f, dh, dw, "max")
    # A block holding any water at all is water. That floods the shoreline by
    # up to one texel, and the shader takes it straight back off again by
    # refusing to draw water that the solid surface already stands above.
    surf = _reduce(water, f, dh, dw, "max")
    kinds = _reduce(kind.astype(np.float32), f, dh, dw, "max").astype(np.uint8)

    # A texel is nothing only if none of the block behind it was anything, so
    # the workings keep their outermost texel rather than losing it to rounding.
    hole = None
    if void is not None and void.any():
        real = _reduce((~void).astype(np.float32), f, dh, dw, "max") > 0.5
        if not real.all():
            hole = ~real
            solid = _spread(solid, hole)

    wet = surf > NO_LIQUID
    live = solid if hole is None else solid[~hole]
    if live.size:
        lo = float(live.min())
        hi = float(live.max())
    else:
        # Nothing to draw at all: a floor whose rock is all mesh, with no
        # tile ground anywhere open to the air. The texels are still packed,
        # every one of them void, and need some range to be packed in.
        lo = hi = 0.0
    if wet.any():
        lo = min(lo, float(surf[wet].min()))
        hi = max(hi, float(surf[wet].max()))
    # A dead flat world would divide by zero, and a range of a few metres
    # quantises so finely that the packing is wasted; a metre either way costs
    # nothing and avoids both.
    lo, hi = lo - 1.0, hi + 1.0

    span = hi - lo
    q = np.clip((solid - lo) / span, 0.0, 1.0)
    q = np.round(q * 65535.0).astype(np.uint32)

    level = np.zeros((dh, dw), dtype=np.uint32)
    if wet.any():
        t = np.clip((surf[wet] - lo) / span, 0.0, 1.0)
        level[wet] = 1 + np.round(t * LEVEL_SPAN).astype(np.uint32)
    packed = (level << KIND_BITS) | np.minimum(kinds, (1 << KIND_BITS) - 1)
    if hole is not None:
        packed[hole] = VOID_MARK

    out = np.empty((dh, dw, 4), dtype=np.uint8)
    out[:, :, 0] = (q >> 8).astype(np.uint8)
    out[:, :, 1] = (q & 255).astype(np.uint8)
    out[:, :, 2] = (packed >> 8).astype(np.uint8)
    out[:, :, 3] = (packed & 255).astype(np.uint8)

    mpp = 64.0 / r.px
    return out, {
        "lo": lo,
        "hi": hi,
        "metresPerTexel": f * mpp,
        # Metres of fine relief per unit of the colour's alpha.
        "relief": 255.0 * RELIEF_RANGE / RELIEF_SCALE,
        # What the textures span on the ground, padding included. The mesh is
        # laid out over this, so it is the size the world is drawn at.
        "spanX": dw * f * mpp,
        "spanY": dh * f * mpp,
        "texW": dw,
        "texH": dh,
        # The overworld sits in an ocean that carries on past its edge, and the
        # page draws one so the world does not read as a slab on a table. A
        # floor of the underground has no such thing: past the edge of the
        # workings there is rock, and past the edge of the floor there is more
        # rock. Saying there is no sea is what stops a sheet of water being laid
        # under the whole of it.
        "sea": None if hole is not None else _sea_level(water),
    }


def _soften(a):
    """The two passes of box blur the flat map takes before its hillshade, so
    the slope of the corner heights does not print a 64 m grid; done in place
    a row and a column at a time, which a fine world has the memory for."""
    for _ in range(2):
        b = a.copy()
        b[1:] += a[:-1]
        b[:-1] += a[1:]
        b[0] += a[0]
        b[-1] += a[-1]
        b[:, 1:] += a[:, :-1]
        b[:, :-1] += a[:, 1:]
        b[:, 0] += a[:, 0]
        b[:, -1] += a[:, -1]
        b *= 0.2
        a = b
    return a


def relief_alpha(r, f, dh, dw):
    """The ground's fine relief, as an alpha channel for the colour texture.

    What is left of the ground once the height texture has had its share: the
    height texture is the ground's block mean, which the page reads back
    bilinearly, so that is what comes off. None when the two textures are the
    same size and there is nothing left over.
    """
    from PIL import Image

    if f <= 1:
        return None
    g = _soften(_ground(r))
    coarse = _reduce(_ground(r), f, dh, dw, "mean").astype(np.float32)
    up = np.asarray(Image.fromarray(coarse, "F").resize((dw * f, dh * f),
                                                         Image.BILINEAR))
    d = _pad(g, f, dh, dw) - up
    del g, up
    d[np.abs(d) > RELIEF_CLIFF] = 0.0
    d *= RELIEF_SCALE / RELIEF_RANGE
    d += RELIEF_ZERO
    return np.clip(np.round(d), 1, 255).astype(np.uint8)


def colour_texture(r, cap=COLOUR_TEXELS):
    """The unshaded ground colour as a PIL image, padded to match the height.

    Padded, and then reduced only if it is larger than a GPU is obliged to
    accept. The 3D view does its own lighting, so what goes up is the colour
    before render() shaded it, with the relief too fine for the height texture
    in its alpha (relief_alpha) for the page to light.
    """
    from PIL import Image

    f, dh, dw = _blocks(r.albedo.shape[0], r.albedo.shape[1], texel_target(r))
    rgb = _pad(r.albedo, f, dh, dw)
    alpha = relief_alpha(r, f, dh, dw)
    img = (Image.fromarray(rgb) if alpha is None
           else Image.fromarray(np.dstack([rgb, alpha]), "RGBA"))
    if max(img.size) > cap:
        k = cap / float(max(img.size))
        img = img.resize((max(1, int(round(img.width * k))),
                          max(1, int(round(img.height * k)))),
                         Image.LANCZOS)
    return img


def payload(r, cd, objects=False, void=None, sink=None):
    """Everything the page needs about the world, ready to be JSON'd."""
    hx, meta = height_texture(r, props=not objects, void=void, sink=sink)
    meta.update({
        "propCeiling": PROP_CEILING,
        "seed": str(cd.get("seed", "?")),
        "cellsX": r.w,
        "cellsY": r.h,
        # Cell coordinates of the map's north-west corner, so the readout can
        # name a place the same way the flat map does.
        "x0": r.x0,
        "y1": r.y1,
        "metresPerCell": 64.0,
    })
    return hx, meta
