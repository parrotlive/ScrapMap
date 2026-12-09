"""Small pieces: which mesh parts are effects, material names and colours, and
how big a floor's plan is drawn."""

import numpy as np

import os
import types

from smmap import assets, output, underground, voxelmats


def run(rep, saves, game, quick=False):
    rep.group("effects, materials and plan size")
    _effects(rep)
    _mats(rep)
    _plan_px(rep)
    _names(rep)


def _effects(rep):
    ep, ie = assets._effect_parts, assets._is_effect
    rep.check("the five effect families are effects",
              all(ie(m) for m in ("Water", "WaterShallow", "ChemicalWaterfall",
                                  "LightCone", "Laser", "MeshDecal_Dirt")))
    rep.check("an ordinary material is not an effect",
              not ie("Metal") and not ie("UvMaterial_Default")
              and not ie(None) and not ie(""))
    rep.check("a mesh of nothing but effects is dropped whole",
              ep({"subMeshMap": {"a": {"material": "Water"},
                                 "b": {"material": "LightCone"}}}) is True)
    mixed = {"subMeshMap": {"water_top_mat": {"material": "Water"},
                            "lights": {"material": "UvMaterial_Default"}}}
    rep.check("a mixed mesh names its effect parts",
              ep(mixed) == {"water_top_mat"}, str(ep(mixed)))
    rep.check("a mesh with no effects drops nothing",
              ep({"subMeshMap": {"a": {"material": "Metal"}}}) == set())
    rep.check("a lod with no parts drops nothing", ep({}) == set())
    rep.check("a list of nothing but effects is dropped whole",
              ep({"subMeshList": [{"material": "LightCone"}]}) is True)
    rep.check("a mixed list drops nothing, its parts having no names",
              ep({"subMeshList": [{"material": "LightCone"},
                                  {"material": "Metal"}]}) == set())


def _mats(rep):
    p = voxelmats.pretty
    rep.check("the bedrock suffix is dropped from a name",
              p("MininghubStone_Bedrock") == "Mininghub Stone", p("MininghubStone_Bedrock"))
    rep.check("a plain name stays", p("Clay") == "Clay")
    rep.check("underscores become spaces", p("Goopite_Ore") == "Goopite Ore")
    rep.check("an empty name reads as Rock", p("") == "Rock")

    fb = voxelmats.fallback()
    rep.check("the fallback has eight materials with colours",
              fb.rgb.shape == (8, 3, 3) and len(fb.names) == 8
              and len(fb.hard) == 8)
    rgb = np.zeros((8, 3, 3), np.float32)
    rgb[:, voxelmats.FLOOR] = (10, 20, 30)
    rgb[:, voxelmats.SIDE] = (100, 110, 120)
    rgb[:, voxelmats.CEILING] = (200, 210, 220)
    m = voxelmats.Materials(rgb, ["m%d" % i for i in range(8)], [False] * 8, None)
    c = m.facing([2, 2, 2], [1.0, 0.0, -1.0])
    rep.check("up is the floor colour, sideways the wall's, down the ceiling's",
              np.allclose(c[0], (10, 20, 30)) and np.allclose(c[1], (100, 110, 120))
              and np.allclose(c[2], (200, 210, 220)), str(c.round(1).tolist()))
    mid = m.facing([5], [0.6])[0]
    rep.check("a slope blends floor and wall",
              (mid > (10, 20, 30)).all() and (mid < (100, 110, 120)).all(),
              str(mid.round(1).tolist()))
    rep.check("facing takes its material per vertex",
              m.facing(np.array([0, 7]), np.array([1.0, 1.0])).shape == (2, 3))


def _plan_px(rep):
    u = underground.plan_px
    rep.check("a small flat plan is drawn at 64", u(32) == 64, str(u(32)))
    rep.check("a small 3D plan keeps its size", u(32, three_d=True) == 32)
    rep.check("a big plan keeps its size", u(128) == 128)
    rep.check("a plan is never under a chunk to the cell",
              u(1, three_d=True) == underground.CHUNKS_PER_CELL)


def _names(rep):
    """The file name you can give a map (issue #1)."""
    dp, fp, b = output.default_path, output.floor_path, os.path.basename
    rep.check("no name keeps the world's own",
              b(dp("f", "My World")) == "My World_map.html")
    rep.check("a name replaces it", b(dp("f", "W", name="fine")) == "fine.html")
    rep.check("a typed extension is not doubled",
              b(dp("f", "W", png=True, name="x.png")) == "x.png")
    rep.check("a named 3D page keeps its suffix",
              b(dp("f", "W", three_d=True, name="x")) == "x_3d.html")
    rep.check("a named world's floors follow the name",
              b(fp("f", "W", "1", name="x")) == "x_floor_1.html")
    rep.check("a name cannot leave the folder",
              b(dp("f", "W", name="../../evil")) == "evil.html")
    rep.check("a blank name is no name", output.named("   ") == "")
    save = types.SimpleNamespace(name="W")
    floor = types.SimpleNamespace(depth=1, label="1")
    rows = output.lift_for(save, [floor], name="x")
    rep.check("the lift links the named pages",
              rows[0]["href"] == "x_map.html" or rows[0]["href"] == "x.html",
              rows[0]["href"])
    rep.check("the lift's floor link is the named floor",
              rows[1]["href"] == "x_floor_1.html", rows[1]["href"])
