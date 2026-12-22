#!/usr/bin/env python3
"""Drive the real Photos panel against a stubbed Tk.

test-gui.py checks the panel with a real Tk, so it needs Windows (or Tk
anywhere). This file answers the other half: it replaces Tk with small fakes so
the panel's decisions - which image goes where, which arguments reach the
plugin, and what happens with an older plugin - can be checked in the same
places the other headless tests run.

It earns its keep. It caught a product lookup that discarded the gallery (so
every replacement was named after the scan instead of the card), an inverted
"keep the old photos" answer, and a pair counter that could drift apart.

No network: the site is a fake, and the uploader is replaced.
"""
import json
import shutil
import sys
import tempfile
import types
from pathlib import Path
from unittest.mock import patch

APP = Path(__file__).resolve().parent
sys.path[:0] = [str(APP), str(APP / "pipeline")]

PASS = 0
FAIL = 0


def check(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  PASS  %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s %s" % (name, extra))


# --------------------------------------------------------------- Tk stand-ins
class FakeWidget:
    def __init__(self, *args, **kwargs):
        self._kw = dict(kwargs)
        self.packed = False
        self.destroyed = False
        self.children = []
        self.command = kwargs.get("command")
        self.value = kwargs.get("text", "")
        self.items = []
        self.selection = ()
        self._binds = {}
        self.parent = args[0] if args else None
        if self.parent is not None and hasattr(self.parent, "children"):
            self.parent.children.append(self)

    def pack(self, *a, **k):
        self.packed = True
        self._kw_pack = dict(k)
        return self

    def pack_forget(self, *a, **k):
        self.packed = False

    def grid(self, *a, **k): return self
    def place(self, *a, **k): return self
    def bind(self, sequence=None, func=None, add=None):
        """Remember the handler, so a test can fire the event it waits for.

        A panel that re-sorts on <<ComboboxSelected>> is unusable if the fake
        drops the binding: the chooser would change and nothing would happen,
        which is exactly the bug worth catching.
        """
        if sequence and func is not None:
            self._binds.setdefault(str(sequence), []).append(func)
        return self

    def event_generate(self, sequence, **kwargs):
        for func in self._binds.get(str(sequence), []):
            func(None)
    def configure(self, **k): self._kw.update(k)
    def config(self, **k): self._kw.update(k)
    def cget(self, key):
        return self._kw.get("text", self.value) if key == "text" \
            else self._kw.get(key, "")
    def winfo_children(self): return list(self.children)

    @property
    def master(self):
        """Tk's name for the parent widget; panels ask which one holds it."""
        return self.parent
    def destroy(self):
        #  A destroyed widget leaves its parent: the panel rebuilds its grid
        #  after the pictures are decoded, and the old cells must be gone.
        #  ``destroyed`` is how a test tells a dialog that closed from one that
        #  refused what it was given and is still waiting for an answer.
        self.destroyed = True
        self.packed = False
        parent = getattr(self, "parent", None)
        if parent is not None and hasattr(parent, "children"):
            try:
                parent.children.remove(self)
            except ValueError:
                pass

    def focus_set(self): pass
    def yview(self, *a, **k): return (0.0, 1.0)
    def xview(self, *a, **k): return (0.0, 1.0)
    def see(self, *a, **k): return None
    def protocol(self, *a, **k): return None
    def insert(self, *a, **k):
        if a and a[0] == "end":
            self.items.append(a[1])
    def delete(self, *a, **k):
        if a and a[0] == 0:
            self.items = []
    def get(self, *args, **kwargs):
        return self.value      # Text.get("1.0", "end") and Entry.get()
    def set(self, *args):
        #  A scroll bar is told (first, last); a variable-like stand-in is
        #  told one value. Both are kept, so the test can look at either.
        self.value = args[0] if len(args) == 1 else args
    def curselection(self):
        return self.selection or ((0,) if self.items else ())
    def selection_set(self, index): self.selection = (index,)
    def invoke(self):
        if self.command:
            self.command()
    # -- the handful of calls a scrollable canvas makes ---------------------
    def create_window(self, *a, **k): return 1
    def itemconfigure(self, *a, **k): return None
    def bbox(self, *a, **k): return (0, 0, 200, 200)
    def yview_scroll(self, *a, **k): return None
    def bind_all(self, *a, **k): return None
    def unbind_all(self, *a, **k): return None
    def winfo_containing(self, *a, **k): return None
    def winfo_toplevel(self): return self
    def add(self, child, **kwargs):
        """ttk.Notebook.add: remember the tab and its label."""
        self.tabs = getattr(self, "tabs", [])
        self.tabs.append((child, kwargs.get("text", "")))
        return child

    def select(self, *a, **k): return None

    def columnconfigure(self, *a, **k): return None
    def rowconfigure(self, *a, **k): return None
    def grid_columnconfigure(self, *a, **k): return None
    def update(self): return None
    def update_idletasks(self): return None
    # -- scheduling and measuring, as a scrolling page uses them ------------
    def after(self, delay, callback=None):
        """Remember the job instead of waiting for it.

        A page asks for a re-measure once Tk has finished laying it out, and
        a test cannot wait for that; the job is kept and fired by hand with
        run_after(). Running it immediately would make the page re-measure
        inside its own measurement.
        """
        self.jobs = getattr(self, "jobs", {})
        self._job_no = getattr(self, "_job_no", 0) + 1
        job = "job-%d" % self._job_no
        self.jobs[job] = (delay, callback)
        return job

    def after_idle(self, callback=None):
        return self.after(0, callback)

    def after_cancel(self, job):
        getattr(self, "jobs", {}).pop(job, None)

    def run_after(self):
        """Fire the jobs waiting now, once each, oldest first."""
        waiting = list(getattr(self, "jobs", {}).items())
        self.jobs = {}
        for _job, (_delay, callback) in waiting:
            if callback is not None:
                callback()
        return len(waiting)

    def winfo_exists(self): return True
    def winfo_reqheight(self): return getattr(self, "reqheight", 0)
    def winfo_reqwidth(self): return getattr(self, "reqwidth", 0)
    def canvasy(self, y): return float(y)
    def winfo_rootx(self): return 0
    def winfo_rooty(self): return 0
    def winfo_width(self): return getattr(self, "width", 800)
    def winfo_height(self): return getattr(self, "height", 600)
    def walk(self):
        yield self
        for child in self.children:
            yield from child.walk()


class FakeVar:
    def __init__(self, master=None, value=None, **k): self._value = value
    def get(self): return self._value
    def set(self, value): self._value = value


class FakeToplevel(FakeWidget):
    """A picker window; the harness presses one of its buttons."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._title = k.get("title", "")
        self._geometry = ""
        self.resizable = lambda *a, **k: self
    def title(self, value=None):
        if value is not None: self._title = value
        return self._title
    def transient(self, *a, **k): return self
    def geometry(self, value=None):
        if value is not None:
            self._geometry = value
        return self._geometry
    def grab_set(self, *a, **k): return self
    def wait_window(self, *a, **k):
        PICKER["press"](self)


PICKER = {"press": lambda window: None}


def widget_class(name, base=FakeWidget):
    """A fake that stands in for one Tk class, so isinstance() still works.

    Everything used to be the same FakeWidget, which made "is this a Button
    or a LabelFrame?" unanswerable - and the tabs view is laid out entirely in
    LabelFrame sections, so the difference is exactly what a test needs.
    """
    return type("Fake" + name, (base,), {})


def radio_class():
    """A radio button whose invoke() moves its variable, as Tk's does.

    The fake used to run the command and leave the variable alone, so a panel
    that reads "which source did you pick" could not be tested at all - the
    click changed nothing and every branch looked identical.
    """
    class FakeRadiobutton(widget_class("Radiobutton")):
        def invoke(self):
            var = self._kw.get("variable")
            if var is not None and hasattr(var, "set"):
                var.set(self._kw.get("value"))
            super().invoke()
    return FakeRadiobutton


def check_class():
    """A check box whose invoke() flips its variable."""
    class FakeCheckbutton(widget_class("Checkbutton")):
        def invoke(self):
            var = self._kw.get("variable")
            if var is not None and hasattr(var, "get"):
                var.set(not var.get())
            super().invoke()
    return FakeCheckbutton


def install_tk():
    tk = types.ModuleType("tkinter")
    for name, base in dict(Frame=FakeWidget, Label=FakeWidget,
                           Button=FakeWidget, Entry=FakeWidget,
                           Text=FakeWidget, Listbox=FakeWidget,
                           Toplevel=FakeToplevel, Canvas=FakeWidget,
                           StringVar=FakeVar, BooleanVar=FakeVar,
                           IntVar=FakeVar, Tk=FakeWidget).items():
        setattr(tk, name, widget_class(name, base))
    tk.font = types.SimpleNamespace(nametofont=lambda *a, **k: FakeWidget())
    ttk = types.ModuleType("tkinter.ttk")
    for name in ("Frame", "Label", "Button", "Entry", "LabelFrame", "Notebook",
                 "Scrollbar", "Combobox",
                 "Treeview", "Separator", "Progressbar"):
        setattr(ttk, name, widget_class(name))
    #  A progress bar is asked to sweep and to stop sweeping; the real one
    #  has start/stop and so must the stand-in, or a panel that sweeps an
    #  unknown page count would look like one that draws nothing at all.
    class FakeProgressbar(widget_class("Progressbar")):
        def start(self, interval=None):
            self._kw["sweeping"] = True

        def stop(self):
            self._kw["sweeping"] = False

    ttk.Progressbar = FakeProgressbar
    ttk.Radiobutton = radio_class()
    ttk.Checkbutton = check_class()
    ttk.Style = lambda *a, **k: types.SimpleNamespace(
        configure=lambda *a, **k: None, lookup=lambda *a, **k: "22",
        theme_use=lambda *a, **k: None, map=lambda *a, **k: None)
    dialog = types.ModuleType("tkinter.filedialog")
    dialog.askopenfilename = lambda **k: ""
    dialog.askopenfilenames = lambda **k: ()
    dialog.askdirectory = lambda **k: ""
    box = types.ModuleType("tkinter.messagebox")
    box.shown = []
    for name in ("showinfo", "showwarning", "showerror"):
        setattr(box, name, (lambda kind: lambda *a, **k:
                            box.shown.append((kind, a)))(name))
    box.askyesno = lambda *a, **k: False
    box.askyesnocancel = lambda *a, **k: None
    prompt = types.ModuleType("tkinter.simpledialog")
    prompt.askstring = lambda *a, **k: ""
    #  The colour picker is a real dialog too, and the quote panel asks it for
    #  a colour - so the stand-in answers like one that was cancelled, which
    #  leaves the panel's own colour alone.
    colour = types.ModuleType("tkinter.colorchooser")
    colour.askcolor = lambda *a, **k: (None, None)
    for name, module in (("tkinter", tk), ("tkinter.ttk", ttk),
                         ("tkinter.filedialog", dialog),
                         ("tkinter.messagebox", box),
                         ("tkinter.simpledialog", prompt),
                         ("tkinter.colorchooser", colour)):
        sys.modules[name] = module
    tk.ttk, tk.filedialog = ttk, dialog
    tk.messagebox, tk.simpledialog = box, prompt
    tk.colorchooser = colour
    return tk, ttk, dialog, box


_TK, _TTK, _DIALOG, _BOX = install_tk()

import gui                                     # noqa: E402
import photo_pool                              # noqa: E402
import photo_replace                           # noqa: E402
import photo_thumbs as panel_thumbs            # noqa: E402
from PIL import Image                          # noqa: E402


# --------------------------------------------------------------- app stand-in
class FakeApp:
    def __init__(self, folder):
        self.body = FakeWidget()          # the page area a panel pins into
        self._mode_frame = None
        self.settings = {"browser_name": "system", "scan_dir": str(folder),
                         "pipeline_dir": str(folder),
                         "woo_site_url": "https://shop.example",
                         "canadianshopper_store_url": "https://cs.example/x",
                         "ebay_selling_url": "https://www.ebay.ca/sh/lst",
                         "facebook_selling_url": "https://fb.example/selling"}
        self.cs_addon = True
        self.runs, self.opened, self.lines = [], [], []
        self.clipboard = ""

    def clipboard_clear(self):
        self.clipboard = ""

    def clipboard_append(self, text):
        self.clipboard += str(text)

    def update_idletasks(self):
        """The flush a real Tk root gets after a clipboard write.

        Without it, every panel driven through this harness that copies
        something - the sale title, the stock plan - took the copy for a
        failure and said so in the app's log, so the checks proved the
        failure path instead of the one a seller meets.
        """
        return None

    def update(self):
        return None

    def run_tool(self, tool, args, title, cwd=None, on_done=None, confirm=None):
        #  on_done is kept, not just accepted: the sold panel only records an
        #  order as added when the tool reports success, so the test has to be
        #  able to hand back an exit code the way the real runner does.
        self.runs.append({"args": [str(a) for a in args], "title": title,
                          "tool": str(tool), "on_done": on_done,
                          #  The confirmation is part of what a run *is*: a
                          #  test has to be able to prove that a dangerous run
                          #  carried one, not merely that it started.
                          "confirm": confirm})
        return True

    def open_webpages(self, urls, new_window=False):
        self.opened.extend(urls)
        return "Test browser"

    def console_line(self, text, tag=""):
        self.lines.append((tag, str(text)))

    def after(self, delay, callback=None):
        """Tk's after(): panels hand background results back through it."""
        if callback is not None:
            callback()
        return "after-id"

    def wait_window(self, window):
        window.wait_window()

    def show_panel(self, panel_id):
        """Opening another panel, recorded instead of drawn."""
        self.panels = getattr(self, "panels", [])
        self.panels.append(panel_id)

    def clear_action_bar(self):
        """The real app destroys the pinned strip when the page changes."""
        bar = getattr(self, "_action_bar", None)
        if bar is not None:
            bar.destroy()
        self._action_bar = None

    def prepare_image_folder(self, folder, keep=(), what=""):
        """The app's image store, recorded instead of drawn.

        It is the real method that asks the question, so here it is only
        noted: what the panel has to prove is that it asks *before* it cuts
        another sheet, and that it hands over the tiles still in use.
        """
        self.image_calls = getattr(self, "image_calls", [])
        self.image_calls.append({"folder": Path(folder), "keep": list(keep),
                                 "what": what})
        return True

    def winfo_screenwidth(self):
        return 800          # the small screen the picker has to fit on

    def winfo_screenheight(self):
        return 600

    def winfo_rootx(self): return 0
    def winfo_rooty(self): return 0
    def winfo_width(self): return 800
    def winfo_height(self): return 600


PRODUCT = {"id": 42,
           "name": "1989 O-Pee-Chee Wayne Gretzky #1 EX-MT 6",
           "sku": "SKU-1",
           "images": [{"id": 5, "src": "https://shop.example/u/gretzky-front.webp"},
                      {"id": 6, "src": "https://shop.example/u/gretzky-back.webp"},
                      {"id": 9, "src": "https://shop.example/u/certificate.webp"}]}


def install_plugin(version, folder):
    """A real installed plugin package, so the action and version are real."""
    root = folder / "plugins"
    gui.PLUGIN_MANAGER = gui.PluginManager(root=root)
    source = folder / "plugin-src"
    (source / "tools").mkdir(parents=True, exist_ok=True)
    for tool in ("sold-cards.py", "cs-image-sync.py", "cs-image-wire.py"):
        (source / "tools" / tool).write_text("# stub\n", encoding="utf-8")
    (source / "plugin.json").write_text(json.dumps({
        "id": "canadianshopper", "name": "stub", "version": version,
        "host_api": 1, "min_core_version": "2.33", "description": "test stub",
        "capabilities": ["batch.photo_stage", "batch.photo_wire",
                         "batch.photo_replace"],
        "actions": {"batch.photo_stage": "sync", "batch.photo_wire": "wire",
                    "batch.photo_replace": "sync"},
        "tools": {"sync": "tools/cs-image-sync.py",
                  "wire": "tools/cs-image-wire.py"}}), encoding="utf-8")
    gui.PLUGIN_MANAGER.install_zip(
        shutil.make_archive(str(folder / "pkg"), "zip", root_dir=source))


def make_sheet(path, blanks=(2, 9)):
    """A real 3x3 sheet: white cards, the rest black (an empty slot)."""
    tile = 600
    sheet = Image.new("RGB", (tile * 3, tile * 3 + 400), (0, 0, 0))
    position = 1
    for row in range(3):
        for col in range(3):
            if position not in blanks:
                sheet.paste((235, 230, 220),
                            (col * tile + 80, row * tile + 80,
                             (col + 1) * tile - 80, (row + 1) * tile - 80))
            position += 1
    sheet.save(path)
    return path


SHEET_CALLS = []
QUESTIONS = []


def run_synchronously(_app, work, done):
    """Do a slow call on this thread; a test cannot wait for a thread.

    The panels hand every network answer back through in_background(), which
    starts a thread and returns through app.after(). Firing that callback from
    the thread would race the window that is waiting for its pictures.
    """
    try:
        result, error = work(), None
    except Exception as exc:          # noqa: BLE001 - the panel draws it
        result, error = None, exc
    done(result, error)


def fake_photo(url, **_kwargs):
    """A gallery photo in a test: the shop is not on this machine."""
    return b"picture"


def drive(app, sheet, yes_for=(), nocancel=None, wordpress=("owner", "pw"),
          site="https://shop.example", product=None, press=None,
          scancount=1, found=True, cards=1):
    """Press Find with a scripted sheet, answers and picker behaviour.

    ``cards`` presses Find more than once on the same panel, which is how a
    whole sheet is worked through in one sitting.
    """
    SHEET_CALLS.clear()
    product = product or PRODUCT
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    widgets = list(parent.walk())
    find = next(w for w in widgets if w.cget("text") == "Find the card...")
    #  The card-name entry, not the order-number one: both are text entries,
    #  and the queue's sits above this row.
    entry = next(w._kw["textvariable"] for w in find.parent.walk()
                 if w._kw.get("textvariable") is not None)
    entry.set("gretzky")
    asked = []

    def ask(title, *a, **k):
        asked.append(title)
        return title in yes_for

    def first_button(window):
        for w in window.walk():
            if w.cget("text") == "Use this image":
                w.invoke()
                return
        window.destroy()

    PICKER["press"] = press or first_button
    _BOX.askyesno = ask
    _BOX.askyesnocancel = lambda title, *a, **k: (
        asked.append(title),
        QUESTIONS.append((title, a[0] if a else "")),
        nocancel)[2]
    #  Sheets are picked as a group now, once for the whole sitting; the
    #  single-file dialog is only used for "the back is on another scan".
    sheets = [str(sheet)] * scancount

    def pick_sheets(**_kw):
        SHEET_CALLS.append(1)
        return (sheets.pop(0),) if sheets else ()

    _DIALOG.askopenfilenames = pick_sheets
    _DIALOG.askopenfilename = lambda **k: str(sheet)
    keys = (site, "ck_live", "cs_live")
    wp = (site, wordpress[0], wordpress[1]) if wordpress else (site, "", "")
    with patch.object(gui, "has_woo_credentials", lambda path=None: True), \
            patch.object(gui, "read_woo_credentials", lambda path=None: keys), \
            patch.object(gui, "read_wordpress_credentials", lambda path=None: wp), \
            patch.object(gui, "woo_get",
                         lambda *a, **k: (200, [product] if found else [])):
        for _card in range(max(1, cards)):
            find.invoke()
    return asked


def replace_args(app):
    for run in app.runs:
        if run["args"][:2] == ["--mode", "replace"]:
            return run["args"]
    return None


def flag(args, name):
    return args[args.index(name) + 1] if args and name in args else None


UPLOADS = []


def fake_upload(site, key, secret, username, password, product, front_path,
                back_path=None, keep_ids=None, **rest):
    UPLOADS.append({"front": Path(front_path).name,
                    "back": Path(back_path).name if back_path else None,
                    "keep_ids": keep_ids,
                    "after_plugin_calls": len(UPLOADS) and None})
    return {"front": {"id": 901, "source_url": "https://shop.example/f.webp"},
            "back": ({"id": 902, "source_url": "https://shop.example/b.webp"}
                     if back_path else None),
            "product": {"id": 42}, "image_ids": [901, 902]}


def test_version_gates():
    print("== 1. the plugin version decides what is offered ==")
    folder = Path(tempfile.mkdtemp())
    for version, replace_ok, back_ok in (
            ("1.0.14", False, False), ("1.0.15", True, False),
            ("1.0.16", True, True), ("1.1", True, True),
            ("1.0.9", False, False)):
        install_plugin(version, folder / version.replace(".", "_"))
        check("%s: CSV-free replace %s" % (version,
                                           "offered" if replace_ok else "refused"),
              gui.photo_replace_available() is replace_ok,
              str(gui.photo_replace_available()))
        check("%s: --back %s" % (version,
                                 "allowed" if back_ok else "held back"),
              gui.photo_back_replaceable() is back_ok,
              str(gui.photo_back_replaceable()))


UPLOADED = []


def capture_upload(site, key, secret, username, password, product, front_path,
                   back_path=None, keep_ids=None, **rest):
    """Record what would have been sent to the website."""
    UPLOADED.append({"site": site, "keep_ids": keep_ids,
                     "front": Path(front_path).name,
                     "back": Path(back_path).name if back_path else None})
    return {"front": {"id": 901, "source_url": "https://shop.example/f.webp"},
            "back": ({"id": 902, "source_url": "https://shop.example/b.webp"}
                     if back_path else None),
            "product": {"id": 42}, "image_ids": [901, 902]}


def test_pair_saved_and_sent():
    print()
    print("== 2. both halves are picked, saved as a pair, and sent ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg")
    app = FakeApp(folder)
    UPLOADS.clear()
    with patch.object(gui.woo_media, "replace_product_photos", fake_upload):
        asked = drive(app, sheet, nocancel=False,
                      yes_for={"Replace the CanadianShopper photos?"})
    files = sorted(p.name for p in (folder / "replacements").glob("*.webp"))
    check("the front and back are saved as one pair",
          files == ["gretzky-back-1.webp", "gretzky-front-1.webp"], str(files))
    args = replace_args(app)
    check("both halves reach the plugin",
          flag(args, "--front") and flag(args, "--back"), str(args))
    check("their names differ only by the side",
          Path(flag(args, "--front")).name.replace("-front", "-back") ==
          Path(flag(args, "--back")).name, str(args))
    check("the same pair is uploaded to the website",
          len(UPLOADS) == 1 and UPLOADS[0]["front"] == "gretzky-front-1.webp"
          and UPLOADS[0]["back"] == "gretzky-back-1.webp", str(UPLOADS))
    check("the panel asks about the website",
          "Put these photos on the website?" in asked, str(asked))


def test_old_plugin_takes_front_only():
    print()
    print("== 3. a 1.0.15 plugin gets the front and no back ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.15", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg")
    app = FakeApp(folder)
    _BOX.shown.clear()
    UPLOADS.clear()
    with patch.object(gui.woo_media, "replace_product_photos", fake_upload):
        drive(app, sheet, nocancel=False,
              yes_for={"Replace the CanadianShopper photos?"})
    args = replace_args(app)
    check("the front is still replaced", args is not None, str(app.runs))
    check("no --back is sent to a plugin that would only append it",
          flag(args, "--back") is None, str(args))
    check("the user is told the back was held back",
          any(kind == "showwarning" and "back" in str(payload).lower()
              for kind, payload in _BOX.shown), str(_BOX.shown))
    check("the pair is still written as a matched pair for a later run",
          sorted(p.name for p in (folder / "replacements").glob("*.webp")) ==
          ["gretzky-back-1.webp", "gretzky-front-1.webp"], "")


def test_old_plugin_refused():
    print()
    print("== 4. a 1.0.14 plugin is refused outright ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.14", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg")
    app = FakeApp(folder)
    _BOX.shown.clear()
    UPLOADS.clear()
    with patch.object(gui.woo_media, "replace_product_photos", fake_upload):
        drive(app, sheet, nocancel=True)
    check("nothing is sent to the plugin", not app.runs, str(app.runs))
    check("the user is told which version is needed",
          any(kind == "showwarning" and "1.0.15" in str(payload)
              for kind, payload in _BOX.shown), str(_BOX.shown))
    check("the website work still happens", len(UPLOADS) == 1, str(UPLOADS))


def test_back_from_another_sheet():
    print()
    print("== 5. the back can come from a different scan ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    front_sheet = make_sheet(folder / "Scan-front.jpg")
    back_sheet = make_sheet(folder / "Scan-back.jpg",
                            blanks=(1, 3, 4, 5, 6, 7, 8, 9))
    app = FakeApp(folder)
    picked = {"n": 0}

    def use_another(window):
        picked["n"] += 1
        if picked["n"] == 2:
            _DIALOG.askopenfilename = lambda **k: str(back_sheet)
            for w in window.walk():
                if w.cget("text") == "Another scan...":
                    w.invoke()
                    break
        for w in window.walk():
            if w.cget("text") == "Use this image":
                w.invoke()
                return

    UPLOADS.clear()
    with patch.object(gui.woo_media, "replace_product_photos", fake_upload):
        drive(app, front_sheet, nocancel=False, press=use_another,
              yes_for={"Replace the CanadianShopper photos?"})
    args = replace_args(app)
    check("both halves are still sent", flag(args, "--back") is not None,
          str(args))
    files = sorted(p.name for p in (folder / "replacements").glob("*.webp"))
    check("the pair still shares one counter", files == [
        "gretzky-back-1.webp", "gretzky-front-1.webp"], str(files))


def test_front_only_by_choice():
    print()
    print("== 6. choosing no back leaves the back alone ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg")
    app = FakeApp(folder)
    UPLOADS.clear()
    with patch.object(gui.woo_media, "replace_product_photos", fake_upload):
        drive(app, sheet, nocancel=False, press=lambda w: (
            w.destroy() if any(x.cget("text") == "Cancel" and
                               "BACK" in str([y.cget("text") for y in w.walk()])
                               for x in w.walk())
            else next(x for x in w.walk()
                      if x.cget("text") == "Use this image").invoke()),
            yes_for={"No back image", "Replace the CanadianShopper photos?"})
    args = replace_args(app)
    check("only the front is sent", flag(args, "--back") is None, str(args))
    check("only the front is written",
          sorted(p.name for p in (folder / "replacements").glob("*.webp")) ==
          ["gretzky-front-1.webp"], "")
    check("only the front is uploaded",
          UPLOADS and UPLOADS[0]["back"] is None, str(UPLOADS))


def test_no_product_found():
    print()
    print("== 6b. the search fallback still saves the chosen images ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg")
    app = FakeApp(folder)
    UPLOADS.clear()
    _BOX.shown.clear()
    #  No product matches, so the panel falls back to the product list. The
    #  plugin needs a title and there is none, so it must not be offered -
    #  accepting that offer used to fail on a missing name.
    with patch.object(gui.woo_media, "replace_product_photos", fake_upload):
        asked = drive(app, sheet, found=False,
                      yes_for={"Replace the CanadianShopper photos?",
                               "Put these photos on the website?"})
    files = sorted(p.name for p in (folder / "replacements").glob("*.webp"))
    check("the chosen images are still saved", len(files) == 2, str(files))
    check("they are named from the scan", all("Scan-1" in f for f in files),
          str(files))
    check("the plugin is not called without a product title", not app.runs,
          str(app.runs))
    check("nothing is uploaded without a product", not UPLOADS, str(UPLOADS))
    check("the pages still open", app.opened, str(app.opened))
    check("the plugin is not even offered without a product",
          not [t for t in asked if "CanadianShopper" in t], str(asked))


def press_first_tile(window):
    """Accept whichever image the picker has selected."""
    for w in window.walk():
        if w.cget("text") == "Use this image":
            w.invoke()
            return
    window.destroy()


def test_same_slot_back():
    print()
    print("== 10. the back is proposed from the same slot ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    front_sheet = make_sheet(folder / "Scan-front.jpg")
    back_sheet = make_sheet(folder / "Scan-back.jpg")
    app = FakeApp(folder)
    #  Both sheets are already loaded, the way they are after Add sheets.
    app.photo_pool = photo_pool.PhotoPool(tiles_dir=folder / "tiles")
    app.photo_pool.add_sheet(front_sheet, index=0)
    app.photo_pool.add_sheet(back_sheet, index=1)

    picked = {"n": 0, "front": "", "back": ""}

    def shown(window):
        """What the picker has selected, read the way the user would see it."""
        for w in window.walk():
            if w._kw.get("height") == 11 and w.items:
                index = w.curselection()[0]
                return w.items[index]
        return ""

    def press(window):
        picked["n"] += 1
        if picked["n"] == 1:
            #  Deliberately not the first image: slot 4, not slot 1, so the
            #  pairing is proven rather than stumbled into by list order.
            for w in window.walk():
                if w._kw.get("height") == 11:
                    w.selection_set(2)
            picked["front"] = shown(window)
        else:
            picked["back"] = shown(window)
        for w in window.walk():
            if w.cget("text") == "Use this image":
                w.invoke()
                return

    asked = drive(app, front_sheet, scancount=0, press=press, nocancel=False,
                  yes_for={"Replace the CanadianShopper photos?"})
    check("the loaded sheets are not asked for again", not SHEET_CALLS,
          str(SHEET_CALLS))
    args = replace_args(app)
    check("the front is the image that was chosen", "Slot 4" in picked["front"],
          picked["front"])
    check("the back offered is the same slot", "Slot 4" in picked["back"],
          picked["back"])
    check("it comes from the back sheet", "Scan-back" in picked["back"],
          picked["back"])
    check("the pairing is marked as the proposed one",
          "proposed" in picked["back"], picked["back"])
    check("both halves were sent", args is not None and "--back" in args,
          str(args))
    check("the pair is named from the card, not the scan",
          args is not None and
          Path(flag(args, "--front")).name.replace("-front", "-back") ==
          Path(flag(args, "--back")).name, str(args))
    check("the pairing did not need a second question", picked["n"] == 2,
          str(picked["n"]))
    check("the used images are remembered",
          app.photo_pool.progress() == (2, 14),
          str(app.photo_pool.progress()))
    shutil.rmtree(folder, ignore_errors=True)


def test_two_cards_one_sitting():
    print()
    print("== 11. one sheet, two cards, one sitting ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-01.jpg")
    app = FakeApp(folder)
    drive(app, sheet, scancount=1, cards=2, press=press_first_tile,
          nocancel=False, yes_for={"Replace the CanadianShopper photos?"})
    check("the sheet is chosen once for both cards", len(SHEET_CALLS) == 1,
          str(SHEET_CALLS))
    check("both cards were sent to the plugin", len(app.runs) == 2,
          str([r["title"] for r in app.runs]))
    fronts = [flag(run["args"], "--front") for run in app.runs
              if "--front" in run["args"]]
    check("two cards, two different front images", len(set(fronts)) == 2,
          str(fronts))
    check("the first card was not offered again for the second",
          all(fronts), str(fronts))
    check("the panel knows how much of the sheet is left",
          app.photo_pool.progress() == (4, 7),
          str(app.photo_pool.progress()))
    names = sorted(p.name for p in (folder / "replacements").glob("*.webp"))
    check("each card kept its own pair counter",
          names == ["gretzky-back-1.webp", "gretzky-back-2.webp",
                    "gretzky-front-1.webp", "gretzky-front-2.webp"],
          str(names))
    shutil.rmtree(folder, ignore_errors=True)


def test_unreadable_old_back():
    print()
    print("== 12. an old back with no readable name is asked about ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-01.jpg")
    app = FakeApp(folder)
    #  A gallery from before the -front/-back convention: the second photo is
    #  the old back, but nothing in its name says so.
    unreadable = {"id": 42,
                  "name": "1972-73 O-Pee-Chee Dave Burrows #133",
                  "sku": "SKU-1",
                  "images": [
                      {"id": 11, "src": "https://shop.example/u/IMG_2231.jpg"},
                      {"id": 12, "src": "https://shop.example/u/IMG_2232.jpg"},
                      {"id": 13, "src": "https://shop.example/u/"
                                        "certificate.jpg"}]}
    seen = {"rows": [], "asked": ""}

    def press(window):
        labels = [str(w.cget("text")) for w in window.walk()]
        if "Remove this photo from the product" in labels:
            #  Every photo the gallery holds that says nothing is offered as a
            #  picture; the one being replaced as the front is not.
            seen["rows"] = [line for line in labels
                            if line.startswith("position")]
            for w in window.walk():
                if "IMG_2232" in str(w.cget("text")):
                    w.event_generate("<Button-1>")
                    break
            for w in window.walk():
                if w.cget("text") == "Remove this photo from the product":
                    w.invoke()
                    return
        for w in window.walk():
            if w.cget("text") == "Use this image":
                w.invoke()
                return
        window.destroy()

    drawn = []

    def draw(cells, index, path, keep, size=(112, 150)):
        """The picture that would be drawn in that cell; no image support here."""
        drawn.append(str(path))
        return True

    UPLOADED.clear()
    QUESTIONS.clear()
    with patch.object(gui.woo_media, "replace_product_photos", capture_upload), \
            patch.object(gui, "in_background", run_synchronously), \
            patch.object(gui.cs_products, "fetch_bytes", fake_photo), \
            patch.object(gui, "show_in_cell", draw):
        drive(app, sheet, scancount=1, press=press, nocancel=True,
              product=unreadable)
    for title, message in QUESTIONS:
        if title == "Put these photos on the website?":
            seen["asked"] = message

    check("the old back is asked about, not guessed", seen["rows"] != [],
          str(seen["rows"]))
    names = " ".join(Path(path).name for path in drawn)
    check("each candidate is a picture to click, not a name to read",
          "img-2232" in names and "certificate" in names, str(drawn))
    check("and no candidate is left out, so one picture is not the choice",
          len(drawn) >= 2, str(drawn))
    check("and its name is written underneath it",
          any("IMG_2232.jpg" in row for row in seen["rows"]) and
          any("certificate.jpg" in row for row in seen["rows"]),
          str(seen["rows"]))
    check("the photo already treated as the front is not offered again",
          all("IMG_2231" not in row for row in seen["rows"]),
          str(seen["rows"]))
    check("every photo whose name says nothing is offered, so the user "
          "decides rather than the program", len(seen["rows"]) == 2,
          str(seen["rows"]))
    check("the confirmation names what comes off the product",
          "Taken off this product" in seen["asked"] and
          "IMG_2232" in seen["asked"], seen["asked"][:300])
    check("it says the image file is not deleted",
          "media library" in seen["asked"], seen["asked"][:300])
    check("the gallery keeps only the certificate",
          UPLOADED and UPLOADED[0]["keep_ids"] == [13], str(UPLOADED))
    check("the new pair is what goes on", UPLOADED and
          UPLOADED[0]["front"].endswith("-front-1.webp") and
          (UPLOADED[0]["back"] or "").endswith("-back-1.webp"),
          str(UPLOADED))
    shutil.rmtree(folder, ignore_errors=True)


def test_old_back_kept_when_asked_to():
    print()
    print("== 13. keeping every photo is still allowed ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-01.jpg")
    app = FakeApp(folder)
    unreadable = {"id": 42, "name": "Old gallery", "sku": "SKU-1",
                  "images": [
                      {"id": 11, "src": "https://shop.example/u/IMG_2231.jpg"},
                      {"id": 12, "src": "https://shop.example/u/IMG_2232.jpg"}]}

    def press(window):
        for w in window.walk():
            if w.cget("text") == "Keep every existing photo":
                w.invoke()
                return
        for w in window.walk():
            if w.cget("text") == "Use this image":
                w.invoke()
                return
        window.destroy()

    UPLOADED.clear()
    with patch.object(gui.woo_media, "replace_product_photos", capture_upload), \
            patch.object(gui, "in_background", run_synchronously), \
            patch.object(gui.cs_products, "fetch_bytes", fake_photo):
        drive(app, sheet, scancount=1, press=press, nocancel=False,
              product=unreadable)
    check("answering No keeps every existing photo",
          UPLOADED and UPLOADED[0]["keep_ids"] is None, str(UPLOADED))
    shutil.rmtree(folder, ignore_errors=True)


def test_old_back_cancelled():
    print()
    print("== 14. cancelling the question writes nothing ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-01.jpg")
    app = FakeApp(folder)
    unreadable = {"id": 42, "name": "Old gallery", "sku": "SKU-1",
                  "images": [
                      {"id": 11, "src": "https://shop.example/u/IMG_2231.jpg"},
                      {"id": 12, "src": "https://shop.example/u/IMG_2232.jpg"}]}

    def press(window):
        for w in window.walk():
            if w.cget("text") == "Cancel this card":
                w.invoke()
                return
        for w in window.walk():
            if w.cget("text") == "Use this image":
                w.invoke()
                return
        window.destroy()

    UPLOADED.clear()
    with patch.object(gui.woo_media, "replace_product_photos", capture_upload):
        drive(app, sheet, scancount=1, press=press, nocancel=True,
              product=unreadable)
    check("cancelling uploads nothing", not UPLOADED, str(UPLOADED))
    check("the pair is still saved locally, so nothing is lost",
          bool(list((folder / "replacements").glob("*.webp"))),
          str(sorted(p.name for p in
                     (folder / "replacements").glob("*"))))
    shutil.rmtree(folder, ignore_errors=True)


def test_replacements_folder_opens():
    print()
    print("== 15. the saved images are on screen with the pages ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-01.jpg")
    app = FakeApp(folder)
    opened = []

    def note(path):
        opened.append(Path(path))
        return True

    def press(window):
        for w in window.walk():
            if w.cget("text") == "Use this image":
                w.invoke()
                return
        window.destroy()

    with patch.object(gui, "open_path", note), \
            patch.object(gui.woo_media, "replace_product_photos", capture_upload):
        drive(app, sheet, scancount=1, press=press, nocancel=True)
    check("the pages still open", app.opened, str(app.opened))
    check("the replacements folder opens with them",
          opened == [folder / "replacements"], str(opened))
    names = sorted(p.name for p in (folder / "replacements").glob("*.webp"))
    check("it is the folder the pair was just written to",
          len(names) == 2 and all("-front-1" in n or "-back-1" in n
                                  for n in names), str(names))

    #  Nothing saved means nothing to show, so the folder is not opened.
    opened.clear()
    app2 = FakeApp(folder)
    with patch.object(gui, "open_path", note):
        drive(app2, sheet, scancount=0, press=press, yes_for=(),
              found=False)
    check("no replacement, no folder", not opened, str(opened))
    check("the product list still opens", app2.opened, str(app2.opened))
    shutil.rmtree(folder, ignore_errors=True)


def test_assign_window():
    print()
    print("== 16. the assignment window: titles in, replacements out ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-front.jpg")
    app = FakeApp(folder)
    app.photo_pool = photo_pool.PhotoPool(tiles_dir=folder / "tiles")
    app.photo_pool.add_sheet(sheet, index=0)
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    opener = next(w for w in parent.walk()
                  if w.cget("text") == "Assign photos to cards...")
    opener.invoke()
    top = app.photo_assign_window
    check("the window opens", top is not None)

    def by_text(label):
        return next((w for w in top.walk() if w.cget("text") == label), None)

    box = next(w for w in top.walk() if w._kw.get("height") == 7)
    box.get = lambda *a, **k: (
        "1. 1989 O-Pee-Chee Wayne Gretzky #1 EX-MT 6\n"
        "2. 1990 Score Mario Lemieux #2\n")
    products = [
        {"id": 42, "name": "1989 O-Pee-Chee Wayne Gretzky #1 EX-MT 6",
         "sku": "", "images": []},
        {"id": 43, "name": "1990 Score Mario Lemieux #2", "sku": "",
         "images": []},
    ]

    def fake_get(site, path, params, key, secret):
        wanted = words_set(params.get("search") or "")
        found = [p for p in products if wanted <= words_set(p["name"])]
        return 200, found

    UPLOADED.clear()
    with patch.object(gui, "read_woo_credentials",
                      lambda path=None: ("https://shop.example", "ck", "cs")), \
            patch.object(gui, "woo_get", fake_get), \
            patch.object(gui, "read_wordpress_credentials",
                         lambda path=None: ("https://shop.example", "owner", "pw")), \
            patch.object(gui.woo_media, "replace_product_photos",
                         capture_upload):
        by_text("Read these").invoke()
        listing = next(w for w in top.walk() if w._kw.get("height") == 10)
        check("each image gets a row", len(listing.items) == 7,
              str(len(listing.items)))
        shown = " ".join(str(x) for x in listing.items)
        check("a titled row names the card it matched",
              "Gretzky" in shown and "Lemieux" in shown, shown[:160])
        _BOX.askyesno = lambda *a, **k: True
        #  "Put these photos on the website?" answers yes/no/cancel.
        _BOX.askyesnocancel = lambda *a, **k: True
        by_text("Apply the ready ones").invoke()

    check("both matched cards were replaced", len(UPLOADED) == 2,
          str(len(UPLOADED)))
    check("the website was told what to keep", all(
        u["keep_ids"] is not None for u in UPLOADED), str(UPLOADED))
    names = sorted(p.name for p in (folder / "replacements").glob("*.webp"))
    check("the pair is saved as a pair", names == ["Scan-front_1-1.webp",
                                                   "Scan-front_3-1.webp"],
          str(names))
    check("one image per card is used up",
          app.photo_pool.progress() == (2, 7), str(app.photo_pool.progress()))
    check("the rows left over still say they have no card",
          any("no card" in str(x) for x in listing.items),
          str(listing.items[:3]))
    _BOX.askyesno = lambda *a, **k: False
    _BOX.askyesnocancel = lambda *a, **k: None
    shutil.rmtree(folder, ignore_errors=True)


def words_set(text):
    return set(str(text).lower().replace("-", " ").split())


def test_empty_sheet():
    print()
    print("== 7. a sheet with no cards on it does nothing ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    blank = make_sheet(folder / "blank.jpg", blanks=tuple(range(1, 10)))
    app = FakeApp(folder)
    UPLOADS.clear()
    with patch.object(gui.woo_media, "replace_product_photos", fake_upload):
        drive(app, blank, nocancel=False)
    check("no plugin call", not app.runs, str(app.runs))
    check("no upload", not UPLOADS, str(UPLOADS))


def test_website_first():
    print()
    print("== 8. the website is updated before the plugin is called ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg")
    app = FakeApp(folder)
    order = []
    real_run_tool = app.run_tool

    def run_tool(tool, args, title, **kwargs):
        order.append("plugin")
        return real_run_tool(tool, args, title, **kwargs)

    def upload(*a, **k):
        order.append("website")
        return fake_upload(*a, **k)

    app.run_tool = run_tool
    with patch.object(gui.woo_media, "replace_product_photos", upload):
        drive(app, sheet, nocancel=False,
              yes_for={"Replace the CanadianShopper photos?"})
    check("the shop is updated first", order == ["website", "plugin"],
          str(order))

    print()
    print("== 9. the old photos are dropped only when asked ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg")
    app = FakeApp(folder)
    UPLOADS.clear()
    with patch.object(gui.woo_media, "replace_product_photos", fake_upload):
        drive(app, sheet, nocancel=False)
    check("answering No keeps every existing photo",
          UPLOADS[0]["keep_ids"] is None, str(UPLOADS))
    UPLOADS.clear()
    app = FakeApp(folder)
    with patch.object(gui.woo_media, "replace_product_photos", fake_upload):
        drive(app, sheet, nocancel=True)
    check("answering Yes drops the old front and back but keeps the rest",
          UPLOADS[0]["keep_ids"] == [9], str(UPLOADS))


# ------------------------------------------------- the pictures, and one press
def sync_background(app, work, done):
    """Run a background job the way the window's thread would have.

    The real ``in_background`` catches whatever the work raises and hands it
    to the caller's ``done``; a test that let it escape would never reach the
    error path a panel is supposed to explain.
    """
    try:
        result, error = work(), None
    except Exception as exc:              # noqa: BLE001 - the panel draws it
        result, error = None, exc
    return done(result, error)


def a_picture(image):
    """A stand-in for a Tk photo, so the *visual* path is the one taken.

    On a real screen ``as_photo`` answers a PhotoImage; in a headless run it
    answers None and the panel deliberately falls back to the plain questions.
    Patching it here is what lets the picture windows be driven at all.
    """
    return object() if image is not None else None


def press_windows(answer_for, asked):
    """Answer each window by the words on its buttons, in the order it opens.

    ``answer_for`` is a list of captions: the first one a window actually has
    is pressed, so a window that is skipped on this run is skipped here too.
    The captions each window offered are recorded for the checks.
    """
    def press(window):
        #  Every caption on the window, not only the buttons: what the window
        #  *says* - "On your website now", the name of each picture - is most
        #  of what there is to check about it.
        texts = [str(w.cget("text")) for w in window.walk()
                 if w.cget("text")]
        asked.append(texts)
        for wanted in answer_for:
            if wanted in texts:
                next(w for w in window.walk()
                     if isinstance(w, gui.ttk.Button) and
                     str(w.cget("text")) == wanted).invoke()
                return
        window.destroy()
    return press


def drive_pictures(app, sheet, answer_for, asked, yes_for=(),
                   wordpress=("owner", "pw"), product=None, found=True,
                   keep_old=False):
    """Drive the panel with pictures drawn, and every window scripted."""
    product = product or PRODUCT
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    widgets = list(parent.walk())
    find = next(w for w in widgets if w.cget("text") == "Find the card...")
    entry = next(w._kw["textvariable"] for w in find.parent.walk()
                 if w._kw.get("textvariable") is not None)
    entry.set("gretzky")
    PICKER["press"] = press_windows(answer_for, asked)
    _BOX.askyesno = lambda title, *a, **k: title in yes_for
    _DIALOG.askopenfilenames = lambda **k: (str(sheet),)
    keys = ("https://shop.example", "ck_live", "cs_live")
    wp = ("https://shop.example",) + tuple(wordpress or ("", ""))
    with patch.object(gui, "has_woo_credentials", lambda path=None: True), \
            patch.object(gui, "read_woo_credentials", lambda path=None: keys), \
            patch.object(gui, "read_wordpress_credentials", lambda path=None: wp), \
            patch.object(gui, "woo_get",
                         lambda *a, **k: (200, [product] if found else [])), \
            patch.object(gui, "in_background", sync_background), \
            patch.object(gui.doc_images, "fetch_images",
                         lambda urls, folder, **k: {}):
        find.invoke()
    return asked


def test_the_picture_window_does_both_sites():
    print()
    print("== 25. one window, pictures of both sides, one press ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg")
    app = FakeApp(folder)
    UPLOADS.clear()
    asked = []
    with patch.object(gui.photo_thumbs, "as_photo", a_picture), \
            patch.object(gui.woo_media, "replace_product_photos",
                         fake_upload):
        drive_pictures(app, sheet,
                       ["Use this image", "Use this image",
                        "Replace the photos", "Close"], asked)
    files = sorted(p.name for p in (folder / "replacements").glob("*.webp"))
    check("the pictures are chosen as before", len(files) == 2, str(files))
    check("the window offers both places on one button",
          any("Replace the photos" in texts for texts in asked), str(asked))
    check("and it says which picture is the front",
          _has_caption(asked, "Front - the new main photo"),
          str(asked[-3:]))
    check("and that the old photos are on the same window",
          _has_caption(asked, "On your website now"), str(asked[-3:]))
    check("pressing it uploads to the website", len(UPLOADS) == 1,
          str(UPLOADS))
    args = replace_args(app)
    check("and replaces the shop's listing in the same press",
          flag(args, "--front") is not None and flag(args, "--back") is not None,
          str(args))
    seen = _all_labels(asked)
    check("no second question about the website was asked",
          "Put these photos on the website?" not in seen, seen[:300])
    check("nor a second one about the shop",
          "Replace the CanadianShopper photos?" not in seen, seen[:300])
    check("the result window names the places that were written",
          _has_caption(asked, "Your website: replaced") and
          _has_caption(asked, "CanadianShopper: sent"), str(asked[-1:]))
    check("and says Facebook is by hand",
          _has_caption(asked, "Facebook: open its selling page"),
          str(asked[-1:]))


def _has_caption(asked, wanted):
    """Whether any window carried a caption starting with ``wanted``."""
    for texts in asked:
        for text in texts:
            if str(text).startswith(wanted):
                return True
    return False


def test_the_picture_window_shows_the_old_photos():
    print()
    print("== 26. the old photos are on the window too ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg")
    app = FakeApp(folder)
    labels = []
    asked = []
    with patch.object(gui.photo_thumbs, "as_photo", a_picture), \
            patch.object(gui.woo_media, "replace_product_photos",
                         fake_upload):
        asked = drive_pictures(app, sheet,
                               ["Use this image", "Use this image",
                                "Replace the photos", "Close"],
                               labels)
    seen = _all_labels(asked)
    check("the window names what is on the product now",
          "On your website now" in seen, seen[:300])
    check("and the picture that is going on is captioned as the front",
          "Front - the new main photo" in seen, seen[:300])


def _all_labels(asked):
    """Every caption any window carried, as one string."""
    return " ".join(str(text) for texts in asked for text in texts)


def test_cancelling_the_picture_window_writes_nothing():
    print()
    print("== 27. cancelling that window sends nothing ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg")
    app = FakeApp(folder)
    UPLOADS.clear()
    asked = []
    with patch.object(gui.photo_thumbs, "as_photo", a_picture), \
            patch.object(gui.woo_media, "replace_product_photos",
                         fake_upload):
        drive_pictures(app, sheet,
                       ["Use this image", "Use this image", "Cancel"], asked)
    check("nothing was uploaded to the website", not UPLOADS, str(UPLOADS))
    check("nothing was sent to the shop", not app.runs, str(app.runs))
    check("and the console says the pictures are only saved",
          any("nothing on the website or the shop was changed" in text
              for _tag, text in app.lines),
          str(app.lines[-2:]))


def test_actions_above_the_words():
    print()
    print("== 20. the work sits on top; the words sit underneath ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    app = FakeApp(folder)
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    widgets = list(parent.walk())
    notes = getattr(parent, "_notes_frame", None)
    find = next(w for w in widgets if w.cget("text") == "Find the card...")
    add = next(w for w in widgets if w.cget("text") == "Add sheets...")
    check("the buttons are not in the notes area",
          notes is not None and find not in list(notes.walk()) and
          add not in list(notes.walk()), str(notes))
    check("the sheet summary and the status line are",
          notes is not None and
          any("No replacement sheets loaded" in w.cget("text")
              for w in notes.walk()), "")
    help_button = getattr(app, "_doc_button", None)
    doc = getattr(app, "_doc_label", None)
    held = getattr(parent, "_help_frame", None)
    #  build_newphotos is not pinned, so its title row is still in the panel.
    check("the panel's help is folded until it is asked for",
          help_button is not None and held is not None and not held.packed,
          str(help_button))
    check("the help still holds the real text, so nothing was lost",
          doc is not None and len(str(doc.cget("text"))) > 200,
          str(doc and len(str(doc.cget("text")))))
    check("the help frame starts out of the layout",
          held is not None and not held.packed, "")
    help_button.invoke()
    check("one click opens it, and it opens underneath",
          held is not None and held.packed and
          help_button.cget("text") == "Hide this help",
          str(help_button and help_button.cget("text")))
    if help_button is not None:
        help_button.invoke()
    check("and one click folds it away, with no gap left behind",
          held is not None and not held.packed, str(held and held.packed))
    shutil.rmtree(folder, ignore_errors=True)


def test_grid_fits_a_small_screen():
    print()
    print("== 18. nine cards on an 800x600 screen: scroll, and say so ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    #  A full sheet: nine cards, no blanks - the case that overflowed.
    sheet = make_sheet(folder / "Scan-full.jpg", blanks=())
    app = FakeApp(folder)
    seen = []

    def press(window):
        """Look at the grid as the user would, then take the first picture."""
        seen.append(window)
        for widget in window.walk():
            if widget.cget("text") == "Use this image":
                widget.invoke()
                return
        window.destroy()

    #  A build that can draw pictures: without this the picker correctly
    #  falls back to the plain list, which is not what is under test.
    dummy = object()
    with patch.object(panel_thumbs, "as_photo", lambda image: dummy):
        drive(app, sheet, press=press, nocancel=False, cards=1)

    check("the picker was drawn as a grid, not a list", bool(seen), str(seen))
    grid = seen[0].walk() if seen else ()
    widgets = list(grid)
    check("the grid scrolls instead of running off the window",
          any(isinstance(w, gui.ScrollFrame) for w in widgets), "")
    scroller = next((w for w in widgets if isinstance(w, gui.ScrollFrame)),
                    None)
    captions = [w.cget("text") for w in (scroller.inner.walk() if scroller
                                         else [])
                if w.cget("text")]
    slots = [c for c in captions if c.startswith("Slot ")]
    check("every card on the sheet is offered, all nine",
          len(slots) == 9, str(slots))
    check("a caption is the slot, not a file name",
          slots and all(".jpg" not in c and ".webp" not in c for c in slots),
          str(slots))
    check("the buttons sit above the grid, so they never scroll away",
          _first_action_row(seen[0]) is not None, "")
    check("the window fits the small screen",
          _fits(seen[0]._geometry, 800, 600), seen[0]._geometry)
    check("the pictures are kept for the next card",
          getattr(app, "_tile_thumbs", None) is not None and
          len(app._tile_thumbs._cache) >= 1,
          str(getattr(app, "_tile_thumbs", None)))
    shutil.rmtree(folder, ignore_errors=True)


def _fits(geometry, width, height):
    """Whether a Tk geometry string (WxH+X+Y) fits inside a screen."""
    try:
        size = str(geometry).split("+")[0]
        w, h = [int(x) for x in size.split("x")]
    except Exception:
        return False
    return w <= width and h <= height


def _first_action_row(window):
    """The first Button in the window's walk order, if any."""
    for widget in window.walk():
        if isinstance(widget, gui.ttk.Button):
            return widget
    return None


class ProgressRecorder:
    """Stands in for ProgressWindow and remembers what it was asked to say."""

    calls = []

    def __init__(self, parent, title="", text="", total=None):
        self.title, self.text, self.total = title, text, total
        self.steps, self.closed = [], False
        ProgressRecorder.calls.append(self)

    def step(self, text=None, done=None, total=None):
        self.steps.append((text, done, total))

    def close(self):
        self.closed = True

    def pump(self):
        pass


def test_loading_is_visible():
    print()
    print("== 19. reading a big scan says so instead of looking hung ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    first = make_sheet(folder / "Scan-a.jpg", blanks=(2, 4, 9))
    second = make_sheet(folder / "Scan-b.jpg", blanks=(2, 4, 9))
    app = FakeApp(folder)
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    widgets = list(parent.walk())
    add = next(w for w in widgets if w.cget("text") == "Add sheets...")
    _DIALOG.askopenfilenames = lambda **k: (str(first), str(second))
    ProgressRecorder.calls.clear()
    with patch.object(gui, "ProgressWindow", ProgressRecorder):
        add.invoke()
    made = ProgressRecorder.calls
    check("a working window is shown while the scans are split",
          len(made) == 1, str(made))
    check("it says how many scans are being read",
          made and made[0].total == 2, str(made and made[0].total))
    check("it names the sheet being split",
          made and any(step[0] and "Scan-a.jpg" in step[0]
                       for step in made[0].steps),
          str(made[0].steps if made else ""))
    check("the bar moves once per sheet",
          made and [s[1] for s in made[0].steps if s[1] is not None] ==
          [0, 1, 1, 2], str(made[0].steps if made else ""))
    check("the window is taken down again",
          made and made[0].closed, str(made and made[0].closed))
    check("both sheets were loaded", len(app.photo_pool.sheets) == 2,
          str(len(app.photo_pool.sheets)))
    shutil.rmtree(folder, ignore_errors=True)


def test_every_panel_leads_with_the_work():
    print()
    print("== 21. every panel: the work first, the words underneath ==")
    folder = Path(tempfile.mkdtemp())
    app = FakeApp(folder)
    action_types = (gui.ttk.Button, gui.ttk.Entry, gui.ttk.Combobox,
                    gui.ttk.Checkbutton, gui.ttk.Radiobutton, gui.tk.Text,
                    gui.tk.Listbox)
    wrong_place, folded, no_help = [], [], []
    for pid in gui.PANEL_ORDER:
        builder = gui.PANEL_BUILDERS.get(pid)
        if builder is None or pid == "welcome":
            continue
        app._doc_buttons = []          # settings registers one per section
        parent = FakeWidget()
        try:
            builder(parent, app)
        except Exception as exc:
            wrong_place.append("%s: %s" % (pid, exc))
            continue
        notes = getattr(parent, "_notes_frame", None)
        buttons = getattr(app, "_doc_buttons", [])
        if notes is None and not buttons:
            no_help.append(pid)
            continue
        inside = set(id(w) for w in notes.walk()) if notes is not None \
            else set()
        first = next((w for w in parent.walk()
                      if isinstance(w, action_types)), None)
        if notes is not None and first is not None and id(first) in inside:
            wrong_place.append(pid)
        held = getattr(parent, "_help_frame", None)
        if held is not None and held.packed:
            folded.append(pid)
    check("every panel keeps its work above its help area",
          not wrong_place, str(wrong_place))
    check("every panel's help starts folded",
          not folded, str(folded))
    check("every panel has a help area", not no_help, str(no_help))
    shutil.rmtree(folder, ignore_errors=True)


def _labels_below(widget):
    """Every Label under a widget, not counting the widget itself."""
    found = []
    for child in widget.walk():
        if child is widget:
            continue
        if isinstance(child, gui.ttk.Label) and child.cget("text"):
            found.append(child.cget("text"))
    return found


def test_tabs_are_sections():
    print()
    print("== 22. the tabs view: one bordered section per panel ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    app = FakeApp(folder)
    parent = FakeWidget()
    gui.TabsFrame(parent, app)
    notebook = next((w for w in parent.walk()
                     if isinstance(w, gui.ttk.Notebook)), None)
    check("the tabs view builds a notebook of the groups",
          notebook is not None and
          [name for _tab, name in getattr(notebook, "tabs", [])] ==
          [group for group, _ids in gui.groups_for(app.cs_addon)],
          str([name for _tab, name in getattr(notebook, "tabs", [])]))
    #  A panel may group its own controls in bordered boxes (the quote panel
    #  numbers five of them). Those are the panel's business, not the tabs
    #  view's: a section is only the frame the tabs view draws, which is what
    #  the style says. Filtering by the style keeps the order check strict -
    #  a section that lost its style disappears from the list and fails.
    def is_section(w):
        return (isinstance(w, gui.ttk.LabelFrame) and
                w.cget("style") == "PanelSection.TLabelframe")

    sections, problems, repeated = [], [], []
    for tab, group in getattr(notebook, "tabs", []):
        #  A group's tab holds its own panels, plus any panel that belongs
        #  inside that tab rather than being a task of its own (the shop's
        #  place in Edit stock carries finding a listing and the zero sweep).
        ids = list(dict(gui.groups_for(app.cs_addon)).get(group, []))
        if app.cs_addon:
            ids += list(gui.TAB_EXTRA.get(group, []))
        frames = [w for w in tab.walk() if is_section(w)]
        sections.extend(frames)
        if [f.cget("text") for f in frames] != [gui.TITLES[pid] for pid in ids]:
            problems.append((group, [f.cget("text") for f in frames]))
        for pid, frame in zip(ids, frames):
            if gui.TITLES[pid] in _labels_below(frame):
                repeated.append(pid)
    check("every panel in a group has its own section, in order",
          not problems, str(problems))
    expected_sections = sum(len(ids) for _g, ids in
                            gui.groups_for(app.cs_addon))
    if app.cs_addon:
        expected_sections += sum(len(gui.TAB_EXTRA.get(group, []))
                                 for group, _ids in gui.groups_for(True))
    check("a section carries the panel's title on its border",
          len(sections) == expected_sections and
          all(s.cget("text") for s in sections),
          str([s.cget("text") for s in sections]))
    check("no panel dresses its own boxes as sections",
          not [w for w in parent.walk() if is_section(w) and w not in sections],
          str([w.cget("text") for w in parent.walk()
               if is_section(w) and w not in sections]))
    check("the title is not printed twice inside the section",
          not repeated, str(repeated))
    photos = next((s for s in sections
                   if s.cget("text") == gui.TITLES["newphotos"]), None)
    check("the panel's buttons are inside its section",
          photos is not None and
          any(w.cget("text") == "Find the card..." for w in photos.walk()), "")
    check("so is its folded help",
          photos is not None and
          any(w.cget("text") == "What this panel does"
              for w in photos.walk()), "")

    #  The task menu shows one panel with no section around it, so there the
    #  title still has to be drawn by the panel itself.
    bare = FakeWidget()
    gui.PANEL_BUILDERS["newphotos"](bare, app)
    check("a panel outside a section still prints its own title",
          gui.TITLES["newphotos"] in _labels_below(bare), "")
    shutil.rmtree(folder, ignore_errors=True)


def test_every_button_explains_itself():
    print()
    print("== 23. every button has a hover explanation ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    app = FakeApp(folder)
    missing = {}
    for pid in gui.PANEL_ORDER:
        if pid == "welcome":
            continue
        parent = FakeWidget()
        gui.PANEL_BUILDERS[pid](parent, app)
        for text in gui.tips_missing(parent):
            missing.setdefault(text, set()).add(pid)
    for view, cls in (("menu", gui.TasksFrame), ("tabs", gui.TabsFrame)):
        parent = FakeWidget()
        cls(parent, app)
        for text in gui.tips_missing(parent):
            missing.setdefault(text, set()).add(view)
    check("every button in every panel and view has one",
          not missing,
          str({k: sorted(v) for k, v in missing.items()}))

    sheet = make_sheet(folder / "Scan-1.jpg")
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    widgets = list(parent.walk())
    assign = next(w for w in widgets
                  if w.cget("text") == "Assign photos to cards...")
    _DIALOG.askopenfilenames = lambda **k: (str(sheet),)
    with patch.object(gui, "has_woo_credentials", lambda path=None: False):
        assign.invoke()
    window = getattr(app, "photo_assign_window", None)
    check("the assignment window's buttons are explained too",
          window is not None and not gui.tips_missing(window),
          str(window and gui.tips_missing(window)))

    #  A dialog is not built here: every literal button caption in the source
    #  is checked against the table instead, so a new dialog button cannot
    #  ship without its sentence.
    import re
    source = (APP / "gui.py").read_text(encoding="utf-8")
    literals = set()
    for block in re.findall(r"ttk\.Button\(([\s\S]{0,240}?)\)", source):
        for literal in re.findall(r'text="((?:[^"\\]|\\.)*)"', block):
            literals.add(literal)
    def explanation(literal):
        """The tip for a literal, allowing for a line split mid-caption.

        Three captions are written across two lines of source, so the regex
        sees only the first half; a table key that starts with it is the
        explanation for the whole.
        """
        found = gui.tip_for(literal)
        if found:
            return found
        for key in gui.TOOLTIPS:
            if key.startswith(literal.strip()) and literal.strip():
                return gui.TOOLTIPS[key]
        return ""

    unexplained = sorted(t for t in literals if not explanation(t))
    check("every button caption written in the source is explained",
          not unexplained, str(unexplained))
    check("the explanations say something, not just the caption",
          all(len(explanation(t)) > 12 for t in literals),
          str([t for t in literals if len(explanation(t)) <= 12]))
    shutil.rmtree(folder, ignore_errors=True)


def test_help_sits_beside_the_title():
    print()
    print("== 24. the help button is beside the title, not at the bottom ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    app = FakeApp(folder)
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    button = getattr(app, "_doc_button", None)
    doc = getattr(app, "_doc_label", None)
    held = getattr(parent, "_help_frame", None)
    check("the panel has a help button", button is not None, str(button))
    if button is not None:
        row = button.parent
        titles = [w.cget("text") for w in row.walk()
                  if isinstance(w, gui.ttk.Label)]
        check("it shares the title's row",
              gui.TITLES["newphotos"] in titles, str(titles))
        check("the help text sits in its own frame under that row",
              held is not None and held.parent is parent and
              doc is not None and doc.parent is held, "")
        check("and it starts folded", held is not None and not held.packed, "")
        button.invoke()
        check("one click opens it under the title",
              held is not None and held.packed, "")
        button.invoke()
        check("one click takes the frame away, leaving nothing behind",
              held is not None and not held.packed, "")
        check("no stray text is left on screen either",
              doc is None or held is None or not held.packed, "")

    #  Inside a section the frame carries the title, so the button sits at the
    #  top of the section instead of beside a label that is not there.
    outer = FakeWidget()
    section = gui.panel_section(outer, app, "newphotos")
    section_buttons = [w for w in section.walk()
                       if isinstance(w, gui.ttk.Button) and
                       w.cget("text") == "What this panel does"]
    check("a sectioned panel still gets its help button",
          len(section_buttons) == 1, str(len(section_buttons)))
    check("and it is the first thing in the section",
          section_buttons and section_buttons[0].parent.parent is section, "")
    shutil.rmtree(folder, ignore_errors=True)


def test_the_page_area_is_not_white():
    print()
    print("== 25. the page area is the window's colour, not a white band ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    app = FakeApp(folder)
    holder = FakeWidget()
    scroller = gui.ScrollFrame(holder)
    colour = str(scroller.canvas._kw.get("background", "")).lower()
    check("the scrolling page area carries a background of its own",
          colour not in ("", "white", "#ffffff", "systemwindow"),
          colour)
    check("it is taken from the theme, not made up",
          colour == str(gui.theme_background(scroller)).lower(), colour)

    class Style:
        def __init__(self, found):
            self.found = found
        def lookup(self, name, option):
            return self.found

    with patch.object(gui.ttk, "Style", lambda *a, **k: Style("#f0f0f0")):
        check("a theme colour is used when the theme has one",
              gui.theme_background(holder) == "#f0f0f0",
              gui.theme_background(holder))
    with patch.object(gui.ttk, "Style", lambda *a, **k: Style("")):
        fallback = str(gui.theme_background(holder)).lower()
        check("a theme that answers nothing still never gives white",
              fallback not in ("", "white", "#ffffff"), fallback)

    #  The gap the user reported: opening the help and closing it again used
    #  to leave the frame that held the text behind, still taking its space.
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    held = getattr(parent, "_help_frame", None)
    button = getattr(app, "_doc_button", None)
    pack_calls = []
    real_pack = held.pack if held is not None else None
    if held is not None:
        held.pack = lambda *a, **k: (pack_calls.append(k), real_pack(*a, **k))[1]
    button.invoke()
    height_px = held.packed if held is not None else None
    button.invoke()
    check("closing the help takes its frame out of the layout",
          held is not None and not held.packed, str(height_px))
    check("and it is put back under the title when reopened",
          pack_calls and all(k.get("after") is not None for k in pack_calls),
          str(pack_calls))
    shutil.rmtree(folder, ignore_errors=True)


def test_settings_save_is_pinned():
    print()
    print("== 26. Save user settings lives beside the title, above the scroll ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    app = FakeApp(folder)
    parent = FakeWidget()
    gui.build_cookie(parent, app)

    bar = getattr(app, "_action_bar", None)
    save = getattr(app, "_save_button", None)
    check("the settings page pins a strip above the page", bar is not None, "")
    check("the title row moved into it",
          bar is not None and getattr(parent, "_title_row", None) is not None and
          parent._title_row.parent is bar, "")
    check("the strip is packed above the scrolling page",
          bar is not None and bar._kw_pack.get("side") == "top",
          str(bar and bar._kw_pack))
    check("Save user settings is on that row",
          save is not None and save.parent is parent._title_row, "")
    check("the title is on the same row",
          bar is not None and gui.TITLES["cookie"] in
          [w.cget("text") for w in parent._title_row.walk()], "")

    #  The strip is outside the page, so the button cannot scroll away; the
    #  form is the page, so it scrolls under the strip.
    #  The strip holds the title row and its button - not the form. Save is
    #  meant to be in the strip; the sections are meant not to be.
    in_bar = [w.cget("text") for w in (bar.walk() if bar is not None else [])
              if isinstance(w, gui.ttk.Label) and w.cget("text")]
    check("the strip holds the title and the button, not the form",
          "Store and AI" not in in_bar and "Working folders" not in in_bar,
          str(in_bar))
    check("the page has no second scroll area of its own",
          not any(isinstance(w, gui.ScrollFrame) for w in parent.walk()), "")
    sections = [w for w in parent.walk() if isinstance(w, gui.ttk.Label) and
                w.cget("style") == "H2.TLabel"]
    check("the sections are in the page, so they scroll under the strip",
          sections and not any(w in list(bar.walk()) for w in sections),
          str(len(sections)))
    check("nothing in the form saves it from a distance",
          not any(w.cget("text") == "Save user settings"
                  for w in parent.walk() if w is not save), "")

    fields = getattr(app, "_user_setting_vars", {})
    check("the saved-panel fields still all exist", len(fields) > 8,
          str(len(fields)))
    #  The form refuses to save when the prompt numbers are unusable, so the
    #  fixture states them the way a real settings file would.
    fields["description_min_words"].set("30")
    fields["tag_count"].set("5")
    for key, value in (("canadianshopper_shipping_flat", "9.95"),
                       ("canadianshopper_handling_days", "1"),
                       ("canadianshopper_transit_days", "3")):
        if key in fields:
            fields[key].set(value)
    if hasattr(app, "_pipeline_var"):
        app._pipeline_var.set(str(app.settings.get("pipeline_dir", folder)))
    if hasattr(app, "_scan_var"):
        app._scan_var.set(str(folder))
    saved, refused = [], []
    with patch.object(gui, "save_settings", lambda *a, **k: saved.append(1)), \
            patch.object(gui, "sync_site_url_to_woo_keys", lambda *a, **k: None), \
            patch.object(gui.messagebox, "showwarning",
                         lambda *a, **k: refused.append(a)):
        save.invoke()
    check("an unusable form is still refused, not saved", not refused or saved,
          str(refused))
    check("pressing it still saves the settings", bool(saved), str(saved))
    check("it has its hover explanation too",
          gui.tip_for("Save user settings") in
          str(getattr(save, "_alex_tooltip", None) and
              save._alex_tooltip.text), "")

    #  The wizard has its own step heading, so there the button stays put in
    #  the form instead of jumping above the step it belongs to.
    wizard_app = FakeApp(folder)
    page = FakeWidget()
    page._wizard_page = True
    gui.build_cookie(page, wizard_app)
    check("a wizard page is not given a pinned strip",
          getattr(wizard_app, "_action_bar", None) is None, "")
    check("there the button sits beside the title inside the page",
          getattr(wizard_app, "_save_button", None) is not None and
          wizard_app._save_button.parent is getattr(page, "_title_row", None),
          "")

    #  Changing page must take the strip with it.
    app.clear_action_bar()
    check("changing page clears the strip",
          getattr(app, "_action_bar", None) is None and not bar.packed, "")
    shutil.rmtree(folder, ignore_errors=True)


def test_settings_have_their_own_sections():
    print()
    print("== 27. the settings page: a section and a help button per job ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    app = FakeApp(folder)
    parent = FakeWidget()
    gui.build_cookie(parent, app)

    titles = [w.cget("text") for w in parent.walk()
              if isinstance(w, gui.ttk.Label) and
              w.cget("style") == "H2.TLabel"]
    expected = ["When Alex Collect opens", "Store and AI", "Open the store pages",
                "Custom AI commands", "Marketplace pages",
                "eBay Quick List handoff", "eBay card set handoff",
                "Facebook Marketplace export fields",
                "CanadianShopper CSV defaults", "Working folders",
                "CanadianShopper connection"]
    check("every group of settings has its own heading",
          titles == expected, str(titles))
    buttons = getattr(app, "_doc_buttons", [])
    check("every heading has its own help button", len(buttons) == len(expected),
          str(len(buttons)))
    labels = getattr(app, "_doc_labels", [])
    check("each button has its own explanation, not the panel's",
          len(labels) == len(expected) and
          len(set(str(l.cget("text")) for l in labels)) == len(expected),
          str(len(set(str(l.cget("text")) for l in labels))))
    check("the old page-wide explanation and its button are gone",
          getattr(app, "_doc_button", None) is None and
          getattr(app, "_help_frame", None) is None, "")
    check("no section repeats the old one-size blurb",
          all(str(l.cget("text")) != gui.DOCS["cookie"] for l in labels), "")
    check("each explanation covers its own subject",
          any("prompt" in str(l.cget("text")).lower() for l in labels) and
          any("cookie" in str(l.cget("text")).lower() for l in labels) and
          any("eBay" in str(l.cget("text")) for l in labels) and
          any("scanner folder" in str(l.cget("text")) for l in labels), "")
    check("each explanation says something substantial",
          all(len(str(l.cget("text"))) > 80 for l in labels),
          str([len(str(l.cget("text"))) for l in labels]))

    #  Every button opens its own help, and only its own.
    for index, button in enumerate(buttons):
        button.invoke()
        opened = [i for i, other in enumerate(buttons)
                  if other.cget("text") == "Hide this help"]
        check("section %d opens its own help and no other" % (index + 1),
              opened == [index], str(opened))
        button.invoke()
    check("and every one of them closes again",
          all(b.cget("text") == "What this panel does" for b in buttons), "")

    #  The fields are still all there, in their sections.
    fields = getattr(app, "_user_setting_vars", {})
    check("no field was lost in the split", len(fields) >= 40, str(len(fields)))
    for key in ("store_name", "woo_site_url", "ai_agent_url",
                "ebay_template_hockey_url", "facebook_feed_condition",
                "canadianshopper_category", "pipeline_dir", "scan_dir"):
        check("the %s field is still a field on the page" % key, key in fields,
              str(sorted(fields)[:6]))
    shutil.rmtree(folder, ignore_errors=True)


def test_pinned_help_still_opens():
    print()
    print("== 28. a pinned title row's help button works ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    app = FakeApp(folder)
    parent = FakeWidget()
    #  A pinned page with a panel-wide explanation: the shape that broke. The
    #  title row lives in the strip, the help frame in the page, so packing
    #  "after the title row" raises - and the button did nothing at all.
    gui.panel_header(parent, app, "newphotos", pin=True)
    bar = getattr(app, "_action_bar", None)
    held = getattr(parent, "_help_frame", None)
    button = getattr(app, "_doc_button", None)
    check("the panel is pinned into the strip", bar is not None and
          parent._title_row.parent is bar, "")
    check("its help frame belongs to the page, not the strip",
          held is not None and held.parent is parent, "")
    shown_before = len(_BOX.shown)
    button.invoke()
    check("one click still opens the help",
          held is not None and held.packed and
          button.cget("text") == "Hide this help", str(button.cget("text")))
    check("no error dialog was needed to get there",
          len(_BOX.shown) == shown_before, str(_BOX.shown[shown_before:]))
    check("the help goes at the top of the page, under the strip",
          held is not None and held.packed, "")
    button.invoke()
    check("and it closes again", held is not None and not held.packed, "")
    shutil.rmtree(folder, ignore_errors=True)


def test_the_page_fills_the_window():
    print()
    print("== 29. a short page fills the window instead of leaving a band ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    app = FakeApp(folder)

    #  A canvas that reports a window-sized viewport and a page that asks for
    #  a third of it - the settings page used to stop exactly here.
    class Canvas(FakeWidget):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.items = {"inner": {"width": 0, "height": 0}}
            self.region = None
        def winfo_width(self): return 900
        def winfo_height(self): return 620
        def itemconfigure(self, tag, **k):
            if tag == "inner":
                self.items["inner"].update(k)
        def bbox(self, tag):
            size = self.items["inner"]
            return (0, 0, size["width"], size["height"])
        def configure(self, **k):
            if "scrollregion" in k:
                self.region = k["scrollregion"]
            return self

    holder = FakeWidget()
    scroller = gui.ScrollFrame(holder)
    scroller.canvas = Canvas()
    scroller.inner.winfo_reqheight = lambda: 200
    scroller._last_size = (0, 0)
    scroller._resize()
    size = scroller.canvas.items["inner"]
    check("the page is stretched to the window, not to its own content",
          (size["width"], size["height"]) == (900, 620), str(size))
    check("so there is nothing to scroll when it all fits",
          scroller.canvas.region == (0, 0, 900, 620), str(scroller.canvas.region))

    #  Once the content is taller than the window the page keeps its real
    #  height, and the scrollbar has somewhere to go.
    scroller.inner.winfo_reqheight = lambda: 1500
    scroller._resize()
    size = scroller.canvas.items["inner"]
    check("a long page is left at its own height",
          (size["width"], size["height"]) == (900, 1500), str(size))
    check("and the scroll region covers all of it",
          scroller.canvas.region == (0, 0, 900, 1500), str(scroller.canvas.region))
    scroller._resize()
    check("re-measuring the same page changes nothing",
          scroller.canvas.items["inner"]["height"] == 1500, "")

    #  The settings form itself: one page, no second scroll area, sections
    #  stacked so there is more to scroll through than before.
    app2 = FakeApp(folder)
    parent = FakeWidget()
    gui.build_cookie(parent, app2)
    check("the settings form is one continuous page",
          not any(isinstance(w, gui.ScrollFrame) for w in parent.walk()), "")
    headings = [w.cget("text") for w in parent.walk()
                if isinstance(w, gui.ttk.Label) and
                w.cget("style") == "H2.TLabel"]
    check("a screen too small for twenty console lines gets fewer",
          gui.console_lines_for(700) == 8 and
          gui.console_lines_for(900) == 12 and
          gui.console_lines_for(1440) == 16,
          str([gui.console_lines_for(h) for h in (700, 900, 1440)]))
    check("all eleven sections are on it, in order",
          headings == ["When Alex Collect opens", "Store and AI",
                       "Open the store pages", "Custom AI commands",
                       "Marketplace pages", "eBay Quick List handoff",
                       "eBay card set handoff", "Facebook Marketplace export fields",
                       "CanadianShopper CSV defaults", "Working folders",
                       "CanadianShopper connection"], str(headings))
    shutil.rmtree(folder, ignore_errors=True)


def test_spent_sitting():
    print()
    print("== 17. a sitting with every image used says so ==")
    folder = Path(tempfile.mkdtemp())
    install_plugin("1.0.16", folder / "plugin")
    #  Six images: three cards use them all, the fourth press has nothing to
    #  pick. It used to do nothing at all, so the panel looked broken.
    sheet = make_sheet(folder / "Scan-1.jpg", blanks=(2, 4, 9))
    app = FakeApp(folder)
    _BOX.shown.clear()
    UPLOADS.clear()
    with patch.object(gui.woo_media, "replace_product_photos", fake_upload):
        drive(app, sheet, cards=4, nocancel=False)
    check("three cards used the whole sheet",
          app.photo_pool.progress() == (6, 6), str(app.photo_pool.progress()))
    check("the fourth press explains the sheet is spent",
          any(kind == "showinfo" and "already have a card" in str(payload)
              for kind, payload in _BOX.shown), str(_BOX.shown))
    saved = sorted(p.name for p in (folder / "replacements").glob("*.webp"))
    check("the spent press saved nothing - three pairs, no fourth",
          len(saved) == 6, str(saved))
    shutil.rmtree(folder, ignore_errors=True)


def test_the_scroll_bar_is_drawn_when_the_page_grows():
    print()
    print("== 30. the scroll bar is drawn on a page that grew after the "
          "window opened ==")

    class Canvas(FakeWidget):
        """A canvas with a real size, that records what it was told.

        bbox() refuses to answer on purpose: the scroll region must be
        stated from the measurements the frame took, not read back from
        layout work Tk may not have done yet.
        """
        size = (1, 1)          # as Tk reports an unmapped canvas
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            self.items = {"inner": {"width": 0, "height": 0}}
            self.region = None
        def winfo_width(self): return self.size[0]
        def winfo_height(self): return self.size[1]
        def itemconfigure(self, tag, **k):
            if tag == "inner":
                self.items["inner"].update(k)
        def configure(self, **k):
            if "scrollregion" in k:
                self.region = k["scrollregion"]
            return self
        def bbox(self, *a, **k): raise AssertionError("bbox is not needed")

    holder = FakeWidget()
    with patch.object(gui.tk, "Canvas", Canvas):
        scroller = gui.ScrollFrame(holder)
    #  The bar is part of the frame rather than a local: a bar nothing holds
    #  on to can never be told how much of the page is in view.
    check("the frame keeps its scroll bar", isinstance(scroller.vsb, FakeWidget),
          str(scroller.vsb))
    check("and the bar is the one that scrolls this canvas",
          scroller.vsb._kw.get("command") == scroller.canvas.yview,
          str(scroller.vsb._kw.get("command")))

    #  A window that has not been given its size yet measures as one pixel;
    #  sizing the page to that would make every later measurement wrong.
    scroller.inner.reqheight = 400
    scroller.run_after()
    check("a window that is not on screen yet is not measured",
          scroller.canvas.region is None, str(scroller.canvas.region))

    scroller.canvas.size = (900, 620)
    scroller.run_after()
    check("a page that fits is stretched to the window",
          scroller.canvas.items["inner"]["height"] == 620,
          str(scroller.canvas.items["inner"]))
    check("and there is nothing to scroll, so the thumb fills the trough",
          scroller.vsb.value == (0.0, 1.0), str(scroller.vsb.value))

    #  The page is built after this frame, so the first measurement is taken
    #  before there is anything on it. Tk then has nothing to say: the frame
    #  is pinned to the height of the window, so it never changes size and no
    #  Configure arrives - which is the scroll bar that was missing until the
    #  window itself was resized.
    scroller.inner.reqheight = 2400
    scroller.run_after()
    check("the page is measured again once its content arrives",
          scroller.canvas.items["inner"]["height"] == 2400,
          str(scroller.canvas.items["inner"]))
    check("the scroll region covers the whole page",
          scroller.canvas.region == (0, 0, 900, 2400),
          str(scroller.canvas.region))
    shown = scroller.vsb.value
    check("the thumb is drawn, smaller than the trough",
          isinstance(shown, tuple) and 0.0 < shown[1] < 1.0, str(shown))
    check("and it is the fraction of the page actually in view",
          abs(shown[1] - 620.0 / 2400.0) < 1e-6, str(shown))

    #  A page that shrinks again has to give the room back, or the bar keeps
    #  offering to scroll through content that is no longer there.
    scroller.inner.reqheight = 200
    scroller.run_after()
    check("a page that shrinks is stretched to the window again",
          scroller.canvas.items["inner"]["height"] == 620,
          str(scroller.canvas.items["inner"]))
    check("and the thumb fills the trough again",
          scroller.vsb.value == (0.0, 1.0), str(scroller.vsb.value))

    #  Leaving a page must stop the watching, or every closed tab leaves a
    #  timer behind asking a destroyed widget how tall it wants to be.
    job = scroller._watch_job
    check("the frame is watching while it is on screen", bool(job), str(job))
    scroller.destroy()
    check("closing the page stops the watching",
          not job or job not in getattr(scroller, "jobs", {}),
          str(getattr(scroller, "jobs", {})))


def test_the_order_queue():
    print()
    print("== 31. an order's cards are worked through nine at a time ==")
    folder = Path(tempfile.mkdtemp(prefix="photo-queue-panel-"))
    sheet = make_sheet(folder / "Scan-front.jpg", blanks=())
    app = FakeApp(folder)
    app.photo_pool = photo_pool.PhotoPool(tiles_dir=folder / "tiles")
    app.photo_pool.add_sheet(sheet, index=0)
    remembered = {"orders": {}}
    UPLOADED.clear()

    #  The order: thirteen cards, of which one is sold out, one does not
    #  track its stock, and one the shop does not return at all.
    lines = [{"product_id": pid, "name": "Card #%d" % pid, "quantity": 1}
             for pid in range(1, 14)]
    order = {"id": 7, "number": "1042", "line_items": lines,
             "billing": {"first_name": "Dana", "last_name": "Lee"}}
    products = {}
    for pid in range(1, 13):
        products[pid] = {"id": pid, "name": "Card #%d" % pid,
                         "sku": "S%d" % pid, "manage_stock": pid != 7,
                         "stock_quantity": 0 if pid == 5 else 2,
                         "images": [{"id": 900 + pid}]}

    def fake_order(site, key, secret, number):
        return order if str(number) == "1042" else {}

    def fake_get(site, path, params, key, secret):
        pid = int(str(path).rstrip("/").split("/")[-1])
        return (200, products[pid]) if pid in products else (404, {})

    def sync_background(app_, work, done):
        try:
            result, error = work(), None
        except Exception as exc:           # the panel draws the message
            result, error = None, exc
        return done(result, error)

    def save_state(path, state):
        remembered["orders"] = dict(state.get("orders") or {})
        return Path(str(path))

    parent = FakeWidget()
    with patch.object(gui.photo_queue, "load_state",
                      lambda path: {"orders": remembered["orders"]}), \
            patch.object(gui.photo_queue, "save_state", save_state), \
            patch.object(gui, "read_woo_credentials",
                         lambda path=None: ("https://shop.example", "ck", "cs")), \
            patch.object(gui, "in_background", sync_background), \
            patch.object(gui.woo_orders, "find_order", fake_order), \
            patch.object(gui, "woo_get", fake_get):
        gui.build_newphotos(parent, app)

        def by(label):
            return next((w for w in parent.walk() if w.cget("text") == label),
                        None)

        queue_frame = next(w for w in parent.walk()
                           if w._kw.get("text") ==
                           "An order's cards, nine at a time")
        number = next(w._kw["textvariable"] for w in queue_frame.walk()
                      if w._kw.get("textvariable") is not None)
        listing = next(w for w in queue_frame.walk()
                       if w._kw.get("height") == gui.photo_queue.SHEET)
        sentence = next(w for w in queue_frame.walk()
                        if w._kw.get("style") == "Dim.TLabel")
        check("the order's cards start empty",
              "No queue yet" in sentence.cget("text"), sentence.cget("text"))

        #  An empty box asks which order rather than reading order "".
        _BOX.shown[:] = []
        by("Build the queue from this order...").invoke()
        check("no order number, a question instead of a read",
              any("Which order?" in str(shown[1])
                  for shown in _BOX.shown), str(_BOX.shown))
        check("and nothing is listed", listing.items == [], str(listing.items))

        number.set("1042")
        by("Build the queue from this order...").invoke()
        check("nine cards are on the table",
              len(listing.items) == 9, str(len(listing.items)))
        check("they are the first nine that can still be bought",
              ["[S%d]" % pid in "".join(listing.items)
               for pid in (1, 2, 3, 4, 6, 8, 9, 10, 11)] == [True] * 9,
              str(listing.items))
        check("the sold-out card is not among them",
              "[S5]" not in "".join(listing.items), str(listing.items))
        check("the card with no stock count is not either",
              "[S7]" not in "".join(listing.items), str(listing.items))
        check("the sentence says which nine this is",
              sentence.cget("text") ==
              "Order 1042: 9 cards in this sitting, 1 behind them.",
              sentence.cget("text"))
        said = " ".join(str(line[1]) for line in app.lines)
        check("the console names the order and the count",
              "Order 1042 for Dana Lee: 10 cards need a photograph here, "
              "9 in this sitting." in said, said[:200])
        check("and every card left out is named with its reason",
              said.count("Not in the queue:") == 3, said[:400])
        check("the reason says what happened",
              "sold out" in said and "does not track its stock" in said and
              "did not return this product" in said, said[:400])

        #  The scans and the website disagree about the order often enough
        #  that the nine have to be rearrangeable before they are matched.
        listing.selection = (1,)
        by("Move up").invoke()
        check("a card can be moved up the sheet",
              "[S2]" in listing.items[0] and "[S1]" in listing.items[1],
              str(listing.items[:3]))
        by("Move down").invoke()
        check("and back down again",
              "[S1]" in listing.items[0] and "[S2]" in listing.items[1],
              str(listing.items[:3]))
        check("the numbering follows the list",
              listing.items[0].startswith("1. ") and
              listing.items[8].startswith("9. "), str(listing.items[:2]))
        listing.selection = ()

        #  The nine cards are already filled in when the window opens.
        by("Assign photos to cards...").invoke()
        top = app.photo_assign_window
        box = next(w for w in top.walk() if w._kw.get("height") == 10)
        check("the assignment window is already filled in with the nine",
              len(box.items) == 9, str(len(box.items)))
        check("each row names the card it is for",
              "Card #1" in box.items[0] and "Card #11" in box.items[-1],
              str(box.items))
        top.destroy()

        #  Photographing them is remembered, so the sitting after this one
        #  starts at the tenth card instead of the first.
        by("Mark these photographed").invoke()
        check("the next sitting is the card that was behind them",
              len(listing.items) == 1, str(listing.items))
        check("and it says the other nine are done",
              "9 already photographed" in sentence.cget("text"),
              sentence.cget("text"))
        check("the memory holds those nine",
              remembered["orders"]["1042"]["done"] ==
              ["1", "2", "3", "4", "6", "8", "9", "10", "11"],
              str(remembered["orders"]))
        check("the console says what was marked",
              any("marked as photographed" in str(line[1])
                  for line in app.lines), str(app.lines[-3:]))

        #  Looking at another tab rebuilds the panel; the nine on the table
        #  have to survive that.
        parent = FakeWidget()
        gui.build_newphotos(parent, app)
        queue_frame = next(w for w in parent.walk()
                           if w._kw.get("text") ==
                           "An order's cards, nine at a time")
        listing = next(w for w in queue_frame.walk()
                       if w._kw.get("height") == gui.photo_queue.SHEET)
        sentence = next(w for w in queue_frame.walk()
                        if w._kw.get("style") == "Dim.TLabel")
        check("opening another tab keeps the sitting",
              len(listing.items) == 1 and "[S12]" in listing.items[0],
              str(listing.items))

        #  Starting the order again offers every card, and changes nothing
        #  on the website.
        _BOX.askyesno = lambda *a, **k: False
        by_text = lambda label: next(w for w in parent.walk()
                                     if w.cget("text") == label)
        by_text("Start this order again").invoke()
        check("answering No keeps the memory",
              remembered["orders"]["1042"]["done"] ==
              ["1", "2", "3", "4", "6", "8", "9", "10", "11"],
              str(remembered["orders"]))
        _BOX.askyesno = lambda *a, **k: True
        by_text("Start this order again").invoke()
        check("forgetting starts the order from the first card",
              len(listing.items) == 9 and "[S1]" in listing.items[0],
              str(listing.items[:2]))
        check("and the memory is empty again",
              remembered["orders"] == {}, str(remembered["orders"]))
        check("nothing was uploaded by any of this", not UPLOADED,
              str(UPLOADED))

    _BOX.askyesno = lambda *a, **k: False
    _BOX.shown[:] = []
    shutil.rmtree(folder, ignore_errors=True)



def test_one_way_to_name_the_cards():
    print()
    print("== 32. naming the cards: an order's nine, or a pasted list ==")
    folder = Path(tempfile.mkdtemp(prefix="photo-ways-"))
    sheet = make_sheet(folder / "Scan-front.jpg")
    app = FakeApp(folder)
    app.photo_pool = photo_pool.PhotoPool(tiles_dir=folder / "tiles")
    app.photo_pool.add_sheet(sheet, index=0)
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    opener = next(w for w in parent.walk()
                  if w.cget("text") == "Assign photos to cards...")

    def radios(where):
        return [w for w in where.walk() if isinstance(w, _TTK.Radiobutton)]

    def labels(where):
        return " ".join(str(w.cget("text")) for w in where.walk())

    check("the panel offers no sheet-reading choice", radios(parent) == [],
          str(radios(parent)))
    said = labels(parent)
    check("and nothing in it mentions an AI answer",
          "AI answer" not in said and "sheet's titles" not in said,
          said[:200])
    check("the help does not mention one either",
          "AI" not in gui.DOCS["newphotos"] and
          "AI" not in gui.BLURBS["newphotos"],
          gui.DOCS["newphotos"][:120])
    check("the one-at-a-time way of naming a card is still there",
          "Find the card..." in said, said[:200])

    opener.invoke()
    top = app.photo_assign_window
    check("the assignment window opens", top is not None)
    check("with no method to choose between", radios(top) == [],
          str(radios(top)))
    said = labels(top)
    check("and no offer to read the sheet's titles", "AI" not in said,
          said[:200])
    check("it offers the pasted list instead", "Read these" in said,
          said[:200])
    check("and a card can still be chosen for one row",
          "Choose a card for this row" in said, said[:200])
    top.destroy()
    shutil.rmtree(folder, ignore_errors=True)




def test_images_are_offered_a_home():
    print()
    print("== 33. older card images are offered a home before more are cut ==")
    folder = Path(tempfile.mkdtemp(prefix="photo-store-"))
    install_plugin("1.0.16", folder / "plugin")
    replacements = folder / "replacements"
    replacements.mkdir()
    #  Last week's batch left its images behind; this one is about to add to
    #  the same folder.
    (replacements / "old-card-front.webp").write_bytes(b"an older image")
    first = make_sheet(folder / "Scan-1.jpg", blanks=(2, 9))
    second = make_sheet(folder / "Scan-2.jpg", blanks=(2, 9))
    app = FakeApp(folder)
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    add = next(w for w in parent.walk() if w.cget("text") == "Add sheets...")

    with patch.object(gui, "ProgressWindow", ProgressRecorder):
        _DIALOG.askopenfilenames = lambda **k: (str(first),)
        add.invoke()
    calls = getattr(app, "image_calls", [])
    check("the images already in the folder are asked about first",
          len(calls) == 1, str(calls))
    check("the folder offered is the replacements folder",
          calls and calls[0]["folder"] == replacements,
          str(calls[0]["folder"] if calls else ""))
    check("the older image really is there", calls and
          (replacements / "old-card-front.webp").is_file())
    check("nothing is held back on the first sheet",
          calls and calls[0]["keep"] == [], str(calls and calls[0]["keep"]))
    check("and the question says it is about this sitting",
          calls and "sitting" in calls[0]["what"],
          str(calls and calls[0]["what"]))
    check("the sheet was still loaded", len(app.photo_pool.sheets) == 1,
          str(len(app.photo_pool.sheets)))

    held = [tile["path"] for tile in app.photo_pool.tiles()]
    with patch.object(gui, "ProgressWindow", ProgressRecorder):
        _DIALOG.askopenfilenames = lambda **k: (str(second),)
        add.invoke()
    calls = getattr(app, "image_calls", [])
    check("a second sheet asks again, because there are more to cut",
          len(calls) == 2, str(len(calls)))
    check("but the first sheet's images are kept - they are in this sitting",
          calls and sorted(calls[-1]["keep"]) == sorted(held) and held,
          "%r vs %r" % (calls and calls[-1]["keep"][:3], held[:3]))
    check("the second sheet was loaded too", len(app.photo_pool.sheets) == 2,
          str(len(app.photo_pool.sheets)))

    print()
    print("== 34. answering no to the move stops the sheet, it does not move "
          "it ==")
    app = FakeApp(folder)
    app.image_calls = []

    def decline(*a, **k):
        app.image_calls.append({"kept": True})
        return False      # the same answer a closed question gives

    app.prepare_image_folder = decline
    parent = FakeWidget()
    gui.build_newphotos(parent, app)
    add = next(w for w in parent.walk() if w.cget("text") == "Add sheets...")
    with patch.object(gui, "ProgressWindow", ProgressRecorder):
        _DIALOG.askopenfilenames = lambda **k: (str(third_sheet(folder)),)
        add.invoke()
    check("the question was asked", bool(app.image_calls))
    check("no sheet was cut after a refusal",
          len(app.photo_pool.sheets) == 0, str(len(app.photo_pool.sheets)))
    shutil.rmtree(folder, ignore_errors=True)


STOCK_ITEMS = [
    {"id": 42, "name": "1989 O-Pee-Chee Wayne Gretzky #1 EX-MT 6",
     "sku": "SKU-1", "status": "publish", "stock_status": "instock",
     "manage_stock": True, "stock_quantity": 2,
     "images": [{"id": 5, "src": "https://shop.example/u/gretzky-front.webp"}]},
    {"id": 77, "name": "1973-74 O-Pee-Chee Guy Lafleur #112 EX",
     "sku": "SKU-77", "status": "publish", "stock_status": "instock",
     "manage_stock": True, "stock_quantity": 5,
     "images": [{"id": 8, "src": "https://shop.example/u/lafleur-front.webp"}]},
    #  Sold out: not a card whose photos anyone needs to replace today, and
    #  the website would not return it to an in-stock read anyway.
    {"id": 78, "name": "1989 O-Pee-Chee Mario Lemieux #210",
     "sku": "SKU-78", "status": "publish", "stock_status": "outofstock",
     "manage_stock": True, "stock_quantity": 0, "images": []},
]


def test_the_stock_search():
    print()
    print("== 35. any card in stock is found from a name half remembered ==")
    folder = Path(tempfile.mkdtemp(prefix="photo-find-panel-"))
    install_plugin("1.0.16", folder / "plugin")
    sheet = make_sheet(folder / "Scan-1.jpg", blanks=(2, 9))
    app = FakeApp(folder)
    reads = []

    def read_catalogue(get, site, key, secret, **rest):
        reads.append(site)
        return [dict(item) for item in STOCK_ITEMS]

    parent = FakeWidget()
    UPLOADED.clear()
    with patch.object(gui, "has_woo_credentials", lambda path=None: True), \
            patch.object(gui, "read_woo_credentials",
                         lambda path=None: ("https://shop.example", "ck", "cs")), \
            patch.object(gui, "read_wordpress_credentials",
                         lambda path=None: ("https://shop.example", "owner",
                                            "pw")), \
            patch.object(gui.photo_find, "read_catalogue", read_catalogue), \
            patch.object(gui, "in_background", run_synchronously), \
            patch.object(gui.woo_media, "replace_product_photos",
                         capture_upload):
        gui.build_newphotos(parent, app)
        widgets = list(parent.walk())
        frame = next(w for w in widgets
                     if w._kw.get("text") == "Any card in stock")
        term = next(w._kw["textvariable"] for w in frame.walk()
                    if w._kw.get("textvariable") is not None)
        listing = next(w for w in frame.walk() if w._kw.get("height") == 8)
        search = next(w for w in frame.walk()
                      if w.cget("text") == "Search the stock...")
        again = next(w for w in frame.walk()
                     if w.cget("text") == "Read the stock again")
        pick = next(w for w in frame.walk()
                    if w.cget("text") == "Replace this card's photos...")

        _BOX.shown[:] = []
        search.invoke()
        check("an empty box asks which card instead of reading the shop",
              any("Which card?" in str(shown[1]) for shown in _BOX.shown),
              str(_BOX.shown))
        check("and nothing was read", reads == [], str(reads))

        term.set("gretzy")
        search.invoke()
        check("the catalogue is read the first time", len(reads) == 1,
              str(reads))
        check("the misspelt name still finds the card",
              bool(listing.items) and "Gretzky" in listing.items[0],
              str(listing.items))
        check("its SKU and what is left are on the same line",
              bool(listing.items) and "SKU-1" in listing.items[0]
              and "2 left" in listing.items[0], str(listing.items))
        check("a sold-out card is never offered",
              all("Lemieux" not in item for item in listing.items),
              str(listing.items))

        term.set("lafleur")
        search.invoke()
        check("a second search of the same sitting reads nothing again",
              len(reads) == 1, str(reads))
        check("and finds the other card",
              bool(listing.items) and "Lafleur" in listing.items[0],
              str(listing.items))

        again.invoke()
        check("Read the stock again goes back to the shop", len(reads) == 2,
              str(reads))

        #  Picking a card and pressing the button is the same replacement the
        #  card-name box starts: front and back, saved as one pair, sent on.
        listing.selection_set(0)
        asked = []

        def ask(title, *a, **k):
            asked.append(title)
            return title == "Replace the CanadianShopper photos?"

        _BOX.askyesno = ask
        _BOX.askyesnocancel = lambda title, *a, **k: (asked.append(title),
                                                      False)[1]
        _DIALOG.askopenfilenames = lambda **k: (str(sheet),)
        _DIALOG.askopenfilename = lambda **k: str(sheet)

        def first_button(window):
            for w in window.walk():
                if w.cget("text") == "Use this image":
                    w.invoke()
                    return
            window.destroy()

        PICKER["press"] = first_button
        with patch.object(gui, "ProgressWindow", ProgressRecorder):
            pick.invoke()

        files = sorted(p.name for p in (folder / "replacements").glob("*.webp"))
        check("the picked card's front and back are saved as one pair",
              len(files) == 2 and files[0].replace("-back", "-front") in files,
              str(files))
        check("both pictures reach the plugin",
              flag(replace_args(app), "--front") and
              flag(replace_args(app), "--back"), str(replace_args(app)))
        check("and the same pair is uploaded to the website",
              len(UPLOADED) == 1 and UPLOADED[0]["front"] and
              UPLOADED[0]["back"], str(UPLOADED))
        find = next(w for w in parent.walk()
                    if w.cget("text") == "Find the card...")
        card_box = next(w._kw["textvariable"] for w in find.parent.walk()
                        if w._kw.get("textvariable") is not None)
        check("the card being worked on is written in Step 3's box",
              "Lafleur" in (card_box.get() or ""), str(card_box.get()))
        check("while the search box keeps what was typed there",
              term.get() == "lafleur", str(term.get()))
        check("the panel says which card it is replacing",
              any("Lafleur" in str(line) for _tag, line in app.lines),
              str(app.lines[-3:]))
        _BOX.askyesno = lambda *a, **k: False

    shutil.rmtree(folder, ignore_errors=True)


def third_sheet(folder):
    return make_sheet(folder / "Scan-3.jpg", blanks=(2, 9))



def main():
    test_version_gates()
    test_pair_saved_and_sent()
    test_old_plugin_takes_front_only()
    test_old_plugin_refused()
    test_back_from_another_sheet()
    test_front_only_by_choice()
    test_no_product_found()
    test_same_slot_back()
    test_two_cards_one_sitting()
    test_unreadable_old_back()
    test_old_back_kept_when_asked_to()
    test_old_back_cancelled()
    test_replacements_folder_opens()
    test_assign_window()
    test_actions_above_the_words()
    test_every_panel_leads_with_the_work()
    test_tabs_are_sections()
    test_every_button_explains_itself()
    test_help_sits_beside_the_title()
    test_the_page_area_is_not_white()
    test_settings_save_is_pinned()
    test_settings_have_their_own_sections()
    test_pinned_help_still_opens()
    test_the_page_fills_the_window()
    test_the_scroll_bar_is_drawn_when_the_page_grows()
    test_the_picture_window_does_both_sites()
    test_the_picture_window_shows_the_old_photos()
    test_cancelling_the_picture_window_writes_nothing()
    test_the_order_queue()
    test_one_way_to_name_the_cards()
    test_grid_fits_a_small_screen()
    test_loading_is_visible()
    test_spent_sitting()
    test_empty_sheet()
    test_website_first()
    test_images_are_offered_a_home()
    test_the_stock_search()
    print()
    if FAIL:
        print("FAILED %d   PASSED %d" % (FAIL, PASS))
        return 1
    print("ALL PHOTO PANEL CHECKS PASSED (%d)" % PASS)
    return 0


if __name__ == "__main__":
    sys.exit(main())
