# Changelog

## 2.4

**The floors are drawn from their rock.** A floor used to be drawn from its
tiles' layers — where a cave tile went and how deep — which says where the
workings are and nothing about their shape. Now the rock itself is read: every
tile's voxels where the grid laid it, the generator's tunnels carved through it
the way `carve_tunnels.lua` carves them, and the player's own changes from the
save on top. The map of a floor is the highest floor with room to stand on it,
a metre to the pixel, coloured with the rock the game paints there — the
material sets and their surface tints come out of the game's files, not out of
a palette typed in here — and darkened where it is shut in.

**What you dug is on the map**, hatched in pink. A save writes the voxels round
a change back as well, as they were, so only the ones whose density moved
count: 7,513 voxels of the 8,329 a Mining Hub's rows rewrite.

**The underground in 3D.** The 3D page of a floor meshes the surface where the
rock meets the air and flies through it: the cutaway takes the roofs off from
above, a cut plane (`[` `]`) goes down through the floor to the caves under the
caves, the depth can be tinted, and the player's digging is a switch. Up to 1.6
million triangles of rock go into a page, at the finest of 1, 2, 4 or 8 metres
a sample that fits (`--cave-step` to choose), packed as one deflated stream of
deltas: the Mining Hub is 1.2 million triangles at two metres.

**And in the window.** `--fly --floor N` opens a floor instead of the surface,
rock and all, with the same cutaway (`K`), cut (`[` `]`) and digging (`G`).

`--no-rock` draws a floor from its tiles as 2.3 did; a floor whose rock will not
read falls back to that by itself, and says so.

**The window looks like what it makes**: black, grey and red, in the pages'
monospace. What to make is one choice — a map page, a 3D page or a picture —
where it used to be two tick boxes that undid each other, and every option has a
line under it saying what it does. One that does nothing for what you picked,
like shading for a 3D page, is greyed out.

**The ground in 3D is as sharp as the map it was drawn from.** The colour went
up capped at 4096 texels, which threw away more than half of a world drawn at
fine; it goes up whole now and only comes down on a card that cannot take it.
Close up a texel is drawn as a crisp square the way the flat map draws its
pixels, rather than smeared across the screen, and the relief too fine for the
height texture rides in the colour's alpha for the sun to light.

**Name a map before it is made** (#1). The window has a file name box under the
folder: leave it empty for the world's own name, or type one to keep the map
you have and make another beside it — the floor pages and the lift links
between them take the name too. The line under it says what will be written,
and a map that is already there is never replaced without asking.

**The ground runs on from tile to tile the way the game's does.** The save's
corner heights were joined corner to corner across every cell, which put a crease
along every cell border, and its cliff levels were read as one per cell and
smeared across the corners, which stood a ledge along the grid wherever a
plateau began. Both are the game's own arithmetic now, transcribed from its
terrain script: Bezier patches from the middle of one cell to the next, flat
across roads, level terraces round a tile's FLATTEN nodes, a cell lifted by its
lowest cliff corner as one block. Props, the point-height `edit --ground` uses
and lake water all ride the same relief. Checked against the script written out
a second time, point by point.

The test suite is 233 checks, 121 of them new: the voxel reader, the plan, the
mesh and its round trip through the page on rock made up for the purpose, the
relief against the game's terrain script, and the names a map is written under.

Fixed:

- A tile's water is a box, and where the box ran on past its cave it was drawn
  in solid rock. With the rock read, water shows only where there is open space
  at its surface, and a pool on a floor's own rock is in the 3D page too.
- Assets with no collision mesh are drawn from their art, and some art is not a
  surface: a cave pool's sheet of water, a lamp's cone of light, a decal. Those
  parts are left out now rather than drawn as pale slabs.
- A prop at the edge of a cave threw its shadow out across the solid rock.
- A floor's page opened fitted to the whole floor, which for the Mining Hub is
  two kilometres of rock with the workings small in the middle of it.
- A relief that starts a hair below zero no longer reads "-0".

## 2.3

**It can move things now.** Everything before this read a save and never wrote
to it. `ScrapMap.exe edit` writes: number what is standing in a world with
`--list`, then put one somewhere else with `--to`, shift it with `--by`, turn it
with `--turn`, or set it down on the terrain with `--ground`. A creation goes
whole — a car's chassis and every wheel behind a bearing are separate bodies and
they travel together — and it lands where you said rather than near it.

It writes `<world> (edited).db` beside the original, and the save you have played
is never opened for writing unless `--in-place --yes` says so in as many words.

**A bed moves with the bed.** The game writes a bed down twice: once as the
block it is, and once as a record of its own in script storage, which is where
you wake up. Both are the same bed, so both move — the record names the very
child shape it is, so which creation it belongs to is a lookup rather than a
guess about what happens to be standing near it. Beacons the same. What nothing
can follow, a quest marker or a lift, it says out loud instead of leaving you to
discover it.

**The world in a window.** `--fly` opens the solid view on OpenGL instead of
writing a page. It is the same world — page and window are built from one
payload, so neither can show something the other would not — and what differs is
the last step: the page has to fold every instance into itself as base64 text,
which for a 9.2 × 7.2 km world is 9.6 seconds and 51.9 MB before a browser has
even opened it, where the window is drawing in 1.2 and writes nothing at all.
WASD to fly, `O` and `L` to drop the objects and the water, `--frames` and
`--shot` to measure it rather than fly it.

The page stays exactly where it was. It is the one you can send to someone, and
it is where the legend, the search and the places live.

**One look for everything on a screen**: dark, monospace, ruled
into columns, one accent colour that only ever marks the live thing. The
window's overlay is drawn to it literally — hairlines are one pixel and 12px
type is 12px type — and it is what the pages will be moved onto next.

**How high the ground is at one point**, which is what `--ground` sets things on:
worked out under all of a creation rather than under its middle, because a bridge
put down by its middle has one end in the hillside.

**A test suite.** 58 checks, run against the saves and the game install on the
machine that runs them. What they measure here: only the moved bodies' rows
change, the r-tree agrees with every record in the file (2,600 of 2,600), no
other table changes, the database is sound afterwards, and exactly one storage
row of 20,781 moves with the bed.

Fixed:

- One value blob in twenty saves would not decode — a userdata kind whose width
  was not in the table. Measured against the blob's own end, where 4 bytes is
  the only width of the six tried that lands the decode exactly on it. Every
  `LUA` blob on this PC now reads: 32,905 of 32,905.

## 2.2

**What the save holds.** A map used to be the world as the generator made it.
It carries what is standing in it now as well: every creation and every
structure, block by block, in the colours they were painted, along with the
beds, the beacons and the quest markers. All of it comes out of the save's own
bodies, so it is where the game put it rather than where a tile says something
should be.

**Yours, kept apart from the world's.** The places legend has a heading for
each, so ticking Yours on its own gives you what you built and nothing else; and
the solid view draws your vehicles, your builds, your loose creations and what
you welded down as four separate things that come and go one at a time.

**The value reader is finished.** Positions, rotations, colours and the game's
object handles were tags it did not know, so any part of a save holding one was
skipped. Widths measured against 4,824 real blobs from six saves.

Fixed:

- Where you died went missing. The only record of it in a save is the bag you
  dropped, and the game's respawn manager takes a bag off its list the moment
  the cell holding it loads. The bag itself is read out of the world instead,
  which is there for as long as the bag is.
- A death of yours and a robot's read alike in the list. They are named apart
  now: the hundred the game remembers are robots, and yours says so.

## 2.1

**Places.** Both maps now name what is in your world — warehouses, the silo
district, the ruined city, the stations, the minidungeon entrances, every
builder quest — read from the tiles themselves rather than from a hand-written
list. Tick kinds off in the legend, search them, click one to go there, tick it
when you have been.

**Spoilers off by default.** A map opens showing where places are, not what
they are. `N` names them.

**The page got out of the way.** Five panels became one bar with three tabs,
all closed to start; `H` hides even that.

**Performance mode.** When the view cannot keep up it gives back detail until
it can, and takes it back when the view is still.

**Linux.** `./make-map.sh`. Saves are found inside the game's Proton prefix,
across every Steam library, and paths are matched case-insensitively where the
filesystem cares.

Fixed:

- Dragging up and down panned the wrong way.
- Modded worlds came out purple: only the game's own folders were searched, so
  a world built on a terrain mod had no tiles it could find. Workshop items and
  local mods are read too.
- `--no-objects` wrote pages with object controls that did nothing.
- Typing in the search box drove the camera.

## 2.0

The world in three dimensions: real height, real water, and every object the
generator placed as its own geometry at its own place, size and angle — 99.95%
of the 2.74 million things a world stands up.

Fixed a rounding fault in the dry-water marker that had quantised every world
flat, collision meshes in FBX that were being dropped, and detail settings that
never reached the ground.
