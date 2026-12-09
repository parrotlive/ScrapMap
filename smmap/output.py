"""Turn a finished render into the file the user keeps.

Both the command line and the window come through here, so the page they write
is the same page.
"""

import os
import sys
import time

from . import assets
from . import palette
from . import viewer


def default_folder():
    """Where a map lands if nobody says otherwise: next to the tool.

    Packaged, "the tool" is the executable. It is emphatically not the folder
    this file is in, which in a one-file build is a temporary directory that is
    deleted the moment the program exits, taking the map with it.
    """
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))


def human_age(ts):
    if not ts:
        return "unknown"
    d = time.time() - ts
    for unit, n in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if d >= n:
            v = int(d // n)
            return "%d %s%s ago" % (v, unit, "s" if v != 1 else "")
    return "just now"


def safe_name(name):
    return "".join(c if c.isalnum() or c in " ._-" else "_"
                   for c in name).strip() or "world"


def named(name):
    """A name you gave the map, as a file stem: no folder, no extension.

    Empty means none was given, and the world's own name is used instead.
    """
    name = os.path.basename((name or "").strip())
    root, ext = os.path.splitext(name)
    if ext.lower() in (".html", ".htm", ".png"):
        name = root
    return safe_name(name) if name.strip() else ""


def default_path(folder, save_name, png=False, three_d=False, name=""):
    """Where a world's map goes. ``name``, if given, is what you called it and
    stands in for the world's name (see :func:`named`)."""
    stem = named(name)
    if three_d:
        return os.path.join(folder, (stem or safe_name(save_name)) + "_3d.html")
    return os.path.join(folder, (stem or safe_name(save_name) + "_map")
                        + (".png" if png else ".html"))


def floor_path(folder, save_name, label, png=False, three_d=False, name=""):
    """Where one underground floor's page goes, beside the surface map."""
    stem = "%s_floor_%s" % (named(name) or safe_name(save_name),
                            safe_name(str(label)))
    if three_d:
        return os.path.join(folder, stem + "_3d.html")
    return os.path.join(folder, stem + (".png" if png else ".html"))


def write_map(path, img, r, cd, info, save, png=False, floors=None, saved=None):
    """Write the map to ``path``. Returns the path actually written."""
    if png:
        img.save(path, optimize=True)
        return path
    _write_viewer(path, img, r, cd, info, save, floors=floors, saved=saved)
    return path


def write_map3d(path, r, cd, info, save, db=None, objects=False,
                budget=None, progress=None, floors=None, saved=None):
    """Write the solid view of the same render, as a page.

    The page and the window are the same world: both are built from what
    :func:`solid_payload` returns, so there is one place where a render becomes
    something you can fly around and two ways of showing it.
    """
    from . import viewer3d

    p = solid_payload(r, cd, info, save, db=db, objects=objects,
                      budget=budget, progress=progress, saved=saved)
    viewer3d.write_html(path, p["colour"], p["height"], p["meta"], p["stats"],
                        save.name,
                        "Scrap Mechanic survival world  ·  1 cell = 64 m",
                        prop=p["prop"], objects=p["objects"],
                        places=p["places"], floors=floors)
    return path


def solid_payload(r, cd, info, save, db=None, objects=False,
                  budget=None, progress=None, saved=None):
    """Everything the solid view needs. Needs render(fields=True).

    Nothing here re-reads the save or the game: the 3D page is made out of the
    very same render the flat map is made of, only taken a step earlier, before
    the height was flattened into shading.

    With ``objects`` the props go in as their own collision meshes rather than
    as bumps in the ground, which needs the asset database the render used.
    """
    from . import objects3d
    from . import poi
    from . import terrain3d

    if r.albedo is None:
        raise RuntimeError("the render did not keep its fields; "
                           "call MapRenderer.render(fields=True)")

    span = terrain3d.extent(r)
    solid = None
    if objects and db is not None and r.baker is not None:
        kw = {} if budget is None else {"budget": budget}
        solid = objects3d.collect(r, db, r.baker.loader, span,
                                  progress=progress,
                                  builds=saved.builds if saved else None, **kw)

    mine = _saved_places(saved, r)
    places = _placed(poi.collect(r) + mine, r, span)
    height, meta = terrain3d.payload(r, cd, objects=solid is not None)
    meta["yours"] = _yours(mine)
    prop = terrain3d.prop_texture(r) if solid is not None else None
    colour = terrain3d.colour_texture(r)

    stats = _world_stats(r, cd, info, save, saved)
    stats.insert(4, ("relief", relief(meta["lo"], meta["hi"])))
    if solid is not None:
        s = solid["stats"]
        stats.append(("objects", "%s of %s placed"
                      % (format(s["drawn"], ",d"), format(s["placed"], ",d"))))
        stats.append(("geometry", "%s kinds, %s triangles"
                      % (format(s["meshes"], ",d"),
                         format(s["triangles"], ",d"))))
    if places:
        stats.append(("places", "%d in %d kinds"
                      % (len(places), len(poi.summary(places)))))
    return {"colour": colour, "height": height, "meta": meta, "prop": prop,
            "objects": solid, "places": places, "stats": stats}


def relief(lo, hi):
    """A range of heights in whole metres. Rounded first, so a floor that
    starts a hair under zero does not start at minus zero."""
    return "%d to %d m" % (int(round(lo)), int(round(hi)))


def _frame(r, span):
    """Where the solid viewer puts its origin, in world metres: the middle of
    the padded extent the terrain mesh covers. East stays east, height stays
    height and north becomes negative south, measured from here."""
    return r.x0 * 64.0 + span[0] * 0.5, (r.y1 + 1) * 64.0 - span[1] * 0.5


def _placed(places, r, span):
    """Put each place where the solid viewer lays the world out.

    The same frame objects3d puts the props in, and the caves.
    """
    left, top = _frame(r, span)
    for p in places:
        p["x"] = round((p["cx"] + 0.5) * 64.0 - left, 2)
        p["z"] = round(top - (p["cy"] + 0.5) * 64.0, 2)
        p["y"] = p.pop("h")
    return places


def _saved_places(saved, r):
    """The creations and the marks, as landmarks like any other."""
    from . import creations

    if saved is None:
        return []
    return creations.places(saved.builds, r) + saved.marks


def _yours(places):
    """Which kinds among ``places`` came out of the save rather than off a tile.

    Worked out from the list itself rather than kept as a table to be edited in
    step with poi.marks: what the save holds is whatever it holds, and a kind
    that appears there and nowhere else is one of yours by definition. The
    viewers group the legend on it, so that a world with one bag in it and four
    thousand tiles does not bury the bag.
    """
    return sorted({p["kind"] for p in places})


def _saved_stats(saved):
    """A line about what the save itself holds, if it holds anything."""
    if saved is None or not saved.builds:
        return []
    built = saved.count("Creation", "Vehicle", "Building")
    out = [("built", "%d creation%s, %s block%s"
            % (built, "" if built == 1 else "s",
               format(saved.blocks, ",d"), "" if saved.blocks == 1 else "s"))]
    welded = saved.count("Structure")
    if welded:
        out.append(("welded", "%d structure%s the world put up"
                    % (welded, "" if welded == 1 else "s")))
    return out


def _world_stats(r, cd, info, save, saved=None):
    """The facts about a world, for whichever viewer is being written."""
    # "Land" is everything the world's water does not cover; counting placed
    # tiles would just say 100%, since the ocean is made of tiles too.
    wet = r.water_mask
    dry = 1.0 - (float(wet.mean()) if wet is not None else 0.0)
    km2 = r.w * r.h * (64 * 64) / 1e6
    stats = [
        ("size", "%d x %d cells" % (r.w, r.h)),
        ("area", "%.1f x %.1f km" % (r.w * 64 / 1000.0, r.h * 64 / 1000.0)),
        ("seed", cd.get("seed", "?")),
        ("land", "%.0f%% (%.1f km²)" % (100.0 * dry, km2 * dry)),
        ("tiles", "%d cells, %d kinds" % (sum(r.used.values()), len(r.used))),
        ("saved", human_age(save.mtime)),
    ]
    if r.props:
        stats.append(("structures", "%s drawn" % format(r.props, ",d")))
    stats += _saved_stats(saved)
    tick = info.get("gametick")
    if isinstance(tick, int) and tick > 0:
        stats.insert(5, ("played", "%.1f h" % (tick / 40.0 / 3600.0)))  # 40 ticks/s
    return stats


def _write_viewer(path, img, r, cd, info, save, floors=None, saved=None):
    from . import poi

    top = sorted(r.used.items(), key=lambda kv: -kv[1])[:1]
    stats = _world_stats(r, cd, info, save, saved)
    if top:
        stats.append(("most common", top[0][0]))
    mine = _saved_places(saved, r)
    places = poi.collect(r) + mine
    if places:
        stats.append(("places", "%d in %d kinds"
                      % (len(places), len(poi.summary(places)))))

    legend = [
        ("Grass", palette.BASE_RGB),
        ("Sand", palette.MATERIAL_RGB[1]),
        ("Dirt", palette.MATERIAL_RGB[3]),
        ("Water", palette.WATER_SHALLOW_RGB),
        ("Deep water", palette.WATER_DEEP_RGB),
    ]
    if r.props:
        legend += [("Buildings", assets.CATEGORY_RGB["build"]),
                   ("Roads", assets.CATEGORY_RGB["road"]),
                   ("Rocks", assets.CATEGORY_RGB["rock"]),
                   ("Trees", assets.CATEGORY_RGB["plant"])]
    # Nothing goes in for the creations: the flat map paints every block in the
    # colour it was painted in the game, so there is no one swatch that means
    # "yours". The places legend is where they are picked apart.
    meta = {"w": img.width, "h": img.height, "px": r.px,
            "x0": r.x0, "y0": r.y0, "x1": r.x1, "y1": r.y1,
            "yours": _yours(mine)}
    subtitle = "Scrap Mechanic survival world  ·  1 cell = 64 m"
    viewer.write_html(path, img, meta, stats, legend, save.name, subtitle,
                      places=places, floors=floors)


# -- the underground ------------------------------------------------------


def lift_for(save, found, here=None, three_d=False, name=""):
    """The lift panel for a world: the surface, then every floor under it.

    All eight floors are listed whether or not this save has been down to them,
    the way the lift itself shows all of its buttons. A floor the save has never
    generated gets no link and no name -- there is nothing to link to, and
    naming it would say what is down there.
    """
    from . import underground

    given = name           # the loop below has floor names of its own
    rows = [{
        "label": "S",
        "name": "Surface",
        "href": os.path.basename(default_path("", save.name, three_d=three_d,
                                              name=given)),
        "here": here is None,
    }]
    by_depth = {f.depth: f for f in found}
    for depth, (_cls, name, label) in enumerate(underground.FLOORS, 1):
        f = by_depth.get(depth)
        rows.append({
            "label": label,
            "name": name if f is not None else "",
            "href": ("" if f is None else os.path.basename(
                floor_path("", save.name, label, three_d=three_d,
                           name=given))),
            "here": here is not None and f is not None and f.depth == here.depth,
        })
    return rows


def floor_title(save, floor):
    return "%s  ·  %s" % (save.name, floor.name)


def _floor_subtitle(floor):
    return ("Scrap Mechanic underground  ·  floor %s  ·  1 cell = 64 m"
            % floor.label)


def _floor_stats(r, floor, info, save, saved=None, rock=None):
    """The facts about one floor, which are not the facts about a world."""
    from . import underground

    dug = getattr(r, "dug", None)
    share = float(dug.mean()) if dug is not None and dug.size else 0.0
    km2 = r.w * r.h * (64 * 64) / 1e6
    stats = [
        ("floor", "%s of %d  (%s)" % (floor.label, len(underground.FLOORS),
                                      floor.name)),
        ("size", "%d x %d cells" % (r.w, r.h)),
        ("area", "%.1f x %.1f km" % (r.w * 64 / 1000.0, r.h * 64 / 1000.0)),
        ("dug out", "%.0f%% (%.2f km²)" % (100.0 * share, km2 * share)),
        ("relief", relief(r.floor_lo, r.floor_hi)),
        ("headroom", "%.0f m to the roof" % r.ceiling),
        ("tiles", "%d laid, %d kinds" % (sum(r.used.values()), len(r.used))),
        ("saved", human_age(save.mtime)),
    ]
    if floor.tunnels:
        metres = sum(t.length for t in floor.tunnels)
        stats.insert(6, ("tunnels", "%d, %.1f km of them"
                         % (len(floor.tunnels), metres / 1000.0)))
    if floor.spawners:
        stats.insert(6, ("spawners", "%d" % floor.spawners))
    if rock is not None:
        # Measured in the rock rather than off the plan: a cavern counts for
        # its height as well as its floor, and a cave under a cave counts.
        air = rock.air()
        if air is not None:
            stats.insert(4, ("open space", "%s m³" % format(air, ",d")))
        if rock.changed:
            stats.insert(5, ("you dug", "%s voxels changed"
                             % format(rock.changed, ",d")))
    if r.props:
        stats.append(("structures", "%s drawn" % format(r.props, ",d")))
    stats += _saved_stats(saved)
    return stats


def _floor_legend(r, floor, materials=None):
    from . import underground

    plan = getattr(r, "plan", None)
    if plan is not None and materials is not None:
        return _rock_legend(r, plan, materials)
    legend = [("Bedrock", palette.BEDROCK_RGB),
              ("Cave floor", palette.CAVE_FLOOR_RGB)]
    seen = []
    for t in floor.tunnels:
        if t.kind not in [k for k, _ in seen]:
            seen.append((t.kind, t.colour))
    legend += seen[:5]
    if r.water_mask is not None and r.water_mask.any():
        legend.append(("Water", palette.WATER_SHALLOW_RGB))
    if r.props:
        legend += [("Buildings", assets.CATEGORY_RGB["build"]),
                   ("Rocks", assets.CATEGORY_RGB["rock"]),
                   ("Wrecks", assets.CATEGORY_RGB["wreck"]),
                   ("Plants", assets.CATEGORY_RGB["plant"])]
    return legend


def _rock_legend(r, plan, materials):
    """What the floors of a plan drawn from the rock are made of, the most of
    it first, then what the tiles put on top."""
    import numpy as np
    from . import voxelmats

    legend = [("Solid rock", palette.BEDROCK_RGB)]
    dug = plan.dug
    if dug.any():
        n = np.bincount(plan.mat[dug].astype(np.intp), minlength=8)[:8]
        for m in np.argsort(-n)[:6]:
            if n[m] < 0.01 * dug.sum():
                break
            rgb = tuple(int(round(c)) for c in materials.rgb[m, voxelmats.FLOOR])
            legend.append((voxelmats.pretty(materials.names[m]), rgb))
    if r.mine is not None and r.mine.any():
        legend.append(("Your digging", palette.DUG_RGB))
    if r.water_mask is not None and r.water_mask.any():
        legend.append(("Water", palette.WATER_SHALLOW_RGB))
    if r.props:
        legend += [("Buildings", assets.CATEGORY_RGB["build"]),
                   ("Rocks", assets.CATEGORY_RGB["rock"])]
    return legend


def _focus(r, w, h, margin=0.08):
    """Where on a floor's plan the workings are, as [x, y, w, h] in its
    pixels with a margin round them, or None when they fill most of it
    anyway. The Mining Hub is two kilometres of rock a side with its
    workings in the middle of it, and fitting the whole of the floor drew
    them a third of the size they could be."""
    import numpy as np

    dug = getattr(r, "dug", None)
    if dug is None or not dug.any() or dug.shape != (h, w):
        return None
    rows = np.flatnonzero(dug.any(axis=1))
    cols = np.flatnonzero(dug.any(axis=0))
    y0, y1 = int(rows[0]), int(rows[-1]) + 1
    x0, x1 = int(cols[0]), int(cols[-1]) + 1
    pad = int(round(max(x1 - x0, y1 - y0) * margin))
    x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
    x1, y1 = min(w, x1 + pad), min(h, y1 + pad)
    if (x1 - x0) * (y1 - y0) > 0.7 * w * h:
        return None
    return [x0, y0, x1 - x0, y1 - y0]


def write_floor(path, img, r, floor, info, save, png=False, floors=None,
                saved=None, rock=None, materials=None):
    """One underground floor as a flat page, laid out like the surface map."""
    from . import poi

    if png:
        img.save(path, optimize=True)
        return path
    mine = _saved_places(saved, r)
    places = poi.underground(floor, r) + mine
    stats = _floor_stats(r, floor, info, save, saved, rock=rock)
    if places:
        stats.append(("places", "%d in %d kinds"
                      % (len(places), len(poi.summary(places)))))
    meta = {"w": img.width, "h": img.height, "px": r.px,
            "x0": r.x0, "y0": r.y0, "x1": r.x1, "y1": r.y1,
            "yours": _yours(mine),
            # This is a floor, so a place is worth listing by how deep it is.
            "floors": True}
    focus = _focus(r, img.width, img.height)
    if focus is not None:
        meta["focus"] = focus
    viewer.write_html(path, img, meta, stats,
                      _floor_legend(r, floor, materials),
                      floor_title(save, floor), _floor_subtitle(floor),
                      places=places, floors=floors)
    return path


# How many triangles of cave a page carries. A floor whose surface would come
# to more is meshed at two metres a sample, or four, until it fits: the Mining
# Hub comes in at two, the onboarding floor whole. A browser on a laptop draws
# this many at a comfortable frame rate, and the page stays under ten MB.
CAVE_BUDGET = 1600000


def cave_mesh(rock, materials, budget=CAVE_BUDGET, step=None):
    """A floor's rock as a surface, at the finest step the budget allows."""
    from . import caves3d

    if step is None:
        step = caves3d.choose_step(rock, budget)
    return caves3d.build(rock, materials, step=step)


def write_floor3d(path, r, floor, info, save, db=None, objects=False,
                  budget=None, progress=None, floors=None, saved=None,
                  rock=None, materials=None, cave_budget=CAVE_BUDGET,
                  cave_step=None):
    """The same floor standing up, which is the only way to see it stacked.

    With ``rock`` (voxels.build) the floor is drawn as what it is, the surface
    of the caves, coloured by ``materials`` (voxelmats); without it, as the
    plan draped over the heights of its floors.
    """
    from . import caves3d
    from . import viewer3d

    p = _floor_parts(r, floor, info, save, db=db, objects=objects,
                     budget=budget, progress=progress, saved=saved, rock=rock,
                     materials=materials, cave_budget=cave_budget,
                     cave_step=cave_step)
    caves = None
    if p["mesh"] is not None:
        left, top = p["frame"]
        caves = caves3d.page_payload(p["mesh"], left, top, materials)
    viewer3d.write_html(path, p["colour"], p["height"], p["meta"], p["stats"],
                        floor_title(save, floor), _floor_subtitle(floor),
                        prop=p["prop"], objects=p["solid"], places=p["places"],
                        floors=floors, sky=viewer3d.CAVERN_SKY, caves=caves)
    return path


def floor_payload(r, floor, info, save, db=None, objects=False, budget=None,
                  progress=None, saved=None, rock=None, materials=None,
                  cave_budget=CAVE_BUDGET, cave_step=None):
    """Everything the window needs to fly one floor: what solid_payload
    gives for the surface, and the caves. Needs render(fields=True)."""
    from . import caves3d

    p = _floor_parts(r, floor, info, save, db=db, objects=objects,
                     budget=budget, progress=progress, saved=saved, rock=rock,
                     materials=materials, cave_budget=cave_budget,
                     cave_step=cave_step)
    caves = None
    if p["mesh"] is not None:
        left, top = p["frame"]
        caves = caves3d.window_arrays(p["mesh"], left, top)
    meta = dict(p["meta"], floor="%s  (%s)" % (floor.label, floor.name))
    return {"colour": p["colour"], "height": p["height"], "meta": meta,
            "prop": p["prop"], "objects": p["solid"], "places": p["places"],
            "stats": p["stats"], "caves": caves}


def _floor_parts(r, floor, info, save, db=None, objects=False, budget=None,
                 progress=None, saved=None, rock=None, materials=None,
                 cave_budget=CAVE_BUDGET, cave_step=None):
    """What a floor's page and its window are both made of, in the frame the
    viewers share: the land, the objects, the places, the cave mesh."""
    from . import objects3d
    from . import poi
    from . import terrain3d

    if r.albedo is None:
        raise RuntimeError("the render did not keep its fields; "
                           "call render(fields=True)")

    span = terrain3d.extent(r)
    solid = None
    if objects and db is not None and r.baker is not None:
        kw = {} if budget is None else {"budget": budget}
        solid = objects3d.collect(r, db, r.baker.loader, span,
                                  progress=progress,
                                  builds=saved.builds if saved else None, **kw)

    mine = _saved_places(saved, r)
    places = _placed(poi.underground(floor, r) + mine, r, span)
    # Rock nobody dug has no surface to draw, so it is cut out rather than
    # laid over the top of everything as a lid. With the rock meshed, the
    # mesh is the floor, and the land is left to draw only what the mesh
    # cannot: a floor tile's own ground, where it is open to the air.
    void = ~r.dug
    sink = None
    if rock is not None and materials is not None and r.land is not None:
        void = ~r.land
        pooled = getattr(r, "pooled", None)
        if pooled is not None and pooled.any():
            # A pool on the rock's own floor is drawn by the land pass, which
            # is the only one that knows about water; the ground under it is
            # let down out of the way, so the mesh stays the floor it lies on.
            void = void & ~pooled
            sink = pooled & ~r.land
    height, meta = terrain3d.payload(r, r.cd, objects=solid is not None,
                                     void=void, sink=sink)
    meta["yours"] = _yours(mine)
    prop = terrain3d.prop_texture(r) if solid is not None else None
    colour = terrain3d.colour_texture(r)

    mesh = None
    if rock is not None and materials is not None:
        mesh = cave_mesh(rock, materials, cave_budget, step=cave_step)
        if not mesh.triangles:
            mesh = None

    stats = _floor_stats(r, floor, info, save, saved, rock=rock)
    if mesh is not None:
        stats.append(("surface", "%s triangles, %d m a sample"
                      % (format(mesh.triangles, ",d"), mesh.step)))
    if solid is not None:
        s = solid["stats"]
        stats.append(("objects", "%s of %s placed"
                      % (format(s["drawn"], ",d"), format(s["placed"], ",d"))))
    if places:
        stats.append(("places", "%d in %d kinds"
                      % (len(places), len(poi.summary(places)))))
    return {"solid": solid, "places": places, "height": height, "meta": meta,
            "prop": prop, "colour": colour, "mesh": mesh,
            "frame": _frame(r, span), "stats": stats}
