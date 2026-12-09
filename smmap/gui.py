"""A window for the map tool, for people who would rather not open a terminal.

It does exactly what the command line does and writes exactly the same file; all
it adds is somewhere to see the worlds you have, somewhere to put the options,
and a progress bar, since a full world is ten seconds at the usual detail and
forty at the finest.

The render runs on a worker thread and talks back through a queue, because
tkinter may only be touched from the thread that made the window, and a frozen
window is the surest way to look broken.
"""

import os
import queue
import subprocess
import sys
import threading
import traceback
import webbrowser

from . import discover
from . import output

# Pixels per 64 m cell, and what that means on the ground.
DETAILS = [("Quick", 16, "4 m per pixel. Fastest, and the smallest file."),
           ("Normal", 32, "2 m per pixel. Right for most worlds."),
           ("Fine", 64, "1 m per pixel. The sharpest; about four times "
                        "as long, and a much bigger file.")]
DEFAULT_DETAIL = 1

# The pages' colours (viewer.py), so the window looks like what it makes.
BG = "#000000"
PANEL = "#161614"
LINE = "#2a2a28"
LINE2 = "#3a3a37"
FG = "#ffffff"
DIM = "#8f8f8f"
OFF = "#5c5c58"
RED = "#ff0000"
MONO = ("Cascadia Mono", "Consolas", "Lucida Console", "Courier New")
# How far a note sits in from its tick box, so it lines up with the label.
INDENT = 22


class Cancelled(Exception):
    """Raised out of the progress callback to unwind a render."""


def _reveal(path):
    """Show a finished file in the file manager."""
    try:
        if sys.platform == "win32":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path)])
    except OSError:
        webbrowser.open("file:///" + os.path.dirname(path).replace("\\", "/"))


class App(object):
    def __init__(self, root, tk, ttk, filedialog, messagebox):
        self.root, self.tk, self.ttk = root, tk, ttk
        self.filedialog, self.messagebox = filedialog, messagebox
        self.q = queue.Queue()
        self.worker = None
        self.stop = threading.Event()
        self.written = []
        self.saves = []
        self._cache = {}

        root.title("Scrap Mechanic map")
        root.minsize(720, 700)
        self._build()
        self._load_saves()
        root.protocol("WM_DELETE_WINDOW", self._close)
        root.after(80, self._pump)

    # -- layout -----------------------------------------------------------

    def _style(self):
        """The pages' own look: black, one grey, white, one red."""
        tk, ttk = self.tk, self.ttk
        import tkinter.font as tkfont
        have = set(tkfont.families(self.root))
        mono = next((f for f in MONO if f in have), "TkFixedFont")
        self.font = (mono, 9)
        self.font_b = (mono, 9, "bold")
        self.font_note = (mono, 8)
        self.font_head = (mono, 8)
        self.font_title = (mono, 14, "bold")
        line = tkfont.Font(root=self.root, font=self.font).metrics("linespace")

        self.root.configure(background=BG)
        s = ttk.Style(self.root)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure(".", background=BG, foreground=FG, font=self.font,
                    bordercolor=LINE, darkcolor=BG, lightcolor=BG,
                    troughcolor=PANEL, fieldbackground=PANEL,
                    selectbackground=LINE2, selectforeground=FG,
                    insertcolor=FG, focuscolor=BG)
        s.configure("TFrame", background=BG)
        s.configure("TLabel", background=BG, foreground=FG)
        s.configure("Dim.TLabel", foreground=DIM, font=self.font_note)
        s.configure("Head.TLabel", foreground=DIM, font=self.font_head)
        s.configure("Title.TLabel", font=self.font_title)
        s.configure("Rule.TFrame", background=LINE)

        # The theme's own tick is a cross, which reads as "no". These are a
        # box that fills red with a white tick, and a ring with a red dot.
        size = max(13, int(round(line * 0.9)))
        gap = max(7, size // 2)
        self._images = []
        for kind, shape in (("Checkbutton", "box"), ("Radiobutton", "ring")):
            img = {state: self._indicator(shape, state, size, gap)
                   for state in ("off", "hover", "on", "dead", "dead_on")}
            name = "Smm.%s.indicator" % kind
            s.element_create(name, "image", img["off"],
                             ("disabled", "selected", img["dead_on"]),
                             ("disabled", img["dead"]),
                             ("selected", img["on"]),
                             ("active", img["hover"]), sticky="w")
            s.layout("T" + kind, [(kind + ".padding", {"sticky": "nswe",
                "children": [(name, {"side": "left", "sticky": ""}),
                             (kind + ".label", {"side": "left",
                                                "sticky": "nswe"})]})])
            s.configure("T" + kind, background=BG, foreground=FG,
                        font=self.font, padding=(0, 1))
            s.map("T" + kind, background=[("active", BG)],
                  foreground=[("disabled", OFF), ("active", FG)])

        s.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                    foreground=FG, bordercolor=LINE, borderwidth=1,
                    rowheight=line + 8, font=self.font)
        s.map("Treeview", background=[("selected", LINE)],
              foreground=[("selected", RED)])
        s.configure("Treeview.Heading", background=BG, foreground=DIM,
                    bordercolor=LINE, relief="flat", font=self.font_head,
                    padding=(6, 4))
        s.map("Treeview.Heading", background=[("active", PANEL)],
              foreground=[("active", FG)])

        s.configure("TButton", background=PANEL, foreground=FG,
                    bordercolor=LINE2, focusthickness=0, padding=(14, 5),
                    font=self.font)
        s.map("TButton", background=[("disabled", BG), ("pressed", LINE),
                                     ("active", LINE)],
              foreground=[("disabled", OFF)],
              bordercolor=[("disabled", LINE)])
        s.configure("Go.TButton", foreground=RED, bordercolor=RED,
                    font=self.font_b)
        s.map("Go.TButton", foreground=[("disabled", OFF)],
              bordercolor=[("disabled", LINE)])

        s.configure("TEntry", fieldbackground=PANEL, foreground=FG,
                    bordercolor=LINE2, insertcolor=FG, padding=(6, 4))
        s.map("TEntry", bordercolor=[("focus", DIM)])
        s.configure("Vertical.TScrollbar", background=PANEL, troughcolor=BG,
                    bordercolor=BG, arrowcolor=DIM, gripcount=0)
        s.map("Vertical.TScrollbar", background=[("active", LINE2)])
        s.configure("Horizontal.TProgressbar", background=RED,
                    troughcolor=PANEL, bordercolor=LINE, lightcolor=RED,
                    darkcolor=RED, thickness=6)

    def _indicator(self, shape, state, size, gap):
        """One tick box or choice dot, drawn large and brought down so the
        edges are smooth, and handed to Tk as a PNG (no ImageTk needed)."""
        import base64
        import io
        from PIL import Image, ImageDraw

        def rgb(h):
            return tuple(int(h[i:i + 2], 16) for i in (1, 3, 5))

        k = 4
        n = size * k
        im = Image.new("RGBA", ((size + gap) * k, n), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        edge, fill, mark = {
            "off": (LINE2, PANEL, None),
            "hover": (DIM, PANEL, None),
            "on": (RED, RED, FG),
            "dead": (LINE, BG, None),
            "dead_on": (LINE2, LINE, OFF),
        }[state]
        w = max(k, int(round(n / 11.0)))
        box = (w // 2, w // 2, n - 1 - w // 2, n - 1 - w // 2)
        if shape == "box":
            d.rectangle(box, fill=rgb(fill), outline=rgb(edge), width=w)
            if mark:
                d.line([(n * 0.24, n * 0.52), (n * 0.43, n * 0.71),
                        (n * 0.77, n * 0.30)], fill=rgb(mark),
                       width=int(n * 0.13), joint="curve")
        else:
            d.ellipse(box, fill=rgb(PANEL if state != "dead" else BG),
                      outline=rgb(edge), width=w)
            if mark:
                r = n * 0.24
                c = n / 2.0
                d.ellipse((c - r, c - r, c + r, c + r),
                          fill=rgb(RED if state == "on" else OFF))
        im = im.resize((size + gap, size), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, format="PNG")
        photo = self.tk.PhotoImage(master=self.root,
                                   data=base64.b64encode(buf.getvalue()))
        self._images.append(photo)
        return photo

    def _section(self, parent, title):
        """A heading the way the pages set them: small, grey, in capitals."""
        ttk = self.ttk
        box = ttk.Frame(parent)
        ttk.Label(box, text=title.upper(), style="Head.TLabel").pack(anchor="w")
        ttk.Frame(box, style="Rule.TFrame", height=1).pack(fill="x",
                                                          pady=(3, 6))
        return box

    def _option(self, parent, widget, text, note, **kw):
        """A tick box or a choice with a line under it saying what it does."""
        ttk = self.ttk
        row = ttk.Frame(parent)
        row.pack(fill="x", anchor="w", pady=(0, 6))
        w = widget(row, text=text, takefocus=False, **kw)
        w.pack(anchor="w")
        lab = ttk.Label(row, text=note, style="Dim.TLabel", justify="left",
                        wraplength=self.wrap)
        lab.pack(anchor="w", padx=(INDENT, 0))
        self.notes[str(w)] = lab
        return w

    def _enable(self, w, on):
        w.state(["!disabled"] if on else ["disabled"])
        self.notes[str(w)].configure(foreground=DIM if on else OFF)

    def _build(self):
        tk, ttk = self.tk, self.ttk
        self._style()
        self.notes = {}
        self.wrap = 300
        pad = dict(padx=18, pady=(0, 14))

        head = ttk.Frame(self.root)
        head.pack(fill="x", padx=18, pady=(16, 12))
        ttk.Label(head, text="SCRAP MECHANIC MAP",
                  style="Title.TLabel").pack(anchor="w")
        self.sub = ttk.Label(head, style="Dim.TLabel",
                             text="Pick a world, choose what to make, and "
                                  "press Make map.")
        self.sub.pack(anchor="w", pady=(2, 0))

        sec = self._section(self.root, "Your worlds")
        sec.pack(fill="both", expand=True, **pad)
        box = ttk.Frame(sec)
        box.pack(fill="both", expand=True)
        cols = ("kind", "size", "played")
        self.tree = ttk.Treeview(box, columns=cols, selectmode="extended",
                                 height=6)
        self.tree.heading("#0", text="WORLD", anchor="w")
        self.tree.heading("kind", text="KIND", anchor="w")
        self.tree.heading("size", text="SIZE", anchor="e")
        self.tree.heading("played", text="   LAST PLAYED", anchor="w")
        self.tree.column("#0", width=270, minwidth=140)
        self.tree.column("kind", width=100, anchor="w", stretch=False)
        self.tree.column("size", width=90, anchor="e", stretch=False)
        self.tree.column("played", width=170, anchor="w", stretch=False)
        bar = ttk.Scrollbar(box, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=bar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        bar.pack(side="right", fill="y")
        self.tree.bind("<Double-1>", lambda e: self._start())
        self.tree.bind("<<TreeviewSelect>>",
                       lambda e: (self._retime(), self._name_note()))
        ttk.Label(sec, style="Dim.TLabel",
                  text="Ctrl-click or shift-click to make several at once."
                  ).pack(anchor="w", pady=(4, 0))

        cols = ttk.Frame(self.root)
        cols.pack(fill="x", **pad)
        cols.columnconfigure((0, 1), weight=1, uniform="col")

        # What comes out: one of three, not two tick boxes that undo each other.
        self.kind = tk.StringVar(value="page")
        self.png = tk.BooleanVar(value=False)
        self.three_d = tk.BooleanVar(value=False)
        self.objects = tk.BooleanVar(value=True)
        make = self._section(cols, "What to make")
        make.grid(row=0, column=0, sticky="nwe", padx=(0, 16))
        self._option(make, ttk.Radiobutton, "Map page",
                     "A map in your browser to zoom, drag and search for "
                     "places.", variable=self.kind, value="page",
                     command=self._sync)
        self._option(make, ttk.Radiobutton, "3D page",
                     "The world in 3D in your browser, to fly around.",
                     variable=self.kind, value="3d", command=self._sync)
        self.objects_box = self._option(
            make, ttk.Checkbutton, "Every object as a model",
            "Buildings, rocks and trees stand up as models. Untick for a "
            "smaller page where they are bumps in the ground.",
            variable=self.objects)
        self.objects_box.master.pack_configure(padx=(INDENT, 0))
        self._option(make, ttk.Radiobutton, "Picture",
                     "One PNG image, to share or print. Nothing to click.",
                     variable=self.kind, value="png", command=self._sync)

        self.detail = tk.IntVar(value=DEFAULT_DETAIL)
        det = self._section(cols, "Detail")
        det.grid(row=0, column=1, sticky="nwe")
        for i, (label, px, note) in enumerate(DETAILS):
            self._option(det, ttk.Radiobutton, label, note,
                         variable=self.detail, value=i, command=self._retime)

        show = self._section(self.root, "On the map")
        show.pack(fill="x", **pad)
        grid = ttk.Frame(show)
        grid.pack(fill="x")
        grid.columnconfigure((0, 1), weight=1, uniform="col")
        left, right = ttk.Frame(grid), ttk.Frame(grid)
        left.grid(row=0, column=0, sticky="nwe", padx=(0, 16))
        right.grid(row=0, column=1, sticky="nwe")
        self.structures = tk.BooleanVar(value=True)
        self.shade = tk.BooleanVar(value=True)
        self.creations = tk.BooleanVar(value=True)
        self.underground = tk.BooleanVar(value=True)
        self._option(left, ttk.Checkbutton, "Buildings, rocks and trees",
                     "Untick for the bare ground: terrain and water only.",
                     variable=self.structures, command=self._retime)
        self.shade_box = self._option(
            left, ttk.Checkbutton, "Shaded hills",
            "Light from one side so slopes show. The 3D page lights itself.",
            variable=self.shade)
        self._option(right, ttk.Checkbutton, "What you built",
                     "Your creations, beds, beacons and where robots died.",
                     variable=self.creations)
        self._option(right, ttk.Checkbutton, "Underground floors",
                     "A map of every floor below the world you have been "
                     "down to, beside the main one.",
                     variable=self.underground)

        sec = self._section(self.root, "Save in")
        sec.pack(fill="x", **pad)
        row = ttk.Frame(sec)
        row.pack(fill="x")
        self.folder = tk.StringVar(value=output.default_folder())
        ttk.Entry(row, textvariable=self.folder, font=self.font).pack(
            side="left", fill="x", expand=True, padx=(0, 8))
        ttk.Button(row, text="Browse", command=self._browse).pack(side="left")
        row = ttk.Frame(sec)
        row.pack(fill="x", pady=(8, 0))
        ttk.Label(row, text="File name").pack(side="left", padx=(0, 8))
        self.name = tk.StringVar(value="")
        ttk.Entry(row, textvariable=self.name, font=self.font).pack(
            side="left", fill="x", expand=True)
        self.name_note = ttk.Label(sec, style="Dim.TLabel", text="")
        self.name_note.pack(anchor="w", pady=(4, 0))
        self.name.trace_add("write", lambda *a: self._name_note())

        foot = ttk.Frame(self.root)
        foot.pack(fill="x", padx=18, pady=(0, 18))
        self.progress = ttk.Progressbar(foot, mode="determinate", maximum=1000)
        self.progress.pack(fill="x")
        line = ttk.Frame(foot)
        line.pack(fill="x", pady=(10, 0))
        self.status = ttk.Label(line, text="", style="Dim.TLabel")
        self.status.pack(side="left")
        self.go = ttk.Button(line, text="Make map", command=self._start,
                             style="Go.TButton")
        self.go.pack(side="right")
        self.reveal = ttk.Button(line, text="Show the file", state="disabled",
                                 command=self._reveal_last)
        self.reveal.pack(side="right", padx=(0, 8))
        self.root.bind("<Return>", lambda e: self._start())
        self._sync()

    # -- saves ------------------------------------------------------------

    def _load_saves(self):
        self.saves = discover.find_saves()
        for s in self.saves:
            kind = "Survival" if s.folder.lower() == "survival" else "Creative"
            self.tree.insert("", "end", text=s.name, values=(
                kind, "%.1f MB" % (s.size / 1e6),
                "   " + output.human_age(s.mtime)))
        if not self.saves:
            self._set_status("No Scrap Mechanic saves found on this PC.")
            self.go.state(["disabled"])
            return
        first = [i for i, s in enumerate(self.saves)
                 if s.folder.lower() == "survival"]
        pick = first[0] if first else 0
        item = self.tree.get_children()[pick]
        self.tree.selection_set(item)
        self.tree.focus(item)
        self.tree.see(item)
        self._retime()

    def _chosen(self):
        idx = [self.tree.index(i) for i in self.tree.selection()]
        return [self.saves[i] for i in idx] or self.saves[:1]

    def _retime(self):
        """A rough idea of the wait, so a Fine render is not a surprise."""
        if self.worker and self.worker.is_alive():
            return
        n = max(len(self._chosen()), 1)
        # Fitted to a full 9.2 x 7.2 km world, which is what a survival world
        # is: 5, 10 and 40 seconds for the three levels of detail. The constant
        # is the prefab trees, which cost the same whatever the pixel; the
        # square term is packing the image into the page, which does not.
        f = (DETAILS[self.detail.get()][1] / 32.0) ** 2
        secs = n * ((3 + 6 * f if self.structures.get() else 2 + 3.5 * f)
                    + 0.85 * f * f)
        how_long = ("%d seconds" % max(5, 5 * round(secs / 5.0)) if secs < 75
                    else "%g minutes" % (round(secs / 30.0) / 2.0))
        self._set_status("%s about %s" % (
            "%d worlds take" % n if n > 1 else "one world takes", how_long))

    def _sync(self):
        """Set what is made from the one choice, and grey out what it ignores:
        the 3D page lights the ground itself, and only it has models."""
        kind = self.kind.get()
        self.png.set(kind == "png")
        self.three_d.set(kind == "3d")
        self._enable(self.objects_box, kind == "3d")
        self._enable(self.shade_box, kind != "3d")
        self._retime()
        self._name_note()

    def _paths(self, saves=None):
        """The file each chosen world's map will be written to. A name you gave
        it is used as it is for one world, and in front of each world's name
        for several, so two worlds never write over each other."""
        saves = saves or self._chosen()
        given = output.named(self.name.get())
        out = []
        for s in saves:
            name = (given if len(saves) == 1 or not given
                    else "%s_%s" % (given, output.safe_name(s.name)))
            out.append((s, name, output.default_path(
                self.folder.get().strip(), s.name, self.png.get(),
                self.three_d.get(), name=name)))
        return out

    def _name_note(self):
        """Say what will be written, so the name is not a guess."""
        if not hasattr(self, "name_note") or not self.saves:
            return
        paths = self._paths()
        first = os.path.basename(paths[0][2])
        more = (" and %d more" % (len(paths) - 1)) if len(paths) > 1 else ""
        hint = ("" if self.name.get().strip()
                else "  (type a name to keep this one and make another)")
        self.name_note.configure(text="Writes %s%s%s" % (first, more, hint))

    def _browse(self):
        d = self.filedialog.askdirectory(initialdir=self.folder.get(),
                                         title="Where should the map go?")
        if d:
            self.folder.set(os.path.normpath(d))

    # -- running ----------------------------------------------------------

    def _start(self):
        if self.worker and self.worker.is_alive():
            self.stop.set()
            self._set_status("stopping...")
            return
        saves = self._chosen()
        if not saves:
            return
        folder = self.folder.get().strip()
        if not os.path.isdir(folder):
            self.messagebox.showerror(
                "Scrap Mechanic map",
                "There is no folder called\n\n%s" % folder)
            return
        paths = self._paths(saves)
        there = [p for _, _, p in paths if os.path.exists(p)]
        if there and not self.messagebox.askyesno(
                "Scrap Mechanic map",
                "%s already exists%s.\n\nReplace it? Choose No and type a "
                "different file name to keep it."
                % (os.path.basename(there[0]),
                   "" if len(there) == 1 else
                   " (and %d more)" % (len(there) - 1)),
                icon="warning", default="no"):
            return
        names = {id(s): n for s, n, _ in paths}
        self.written = []
        self.stop.clear()
        self.progress["value"] = 0
        self.go.configure(text="Stop")
        self.reveal.state(["disabled"])
        opts = dict(px=DETAILS[self.detail.get()][1],
                    structures=self.structures.get(),
                    shade=self.shade.get(), png=self.png.get(),
                    three_d=self.three_d.get(), objects=self.objects.get(),
                    underground=self.underground.get(),
                    creations=self.creations.get(), folder=folder,
                    names=names)
        self.worker = threading.Thread(target=self._work, args=(saves, opts),
                                       daemon=True)
        self.worker.start()

    def _work(self, saves, opts):
        try:
            from PIL import Image
            from . import assets, savefile, tiles
            from .render import MapRenderer

            self._post("say", "finding the game")
            game = discover.find_game()
            if not game:
                raise RuntimeError(
                    "Could not find your Scrap Mechanic installation.\n"
                    "Is the game installed through Steam on this PC?")
            index = self._cache.get("index")
            if index is None:
                self._post("say", "reading the terrain tiles")
                index = tiles.TileIndex(game)
                if not index:
                    raise RuntimeError(
                        "Found the game at\n%s\nbut no terrain tiles in it." % game)
                self._cache["index"] = index
            db = self._cache.get("db")
            if db is None:
                self._post("say", "reading the asset catalogue")
                db = assets.AssetDb(game)
                self._cache["db"] = db
            cat = self._cache.get("cat")
            if cat is None and opts["creations"]:
                from . import creations
                self._post("say", "reading the blocks and parts")
                cat = self._cache["cat"] = creations.Catalogue(game)

            done = []
            for n, save in enumerate(saves):
                self._check()
                base = float(n) / len(saves)
                span = 1.0 / len(saves)
                self._post("say", "reading %s" % save.name)
                with savefile.SaveFile(save.path) as sf:
                    cd = sf.cell_data()
                    if cd is None:
                        self._post("skip", (save.name, "no overworld terrain"))
                        continue
                    info = sf.game_info()
                    # Asked before the surface is drawn: its page carries the
                    # lift panel that links to the floors under it.
                    found = []
                    if opts["underground"]:
                        from . import underground as ug
                        self._post("say", "looking under %s" % save.name)
                        found = ug.floors(sf, index)
                    saved = self._saved(sf, sf.overworld_id(), info, cat, opts)
                    r = MapRenderer(cd, index, px=opts["px"], asset_db=db,
                                    structures=opts["structures"])

                    def step(a, b, base=base, span=span, name=save.name):
                        self._check()
                        self._post("progress",
                                   (base + span * (0.9 * a / max(b, 1)),
                                    "drawing %s  %d%%" % (name, 100 * a // max(b, 1))))

                    arr = r.render(hillshade=opts["shade"], progress=step,
                                   fields=opts["three_d"])
                    if saved is not None:
                        from . import creations
                        creations.paint(arr, r, saved.builds)
                    self._post("progress", (base + span * 0.92,
                                            "writing the file"))
                    name = opts["names"].get(id(save), "")
                    path = output.default_path(opts["folder"], save.name,
                                               opts["png"], opts["three_d"],
                                               name=name)
                    # A plain image has no bar to put a lift panel in.
                    lift = (output.lift_for(save, found,
                                            three_d=opts["three_d"], name=name)
                            if found and not opts["png"] else None)
                    if opts["three_d"]:
                        def stand(a, b, base=base, span=span, name=save.name):
                            self._check()
                            self._post("progress",
                                       (base + span * (0.92 + 0.06 * a / max(b, 1)),
                                        "standing up %s  %d%%"
                                        % (name, 100 * a // max(b, 1))))

                        output.write_map3d(path, r, cd, info, save, db=db,
                                           objects=opts["objects"],
                                           progress=stand, floors=lift,
                                           saved=saved)
                    else:
                        img = Image.fromarray(arr)
                        output.write_map(path, img, r, cd, info, save,
                                         png=opts["png"], floors=lift,
                                         saved=saved)
                    done.append(path)
                    self._post("wrote", (save.name, path, len(r.missing)))
                    for floor in found:
                        self._check()
                        self._post("say", "drawing floor %s of %s"
                                   % (floor.label, save.name))
                        done.append(self._floor(floor, found, save, sf, index,
                                                db, cat, info, opts))
            self._post("finished", done)
        except Cancelled:
            self._post("cancelled", None)
        except Exception:
            self._post("failed", traceback.format_exc())

    def _saved(self, sf, world_id, info, cat, opts):
        """What one world of the save holds, or None if it was not asked for."""
        if not opts["creations"] or world_id is None:
            return None
        from . import creations
        try:
            return creations.gather(sf, world_id, cat,
                                    info.get("gametick") or 0)
        except Exception:
            # A world whose bodies will not read is still a world worth
            # drawing; the terrain is the map and this is what is on it.
            return None

    def _floor(self, floor, found, save, sf, index, db, cat, info, opts):
        """One underground floor, written beside the surface map."""
        from PIL import Image
        from . import underground as ug

        rock, materials, _ = ug.rock_of(floor, sf, index)
        r = ug.UndergroundRenderer(floor, index,
                                   px=ug.plan_px(opts["px"],
                                                 three_d=opts["three_d"]),
                                   asset_db=db,
                                   structures=opts["structures"],
                                   rock=rock, materials=materials)
        saved = self._saved(sf, floor.world.id, info, cat, opts)
        arr = r.render(hillshade=opts["shade"], progress=lambda a, b: self._check(),
                       fields=opts["three_d"])
        if saved is not None:
            from . import creations
            creations.paint(arr, r, saved.builds)
        name = opts["names"].get(id(save), "")
        path = output.floor_path(opts["folder"], save.name, floor.label,
                                 png=opts["png"], three_d=opts["three_d"],
                                 name=name)
        lift = (None if opts["png"] else
                output.lift_for(save, found, here=floor,
                                three_d=opts["three_d"], name=name))
        if opts["three_d"]:
            output.write_floor3d(path, r, floor, info, save, db=db,
                                 objects=opts["objects"], floors=lift,
                                 saved=saved, rock=rock, materials=materials)
        else:
            output.write_floor(path, Image.fromarray(arr), r, floor, info, save,
                               png=opts["png"], floors=lift, saved=saved,
                               rock=rock, materials=materials)
        return path

    def _check(self):
        if self.stop.is_set():
            raise Cancelled()

    def _post(self, kind, payload):
        self.q.put((kind, payload))

    # -- the ui side of the conversation ----------------------------------

    def _pump(self):
        try:
            while True:
                kind, payload = self.q.get_nowait()
                self._handle(kind, payload)
        except queue.Empty:
            pass
        self.root.after(80, self._pump)

    def _handle(self, kind, payload):
        if kind == "say":
            self._set_status(payload)
        elif kind == "progress":
            frac, text = payload
            self.progress["value"] = int(1000 * frac)
            self._set_status(text)
        elif kind == "skip":
            name, why = payload
            self._set_status("%s: %s" % (name, why))
        elif kind == "wrote":
            name, path, missing = payload
            self.written.append(path)
            if missing:
                self._set_status("%s: %d tile kind(s) are not on this PC and "
                                 "came out purple. They belong to a mod — "
                                 "subscribe to it and run the game once."
                                 % (name, missing))
        elif kind == "finished":
            self._end()
            self.progress["value"] = 1000
            if not self.written:
                self._set_status("Nothing to draw. Creative worlds with no "
                                 "terrain have no map.")
                return
            self._set_status("done: %s" % os.path.basename(self.written[0])
                             + ("" if len(self.written) == 1
                                else " and %d more" % (len(self.written) - 1)))
            self.reveal.state(["!disabled"])
            self._open(self.written[0])
        elif kind == "cancelled":
            self._end()
            self.progress["value"] = 0
            self._set_status("stopped")
        elif kind == "failed":
            self._end()
            self.progress["value"] = 0
            self._set_status("that did not work")
            lines = [l for l in payload.strip().splitlines() if l.strip()]
            self.messagebox.showerror("Scrap Mechanic map", lines[-1]
                                      if lines else "Unknown error")

    def _end(self):
        self.go.configure(text="Make map")

    def _open(self, path):
        if not path.lower().endswith(".html") and hasattr(os, "startfile"):
            try:
                os.startfile(path)        # the machine's own image viewer
                return
            except OSError:
                pass
        webbrowser.open("file:///" + path.replace("\\", "/"))

    def _reveal_last(self):
        if self.written:
            _reveal(self.written[0])

    def _set_status(self, text):
        self.status.configure(text=text)

    def _close(self):
        self.stop.set()
        self.root.destroy()


def run():
    """Open the window. Returns False if this Python has no tkinter."""
    try:
        import tkinter as tk
        from tkinter import ttk, filedialog, messagebox
    except ImportError:
        return False

    if sys.platform == "win32":
        # Without this the whole window is drawn blurry on a scaled display.
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    root = tk.Tk()
    App(root, tk, ttk, filedialog, messagebox)
    if sys.platform == "win32":
        # A dark title bar to go with the window, where Windows offers one.
        try:
            import ctypes
            root.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(root.winfo_id())
            on = ctypes.c_int(1)
            for attr in (20, 19):       # DWMWA_USE_IMMERSIVE_DARK_MODE
                if not ctypes.windll.dwmapi.DwmSetWindowAttribute(
                        hwnd, attr, ctypes.byref(on), ctypes.sizeof(on)):
                    break
        except Exception:
            pass
    root.mainloop()
    return True
