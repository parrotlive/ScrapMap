# ScrapMap

Makes a map of your Scrap Mechanic survival world. It reads your save and the
game's files directly, so you don't have to patch or load anything in the game.

![](docs/example.png)

You get a map page for your browser with zoom, search and every place in the
world pinned, a 3D version you can fly around, or a plain PNG. It also maps the
underground floors you've been to and the things you've built.

## Download

Get `ScrapMap.exe` from [Releases](https://github.com/parrotlive/ScrapMap/releases/latest)
and double-click it. Pick a world and press **Make map**. All you need is the
game installed.

![](docs/gui.png)

Windows may warn you about the download because the exe isn't signed. If you'd
rather not run it, use the source instead (see below).

## 3D

![](docs/ground3d.png)

Drag to turn, scroll to zoom, WASD to fly. Every building, rock and tree is in
there as a model. The floors under the world work too, and you can take the
roof off the caves:

![](docs/caves3d.png)

## From source

Needs Python 3.8 or newer. numpy and Pillow are installed the first time.

- Windows: double-click `Make map.bat`
- Linux: run `./make-map.sh` (it finds the game under Proton)

## Command line

The exe and the scripts take the same arguments:

```
ScrapMap.exe --list            list your saves
ScrapMap.exe "My World"        map one world
ScrapMap.exe --3d              3D page
ScrapMap.exe --fly             3D in a window instead of the browser
ScrapMap.exe --png --px 64     PNG at one metre per pixel
ScrapMap.exe edit --list       number what's built in a world, then move it with edit --move
```

`edit` writes a copy of the save next to the original and leaves the original
alone. Close the game before you use it.

## More

- [docs/usage.md](docs/usage.md): every option, the controls, moving things, Linux, building the exe
- [docs/how-it-works.md](docs/how-it-works.md): how the save and the game files are read
- [CHANGELOG.md](CHANGELOG.md): what changed in each version

## Credits

The `cells.json` map tools came first, and their hand-drawn tiles are lovely.
This one goes a different way: it never runs the game and works everything out
from the files instead.

## License

[CC BY-NC-SA 4.0](LICENSE). You can use it, change it and share it as long as
you give credit, don't sell it, and share your changes under the same license.
