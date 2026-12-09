# How it works

Notes for anyone who wants to know what is going on inside, or wants to
work on it. Using it is in [usage.md](usage.md).

## Why this exists

Scrap Mechanic already has map tools, and good ones. The `cells.json` mappers
are how most people first saw their world from above, and the hand-made tile art
in them is lovely — someone sat down and drew every one of those tiles. This is
not meant to replace them or to compete with them. It takes a different road to
the same place, and the two are worth having for different reasons.

Those tools ask the game what it generated: you patch `terrain_overworld.lua`
and `tile_database.lua`, load the world once so it writes a `cells.json`, and the
page draws that dump against a library of tile images.

This one never runs the game. It reads the save and the game's own data files —
the terrain heightmaps, the material weights, the asset meshes — and draws the
ground and everything standing on it from those. Which buys less setup and a
tile for every tile, and costs the character of artwork someone chose by hand:
what you get here is computed, not drawn.

|                     | `cells.json` mappers          | this                            |
| ------------------- | ----------------------------- | ------------------------------- |
| Reads               | a dump from the running game  | the save and the game's files   |
| Setup               | patch two Lua files, load once | none                           |
| Look                | hand-drawn tile art           | computed from textures and meshes |
| Coverage            | the tiles that have art       | every tile in the world         |
| Serving             | a web server, or inline it     | one self-contained HTML file    |

If you want a map that looks the way an artist meant it to, use those. If you
want one that shows exactly what the generator put in your world, without setting
anything up, this is that.

## Reading the game

Everything below was recovered from the save format and the game's data files;
there is no third-party dependency for reading either.

**The save** (`.db`) is SQLite. Every BLOB shares one envelope — 16-byte uid,
`u16` key length, key, `u16` world id, `u8` flags, `u32` compressed size — around
a raw LZ4 block (`lz4.py`).

**The cell grid** is a `LUA` value blob in `ScriptData`, written by
`sm.terrainData.save()`. It is bit-packed rather than byte-aligned: an 8-bit tag
then a payload, where a table is `count` + one "is array" bit + a signed start
index (which is how the grid stores negative world coordinates), and a string
realigns to a byte boundary before its text. `smlua.py` decodes it into the
`uid` / `rotation` / `xOffset` / `yOffset` / `elevation` / `cliffLevel` grids for
every cell in the world. Tile UUIDs are stored byte-reversed.

**Which world is which.** A save holds more than one: the overworld, each
warehouse, and each floor of the underground the player has taken the lift to,
all numbered in the order they were first opened and all written by the same
`sm.terrainData.save()`. `GenericData` carries a descriptor per world — a 32-bit
word then three `u16`-length-prefixed strings: the script that generates it, the
class name, and the JSON it was created with. So the overworld says it is the
overworld and a floor says which floor it is, and nothing has to be guessed from
an id (`savefile.py`).

**The floors under it** are the same grid again with a third axis folded into
it (`underground.py`). A floor is sixteen chunks of sixteen metres tall, four
chunks to a cell, so a cell is a column rather than a square, and beside `uid`
it carries `caves`, `pockets`, `spawners` and — per world — `tunnels`. The caves
and pockets are packed one to an integer, laid out by `AddCaveCellData` and
`AddPocketCellData` in the game's own `chunk_raster.lua`: a tile index, a height
in chunks, a size, an offset into the tile and a rotation, with the cave's
offsets counted in cells and the pocket's in chunks, which is why a pocket can
sit a quarter of the way into a cell and a cave cannot. The tunnels are
polylines in metres with the seam they were dug for on each.

**The rock** of a floor is voxels, a byte and a cubic metre each: a density
from 0 (air) to 31 (solid) in the low five bits and which of the floor's eight
rocks it is in the top three (`voxels.py`). A tile carries its voxels cell by
cell, one LZ4 block of 16 m chunks; a floor starts as nothing but bedrock, the
tiles' voxels go in where the grid laid them, and the generator's tunnels are
carved the way `carve_tunnels.lua` carves them, as convex hulls swept along a
spline (`tunnels.py`). What you dug is in the save, a row of changes per chunk:
flags and bit masks in Morton order saying which voxels, then their new
densities, five bits each in one kind of row and a whole byte in the other. A
save writes the voxels round a change back as well, as they were, so only the
ones whose density moved count as yours. The colours are the floor's own voxel
material set: the tint of each rock's floor, wall and ceiling surface
(`voxelmats.py`).

The plan is read off that rock a 16 m strip at a time (`cavemap.py`). The 3D
surface is Naive Surface Nets over it (`mesher.py`), meshed a column of chunks
at a time, so a floor of any size never has more than one column of rock in
hand; `caves3d.py` colours it, works out how shut in every vertex is, and packs
it for the page as one deflated stream of deltas that the browser inflates
itself.

**The terrain** comes from the game's `.tile` files (`tiles.py`). Each holds six
LZ4-compressed LOD levels; a level is `(S/2+1)²` float32 heights followed by `S²`
cells of eight `uint8` material weights, with S = 65 down to 3. That grid is a
fixed 65x65 per tile whatever the tile measures on the ground — one sample a
metre for a 64 m meadow, one every eight for a 512 m point of interest, and for
the Silo District not even that: its whole-tile grid is empty.

**The real ground for those** is one grid per 64 m cell, sitting base64'd and
LZ4'd in the `.tileson`: 33x33 float32 heights, the same again for the mask the
`.tile` keeps beside them, then 65x65x8 material weights stored plane by plane
rather than interleaved. For a one-cell tile it reproduces the `.tile`'s own
LOD 0 exactly, which is how the layout was pinned down; for a 512 m district it
is sixty-four times the detail, and it is where a point of interest keeps its
roads and its yards. Cells run x fastest — verified by the boundary samples
neighbouring cells share, 8744 of 8744 shared edges matching exactly.

**Colours** are the mean colours of the ground diffuse textures listed in
`Data/Terrain/Materials/gnd_standard_materialset.json`, blended by weight over
the "Grass" base the terrain falls back to where all eight weights are zero
(`palette.py`).

**The structures** are in the same `.tileson`: assets, harvestables and
kinematics with a position in tile metres, an Euler rotation, a scale and a
per-material colour map — and nested prefabs, which is where the bulk of a place
lives. A warehouse is one prefab, the ruined city is 124, and each `.prefab` has
a `.prefabson` of exactly the same shape, so `props.py` walks the tree and
flattens it into one list of world-space placements. It carries rotation and
scale as a matrix rather than as angles, because composing a child's rotation
with a parent's non-uniform scale does not in general give back a rotation and a
scale. Reading only the top level draws the fences and misses the buildings:
expanding the tree takes the ruined city from 1272 placements to 5232.

Each placement is looked up in the game's `.assetset`, `.harvestableset` and
`.kinematicset` databases, which name it and point at a collision mesh
(`assets.py`). The kinematics are the moving furniture — guardrails, doors,
lifts, rails, the drill bots' gantries — and `props.py` had always read them out
of the tilesons; without their own catalogue they had no name and no mesh, so
they were placed and then dropped. A couple of those files are JSON with `//`
comments in them, which is not JSON: the comments come out rather than the file,
because dropping the farming set loses every crop in the world.

`detail.py` reduces that mesh to its extreme points, rotates and
scales them into world space, and fills the outline they project to — deepest
first, and only where the prop stands clear of the ground, so mine workings do
not print through the mountain above them. The colour is the map colour for its
kind — building, road, rock, plant, wreck — carrying 42% of the prop's own
paint, which keeps a town legible instead of noisy. Their heights drive a rim
light and a shadow, which is what makes a warehouse look like a warehouse from a
kilometre up.

**Water** is not a plane at sea level. There is no sea plane: the ocean, every
lake and every pond is a box some tile places, and its surface is the top of
that box — `waterLevel = height + scaleZ * 0.5` in the game's own
`terrain_util2.lua`. Ocean and lake tiles put a 64 x 64 box over each of their
cells with its top at −2 m; a point of interest up on a plateau carries its
canals at whatever height it stands. Such a box has no collision mesh and no
shape of its own, and the only thing marking it out is that its renderable draws
with a water material — seven assets do, from `water` through `oil` and
`chemicals` to `sewerwater`.

Drawing water wherever the ground falls below zero instead looks right at a
glance and is wrong everywhere: ordinary meadow, forest and field tiles ripple a
metre or so either side of zero, so a fifth of every one of them floods. One
world came out with 3905 separate bodies of water, 1627 of them four pixels or
smaller; going by the volumes it has 164, of which 31 are that small. It cuts
the other way too — the excavation mine descends 95 m below the sea and is bone
dry, because nothing ever put water in it.

Dry ground is marked by a level no ground can be under, and that mark must
survive being lifted by the cell it sits in. A sentinel of −1e9 does not: in
float32 it survives a cell elevation of 32 m and does not survive one of 96 m,
so on high ground a dry pixel came out a hair above the sentinel and read as a
lake a billion metres down. That stretched the world's height range from three
hundred metres to a billion, and the 3D view packs its height into sixteen bits
over that range — which quantised every hill in the world to the same number and
laid the whole map out flat. The elevation is now added to the water and not to
the mark that says there is none, and the ground has its relief back: 42,979
distinct heights across a world instead of one.

A body of liquid stops at whatever comes up through it, which is what gives a
pond its shoreline and lets a pier, a canopy or a silo stand in the water rather
than under it. That test needs a prop's height, and a prop's height is a single
number for the whole of it — fine for a silo, wrong for the rock a lake is a
hollow in, which is a bowl forty metres across whose rim breaks the surface. Its
outline covers the lake, so its rim height drains the lake. Comparing the water
surface against the middle of a prop rather than its top tells a pier from a
basin. Ground lying under a water surface and drawn dry anyway falls from 2.0%
of the map to 1.0%, and what is left of that is the mine, the sunken forest
basins and the tree canopies that really do hang over the water.

Three conventions could not simply be read off the formats, so each was settled
by measurement rather than by guessing:

- **The rotation convention** for the tileson's Euler triples. The binary `.tile`
  records store the same placements as quaternions, so matching the two by
  position over 431 assets and searching the orders and signs gives `Rx·Ry·Rz`
  with a mean Frobenius error of 0.0000.
- **How a tile's sample block maps into the image** — flip, transpose and
  rotation direction. Rendering a whole world under all sixteen combinations and
  scoring colour continuity across cell seams: the one used scores 1.4, the next
  best 6.1, against an in-cell reference of 3.3. Coastlines and roads line up
  across cells because of it.
- **That the props share that frame.** Props stand on the ground, so the right
  mapping is the one that puts a tree's foot closest to the terrain beneath it:
  over 146 tiles with relief it is out by 3.9 m, every mirrored or transposed
  alternative by 6.3 m or more.

**The lie of the land** between tiles is the game's own arithmetic
(`elevation.py`), transcribed from `terrain_overworld.lua`. The save's
`elevation` is one height per cell corner, but the game does not run a straight
line from corner to corner — that leaves a crease along every cell border, a
64 m grid printed over the world. It builds control points at the middle of
each cell and of each of its edges, and lays a cubic Bézier patch from the
middle of one cell to the middle of the next, so the slope carries straight on
over every border; a road pulls the curve flat across itself. Around a tile's
`FLATTEN` node the ground eases onto a level terrace, a quarter-metre step,
over twice the node's radius. `cliffLevel` is per corner too, eight metres a
level, and a cell is lifted by the lowest of its four corners as one block: the
cliff tiles carry the climb in their own shape. Props go up by the same lift,
read at their prefab's root, so a building on a slope stays square; a lake's
water is lifted by the cliff alone and lies level. All of it is checked against
the script transcribed a second time, one point at a time, to 1e-14 m. The one
part left out is the game's random flattening of one empty cell in seven, which
hangs on a hash inside the engine.

**Putting something somewhere else.** Where a body is takes three fields of a
plain 60- or 80-byte `RigidBody` record — a footprint, a rotation and a position
— and the game keeps a second copy of the footprint in an r-tree beside the
table, which is how it asks what is near a cell it is loading. The r-tree holds
the record's own four floats bit for bit in 7,499 of the 7,500 bodies in twenty
saves; the exception is one body written as NaN in every float it has, which the
physics lost and whose r-tree row is four NULLs. Two snapshots of one world
hours apart say which bytes a move touches: those three fields, and for a body
that can move its speed. Nothing else in the record changes and nothing outside
it does — a joint holds its two shapes in body-local blocks, so a joined machine
travels whole without a joint being touched.

The footprint is not the shape of the body. It is the physics broadphase's box,
which sits about 1/256 m inside the blocks for a body at rest and 10/256 m
outside them for one still being tracked, and neither margin is anything that
can be derived: rebuilding the box from the blocks lands within half a
millimetre on four fifths of the welded bodies made of plain blocks, and less
often on the rest. So a body that only slides carries its own box along — the
margin the game chose stays chosen, and the move is exact to the last bit a
float32 holds — and a body that turns is given a new one, which a quarter turn
makes exact because it maps a box onto a box, and which is otherwise cut to the
blocks themselves (`place.py`, `savefile.py`).

**What the save remembers about a thing, apart from the thing.** A bed, a
beacon and their like are written twice: as the block, and as a record on one of
`sm.storage`'s channels carrying a position, a rotation and — the part that
matters — the id of the very child shape it is. So which creation a record
belongs to is a lookup rather than a measurement, and a welded body settles the
convention outright: the record's quaternion is the body's own, to the bit, in
every case measured. Moving the body moves the record with it. What the record
holds is where the thing was when the game last wrote it down, which for a bed
slept in on a vehicle can be a kilometre from where the vehicle is now; moving
it keeps it exactly as stale as it was rather than inventing a correction.

Writing one back goes through the whole stack — value codec, LZ4, envelope — so
the standard is the same: **32,905 of 32,905** stored values across twenty saves
decode and re-encode to the blob that was there, which is what makes an edit
that changes one number change one number.

**How high the ground is at a point** (`ground.py`) is the same two things the
map composes, asked one point at a time instead of a world at a time: the tile
filling the cell, turned by the quarter turn the save records for it, and the
save's relief, read through the very object the map reads it through. It is
checked against the map term by term — the relief identical under every point,
and the tile's shape exact at every sample the renderer keeps. The two do differ by about a tenth of a metre where the ground
is steep, and for a reason worth writing down: a map pixel covers two metres,
and where 33 samples go to 32 pixels the renderer keeps the corner sample rather
than averaging the pair.

## Every object as itself

What stands on the ground is not relief in a heightmap. Every object the world
generator placed goes in as its own geometry, at its own place, size and angle:
a warehouse is a box you can walk round, a silo is a cylinder twenty-six metres
up, a district reads as a district from the ground rather than only from above.

The shapes are the game's **collision meshes** — what the game itself collides
against. They are not the art it draws: no textures, fewer faces, and a tree is
a trunk and a cone rather than every leaf. What is here is the real shape of the
real object in the real place, painted the colour the placement says it is.

A collision mesh is written either as a plain `.obj` or as an FBX, and which one
is nothing to do with the asset — it is who exported it. So `fbx.py` reads that
format too, binary and text alike: without it the piers, the rubble piles, the
platforms and half the ruins in a world are placed and then quietly dropped,
which was two hundred of the six hundred kinds of thing a world stands up.

A quarter of everything a world places has no collision mesh at all, because a
player walks straight through it: the sea plants, the buxus, the column shrubs,
the sprouts and the sunflowers. For those the only geometry the game has is the
art, so the art is what goes in — its coarsest level, thinned to its largest
facets, which is enough for undergrowth seen from above and cheap enough to
stand a hundred thousand of. Without it a world comes out mown.

Between them the world goes up whole: of the 2.74 million objects one survival
world places, 99.95% now have geometry, against 62% when only `.obj` was read.
What is left is the invisible collision volumes — the collider cubes and wedges
the game does not draw either.

Meshes are shared and placements are not, which is what makes it affordable: a
world uses a few hundred distinct assets and stands a few hundred thousand of
them about, so each mesh goes up once and each object costs a transform, a
colour and a size — thirty-six bytes. Size is also what decides how far away it
is worth drawing, so a warehouse carries for kilometres and a bush does not,
and that is the whole of the level of detail.

`--objects N` caps how many are carried, biggest first, because this is the one
part of the page that does not fit in a couple of megabytes: about a megabyte
and a half of file per ten thousand objects. The default of 800,000 carries
every object in an ordinary world outright — a full one comes to about fifty
megabytes — and only a very crowded one loses anything, smallest first;
`--objects 0` carries all of them whatever the size, and `--no-objects`
carries none, putting the props back into the ground as relief the way the flat
map does. Objects do not cast shadows on each other — their shadows on the
ground come from the same height field the terrain's do.

It needs WebGL 2, which every current browser has; the flat map needs nothing.

## Layout

```
ScrapMap.exe        the whole thing in one file (built by build_exe.py)
Make map.bat        double-click launcher, for running from the source
make-map.sh         the same, for Linux
build_exe.py        packs it into the executable
smmap/
  app.py            where the packaged program starts
  __main__.py       command line
  edit.py           command line for changing a world
  gui.py            the window
  output.py         writes the page or the image, for all of the above
  discover.py       finds Steam, the game and your saves
  savefile.py       save database reader, and the editor that writes one back
  place.py          body records: where a thing is, and putting it elsewhere
  ground.py         how high the ground is at one point
  elevation.py      the game's relief between tiles: Bezier patches, terraces, cliffs
  smlua.py          'LUA' bit-packed value codec
  bitreader.py      MSB-first bit reader
  bitwriter.py      and its inverse
  lz4.py            LZ4 block codec
  tiles.py          .tile index, LOD decoder, per-cell surface grids
  props.py          .tileson / .prefabson placements, prefab trees flattened
  poi.py            names the places in a world, from the tiles under them
  creations.py      what the save holds that no tile put there
  assets.py         asset, harvestable and kinematic databases, meshes
  fbx.py            binary and text FBX reader, for the meshes not in .obj
  detail.py         rasterises props and pools into a per-tile overlay
  palette.py        terrain and liquid colours
  render.py         map compositing
  underground.py    the floors under a world: their grid, their tiles, their map
  voxels.py         the rock of a floor, voxel by voxel, and what you dug in it
  tunnels.py        the tunnels the generator cut, carved the game's way
  voxelmats.py      what colour each floor's rock is
  cavemap.py        the plan of a floor, read off its rock
  mesher.py         Surface Nets: voxels to a triangle surface
  caves3d.py        that surface to fly through, packed for the page
  viewer.py         self-contained HTML viewer
  terrain3d.py      packs a render's heights and colour into GPU textures
  objects3d.py      collision meshes and world-space instances for the 3D view
  viewer3d.py       self-contained WebGL viewer
  viewergl.py       the same world in a window, on OpenGL
tests/              checks, run with python -m tests
```

There is no fixture for a Scrap Mechanic world, so the checks run over whatever
saves and whatever game install the machine has and say how many of each they
found — `python -m tests`, or `--quick` for one save. A claim like "every row
re-encodes byte for byte" means nothing without the count beside it.

The viewer never hands the whole map to the browser as one transformed element:
sixteen megapixels of it would be a large thing to ask a compositor to scale on
every frame of a drag. Each frame copies only the rectangle that is on screen
into a viewport-sized canvas, which costs the same at any zoom and for any size
of world.

The 3D one carries no geometry at all. Every vertex works out which corner of
which quad it is from its own index and reads its height out of a texture, so
the land can be re-tessellated between a hundred thousand triangles and eleven
million by changing one number, with nothing to rebuild and nothing to send to
the card. Height goes up as a 16-bit number split across two channels of an
ordinary image, which is why it is the one thing in the page that must stay a
PNG: it is data, not a picture, and there is no visually identical smaller
version of it. Shadows are traced once into an offscreen texture when the sun
moves rather than marched again for every pixel of every frame — twice over, in
fact, into two channels: one walk counts the props as part of the ground, which
is what puts a building's shadow on the grass beside it, and one counts only the
land, because a building stands inside its own footprint and would otherwise be
in its own shadow.

The objects reach the page through the same placement reader the flat map uses.
`props.py` already flattens a tile's prefab tree into world-space placements, so
`objects3d.py` walks the same cell-to-tile map `render.py` built, turns each
tile-local position through the cell's own quarter turn — the point-wise version
of the block rotation the flat map applies to samples — and lifts it onto the
ground the way the game does (`elevation.py`), at the root of its prefab. `assets.py` was already opening every collision `.obj`
to find a prop's footprint and keeping only its extreme points; it now keeps the
faces too, which is where the geometry comes from and why nothing new has to be
read off disk to get it.

Making a map opens the save read-only and never writes to it. Only `edit`
writes, and only to a copy unless told `--in-place --yes`.
