"""Terrain colours.

These are the mean colours of the game's own ground diffuse textures, in weight
order, taken from Data/Terrain/Materials/gnd_standard_materialset.json. Index 8
("Grass") is the base layer the terrain shows wherever all eight weights are
zero, which is most of a meadow.
"""

MATERIAL_RGB = [
    (114, 123, 108),   # 0 Concrete
    (210, 149, 68),    # 1 Sand
    (111, 121, 108),   # 2 Stone
    (111, 91, 51),     # 3 Dirt
    (105, 103, 17),    # 4 Weeds
    (95, 103, 95),     # 5 Rough Stone
    (192, 132, 37),    # 6 Hay
    (117, 126, 0),     # 7 Bright grass
]
BASE_RGB = (98, 134, 0)        # 8 Grass -- shown where no weight is present

OCEAN_RGB = (38, 86, 128)      # cells outside the generated world
UNKNOWN_RGB = (150, 60, 150)   # a tile uuid the installed game does not have

# Underground. Rock that was never dug is what most of a floor is, so it is the
# page the workings are drawn on and wants to sit well back; the floor colour is
# what a cut cave surface comes out as where its tile carries no ground
# materials, which is nearly all of them.
BEDROCK_RGB = (26, 24, 22)
CAVE_FLOOR_RGB = (104, 94, 84)

# How deep a floor runs is the one thing a plan of it cannot show by itself, so
# depth is carried as a hue: cool at the bottom of the floor, warm at the top.
# The pair is used as a tint at constant brightness, because brightness is
# already saying which way the ground slopes.
DEPTH_LOW_RGB = (96, 112, 140)
DEPTH_HIGH_RGB = (150, 126, 96)

# What the player dug out themselves, laid over the rock it was dug from. A
# hue no rock in the game comes near -- the Mining Hub's floor is orange and
# the Onboarding's is salmon, and an orange mark vanished into both -- and
# hatched as well as tinted, so it reads over whatever it was dug from. The
# same on the plan and in the 3D page, where it is a switch.
DUG_RGB = (255, 50, 150)
# The hatching: a stripe this many metres wide in every DUG_PERIOD.
DUG_STRIPE = 3.0
DUG_PERIOD = 8.0

# The world has a water plane at z = 0; anything below it reads as water.
WATER_SHALLOW_RGB = (74, 141, 168)
WATER_DEEP_RGB = (24, 61, 104)

# A point of interest can stand its own pool above that plane, and not all of
# them hold water. Indexed by the liquid kind detail.py records.
LIQUID_RGB = [
    (WATER_SHALLOW_RGB, WATER_DEEP_RGB),
    ((140, 168, 46), (74, 100, 20)),      # chemicals
    ((52, 46, 40), (22, 19, 16)),         # oil
]


def recompute_from_game(game_dir):
    """Re-derive the palette from the installed textures.

    Not needed normally -- the constants above already come from the game -- but
    it keeps the tool honest if Axolot ever reskins the ground materials.
    """
    import json
    import os
    import numpy as np
    from PIL import Image

    from . import discover

    cfg = discover.resolve(os.path.join(game_dir, "Data", "Terrain", "Materials",
                                        "gnd_standard_materialset.json"))
    with open(cfg, "r", encoding="utf-8", errors="replace") as f:
        textures = json.load(f)["groundMaterials"]["textures"]

    out = []
    for t in textures:
        p = (t["diffuse"].replace("$GAME_DATA", os.path.join(game_dir, "Data"))
                          .replace("$SURVIVAL_DATA", os.path.join(game_dir, "Survival"))
                          .replace("/", os.sep))
        with Image.open(discover.resolve(p)) as im:
            a = np.asarray(im.convert("RGB")).reshape(-1, 3)
        out.append(tuple(int(round(v)) for v in a.mean(axis=0)))
    return out[:8], (out[8] if len(out) > 8 else BASE_RGB)
