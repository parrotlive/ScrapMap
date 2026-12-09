# Using ScrapMap

The full version of what the [README](../README.md) keeps short. How it
reads the game is in [how-it-works.md](how-it-works.md).

## Requirements

Windows, and Scrap Mechanic installed. `ScrapMap.exe` carries its own Python,
numpy and Pillow, so there is nothing else to install.

To run it from the source instead, you need Python 3.8+ and you double-click
`Make map.bat`, which installs `numpy` and `Pillow` the first time if they are
missing.

### On Linux

Run `./make-map.sh` instead — same window, same command line, nothing to
configure. It finds Python, installs `numpy` and `Pillow` the first time, and
falls back to a virtual environment in `.venv` when the distribution refuses to
install into the system Python, which most now do. If `tkinter` is missing it
says which package to install rather than failing at a traceback.

Scrap Mechanic is a Windows game, so Steam runs it under Proton. That changes
where its files are but not what is in them: the saves are the same SQLite, the
tiles are the same tiles. The tool looks inside the game's Proton prefix —
`steamapps/compatdata/387990/pfx/drive_c/users/steamuser/AppData/...` — across
every Steam library, and handles the Flatpak and Debian install layouts, both
spellings of AppData that Wine keeps, and prefixes made before Proton settled
on the `steamuser` account name.

One thing that has no Windows equivalent: Linux filesystems care about case, and
the game's data files refer to each other in whatever case its exporter wrote,
which need not be the case the depot put on disk. Wine hides that from the game;
it does not hide it from a tool reading those files directly, where one wrong
letter silently costs a mesh, a texture, or a whole asset set. Paths that do not
resolve are therefore retried case-insensitively, which costs nothing whenever
they do.

To build the executable yourself:

```
python build_exe.py
```

That makes a throwaway virtual environment under `build/`, fetches PyInstaller
into it and cuts a 30 MB `ScrapMap.exe` from it, which opens its window about
two seconds after you double-click it. Nothing is installed into the Python you
use, and the environment it is cut from holds only what the tool imports.

## The window

Every save on the PC, newest first, with the one you last played picked out.
Detail runs from quick (4 m per pixel) through normal to fine (1 m per pixel,
about a minute and a half for a full world); you can turn off the structures or
the shading, write a plain image instead of a page or a 3D one you can fly
around, and choose where it lands. Detail sets how fine the ground is in 3D as
well — 12, 6 or 3 metres a sample — so fine is worth asking for there.

Leave **File name** empty and the map is named after the world. Type a name to
keep the map you already have and make another one beside it. If the file is
already there it asks before replacing it.
Pick several worlds and it does them one after another. It tells you roughly how
long it will take before you start, how far along it is while it runs, and the
same button stops it.

## Output

`<world>_map.html` beside `ScrapMap.exe` — a single self-contained file (the
image is embedded, so you can move it anywhere or send it to someone). Drag to
pan, scroll to zoom, `F` to fit, `1` for 100%. The readout shows cell and world
coordinates under the cursor, which is handy for `/teleport`, and every place in
the world is pinned on the map and listed under **Places** — click one to centre
on it, tick it to mark it found. `H` hides the page's own furniture. Ticks are
kept under the world's name, so renaming or moving the file does not lose them.

Ground colours come from the game's own terrain textures, so grass, sand, dirt
and rock read the way they do in game. Relief is hillshaded from the terrain
heightmap. Water is drawn where the world actually has water and nowhere else —
the sea, every lake, the pond inside a hideout, the canals around the silo
district — with chemical baths and oil pools drawn as what they are, and a dry
pit like the excavation mine left dry however far below the sea it goes.

![](poi.png)

## In three dimensions

`--3d`, or **3D page** in the window, writes `<world>_3d.html` instead: the
same map, standing up. Drag to turn, right-drag or `shift`-drag to move, scroll
to zoom, `W A S D` to fly, `R` to reset the view, `T` to look straight down and
`H` to put the page's own furniture away.
The sun moves round the compass and up and down the sky, the relief exaggerates
from a half to six times for a world that is mostly gentle, and the ground
detail comes down for a slower machine.

It is the same render, taken a step earlier. The flat map spends the world's
height on shading it into a picture; the 3D page keeps the height and lets the
graphics card do the shading instead. The ground colour goes up as a texture and
the ground itself as a mesh, built from the heightmaps the tiles carry — which
is the same data the game builds its ground from, at two metres a sample.
Water is a surface at the level the tiles put it, cut off exactly where the land
comes up through it, and the shadows are cast by the terrain rather than drawn
on, so moving the sun moves them.

![](objects3d.png)

## Command line

Not required, but it's there — the executable is the same program, so
`ScrapMap.exe --list` works exactly like `python -m smmap --list`:

```
python -m smmap                  # newest survival world -> HTML, opens it
python -m smmap --gui            # the window
python -m smmap --list           # show every save it found
python -m smmap "My World"       # a world by name (substring is fine)
python -m smmap --all            # every survival world
python -m smmap --png            # PNG instead of HTML
python -m smmap --3d             # the world in 3D, to fly around
python -m smmap --3d --objects 0 # ...carrying every last object, at any size
python -m smmap --3d --no-objects  # ...with the props left in the ground
python -m smmap --px 64          # 64 px per 64 m cell (one metre per pixel)
python -m smmap --no-structures  # bare terrain, still with its water
python -m smmap --no-shade       # flat colours, no hillshading
python -m smmap --no-underground # the surface only, without the floors under it
python -m smmap --no-rock        # the floors from their tiles, without their rock
python -m smmap --3d --cave-step 1  # the rock at a metre a sample, however big
python -m smmap --fly --floor 2  # the second floor down, in a window
python -m smmap --game "D:\...\Scrap Mechanic"
```

Default is 32 px per cell — two metres per pixel, so a full world is 4608 x 3584
and takes about ten seconds. A floor of the underground is drawn at 64 unless
asked for finer, a metre to the pixel, because a metre is what its rock is read
at.

## Moving what is standing in it

Everything above reads a save and never writes to it. There is a second command
that writes, and what it does is move things:

```
ScrapMap.exe edit --list                     # number everything standing there
ScrapMap.exe edit --move 6 --to -1900 -1600  # put it there
ScrapMap.exe edit --move 6 --by 0 0 20       # or shift it
ScrapMap.exe edit --move 6 --turn 90         # turn it about its own middle
ScrapMap.exe edit --move 6 --to -1900 -1600 --ground   # set it on the terrain
ScrapMap.exe edit --move 6 --ground 2        # or two metres above it, where it is
ScrapMap.exe edit --body 4117 --by 5 0       # by body id rather than by number
```

From the source that is `smmap edit ...` — `Make map.bat` and `make-map.sh` pass
their arguments through, so `Make map.bat edit --list` works too, and the module
runs on its own as `python -m smmap.edit ...`.

It writes `<world> (edited).db` beside the original, which the game lists as
another world you can play. The save you have played is not opened for writing
at all unless you say `--in-place --yes`. **Close the game first**: a save it has
open is a file being written to, and copying one mid-write is how a world gets a
torn page in it.

A creation is more than one body — a car's chassis is one and every wheel behind
a bearing is another — so a move moves all of them together and the thing comes
out in one piece. `--ground` sets it on the terrain under all of it rather than
under its middle, because a bridge put down by its middle has one end in the
hillside.

A bed is written down twice — once as the block it is, and once as a record of
its own in the game's script storage, which is where you wake up. Both are the
same bed, so both move, and the record says so:

```
  moved 262 blocks and 7 parts (262 blocks, 11 bodies)
    turned  90 degrees about its own middle
      from  -1876.83, -1644.98, 9.83
        to  -1900.00, -1600.00, 10.03
            set on the ground, which is 10.03 m up there
    and with it  the bed you slept in
```

What it cannot follow, it says out loud: a quest marker or a lift is a place
the game remembers rather than a thing bolted to a body, so moving the blocks
around one leaves it where it was.

## In a window, instead of a page

The 3D page has to carry the world inside itself — every instance base64'd into
the file — which is what makes it something you can send to somebody, and also
what makes it 52 MB. `--fly` skips the file:

```
ScrapMap.exe --fly                  the world you played last
ScrapMap.exe --fly --objects 0      every object, however many that is
ScrapMap.exe --fly --frames 600 --shot frame.png   fly nothing, report the cost
ScrapMap.exe --fly --floor 1        the first floor down, rock and all
```

Same world, same numbers: both are built from one payload, so the window shows
what the page would have shown. What differs is the last step. From the same
render, on this PC, for a 9.2 × 7.2 km world:

| | page | window |
|---|---|---|
| assemble | 9.6 s | 1.2 s |
| carries | 51.9 MB on disk | nothing on disk |
| then | a browser parses it | it is already drawn |

WASD to fly, `shift` to hurry, `E`/`Q` for up and down, `O` and `L` to drop the
objects and the water, `tab` to let go of the mouse, `esc` to close. On a floor,
`K` puts the roof back on and takes it off again, `[` and `]` (or page up and
down) move the cut, and `G` shows or hides your digging.

![](fly-floor.png)

It needs OpenGL 3.3 and two libraries the rest of the tool does not use
(`moderngl`, `pyglet`); without them it says so and nothing else changes. The
page is not going anywhere — it is still the one you can hand to someone else,
and it is still where the legend, the search and the places live.
