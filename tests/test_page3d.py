"""The 3D page's cave mode, on a cave small enough to make up.

Nothing here needs a save or the game. A sphere of air is cut out of solid rock,
meshed, packed the way the page is handed it and written into a page; the checks
are on what lands in the page, and on whether its script is at least valid
JavaScript. A browser is what says whether it draws, and there is none here.
"""

import base64
import os
import re
import shutil
import subprocess
import tempfile
import zlib

import numpy as np

from smmap import caves3d, viewer3d, voxelmats, voxels


def run(rep, saves, game, quick=False):
    rep.group("the 3D page")
    work = tempfile.mkdtemp(prefix="page3d")
    try:
        with_caves = _page(work, "caves.html", _payload(rep))
        without = _page(work, "plain.html", None)
        _tokens(rep, with_caves)
        _blob(rep, with_caves)
        _surface(rep, without)
        _syntax(rep, work, with_caves, without)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _payload(rep):
    rock = voxels.Rock()
    ar = np.arange(32)
    x, y, z = np.meshgrid(ar, ar, ar, indexing="ij")
    dist = np.sqrt((x - 15.5) ** 2 + (y - 15.5) ** 2 + (z - 15.5) ** 2)
    density = np.clip(np.round(15.5 + 15.5 * (dist - 9.0)), 0, 31)
    vox = ((1 << voxels.DENSITY_BITS) | density.astype(np.int64)).astype(np.uint8)
    for cx in range(2):
        for cy in range(2):
            for cz in range(2):
                rock.put((cx, cy, cz), vox[cx * 16:cx * 16 + 16,
                                           cy * 16:cy * 16 + 16,
                                           cz * 16:cz * 16 + 16])
    mats = voxelmats.fallback()
    mesh = caves3d.build(rock, mats, step=1)
    payload = caves3d.page_payload(mesh, 0.0, 0.0, mats)
    rep.check("the made-up cave has a surface", payload is not None,
              "%d triangles" % mesh.triangles)
    return payload


def _page(work, name, caves):
    from PIL import Image
    path = os.path.join(work, name)
    meta = {"texW": 4, "texH": 4, "spanX": 32.0, "spanY": 32.0, "lo": -1.0,
            "hi": 33.0, "sea": None, "propCeiling": 1.0}
    height = np.zeros((4, 4, 4), np.uint8)
    height[:, :, 2] = 0
    height[:, :, 3] = 3                       # the void mark: no ground here
    viewer3d.write_html(path, Image.new("RGB", (4, 4), (90, 80, 70)), height,
                        meta, [("Floor", "test")], "Test", "a made-up cave",
                        sky=viewer3d.CAVERN_SKY, caves=caves)
    with open(path, encoding="utf-8") as f:
        return f.read()


def _tokens(rep, page):
    left = re.findall(r"__[A-Z_]+__", page)
    rep.check("no placeholder is left in the page", not left, str(left[:3]))


def _blob(rep, page):
    m = re.search(r"^const CAVE_BLOB = '([^']*)';$", page, re.M)
    meta = re.search(r"^const CAVE = (\{.*\});$", page, re.M)
    rep.check("the page carries a blob and its meta", bool(m and meta))
    if not (m and meta):
        return
    raw = zlib.decompress(base64.b64decode(m.group(1)))
    import json
    info = json.loads(meta.group(1))
    rep.check("the blob inflates to the size the meta names",
              len(raw) == info["bytes"], "%d bytes" % len(raw))


def _surface(rep, page):
    rep.check("a page without caves says so", "const CAVE = null;" in page
              and "const CAVE_BLOB = null;" in page)


def _syntax(rep, work, *pages):
    node = shutil.which("node")
    if not node:
        rep.skip("the page's script is valid JavaScript", "node is not on PATH")
        return
    for i, page in enumerate(pages):
        js = page[page.index("<script>") + 8:page.rindex("</script>")]
        path = os.path.join(work, "page%d.js" % i)
        with open(path, "w", encoding="utf-8") as f:
            f.write(js)
        r = subprocess.run([node, "--check", path], capture_output=True,
                           text=True)
        rep.check("the page's script is valid JavaScript (%s)"
                  % ("caves" if i == 0 else "surface"), r.returncode == 0,
                  r.stderr.strip()[:200])
