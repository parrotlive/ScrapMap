"""What colour the rock of each floor is.

A voxel says which of eight materials it is, and the floor says which eight:
each underground world script names a voxel material set
(Survival/Terrain/Materials/voxel_materialset_*.voxelmaterialset), and each
material in the set names the surfaces it is drawn with -- one for floors, one
for walls, one for ceilings, any of which may be missing and fall back to the
wall. A surface file carries the colours its texture is tinted with, three
stops of a gradient under ``valuePack.diffuse``. A weighted mean of the three is
the colour that surface reads as from any distance, and that is what is used.

So a floor of the Mining Hub is the orange of its canyon rock and a drill floor
the blue-grey of its bedrock, with Goopite blue and Crimsonite red in the walls
where the game puts them, and none of it is a palette typed in here. The table
at the bottom is only for a machine without the game on it.
"""

import json
import os
import re

import numpy as np

# Which set each floor's world script uses, from UndergroundWorld.lua. The
# scripts name the file outright; the class is how a save names the world.
SETS = {
    "undergroundworldmininghub": "mininghub",
    "undergroundworldtutorial": "onboarding",
    "undergroundworlddrill1": "drill1",
    "undergroundworldstation1": "controlstation",
    "undergroundworldscrapyard": "scrapyard",
    "undergroundworlddrill2": "drill2",
    "undergroundworldstation2": "controlstation",
    "undergroundworldfinalbosslobby": "drill1",
}
DEFAULT_SET = "drill1"

FLOOR, SIDE, CEILING = 0, 1, 2

# Clay, two rocks, a third, ore-rich, two ores and bedrock: roughly what the
# drill floors' set looks like, for when the game's own files are not there.
_FALLBACK = np.array([
    (73, 43, 30), (104, 140, 155), (180, 125, 90), (70, 74, 74),
    (54, 52, 56), (70, 110, 151), (93, 13, 50), (67, 72, 91)], np.float32)

# How much each stop of a surface's gradient counts. The middle one is the
# colour most of the texture is; the dark and the light stops are its range.
_STOPS = (0.25, 0.5, 0.25)


class Materials(object):
    """The eight materials of one floor.

    ``rgb[m, FLOOR | SIDE | CEILING]`` is the colour material m is drawn in on
    a surface facing up, sideways or down; ``names[m]`` what the game calls it
    and ``hard[m]`` whether it can be dug at all.
    """

    def __init__(self, rgb, names, hard, source):
        self.rgb = rgb
        self.names = names
        self.hard = hard
        self.source = source

    def facing(self, mat, nz):
        """Per vertex: the colour of material ``mat`` for a surface whose
        normal points ``nz`` up (1), sideways (0) or down (-1)."""
        mat = np.asarray(mat, np.intp)
        nz = np.asarray(nz, np.float32)
        up = np.clip((nz - 0.35) / 0.4, 0.0, 1.0)[:, None]
        down = np.clip((-nz - 0.35) / 0.4, 0.0, 1.0)[:, None]
        side = 1.0 - up - down
        c = self.rgb[mat]
        return c[:, FLOOR] * up + c[:, SIDE] * side + c[:, CEILING] * down


def pretty(name):
    """A material's name as a legend shows it: "MininghubStone_Bedrock" is
    Mininghub Stone, the suffix only saying that it cannot be dug."""
    name = re.sub(r"_Bedrock$", "", str(name))
    name = re.sub(r"(?<=[a-z])(?=[A-Z0-9])", " ", name.replace("_", " "))
    return name.strip() or "Rock"


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _resolve(game_dir, path):
    for token, sub in (("$GAME_DATA", "Data"), ("$SURVIVAL_DATA", "Survival")):
        if path.startswith(token):
            return os.path.join(game_dir, sub, *path[len(token):].lstrip("/").split("/"))
    return None


def _surface_rgb(game_dir, ref, cache):
    if isinstance(ref, dict):
        ref = ref.get("surface")
    if not isinstance(ref, str) or not ref:
        return None
    if ref in cache:
        return cache[ref]
    out = None
    path = _resolve(game_dir, ref)
    if path is not None and os.path.isfile(path):
        try:
            stops = _read_json(path)["valuePack"]["diffuse"]
            c = sum(w * np.asarray(s[:3], np.float32) for w, s in zip(_STOPS, stops))
            out = np.clip(c * 255.0, 0.0, 255.0)
        except (ValueError, KeyError, TypeError, IndexError, OSError):
            out = None
    cache[ref] = out
    return out


def fallback():
    rgb = np.repeat(_FALLBACK[:, None, :], 3, axis=1)
    return Materials(rgb, ["Material %d" % i for i in range(8)],
                     [False] * 7 + [True], None)


def for_world(game_dir, world_cls):
    """The Materials of the floor whose world script class is ``world_cls``."""
    name = SETS.get((world_cls or "").lower(), DEFAULT_SET)
    if not game_dir:
        return fallback()
    path = os.path.join(game_dir, "Survival", "Terrain", "Materials",
                        "voxel_materialset_%s.voxelmaterialset" % name)
    try:
        mats = _read_json(path)["voxelMaterials"]["materials"]
    except (OSError, ValueError, KeyError, TypeError):
        return fallback()
    base = fallback()
    rgb = base.rgb.copy()
    names = list(base.names)
    hard = list(base.hard)
    cache = {}
    for i, m in enumerate(mats[:8]):
        if not isinstance(m, dict):
            continue
        names[i] = str(m.get("name") or names[i])
        hard[i] = bool(m.get("indestructible"))
        surf = m.get("surfaces") or {}
        side = _surface_rgb(game_dir, surf.get("side"), cache)
        if side is None:
            continue
        floor = _surface_rgb(game_dir, surf.get("floor"), cache)
        ceiling = _surface_rgb(game_dir, surf.get("ceiling"), cache)
        rgb[i, SIDE] = side
        rgb[i, FLOOR] = side if floor is None else floor
        rgb[i, CEILING] = side if ceiling is None else ceiling
    return Materials(rgb, names, hard, path)
