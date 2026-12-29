#!/usr/bin/env python3
# ===========================================================================
#  Alex Collect - Control Panel (the GUI)
# ===========================================================================
#  One window for every tool in this folder. It does not contain any
#  business logic of its own: every button runs the same tested command
#  line that the .bat launchers run, so there is "one brain and two skins".
#  If a tool changes, the GUI picks the change up automatically.
#
#  Three ways in (View menu / the gear button):
#    * Wizard   - guided tour, shown on the very first launch
#    * Tasks    - "what do you want to do today?" menu (the default after)
#    * Tabs     - everything laid out in tab groups
#
#  The console pane at the bottom always shows what is running. If a tool
#  asks a question ("paste the cookie:", "Stage all of them? [Y/n]"),
#  type the answer into the box next to Send and press Send.
#
#  Everything is preview-first: nothing is written to CanadianShopper or
#  to your files without an extra confirmation step.
#
#  Run:  python gui.py            (or double-click AlexCollect.bat)
#  Test: python test-gui.py
# ===========================================================================

import json
import os
import queue
import re
import shutil
import string
import subprocess
import sys
import threading
import time
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path

import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, simpledialog, ttk

from browser_utils import available_browsers, browser_label, open_urls as launch_urls
from plugin_manager import (PluginError, PluginManager,
                            version_at_least)
from process_utils import no_window_kwargs
import image_store
import photo_assign
import photo_find
import photo_pick
import photo_pool
import photo_queue
import photo_replace
import market_stock
import photo_thumbs
import sale_preview
import cs_edit
import cs_gallery
import cs_proof
import cs_record
import cs_state
import cs_stage
import cs_listing
import cs_picture
import cs_products
import stock_compare
import stock_write
import doc_images
import ebay_fill
import ebay_card_set
import ebay_skip
import order_edit
import order_pdf
import quote as quote_model
import quote_pdf
import product_fields
import woo_create
import woo_edit
import woo_media
import woo_orders
from sale_inputs import woo_get
from user_settings import (default_scan_dir, has_woo_credentials,
                           has_wordpress_credentials, load_user_settings,
                           marketplace_seller_urls, normalize_web_url,
                           product_edit_url, product_search_url,
                           read_woo_credentials, read_wordpress_credentials,
                           restrict_file_permissions, site_admin_url,
                           sync_site_url_to_woo_keys)

VERSION = "3.94"

DEFAULT_SCAN_DIR = default_scan_dir()
APP_NAME = "Alex Collect Control Panel"
#  The colour a quote is printed in until the user picks their own.
DEFAULT_QUOTE_COLOR = quote_model.DEFAULT_COLOR

BASE = Path(__file__).resolve().parent          # the tools folder
HERE_HAS_PIPELINE = (BASE.parent / "card_pipeline.py").exists()
WORK = BASE.parent if HERE_HAS_PIPELINE else BASE   # where card_pipeline.py + CSVs live

PLUGIN_MANAGER = PluginManager(core_version=VERSION)
CS_PLUGIN_ID = "canadianshopper"
#  The photo work is three different jobs behind one script, so they are
#  resolved by action ID rather than by filename: staging prepares images,
#  photo_wire re-wires the whole staged batch, and photo_replace re-wires the
#  one card being edited (plugin 1.0.14 and newer).
CS_PHOTO_STAGE = "batch.photo_stage"
CS_PHOTO_WIRE = "batch.photo_wire"
CS_PHOTO_REPLACE = "batch.photo_replace"
#  Reading CanadianShopper's own order list, so a sale there can be
#  previewed before it is written. Optional: a plugin without it
#  still sells cards, the panel just says what is missing.
CS_ORDERS_ACTION = "after_sale.orders"
#  Listing CanadianShopper's whole catalogue with its inventory, so the
#  two sites can be compared without opening either dashboard.
CS_STOCK_ACTION = "stock.list"
#  The write half. It is asked for exactly as the plugin names it, so an
#  older plugin that cannot set stock is detected rather than assumed.
CS_STOCK_SET_ACTION = "stock.set"
#  1.0.25 stopped filtering stock.list down to the listings that are on sale:
#  every listing comes back with its own state. Without that, a card whose
#  listing is a draft, hidden or archived simply vanishes from the comparison
#  and comes back as "only on your website" - which is why the version is
#  checked before the panel explains one of those cards away.
CS_STOCK_STATUS_VERSION = "1.0.25"
#  1.0.26 asks the site for a page it cannot serve from its cache, and re-reads
#  once when a page comes back byte-identical to the last run. Before it, a
#  listing moved in the vendor dashboard could keep coming back in its old
#  state, which reads as the app being stale when it is only repeating what it
#  was given - so the version decides what the panel is allowed to claim.
CS_STOCK_CACHE_VERSION = "1.0.26"
#  1.0.27 streams the publisher instead of capturing it, so the "type PUBLISH"
#  question reaches the console. Before it the question was invisible and a
#  run could sit there looking frozen - which is what the panel says, and why
#  the version decides which sentence a silent run gets.
CS_NESTED_STREAM_VERSION = "1.0.27"
#  Creating listings is the plugin's own importer: the core writes the CSV it
#  has always written, and this action takes that file and makes the drafts.
CS_IMPORT_ACTION = "marketplace.import_csv"
#  Changing one listing's own details - its title, price, stock or state -
#  without opening the vendor dashboard. The plugin is asked for the fields
#  that changed and nothing else, so an edit cannot put an old value back.
CS_LISTING_UPDATE_ACTION = "marketplace.listing_update"
#  The plugin version that declares it, and the one that reports each
#  listing's address and price so the panel can show and link them.
CS_LISTING_UPDATE_VERSION = "1.0.28"
#  1.0.34 reports each listing's real product id - as a string, exactly as the
#  vendor gives it, and with the key left out rather than sent as 0 when there
#  is none. Before it a whole read could come back with "product_id": 0 on
#  every row, which is not an id, so nothing in such a list could be written.
#  The version decides which sentence that read gets: update the plugin, or
#  report the defect.
CS_PRODUCT_ID_VERSION = "1.0.34"
#  batch.photo_replace existed in 1.0.14 but only matched a staged CSV
#  row. The CSV-free --mode replace arrived in 1.0.15, so the action ID
#  alone cannot tell the two apart - the version has to be checked.
CS_PHOTO_REPLACE_VERSION = "1.0.15"
#  --back was additive until 1.0.16, which replaces the paired gallery row
#  instead of adding a second back beside it. Sending --back to 1.0.15 would
#  leave the old back photo on the listing, so the gate is separate.
CS_PHOTO_BACK_VERSION = "1.0.16"
CS_TOOL_ACTIONS = {
    "sold-cards.py": "after_sale.stock_update",
    # Filename resolution can only name ONE of the photo actions; call sites
    # that mean a specific one resolve it with TOOL_ACTION() instead.
    "cs-image-sync.py": CS_PHOTO_STAGE,
    "pad-and-upload.py": "batch.photo_cache_repair",
    "cs-publish-drafts.py": "marketplace.publish_drafts",
}
CS_ADDON_TOOLS = tuple(CS_TOOL_ACTIONS)


def TOOL(name):
    """Resolve core tools or plugin actions, preferring installed plugins."""
    core_path = BASE / str(name)
    action = CS_TOOL_ACTIONS.get(Path(str(name)).name)
    if action:
        try:
            return str(PLUGIN_MANAGER.resolve_action(action))
        except PluginError:
            if (PLUGIN_MANAGER.root / CS_PLUGIN_ID).exists():
                # An installed but disabled/broken plugin must not fall back to
                # stale v2.20 copies sitting beside the core tools.
                return str(PLUGIN_MANAGER.root / CS_PLUGIN_ID / "__disabled__" /
                           Path(str(name)).name)
    if ((BASE / "addon-canadianshopper.txt").is_file() and
            core_path.is_file()):
        return str(core_path)
    return str(core_path)


def TOOL_ACTION(action_id):
    """Resolve one specific plugin action, or "" when nothing provides it.

    Call sites that need a particular photo action use this instead of a
    filename, so a single script can back several actions. An empty result
    means the installed plugin predates the action; the caller decides
    whether to say so or to fall back to the filename.
    """
    try:
        return str(PLUGIN_MANAGER.resolve_action(action_id))
    except PluginError:
        return ""


def last_tool_output(app):
    """What the tool that just finished printed, or "" when nothing is known.

    A plugin's own summary is the only reliable answer to "how many drafts
    did you find" - its report file is its format, not the core's. The runner
    keeps the text of the current run for exactly that question, and a caller
    that cannot find it gets "" rather than a guess.
    """
    return str(getattr(getattr(app, "runner", None), "output", "") or "")


def runner_command(app):
    """The command line the runner is running, as its own window shows it.

    Kept beside :func:`last_tool_output` because both answer a question about
    the run that just finished - and which flags that run carried is what says
    whether a list with no product ids was read that way on purpose.
    """
    return str(getattr(getattr(app, "runner", None), "cmd", "") or "")


def plugin_version(plugin_id=CS_PLUGIN_ID):
    """The installed plugin's declared version, or "" when unreadable."""
    try:
        return str(PLUGIN_MANAGER.get_plugin(plugin_id).get("version") or "")
    except PluginError:
        return ""


def photo_replace_available():
    """Whether the plugin can replace ONE card's photos without a staged CSV.

    The action ID is not enough: 1.0.14 declares batch.photo_replace but only
    matches a staged CSV row, which a replacement run does not have. Offering
    it there would produce the "CSV(s) not found" failure the user already hit.
    """
    if not TOOL_ACTION(CS_PHOTO_REPLACE):
        return False
    return version_at_least(plugin_version(), CS_PHOTO_REPLACE_VERSION)


def photo_back_replaceable():
    """Whether --back replaces the listing's back instead of adding one."""
    if not photo_replace_available():
        return False
    return version_at_least(plugin_version(), CS_PHOTO_BACK_VERSION)


def cs_addon_present():
    """Whether the optional CanadianShopper plugin is available and enabled.

    Legacy v2.20 installs remain usable; new installs are isolated under the
    per-user plugin folder managed by plugin_manager.py.
    """
    managed_dir = PLUGIN_MANAGER.root / CS_PLUGIN_ID
    if managed_dir.exists():
        try:
            return all(PLUGIN_MANAGER.resolve_action(action).is_file()
                       for action in CS_TOOL_ACTIONS.values())
        except PluginError:
            return False
    return ((BASE / "addon-canadianshopper.txt").is_file() and
            all((BASE / n).is_file() for n in CS_ADDON_TOOLS))

def cs_plugin_installed(app=None):
    """Whether the CanadianShopper plugin is there to talk to the shop.

    The plugin owns the shop's session and the actions that call its API. The
    proof, the record write, the reprice and the diagnosis probe are the same
    conversation held by this app, so they are offered only while the plugin is
    installed - ``app.cs_addon`` is what the window found at startup, and the
    folder is checked again for a plugin removed (or never installed) since.
    """
    if getattr(app, "cs_addon", False):
        return True
    return cs_addon_present()


def cs_plugin_note(what=""):
    """What a button says when the plugin that owns the site is not installed."""
    return ("%s needs the CanadianShopper plugin: it is the piece that talks "
            "to your shop, and it is not installed (or its files are "
            "missing).\n\nNothing was read and nothing was written. Install "
            "the plugin from the Plugins panel and this button will work."
            % (what or "This"))


#: The word a person types before a listing is deleted. Every other write in
#: this app is a Yes and a read-back; deleting is the one click that cannot be
#: undone from here, so it asks for the word the publisher asks for - and it is
#: asked once, beside the listings it will delete, not in a second dialog.
DELETE_WORD = "DELETE"


def delete_lines(items, limit=15):
    """One line per listing about to be deleted, with its own id."""
    lines = []
    for item in items or []:
        details = []
        state = str(item.get("state") or "").strip()
        if state:
            details.append(state)
        count = item.get("qty")
        if count is not None:
            details.append("%s in stock" % count)
        lines.append("  %s  (id %s)%s"
                     % (item.get("name") or "a listing", item.get("id") or "?",
                        " - " + ", ".join(details) if details else ""))
    if limit is not None and len(lines) > limit:
        lines = lines[:limit] + ["  ... and %d more" % (len(lines) - limit)]
    return lines


def ask_delete(parent, items):
    """The typed word, beside the listings it would delete. True when typed."""
    one = len(items) == 1
    typed = simpledialog.askstring(
        "Delete %d listing%s from CanadianShopper?" %
        (len(items), "" if one else "s"),
        "This deletes the listing%s itself - not the state, not a field: the "
        "record goes.\n\n"
        "Each record is read first (its own id has to be the listing below), "
        "then deleted, then read again. A site that only moves a listing to "
        "its bin is reported as that, and one that ignores the delete is "
        "reported as unchanged rather than as deleted.\n\n%s\n\n"
        "Your website is not changed, and this app does not touch the "
        "listing's photos.\n\nType %s to delete %s."
        % ("" if one else "s", "\n".join(delete_lines(items)), DELETE_WORD,
           "it" if one else "them"),
        initialvalue="", parent=parent)
    return str(typed or "").strip().upper() == DELETE_WORD


def delete_listings(app, parent, items, say=None, summary=None, then=None):
    """Delete listings at their own records, after the word has been typed.

    ``items`` is ``[{id, name, state, qty}]``. Nothing is sent for an item with
    no listing id, and nothing is sent at all until the word is typed. What the
    site did is what is reported - ``deleted``, ``trashed`` (kept in the site's
    bin), ``left`` (accepted and unchanged), refused, or unreadable - and
    ``then`` is given the ``(item, result)`` pairs that are really gone.
    """
    say = say or (lambda text, tag="dim": app.console_line(text, tag))
    items = [dict(item) for item in items or []
             if str(item.get("id") or "").strip()]
    if not items:
        messagebox.showinfo(
            "Nothing to delete",
            "Nothing here names a CanadianShopper listing, so nothing can be "
            "deleted.", parent=parent)
        return False
    if not ask_delete(parent, items):
        say("Nothing was deleted: the word %s was not typed." % DELETE_WORD,
            "dim")
        if summary is not None:
            summary.configure(text="Nothing was deleted.")
        return False
    cookie = load_cookie_text() or ""
    one = len(items) == 1
    say("Deleting %s from CanadianShopper, then reading the record back..."
        % ("that listing" if one else "%d listings" % len(items)), "cmd")
    if summary is not None:
        summary.configure(text="Deleting %s, then reading %s back..."
                          % ("the listing" if one else "%d listings" % len(items),
                             "it" if one else "each"))

    def work():
        answers = []
        for item in items:
            listing_id = str(item["id"])
            answers.append((item, cs_state.remove(
                cs_record.url_for(listing_id, CS_HOME), cookie,
                listing_id=listing_id,
                listing={"name": item.get("name") or ""})))
        return answers

    def done(answers, error):
        if error is not None:
            say("The listing could not be deleted: %s. Nothing was deleted by "
                "this attempt." % error, "err")
            if summary is not None:
                summary.configure(text="The listing could not be deleted: %s"
                                  % error)
            if then is not None:
                then([])
            return
        gone = []
        for item, result in answers:
            say(cs_state.remove_sentence(result, item.get("name") or ""),
                "ok" if cs_state.removed(result) else "err")
            if cs_state.removed(result):
                gone.append((item, result))
        if summary is not None:
            if gone:
                summary.configure(
                    text=("%s deleted from CanadianShopper; your website was "
                          "not changed." % ("The listing" if len(gone) == 1
                                            else "%d listings" % len(gone))))
            else:
                summary.configure(text="Nothing was deleted.")
        if then is not None:
            then(gone)

    in_background(app, work, done)
    return True


SETTINGS_FILE = BASE / "gui-settings.json"
#  Where the app's own log is written. `check.py` sets ALEX_COLLECT_GUI_LOG to
#  a temporary file for every script it runs, so a check run never writes into
#  the seller's log - a green run used to leave "could not copy..." lines in
#  gui-log.txt, which reads exactly like a fault the checks had found.
LOG_FILE = Path(os.environ.get("ALEX_COLLECT_GUI_LOG")
                or (BASE / "gui-log.txt"))
CHECKLIST = BASE / "sold-cards-checklist.csv"
CS_COOKIE_FILE = BASE / "cookie.txt"
#  eBay's own active-listings page, used when User Settings has no other. It
#  is where the listing titles, SKUs and quantities this app reads live, and
#  where the "Open the eBay listing page" button sends someone to sign in.
EBAY_ACTIVE_URL = "https://www.ebay.ca/sh/lst/active"
#  Which orders have already been turned into checklist rows. It is a
#  cache, not a record: the checklist and the ledger stay the truth,
#  and losing this file only means a preview shows older orders again.
SOLD_ORDERS_SEEN = BASE / sale_preview.SEEN_FILE
CS_HOME = "https://canadianshopper.ca"
_TOOL_DIALOG_START = "\x1eALEX_COLLECT_DIALOG:"
_TOOL_DIALOG_END = "\x1f"
#  A tool that creates many things says how far along it is the same way: one
#  JSON object per event, wrapped in markers so it never reaches the console.
#  The markers are stripped here and turned into a bar, because "[3/9] Some
#  Card" is the line a person reads and the bar is what says "still moving".
_TOOL_PROGRESS_START = "\x1eALEX_COLLECT_PROGRESS:"
#  What a tool's stage names mean in plain words. A bar that says "photos"
#  is the tool's vocabulary; "uploading the photos" is the person's.
PROGRESS_WORDS = {
    "start": "creating the product",
    "photos": "uploading the photos",
    "create": "creating the draft and reading it back",
    "attach": "wiring the photos to the product",
    "retry": "the website is slow - trying again",
    "pace": "waiting a moment for the website",
    "publish": "putting it on sale",
    "done": "created and read back",
    #  A CanadianShopper stock read (plugin 1.0.38 reports these): the pages
    #  of the catalogue, then each listing's own product, which the list-only
    #  read skips entirely.
    "read": "reading the catalogue",
    "ids": "resolving product ids",
}


def is_sale_comment(line):
    """Keep leading card numbers like #254; ignore ordinary # comments."""
    stripped = (line or "").lstrip()
    return stripped.startswith("#") and not re.match(r"^#\s*\d", stripped)


def typed_sale_title(text):
    """Return one typed title without the quantity/channel suffix, else None."""
    lines = [line.strip() for line in text.splitlines()
             if line.strip() and not is_sale_comment(line)]
    if len(lines) != 1:
        return None
    title = re.sub(r"\s+@(website|web|site|canadianshopper|cs|ebay|facebook|fb|inperson|person)$",
                   "", lines[0], flags=re.IGNORECASE).strip()
    title = re.sub(r",\s*(?:last|\d+)\s*$", "", title,
                   flags=re.IGNORECASE).strip()
    return title or None


def sale_followup_urls(title, sold_on, settings=None):
    """Seller pages for other channels, using the user's saved URLs."""
    settings = settings or load_settings()
    urls = []
    woo_orders = site_admin_url("wp-admin/admin.php?page=wc-orders", settings)
    if sold_on != "website" and woo_orders:
        urls.append(woo_orders)
    if sold_on != "ebay" and settings.get("ebay_selling_url"):
        urls.append(settings["ebay_selling_url"])
    if sold_on != "facebook" and settings.get("facebook_selling_url"):
        urls.append(settings["facebook_selling_url"])
    if (sold_on != "canadianshopper" and
            settings.get("canadianshopper_store_url")):
        urls.append(settings["canadianshopper_store_url"])
    return urls




# ---------------------------------------------------------------- settings
def load_settings():
    s = load_user_settings(SETTINGS_FILE)
    if not s.get("pipeline_dir"):
        s["pipeline_dir"] = str(WORK)
    # A stale saved folder (e.g. the folder moved) must not hide the pipeline.
    if not (Path(s["pipeline_dir"]) / "card_pipeline.py").exists() and \
            (WORK / "card_pipeline.py").exists():
        s["pipeline_dir"] = str(WORK)
    return s


def save_settings(s):
    try:
        SETTINGS_FILE.write_text(
            json.dumps(s, indent=2, sort_keys=True), encoding="utf-8")
    except Exception as e:
        log("could not save settings: %s" % e)


def log(line):
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                   line))
    except Exception:
        pass


def command_from_log(title, path=None):
    """The command the last run called ``title`` was started with, from the log.

    The runner writes ``START <title> | <command>`` before every run, so a
    diagnosis written after the window that made the read has closed can still
    say which command produced the list on screen - which is what turns "the
    app does not pass that flag" from a recollection into a line in the file.
    """
    marker = "START %s | " % title
    try:
        text = Path(path or LOG_FILE).read_text(encoding="utf-8",
                                                errors="replace")
    except OSError:
        return ""
    for line in reversed(text.splitlines()):
        at = line.find(marker)
        if at >= 0:
            return line[at + len(marker):].strip()
    return ""


def at_end_of_console(view, tolerance=0.001):
    """Whether the console's visible window reaches its end.

    ``view`` is Tk's ``yview()``: the first and last visible fractions of the
    text. 1.0 at the end means the newest line is on screen, so new output may
    scroll to it; anything less means the reader has scrolled up into the run
    and the view is left where it is. A widget that cannot answer behaves as
    it always did, because a display that fails must not stop a tool.
    """
    try:
        return float(view[1]) >= 1.0 - float(tolerance)
    except (TypeError, ValueError, IndexError, KeyError):
        return True


def open_path(path):
    """Open a file or folder in the desktop's own way. Never raises."""
    p = Path(path)
    try:
        if not p.exists():
            return False
        if sys.platform == "win32":
            os.startfile(str(p))                                # noqa
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(p)])
        else:
            subprocess.Popen(["xdg-open", str(p)])
        return True
    except Exception as e:
        log("open_path failed for %s: %s" % (p, e))
        return False


def first_existing(*paths):
    for p in paths:
        if Path(p).exists():
            return Path(p)
    return None


# ------------------------------------------------------------------- cookie
def load_cookie_text(explicit=None):
    """Cookie string from the given text/file, or from cookie.txt."""
    raw = None
    if explicit:
        raw = explicit
    elif CS_COOKIE_FILE.exists():
        raw = CS_COOKIE_FILE.read_text(encoding="utf-8", errors="replace")
    if not raw:
        return None
    return clean_cookie_row(raw)


def clean_cookie_row(raw):
    """Accept a DevTools cookie row/header or bare value, without plugin code."""
    text = str(raw or "").strip()
    if not text:
        return ""
    # A copied DevTools table row is Name<TAB>Value<TAB>Domain<TAB>...
    if "\t" in text:
        columns = [part.strip() for part in text.split("\t")]
        if len(columns) >= 2 and re.fullmatch(r"[A-Za-z0-9_.-]+", columns[0]) and columns[1]:
            text = "%s=%s" % (columns[0], columns[1])
    if "\n" in text or "\r" in text:
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        cookie_line = next((line.split(":", 1)[1].strip() for line in lines
                            if line.lower().startswith("cookie:")), None)
        text = cookie_line or next((line for line in lines
                                    if "=" in line or "session_token" in line),
                                   lines[0])
    if text.lower().startswith("cookie:"):
        text = text.split(":", 1)[1].strip()
    pairs = []
    for token in re.split(r"[;\s,]+", text):
        if "=" not in token:
            continue
        name, value = token.split("=", 1)
        name, value = name.strip(), value.strip()
        if re.fullmatch(r"[A-Za-z0-9_.-]+", name) and value:
            pairs.append("%s=%s" % (name, value))
    if pairs:
        session = next((item for item in pairs if "session_token" in item), None)
        return session or "; ".join(pairs)
    # A bare session-cookie value has no key in the DevTools paste.
    value = re.sub(r"[^A-Za-z0-9._~%+/-]", "", text)
    value = value.split("/", 1)[0]
    if len(value) >= 16 and ("." in value or "%2e" in value.lower()):
        return "__Secure-better-auth.session_token=" + value
    return text


def test_connection(cookie=None):
    """Return (ok, message). Read-only; never raises."""
    cookie = cookie or load_cookie_text()
    if not cookie:
        return False, ("No cookie saved yet. Paste it in the Connection "
                       "panel (it comes from your browser, DevTools -> "
                       "Application -> Cookies -> canadianshopper.ca).")
    try:
        req = urllib_request(
            CS_HOME + "/api/auth/get-session",
            headers={
                "User-Agent": "Mozilla/5.0 (AlexCollect-GUI)",
                "Cookie": cookie,
                "Accept": "application/json",
            })
        import json as _json
        body = _json.loads(req.read().decode("utf-8", "replace"))
    except Exception as e:
        return False, "Could not reach canadianshopper.ca: %s" % e
    if not body or body in ("null", "None") or body is None:
        return False, ("The site answered, but the cookie did not log in "
                       "(no session). Paste a fresh one: log in, DevTools -> "
                       "Application -> Cookies -> canadianshopper.ca -> the "
                       "row __Secure-better-auth.session_token.")
    who = ""
    try:
        who = body.get("user", {}).get("email") or body.get("user", {}).get(
            "id") or ""
    except Exception:
        pass
    return True, "Session OK%s. The tools can talk to CanadianShopper." % (
        " (" + str(who) + ")" if who else "")


def urllib_request(url, headers=None, timeout=15):
    import urllib.request
    return urllib.request.urlopen(
        urllib.request.Request(url, headers=headers or {}), timeout=timeout)


# ------------------------------------------------------------------ prompts
#  The two AI commands that turn a 9-card sheet scan into the seven parsed
#  headers the card pipeline eats. Editable: the .txt files next to gui.py
#  win over these embedded copies.
PROMPT_FALLBACKS = {
    "multi": 'I am listing 9 single trading cards for {{STORE_NAME}}. I need high-conversion, SEO-friendly product listings based on images of 9-card sheets. Do not use bulleted lists or — in the output.\nI\'m uploading two images of the same 3x3 sheet of trading cards in a protective sleeve:\n1. FRONT of all 9 cards\n2. BACK of all 9 cards (same 9 cards, sheet flipped horizontally like a page)\n\nGRID NUMBERING (based on the FRONT image):\n[1][2][3]\n[4][5][6]\n[7][8][9]\n\nPosition 1 = top-left, reading left-to-right then top-to-bottom, like English text.\n\nMAPPING BACK IMAGE TO FRONT POSITIONS:\nBecause the sheet is flipped horizontally (like a page turn), each row stays in the same row, but the column order reverses:\n- Left column on BACK = Right column on FRONT\n- Middle column on BACK = Middle column on FRONT\n- Right column on BACK = Left column on FRONT\n\nSo: BACK position 1 → FRONT position 3, BACK position 2 → FRONT position 2, BACK position 3 → FRONT position 1, BACK position 4 → FRONT position 6, BACK position 5 → FRONT position 5, BACK position 6 → FRONT position 4, BACK position 7 → FRONT position 9, BACK position 8 → FRONT position 8, BACK position 9 → FRONT position 7.\n\nWAIT until both images are uploaded before responding.\n\nOnce both images are provided, output results in FRONT position order (1 through 9), using this format for each:\n\nPosition [X] [card details] \nSEO Image titles (must be unique):\n[Manufactures Card #]-[Player Name]-[Year(s)]-[Brand]-front-[grade]\n[Manufactures Card #]-[Player Name]-[Year(s)]-[Brand]-back-[grade]\n\nSEO Title: (Format: \n[Year] [Brand] [Player/Character Name] #[Card #] [Key Rookie/Insert Info] [Team/Series] [grade]) Product Description: ({{DESCRIPTION_MIN_WORDS}}+ words. Write a seamless, paragraph-only narrative with a hook intro, historical context, specific pop-culture or sporting achievements, and a \'Condition Report\' section detailing the exact corner wear, edge chipping, and centering seen in the photos. {{LISTING_CONTEXT}} Include a conservative grade estimate explanation). \n\nGrade Estimate: \n(Carefully analyse for creases, wrinkles and marks. Provide a conservative raw grade estimate based on photos e.g., EX-MT 6). Price \n\nRecommendation: \n(Single price rounded up to the nearest {{CURRENCY_NAME}} based on current market value of RAW grade). \n\nPrimary SEO Keyword: \n(Best high-volume search phrase, matching the title exactly and woven naturally into the description). \n\nWooCommerce Tag Bundle: \n(A comma-separated string of exactly {{TAG_COUNT}} relevant tags).\n\nSTRICT OUTPUT FORMAT — DO NOT DEVIATE: This output gets parsed automatically by a script, so the seven headers below must appear EXACTLY as written, character-for-character, every time, with no variation across cards or across responses:\n\nSEO Image titles: SEO Title: Product Description: Grade Estimate: Price Recommendation: Primary SEO Keyword: WooCommerce Tag Bundle:\n\nFollow these rules with no exceptions:\n\nUse these exact seven header strings, spelled and worded exactly as shown above. Never rename, reword, or paraphrase a header (for example, never write "Raw Grade Estimate:" instead of "Grade Estimate:", and never split "SEO Image titles:" into separate "Front SEO Image Title:" / "Back SEO Image Title:" headers).\nEach header goes on its own line, followed immediately by a colon and nothing else on that line — no parenthetical notes, no asides, no instructions repeated back (for example, never write "SEO Image titles (must be unique):").\nDo not bold, italicize, or otherwise wrap any header in markdown (no Grade Estimate:).\n"SEO Image titles:" is always followed by exactly two lines: the front filename, then the back filename, in that order, with no blank line between them and nothing else on those lines.\nThe "Condition Report" sentence inside the Product Description must begin with the literal words "Condition Report:" (with the colon) so it can be identified within the paragraph, but it stays embedded in the Product Description narrative as instructed above — do not give it its own top-level header.\nThe content under "Grade Estimate:" should lead with the short letter/number grade itself (e.g. "EX 5" or "VG-EX 4") before any explanatory sentence, so the grade is the very first thing after the header.\nThe content under "Price Recommendation:" should be a single price only, formatted as "{{CURRENCY_PREFIX}}" followed by a whole number (e.g. "{{CURRENCY_PREFIX}}9"), with no extra words.\nDo not insert any other headers, section titles, or labels anywhere in the output beyond the seven listed above.',
    "single": 'I am listing 9 single trading cards for {{STORE_NAME}}. I need high-conversion, SEO-friendly product listings based on images of 9-card sheets. Do not use bulleted lists or — in the output.\nI\'m uploading two images of the same 3x3 sheet of trading cards in a protective sleeve:\n1. FRONT of all 9 cards\n2. BACK of all 9 cards (same 9 cards, sheet flipped horizontally like a page)\n\nGRID NUMBERING (based on the FRONT image):\n[1][2][3]\n[4][5][6]\n[7][8][9]\n\nPosition 1 = top-left, reading left-to-right then top-to-bottom, like English text.\n\nMAPPING BACK IMAGE TO FRONT POSITIONS:\nBecause the sheet is flipped horizontally (like a page turn), each row stays in the same row, but the column order reverses:\n- Left column on BACK = Right column on FRONT\n- Middle column on BACK = Middle column on FRONT\n- Right column on BACK = Left column on FRONT\n\nSo: BACK position 1 → FRONT position 3, BACK position 2 → FRONT position 2, BACK position 3 → FRONT position 1, BACK position 4 → FRONT position 6, BACK position 5 → FRONT position 5, BACK position 6 → FRONT position 4, BACK position 7 → FRONT position 9, BACK position 8 → FRONT position 8, BACK position 9 → FRONT position 7.\n\nWAIT until both images are uploaded before responding.\n\nOnce both images are provided, output results in FRONT position order (1 through 9), using this format for each:\n\nPosition [X] [card details] \nSEO Image titles: \n[Manufactures Card #]-[Player/Character Name]-[Year(s)]-[Brand]-front \n[Manufactures Card #]-[Player/Character Name]-[Year(s)]-[Brand]-back\n \nSEO Title: (Format: \n[Year] [Brand] [Player/Character Name] #[Card #] [Key Rookie/Insert Info] [Team/Series]) Product Description: ({{DESCRIPTION_MIN_WORDS}}+ words. Write a seamless, paragraph-only narrative with a hook intro, historical context, specific pop-culture or sporting achievements, and a \'Condition Report\' section detailing the exact corner wear, edge chipping, and centering seen in the photos. {{LISTING_CONTEXT}} Include a conservative grade estimate explanation). \n\nGrade Estimate: \n(Carefully analyse for creases, wrinkles and marks. Provide a conservative raw grade estimate based on photos e.g., EX-MT 6). Price \n\nRecommendation: \n(Single price rounded up to the nearest {{CURRENCY_NAME}} based on current market value of RAW grade). \n\nPrimary SEO Keyword: \n(Best high-volume search phrase, matching the title exactly and woven naturally into the description). \n\nWooCommerce Tag Bundle: \n(A comma-separated string of exactly {{TAG_COUNT}} relevant tags).\n\nSTRICT OUTPUT FORMAT — DO NOT DEVIATE: This output gets parsed automatically by a script, so the seven headers below must appear EXACTLY as written, character-for-character, every time, with no variation across cards or across responses:\n\nSEO Image titles: SEO Title: Product Description: Grade Estimate: Price Recommendation: Primary SEO Keyword: WooCommerce Tag Bundle:\n\nFollow these rules with no exceptions:\n\nUse these exact seven header strings, spelled and worded exactly as shown above. Never rename, reword, or paraphrase a header (for example, never write "Raw Grade Estimate:" instead of "Grade Estimate:", and never split "SEO Image titles:" into separate "Front SEO Image Title:" / "Back SEO Image Title:" headers).\nEach header goes on its own line, followed immediately by a colon and nothing else on that line — no parenthetical notes, no asides, no instructions repeated back (for example, never write "SEO Image titles (must be unique):").\nDo not bold, italicize, or otherwise wrap any header in markdown (no Grade Estimate:).\n"SEO Image titles:" is always followed by exactly two lines: the front filename, then the back filename, in that order, with no blank line between them and nothing else on those lines.\nThe "Condition Report" sentence inside the Product Description must begin with the literal words "Condition Report:" (with the colon) so it can be identified within the paragraph, but it stays embedded in the Product Description narrative as instructed above — do not give it its own top-level header.\nThe content under "Grade Estimate:" should lead with the short letter/number grade itself (e.g. "EX 5" or "VG-EX 4") before any explanatory sentence, so the grade is the very first thing after the header.\nThe content under "Price Recommendation:" should be a single price only, formatted as "{{CURRENCY_PREFIX}}" followed by a whole number (e.g. "{{CURRENCY_PREFIX}}9"), with no extra words.\nDo not insert any other headers, section titles, or labels anywhere in the output beyond the seven listed above.',
}
PROMPT_FILES = {
    "multi": "card description command - with grade.txt",
    "single": "card description command.txt",
}
PROMPT_TITLES = {
    "multi": "Add grades to titles",
    "single": "No grades in titles",
}
PROMPT_TOOLTIPS = {
    "multi": ("If products on this sheet have multiple grades, this command "
              "adds each card's grade to the end of its title."),
    "single": ("If this is one product or the copies share one grade, this "
               "command leaves the grade out of the product title."),
}


def custom_ai_commands(settings=None):
    """Return sanitized custom commands with stable button IDs."""
    settings = load_settings() if settings is None else settings
    raw = settings.get("custom_ai_commands", [])
    if not isinstance(raw, list):
        return []
    commands = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        name = str(item.get("name", "")).strip()
        prompt = str(item.get("prompt", "")).strip()
        if not name or not prompt:
            continue
        commands.append({
            "id": str(item.get("id") or ("legacy-%d" % index)),
            "name": name,
            "tooltip": str(item.get("tooltip", "")).strip() or
                       "Custom AI command. Copies this command to the clipboard.",
            "prompt": prompt,
        })
    return commands


def ai_prompt_buttons(settings=None):
    """(id, label, hover-help) for the default and user-created commands."""
    settings = load_settings() if settings is None else settings
    choices = [(kind, PROMPT_TITLES[kind], PROMPT_TOOLTIPS[kind])
               for kind in ("multi", "single")]
    choices.extend(("custom_" + item["id"], item["name"], item["tooltip"])
                   for item in custom_ai_commands(settings))
    return choices


def _render_prompt(text, settings):
    store_name = str(settings.get("store_name", "")).strip() or "my online store"
    currency_prefix = str(settings.get("currency_prefix", "C$")).strip() or "$"
    currency_name = str(settings.get("currency_name", "Canadian dollars")).strip() or "your currency"
    description_words = str(settings.get("description_min_words", 400))
    tag_count = str(settings.get("tag_count", 8))
    listing_context = str(settings.get("listing_context", "")).strip()
    return (text.replace("{{STORE_NAME}}", store_name)
             .replace("{{CURRENCY_PREFIX}}", currency_prefix)
             .replace("{{CURRENCY_NAME}}", currency_name)
             .replace("{{DESCRIPTION_MIN_WORDS}}", description_words)
             .replace("{{TAG_COUNT}}", tag_count)
             .replace("{{LISTING_CONTEXT}}", listing_context))


def load_prompt(kind, settings=None):
    settings = load_settings() if settings is None else settings
    if kind.startswith("custom_"):
        custom_id = kind[len("custom_"):]
        for item in custom_ai_commands(settings):
            if item["id"] == custom_id:
                return _render_prompt(item["prompt"], settings)
        raise KeyError("Custom AI command is no longer available: %s" % kind)
    if kind not in PROMPT_FILES:
        raise KeyError("Unknown AI command: %s" % kind)
    p = BASE / PROMPT_FILES[kind]
    try:
        text = p.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
        if not text:
            text = PROMPT_FALLBACKS[kind]
    except Exception:
        text = PROMPT_FALLBACKS[kind]
    return _render_prompt(text, settings)


def classify_clipboard(text, settings=None):
    """(kind, verdict) for whatever the clipboard holds:
    short / prompt / answer / other."""
    t = (text or "").strip()
    if not t:
        return "short", "clipboard is empty"
    settings = load_settings() if settings is None else settings
    for kind, _label, _tip in ai_prompt_buttons(settings):
        prompt = load_prompt(kind, settings)
        if prompt and t.startswith(prompt[:min(60, len(prompt))]):
            return "prompt", "still the PROMPT you copied for the AI chat"
    if len(t) < 200:
        return "short", "too short to be the full answer"
    if t.startswith("SEO Image titles") or "Grade Estimate:" in t:
        return "answer", "looks like the AI's answer"
    return "other", "some other text"


def to_clipboard(app, text):
    """Put ``text`` on the clipboard; True when the text got there.

    The two clipboard calls *are* the copy. The flush after them
    (``update_idletasks``/``update``) is what hands ownership to the system
    clipboard and is worth doing - but it is not the copy: a window that
    cannot flush has still been given the text, and reporting "could not
    copy" over it sends the person looking for a fault that is not there.

    That is not hypothetical. Six call sites wrote their own three-line
    version with the flush inside the same ``try``, so a harness without a
    Tk root - and any build where the flush fails - reported a copy that had
    already happened as a failure, and left "could not copy..." in the log of
    a run where every copy worked.

    One place owns it now, so "did it copy" has one answer everywhere.
    """
    try:
        app.clipboard_clear()
        app.clipboard_append(text)
    except Exception as e:                 # no clipboard on this desktop
        log("clipboard failed: %s" % e)
        return False
    for flush in ("update_idletasks", "update"):
        flush_it = getattr(app, flush, None)
        if flush_it is None:
            continue                       # a stand-in without a Tk root
        try:
            flush_it()
        except Exception as e:             # the text is on it already
            log("copied, but %s failed: %s" % (flush, e))
    return True


PIPELINE_PROMPT_HINTS = [
    ("Are the products created and published on the website?",
     "The pipeline asks whether the new cards are already PUBLISHED on "
     "your website - whether the app created them or you imported the CSV. "
     "'y' + Send continues to the Facebook files (they only include "
     "published products); 'n' or an empty Send stops here - the Woo + "
     "CanadianShopper CSVs are already written, nothing is lost. "
     "If the cards are still drafts: publish them on the website, then use "
     "the Facebook feed updater button afterwards."),
    ("product(s) on",
     "The products are about to be created on your website with the saved "
     "WooCommerce keys. 'y' + Send creates them as drafts (photos uploaded "
     "first, every product read back); 'n' or an empty Send leaves the "
     "website untouched and keeps the CSV. Nothing is ever deleted - a "
     "card whose SKU is already there is skipped."),
    ("Put the ones whose photos upload on sale",
     "'y' puts each product on sale once its front/back photos are on the "
     "site; a product whose photos did not upload stays a draft and the "
     "report says why. 'n' or an empty Send leaves them all as drafts, "
     "which you can publish any time from the website."),
    ("Create these listings as drafts",
     "The CanadianShopper plugin has staged the CSVs with the square front + "
     "back photos and is offering to send them to CanadianShopper's import "
     "service. 'y' + Send creates the listings as UNPUBLISHED DRAFTS - it "
     "never publishes anything and never changes an existing listing, and a "
     "title already on your vendor account is skipped. 'n' or an empty Send "
     "leaves the CSVs in cs-ready to import by hand. This is a different "
     "question from the one about creating products on your own website."),
    ("pick a category",
     "The pipeline detected categories - type the number(s) it shows and "
     "press Send."),
    ("Press Enter to generate Excel",
     "Press Send Enter (or Send with an empty box) to write the "
     "Marketplace delta xlsx; typing anything else cancels."),
    ("No facebook_history.xlsx found",
     "This is the first run on this computer. The updater matches the "
     "newest Woo import CSV in the pipeline folder to the live feed: "
     "only those batch cards go in the delta, while the full live feed "
     "becomes the history. Check the CSV name and match count in the "
     "preview before pressing Enter."),
    ("Facebook feed script exited with code",
     "The feed helper failed; scroll up in this console for its traceback. "
     "The app now launches nested feed tools with the console-enabled "
     "python.exe so the underlying error is visible."),
    ("Safe first-run bootstrap stopped",
     "The updater could not safely match every row in the newest Woo CSV "
     "to a live feed product. It deliberately wrote neither history nor "
     "delta, to avoid losing cards from a future delta. Confirm all batch "
     "products are published and the latest Woo CSV is in the pipeline "
     "folder; then retry."),
    ("quantities correct?",
     "The pipeline is confirming the stock quantities read from the "
     "listing text. Send Enter accepts (Y); type n and Send if you want "
     "to edit one - it asks for a card number."),
    ("Drafts: v = view",
     "Type v and Send for a read-only ready/blocked draft preview; the "
     "choices return afterwards. Type y and Send to publish ready drafts, "
     "then type PUBLISH at the publisher's confirmation. Type n (or send an "
     "empty reply) to skip draft review. Photo wiring continues without an "
     "extra Enter prompt."),
    ("photo stage not installed",
     "The CanadianShopper CSV was still written and can be imported by "
     "hand - only the automatic photo staging was skipped. Install the "
     "stage from the Add-ons panel ('Install the shipped CanadianShopper "
     "add-on'), then re-run the listing; the cookie saved in this app is "
     "picked up automatically."),
]


def _prompt_hint_for(text):
    """A human hint for a known tool question, or None."""
    for needle, hint in PIPELINE_PROMPT_HINTS:
        if needle in text:
            return hint
    return None


#  The CanadianShopper plugin runs its publisher as its own process, so the
#  publisher's "type PUBLISH" question can be swallowed and the run simply
#  stops moving. Nobody can answer a question they cannot see, so the app
#  says what to type after this long with no output at all.
PUBLISHER_WAIT_SECONDS = 20
PUBLISHER_WAIT_MARKER = "Publishing ready CanadianShopper drafts"
PUBLISHER_WAIT_NOTE = (
    "The plugin's publisher is running and has printed nothing since. This "
    "plugin is older than 1.0.27, which is the version that keeps the "
    "publisher's question visible: in this one it waits for the word PUBLISH "
    "without showing its prompt. Type PUBLISH in the answer box below and "
    "press Send, then update the plugin. If nothing happens after that, "
    "press Stop and use the card-pipeline panel's \"Publish ready drafts\" "
    "button - it is the same publisher, run so its prompt is always visible.")
PUBLISHER_WAIT_NOTE_STREAMED = (
    "The plugin's publisher has printed nothing for a while. Plugin 1.0.27 "
    "and later keep its question on screen, so this is the wait itself - "
    "reading your draft listings and checking each one - not a question "
    "nobody can see. Give it a little longer; if it never moves, press Stop "
    "and use the card-pipeline panel's \"Publish ready drafts\" button, "
    "which runs the same publisher on its own.")


def publisher_wait_note(text, version=""):
    """The note to show when a run has gone quiet at the publisher, or "".

    What the sentence may claim depends on the plugin: 1.0.27 streams the
    publisher, so silence there means work rather than a hidden question.
    """
    if PUBLISHER_WAIT_MARKER not in (text or ""):
        return ""
    if version and version_at_least(version, CS_NESTED_STREAM_VERSION):
        return PUBLISHER_WAIT_NOTE_STREAMED
    return PUBLISHER_WAIT_NOTE


MARKET_RERUNS = {
    "woocommerce": (
        "WooCommerce CSV",
        "Rebuild woocommerce_import_<time>.csv from the AI text already on "
        "disk, and create the products on the website if you ask for it. "
        "Images are not moved or renamed."),
    "canadianshopper": (
        "CanadianShopper CSV",
        "Rebuild the CanadianShopper import CSV (and let the plugin stage "
        "the photos) without repeating the AI or image steps."),
    "facebook": (
        "Facebook feed + xlsx",
        "Refresh the live feed and write the Marketplace delta xlsx. No CSV "
        "or images are rebuilt."),
    "ebay": (
        "eBay Quick List",
        "Rebuild the eBay Quick List page from the same AI text."),
}

RERUN_NEEDS_CARDS = ("woocommerce", "canadianshopper", "ebay")


def newest_ai_text(app, script=None):
    """The newest AI listing reply a re-run can reuse, or None."""
    script = script if script is not None else find_pipeline_script(
        app.settings)
    folders = []
    if script is not None:
        folders.append(script.parent)
    try:
        folders.append(Path(app.settings.get("pipeline_dir") or WORK))
    except Exception:
        pass
    seen, found = set(), []
    for folder in folders:
        try:
            candidates = [folder / "_card_input.txt"]
            candidates += sorted(folder.glob("*_card_input*.txt"),
                                 key=lambda p: _safe_mtime(p), reverse=True)
        except OSError:
            continue
        for path in candidates:
            if path in seen:
                continue
            seen.add(path)
            try:
                if path.is_file() and path.stat().st_size:
                    found.append(path)
            except OSError:
                continue
    return found[0] if found else None


def _safe_mtime(path):
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def short_file_name(path, width=18):
    """A file's name without its extension, cut short for a small caption.

    The grid's captions sit under a 132-pixel picture, so a listing title
    would wrap into three lines and push the next row off the window. What
    matters here is telling one tile from another, and the start of the name
    does that; the full name is in the console line after a failure.
    """
    stem = Path(str(path)).stem or Path(str(path)).name
    if len(stem) <= width:
        return stem
    return stem[:max(1, width - 1)] + "\u2026"


def find_pipeline_script(settings):
    """Where card_pipeline.py lives: saved batch folder, the app's own
    pipeline folder, next to the tools folder (the Scan folder), or next
    to the tools."""
    for cand in (Path(settings.get("pipeline_dir", "")) / "card_pipeline.py",
                 BASE / "pipeline" / "card_pipeline.py",
                 WORK / "card_pipeline.py",
                 BASE.parent / "card_pipeline.py"):
        try:
            if cand.is_file():
                return cand
        except Exception:
            pass
    return None


def tool_env():
    """The environment every tool this app starts is given.

    A plugin tool that runs its own children must stream them rather than
    capture their output: this console is where the person reads the question
    they are expected to answer. Plugin 1.0.27 and later read
    ``ALEX_COLLECT_NESTED`` and add progress around each child; older ones
    ignore it, so it is safe to set for every tool.
    """
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env["ALEX_COLLECT_NESTED"] = "1"
    return env


# ------------------------------------------------------------------ runner
class Runner:
    """Runs ONE tool at a time, streams its output into the console,
    and can feed it keyboard answers (the cookie prompt, [Y/n] questions)."""

    def __init__(self, app):
        self.app = app
        self.proc = None
        self.q = queue.Queue()
        self.title = ""
        self.cmd = ""
        self.on_done = None
        self._dialog_buffer = ""
        #  What the running tool printed, so a step that has to act on the
        #  tool's own words ("Drafts found: 0") can read them instead of
        #  guessing from a file whose format the core does not own.
        self.output = ""
        #  Watched so a run that stops at the plugin's hidden PUBLISH question
        #  is explained instead of looking hung.
        self._publish_watch = None
        self._publish_note_shown = False
        #  Whether the person ended this run. A stop is not a failure, and a
        #  panel that calls it one tells the reader to fix a cookie that was
        #  working for a run the person chose to end.
        self.stopped = False
        self.started_at = 0.0
        self._quiet_watch = None
        self._quiet_note_index = 0

    def busy(self):
        return self.proc is not None and self.proc.poll() is None

    def start(self, script, args, cwd, title, on_done=None, confirm=None):
        if self.busy():
            messagebox.showwarning(
                "Already running",
                "\"%s\" is still running.\nOne thing at a time: each step "
                "writes the files the next step reads." % self.title)
            return False
        if confirm and not messagebox.askyesno(title, confirm):
            log("user declined: %s" % title)
            return False
        cmd = [sys.executable, "-u", str(script)] + [str(a) for a in args]
        env = tool_env()
        self.cmd = " ".join(cmd)
        self.title = title
        self.on_done = on_done
        self.stopped = False
        self.started_at = time.time()
        self._quiet_watch = None
        self._quiet_note_index = 0
        self._dialog_buffer = ""
        self.output = ""
        self._publish_watch = None
        self._publish_note_shown = False
        try:
            self.proc = subprocess.Popen(
                cmd, cwd=str(cwd), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                env=env, **no_window_kwargs())
        except Exception as e:
            messagebox.showerror("Could not start", "%s\n\n%s" % (title, e))
            return False
        log("START %s | %s" % (title, self.cmd))
        threading.Thread(target=self._pump, daemon=True).start()
        self.app.on_run_start(title, self.cmd)
        self._schedule_quiet_note()
        return True

    def _pump(self):
        # byte-level reads: a tool that asks "pick a category [1/2/3]: "
        # without pressing Enter must STILL show up in the console
        import os as _os
        p = self.proc
        try:
            fd = p.stdout.fileno()
            while True:
                data = _os.read(fd, 4096)
                if not data:
                    break
                self.q.put(("out", data.decode("utf-8", "replace")))
        except Exception:
            pass
        rc = p.wait()
        self.q.put(("exit", rc))

    def send(self, text):
        if self.busy():
            try:
                self.proc.stdin.write((text + "\n").encode("utf-8"))
                self.proc.stdin.flush()
                log("sent to tool: %s" % text)
            except Exception as e:
                log("send failed: %s" % e)

    def stop(self):
        if self.busy():
            #  Recorded before the process is killed, because the panel is
            #  asked what happened the moment it exits.
            self.stopped = True
            try:
                self.proc.terminate()
                log("user stopped: %s" % self.title)
            except Exception:
                pass

    #: How long a run may go without printing before the app says it is still
    #: working, then how long to wait between reminders. A whole-shop read
    #: legitimately takes minutes and says nothing until it is done, which is
    #: indistinguishable from a frozen window - a run stopped for looking hung
    #: costs every minute it had already spent.
    QUIET_NOTE_SECONDS = (60, 180, 300)

    def _schedule_quiet_note(self):
        index = min(self._quiet_note_index, len(self.QUIET_NOTE_SECONDS) - 1)
        try:
            self._quiet_watch = (len(self.output), self.app.after(
                self.QUIET_NOTE_SECONDS[index] * 1000, self._still_running))
        except Exception:
            pass          # no window to schedule on: the run itself is fine

    def _still_running(self):
        """Say so, when a run that is still going has printed nothing new."""
        if not self.busy() or self.stopped:
            return
        quiet = self._quiet_watch and len(self.output) == self._quiet_watch[0]
        if quiet:
            waiting = bool(getattr(self.app, "_saw_dangling_prompt", False))
            try:
                if waiting:
                    #  The tool is not thinking, it is asking - and the answer
                    #  box is the only thing standing in the way. Saying
                    #  "nothing has been printed" over a question somebody has
                    #  not answered reads as a hang, which is exactly what a
                    #  run in a real batch did for eleven minutes.
                    self.app.console_line(
                        "Waiting for your answer: %s - %s so far, and the tool "
                        "is holding at a question (type the answer below and "
                        "press Send)." %
                        (self.title,
                         elapsed_text(time.time() - self.started_at)), "warn")
                else:
                    self.app.console_line(
                        "Still running: %s - %s so far%s." %
                        (self.title,
                         elapsed_text(time.time() - self.started_at),
                         ", and nothing has been printed since it started"
                         if not self.output.strip() else
                         ", and nothing has been printed since the last line"),
                        "dim")
            except Exception:
                pass
        self._quiet_note_index += 1
        self._schedule_quiet_note()

    def _consume_dialog_protocol(self, chunk):
        """Hide structured tool requests and answer them with real Tk dialogs.

        Also hides the progress markers a long step prints. Both travel the
        same way - a marker, one JSON object, then the end marker - so one
        function keeps one buffer, and a chunk broken in the middle of either
        marker is put back together instead of leaking half a marker into the
        console.
        """
        text = self._dialog_buffer + chunk
        self._dialog_buffer = ""
        shown = []
        end = _TOOL_DIALOG_END
        markers = ((_TOOL_DIALOG_START, "dialog"),
                   (_TOOL_PROGRESS_START, "progress"))
        while text:
            found = [(text.find(marker), marker, kind)
                     for marker, kind in markers]
            found = [hit for hit in found if hit[0] >= 0]
            if not found:
                # Hold only a possible partial marker; stream all other text,
                # including tools' bare prompts, immediately.
                keep = 0
                longest = max(len(marker) for marker, _ in markers)
                for n in range(1, min(longest, len(text)) + 1):
                    if any(marker.startswith(text[-n:])
                           for marker, _ in markers):
                        keep = n
                if keep:
                    shown.append(text[:-keep])
                    self._dialog_buffer = text[-keep:]
                else:
                    shown.append(text)
                break
            pos, start, kind = min(found)
            shown.append(text[:pos])
            end_pos = text.find(end, pos + len(start))
            if end_pos < 0:
                self._dialog_buffer = text[pos:]
                break
            body = text[pos + len(start):end_pos]
            if kind == "dialog":
                try:
                    request = json.loads(body)
                    answer = self.app.handle_tool_dialog(request)
                    self.send(json.dumps(answer, ensure_ascii=False,
                                         separators=(",", ":")))
                except Exception as exc:
                    log("tool dialog protocol failed: %s" % exc)
                    self.send("{}")
            else:
                try:
                    self.app.on_progress(json.loads(body))
                except Exception as exc:
                    #  A bar that cannot be drawn must never stop the work.
                    log("tool progress protocol failed: %s" % exc)
            text = text[end_pos + len(end):]
        return "".join(shown)

    def _watch_publisher(self):
        """Notice a run that stops at the plugin's invisible PUBLISH prompt.

        The marker is the plugin's own line, printed just before it starts the
        publisher; if nothing at all follows it, the answer box is the only
        thing standing between the person and a window that looks frozen.
        """
        if self._publish_note_shown or not publisher_wait_note(self.output):
            return
        length = len(self.output)
        if self._publish_watch and self._publish_watch[0] == length:
            return
        self._publish_watch = (length, self.app.after(
            PUBLISHER_WAIT_SECONDS * 1000, self._publish_still_waiting))

    def _publish_still_waiting(self):
        """After the wait: say what to type, if the run really went quiet."""
        if self._publish_note_shown or not self.busy():
            return
        if not self._publish_watch \
                or len(self.output) != self._publish_watch[0]:
            return
        self._publish_note_shown = True
        try:
            self.app.console_line(
                "NOTE: " + publisher_wait_note(self.output, plugin_version()),
                "dim")
            self.app.status.config(
                text="Waiting for the word PUBLISH - type it below and press "
                     "Send (or Stop the run).")
        except Exception:
            pass          # the window went away while the timer was waiting

    def drain(self):
        """Called from the Tk loop; moves queued output into the console."""
        got = False
        while True:
            try:
                kind, payload = self.q.get_nowait()
            except queue.Empty:
                break
            got = True
            if kind == "out":
                if len(self.output) < 400000:
                    self.output += payload
                shown = self._consume_dialog_protocol(payload)
                if shown:
                    self.app.console_write(shown)
                    self._watch_publisher()
                    hint = _prompt_hint_for(shown)
                    if hint and hint not in self.app._hinted:
                        self.app._hinted.add(hint)
                        self.app.console_line("NOTE: " + hint, "dim")
                        self.app.status.config(
                            text="The tool asked a question - see the note "
                                 "above the answer box.")
                    if not shown.endswith("\n"):
                        self.app._saw_dangling_prompt = True
                        if self.busy():
                            self.app.status.config(
                                text=self.app.runner.title +
                                " is waiting for your answer - type it below "
                                "and press Send")
                            try:
                                self.app.inp.focus_set()
                            except Exception:
                                pass
            else:  # exit
                if self._dialog_buffer:
                    self.app.console_write(self._dialog_buffer)
                    self._dialog_buffer = ""
                self.app.on_run_end(self.title, payload)
                cb, self.on_done = self.on_done, None
                if cb:
                    cb(payload)
        return got


# -------------------------------------------------------------------- docs
DOCS = {}

DOCS["welcome"] = """\
You sell each card in up to FOUR places: your own website
your store, CanadianShopper, eBay and Facebook Marketplace.
Whichever one sells, the others keep offering it - so after every sale
the other listings have to be fixed, and after every new scan the
photos have to be updated everywhere.

This window is the control panel for all of it. Every button runs the
same tested tool that the .bat launchers run - nothing is reinvented.
Two safety rules, everywhere:

  * PREVIEW FIRST. Steps that change anything show you what they are
    about to do and ask before they do it.
  * ONE THING AT A TIME. The console at the bottom always shows which
    tool is running and exactly what it printed."""

DOCS["cookie"] = """\
This is the central place for your store connection, AI page, preferred browser,
marketplace pages, Facebook workbook fields/templates, listing prompt preferences,
marketplace defaults, and working folders. Save changes here; URLs and folder
paths are used across the GUI and command-line tools. If no browser is saved,
Alex Collect asks the first time it needs to open a webpage.

WooCommerce REST API credentials stay in the private, git-ignored
woo-keys.txt file. The CanadianShopper session cookie (if its plugin is
installed) is a live login; do not share it, and refresh it when the plugin
reports that authentication has expired."""

DOCS["folders"] = """\
Four folders the tools should know about:

* Batch folder - where card_pipeline.py and generated CSVs live. It is
  detected beside the tools by default; change it if your files are elsewhere.

* Scan folder - where your scanner drops files. Choose it here; the
  photo-replacement tool opens it when you replace a card's photos.

* Quotes folder - where the quote panel saves each quote and its PDF. Leave
  it blank to keep them in the app's own quotes folder, which is the one
  **Open the quotes folder** opens.

* Older card images - where the images from earlier batches are moved before
  a new batch writes its own. A batch folder is a workspace, not an archive:
  output/ and replacements/ fill up with every image the shop has ever used,
  so before the first image of a new batch is written the older ones are
  offered a way out. Nothing is deleted and nothing is renamed - they are
  moved into a dated folder per batch. Left blank, Alex Collect asks the
  first time there is something to move, and remembers the answer for that
  sitting only."""

DOCS["pipeline"] = """\
Use this for a new batch of cards. Choose the FRONT scan and, if you have
one, the BACK scan. The saved AI chat page opens in your selected browser
(or Alex Collect asks you to choose a browser the first time). Select one of
the available AI command buttons (two built-in options plus any custom
commands you added in User Settings); it is copied to the clipboard. Upload
the scans and paste the command into the AI page manually.
When you copy the complete AI reply, the app detects it and asks whether to
split and build or split only. Alex Collect matches descriptions to images
and prepares the import files and photos in your batch folder. File
preparation does not upload or publish anything. With the CanadianShopper
plugin enabled, confirm the draft import, then use the pipeline console:
v previews drafts without changes and returns to the choices, y publishes
ready drafts after you type PUBLISH, and n (or Enter) skips draft review.
Photo wiring continues without another Enter prompt. The same Preview drafts
and Publish ready drafts controls are below and in Import / publish drafts.
After products are published, the workflow can refresh your Facebook feed."""

DOCS["combine"] = """\
card_pipeline writes up to 500 cards per CSV, and the CanadianShopper
importer refuses bigger files. If several batches have piled up, this
merges them into import-sized files (500 rows / 2 MB each), skipping
titles that are already in an earlier file, so you never import the
same card twice. The originals are kept."""

DOCS["ebayfill"] = """\
An eBay store holds a fixed number of active listings (250 on a free
store), and it is worth more full of your dearest cards. Doing that by
hand means opening the website's products, sorting by price, and working
out which of the top ones are not on eBay yet.

This panel does the arithmetic. It reads your whole website catalogue
and your eBay active listings - live when eBay answers, from the page
you saved when it does not - and keeps the dearest products that are not
listed yet and fit under the limit. A card already on eBay is matched by
SKU first and then by title, with the same matcher the stock comparison
uses, so it is not offered twice.

**Choose the cards** decides the order they are taken in, because the
dearest card is not always the one a shop wants: *dearest first* (the
default, and the most money for a fixed number of listings), *newest
first* when a batch has just been made, *oldest first*, *cheapest
first*, and *in the order I type* for a list of titles, SKUs or product
ids typed into the box below - those cards first, in that order, and the
rest after them. A typed card that is not there is named on the console
rather than silently skipped. **Only this category** narrows the
catalogue to products filed under one category of the website (part of
its name is enough, and blank means all of it), and says how many
products that left out.

A card that should never be listed - it is damaged, it is being kept, its
photos are wrong - is marked once and never offered again. **Skip the
selected card...** takes it off the page that is already written and out
of every Quick List after it, in this panel and in the batch's own eBay
prompt, because both read the same small file beside the app
(ebay-skips.json). What identifies it is its SKU, which is the same string
on the website's product and in the batch's CSV; a product id or the title
stands in when there is no SKU. **Skipped cards...** lists what is marked
and puts one back. Neither button changes anything on a site.

What it writes is the eBay Quick List page for those cards: one
draggable, click-to-copy button per field (title, price, SKU, year,
manufacturer, card number, player, set, condition, grade), each card's
own website photos, and a link to the matching eBay template. The
template pages for the sports involved are opened as well, once each.
Card facts come from the product's own attributes; the marketplace
defaults in User Settings fill in what a product does not say.

**Create an eBay card set...** opens the builder for a multi-variation
listing. Each card's *card choice* - the value a buyer picks from eBay's
variation menu - is built from that card and nothing else: its number, the
player, the grade the title states and the team it names, in that order.
The year and the maker are never in it, because every card in one set
shares them. eBay cuts a variation value at fifty characters rather than
refusing it, so a choice too long gives up its team first, then its grade,
and only then the end of the player's name - always between words. What a
title puts in brackets - "(Miscut)", "(Trimmed)", "(see photos)" - is
left out, because it is a note about the card rather than its name; it comes
back only when two cards would otherwise read the same, which is the one
time it is worth something: all of its words when they fit, and the first
one when they do not. A card with no such note, or two cards noted alike,
still get " (2)" instead of a value eBay would merge. A draft saved before
any of this has its choices rebuilt when it is opened.

Nothing is listed and nothing is changed - not on eBay, not on the
website. The limit is remembered in User Settings, so both places show
the same number.""" 

DOCS["stage"] = """\
The importer can only set ONE photo per card and cannot create the
back-photo gallery row. So before importing, this step:

  1. squares every front photo (the site crops anything else),
  2. uploads fronts AND backs to CanadianShopper's own file store,
  3. rewrites the current batch into pipeline\\canadianshopper_products\\cs-ready\\ with hosted URLs,
     plus back-map.json so the backs can be attached after the import.
Older staged batches are consolidated into a history file after the next successful stage.

It needs the session cookie (Connection panel). It re-uses every image
it has already uploaded - image-cache.json - so a re-run uploads
nothing new."""

DOCS["importpanel"] = """\
Import the staged CSV on CanadianShopper, then manage draft activation here
inside Alex Collect - no bookmarklet is required for publishing:

  1. Open CanadianShopper (button below) and log in.
  2. Vendor dashboard -> Products -> upload / import the CSV.
     (A listing made from the stock panel writes the same file and can
     import it as drafts itself, when the plugin supports it.)
  3. Use the newest file from the cs-ready folder - the name starts
     with canadianshopper_import_ and ends _01_of_NN.csv.
  4. Choose Preview drafts. It lists ready and blocked drafts and writes
     a report without changing any products.
  5. Choose Publish ready drafts, accept the app's confirmation, then type
     PUBLISH in the output console to activate every ready draft. Blocked
     drafts remain drafts; use the report's edit links to fix them.

The running card pipeline offers the same actions after its draft import:
v = preview, y = publish ready drafts, n = skip. Its photo wiring continues
without a separate Enter prompt. For a manual import, press "Wire the photos"
to attach the hosted front and back."""

DOCS["wire"] = """\
After the import, this step attaches what the importer could not:
it points every new listing's main photo at the hosted square front
and adds the back photo as a gallery row behind it, using the
back-map.json from the staging step.

Always Dry-run first: the report (cs-image-report.csv) marks every
card ok / skip / unmatched / no-back, and nothing is changed. When the
dry run looks right, press Wire for real."""

DOCS["rerun"] = """\
CanadianShopper plugin repair. If a fresh CSV import has replaced photos,
this re-points listings covered by the hosted-image cache at their square
front and back gallery URLs. It uses the cached URLs directly: no WooCommerce
export is needed and no images are downloaded or uploaded. Run Dry-run first,
then review the report before applying the changes."""

DOCS["sold"] = """\
A card sold. Choose where it sold; the checklist covers the other places the
card is advertised. CanadianShopper is one of the source choices. Your cards
often exist as several copies, so enter the quantity sold—or mark the last
copy—to get the right follow-up (reduce quantity versus end the listing).

The checklist is the reminder for manual follow-ups. For one typed card, the
remaining seller pages open in your selected browser; the CanadianShopper store
search, eBay and Facebook still need the title pasted into their search fields.
The title is copied for you. Without the CanadianShopper plugin, its stock task stays manual.
When the plugin is enabled, a separate checkbox lets you preview and approve a
stock update; it is independent of the sale-source choice."""

DOCS["checklist"] = """\
The checklist (tools\\sold-cards-checklist.csv) is the memory of what
still needs doing. Every sale adds one row per channel that still
advertises the card. Tick a row off here (or put an x in the done
column in Notepad/Excel) and it stops nagging you - and every tool
run, including the .bat launchers, prints what is still outstanding
until you do."""

DOCS["editeb"] = """\
eBay's place in the Edit stock section: the same comparison as the shop's, run
against your eBay active listings instead of CanadianShopper, and the list of
what needs attention between it and your website.

eBay publishes no list this app can write to, so nothing is ever changed there
from this panel - a finished page offers no write button at all rather than one
that would fail. What the panel does is be exact about the work: the rows that
need changing are copied onto the clipboard as a worklist, one card per line
with both counts and the site's own state, ready to paste beside the site's own
editor. A card can be opened on your website, where the app *can* write its
count, and a card that is not really a disagreement can be ignored so it stops
being compared again.

Reading needs a signed-in session, pasted once into ebay-cookie.txt: the whole
Cookie header at once, on one line or several. eBay checks whether a request
comes from a browser and answers a refused one with a "Pardon our interruption"
page; the app recognises that page, says so rather than calling the shop empty,
and falls back to the page saved from a signed-in browser, newest first, in its
own folder and in Downloads. A free store is read up to 250 listings, which is
the whole of it.""" 

DOCS["zerostock"] = """\
Sweep on the CanadianShopper side: every listing already sitting at
quantity 0 gets archived (reversible - it can be reactivated later).
Useful after you sold the last copies in person. Preview shows the
list first; nothing is archived without the second click."""

DOCS["woostock"] = """\
Your website, through the WooCommerce API. The keys are the ones in
woo-keys.txt that the batch uses to create products; without them nothing here
can read the shop.

Find a product and set its stock reads the whole catalogue once, then finds the
card you mean by its name, its SKU or its product id and shows the count the
shop holds. Type the count the website should show and press the button: the
count is sent for that one product and read back, so the number reported is the
number the website kept. A product the shop does not count has no number to
edit - the window says so and names the setting that turns counting on, rather
than sending a count the shop would ignore.

Check the website's SKUs reads every product and names the ones whose title
says which printing the card is and whose SKU does not. The website holds one
product per SKU, so a product holding the SKU of the card sold without that
printing stops the other card from being created at all.

Neither tool writes on its own: the count waits for the button, and the SKUs
wait until the list has been shown and agreed to. Only the field that was asked
for is changed - title, price, photos and state are untouched, and nothing is
added or removed.

What a product is missing is filled in from its own title, one field at a time.
A product created before a field was part of the batch sits on the website
without it, and five buttons find those products: **Find products with no
brand**, **...no keyword**, **...no category**, **...no SKU** and **...no tags**.
Each reads the catalogue once, lists the products that have nothing in that
field, and shows - product by product - the words that would fill it, worked
out from the card's own SEO title with the same rules the batch uses: the maker
the title names, the year, the maker and the player for the focus keyword - the
phrase a buyer searches for, which is what the batch's own Primary SEO Keyword
line says, and never the whole title - the sport its own words name for the
category, the batch's own SKU from the year, number, player and grade, and the
year, maker, player and number the title already states for the tags.

Nothing is written until the list has been shown and agreed to, and then only
that one field on each product: a title, a price, a stock count, a photo, a
state and the other four fields are untouched. A product that already has the
field is never on the list, so nothing anybody typed by hand is replaced. A
brand or a category the shop does not have yet is created there first, and a
SKU another product already holds is left out rather than fought over. A title
that does not state the fact gets no value at all - those products are counted
and named, with the reason, instead of being given a guess. The whole list is
also written to a CSV beside the app.

A shop with no Brands list at all - WooCommerce before 9.6, which made Brands
part of the shop - is told apart from a shop full of brandless products, and
says so rather than listing every product as missing one.

New products get their brand at creation: the brand the batch CSV states, or
the maker the card's own title names, resolved in the shop's Brands list and
created there when it is not. A shop with no Brands list still gets its cards,
and the run says why the brand is not there.
"""
DOCS["stock"] = """\
Where the numbers disagree, and where they get put right. One card can sit on
four sites; when one of them sells it, the others keep offering it until
somebody changes them. This panel reads a catalogue - your website through its
REST API keys, and CanadianShopper, eBay or Facebook through a signed-in
session - matches the cards, and lists ONLY the ones that need something done:
a count that differs, or a card that exists on one side only.

The list is the work, not a report. The website is right far more often than
not, so the first button sets every differing CanadianShopper count to the
website's count - and it always shows the exact changes and asks before writing
anything. Select rows to fix or ignore just those, and when the website is the
wrong side, select the card and open its product page: the app's keys can only
read, so the website is changed on the website's own screen. A card that is no
longer sold on the other site is ignored, which stops it being compared again
until it is restored.

A listing that exists but is not on sale - a draft, hidden, archived or out of
stock - gets its own row, because a stock count cannot fix it and stock.set
only touches listings that are on sale. When one of them is a draft, publishing
is offered; anything else is a vendor-dashboard job.

A card at zero on your website that the other site does not list either is not
shown at all: there is no count to set and a listing at zero would be refused as
out of stock, so the only thing such a row could do is make the list look like
work. Nor is a card whose listing the other site has **archived** while the
website has none left - that pair needs a restock, not a count or a publish, and
it is the shape a card takes after it sells out here and is swept off there. The
summary says how many were left out in both cases, so a card never simply
vanishes.

The list can be sorted - what needs attention first, card name either way, the
biggest difference, or the most stock on either side - and the choice is
remembered for the next comparison. Reading says where it is: a progress bar
over the pages of your website's catalogue (the site states the page count, so
it is a real fraction) or a sweeping bar for a marketplace whose session has to
be read in one go, and the pages of the catalogue are read a few at a time
rather than one after another.

A card that exists on the website and no longer on CanadianShopper is the one
that can be put back rather than corrected: the listing buttons write the
CanadianShopper import file from the website product itself - its title, price,
photo URL and stock count - in the same fourteen columns and with the same
filename as a batch from the pipeline. Nothing appears on CanadianShopper until
that file is imported, which the panel offers to do itself when the plugin can.
It arrives as an unpublished draft, and the same run then offers to publish it:
the publisher scans every draft, activates only the ones that pass all the
readiness checks, and still asks for PUBLISH to be typed.

A pair is only made when a shared SKU or the title identifies the same card - a
wrong pair would accuse a card that is fine - and an unpaired card is never
called wrong, only "on one side"."""

DOCS["editfb"] = """\
Facebook's place in the Edit stock section: the same comparison as the shop's,
run against your Facebook selling page instead of CanadianShopper, and the list
of what needs attention between it and your website.

Facebook publishes no list this app can write to, so nothing is ever changed
there from this panel - a finished page offers no write button at all rather
than one that would fail. What the panel does is be exact about the work: the
rows that need changing are copied onto the clipboard as a worklist, one card
per line with both counts and the site's own state, ready to paste beside the
site's own editor. A card can be opened on your website, where the app *can*
write its count, and a card that is not really a disagreement can be ignored so
it stops being compared again.

Reading needs a signed-in session, pasted once into fb-cookie.txt: the whole
Cookie header at once, on one line or several. If Facebook refuses the request
- it answers HTTP 400 to anything it thinks is not a browser - the app looks
for the page saved from a signed-in browser, newest first, in its own folder
and in Downloads, and reads that instead, saying which file it used. Facebook
renders its first batch and loads the rest as you scroll, so a page saved after
scrolling covers more than a request can; when it does, that page is the one
compared.""" 

DOCS["csedit"] = """\
Find one CanadianShopper listing and change it here, without opening the vendor
dashboard. Type the card's name the way you remember it - the search weighs
words the way the order panel does, so "tkaczuk 25" finds
"1973-74 O-Pee-Chee Walt Tkaczuk #25 EX-MT", and a SKU or a listing id typed
exactly is a hit on its own. Leave the box empty instead and pick a state to
work through: everything archived, everything on sale, every draft.

Every row is numbered, and reads card, state, stock, price and SKU. Select one
and **Edit the selected listing...** opens all of its details in one form -
title, price, quantity in stock and state, each filled with what it is now - so
repricing a card and archiving it is a single visit. The two state buttons,
**Put on sale** and **Archive**, do only the state, which is the quick way
through a restock - and the list is multi-select, so Ctrl-clicking (or
Shift-clicking) several rows moves every one of them behind one confirmation
that names each listing, in one plan and one run of the plugin. A listing
already in that state is left out and counted rather than sent again, and a row
that cannot be addressed stops the whole change instead of half-doing it.

The listing's photos are in that form too. A gallery is rows of its own
(``productImage``) keyed by the listing's id, not a field on the record, so the
form reads them from the site and lists every one with its position and its
full address - the main photo above is only one of them - and **Add a photo to
the gallery...** and **Remove a photo from the gallery...** change them from
there.

**Replace this listing's pictures...** is the third way in, and the one for
pictures that are not on the site, in the batch or in a paste box at all. It is
the way a scanned replacement arrives: the front sheet and the back sheet are
chosen once, each is cut into the same nine slots the batch tools use (or, if
the file is one card photographed on its own, it is the single picture on it -
the window says which reading it used, and one button changes it), and every
slot is *shown* as a picture and clicked. The back in the slot of the clicked
front is offered first, because the two scans are usually one sitting. Both
pictures are then padded onto a white square - the same padding
``SquareImages.bat`` does - and shown side by side in one window with one
button before anything is written. Then the plugin hosts them in one run and
puts the front at position 1 and the back at 2. A back replaced on its own is
sent with the front the listing shows now, unchanged: the old back is replaced
rather than doubled, and it does not have to be removed first. The two files
are remembered for the next card, so a sheet of nine is nine clicks, not nine
file pickers.

If the listing's own gallery holds a photo whose name does not say whether it
is the front or the back, the plugin asks which one it is - and here too the
answer is a picture: every row is drawn with its name underneath, and the one
that is the old back is clicked. The question is only asked when the photos
really have to be looked at, because when the read taken on the way in already
shows the gallery holds nothing but the front, the new back is simply added
beside it.

Every change is named field by field before it is sent - "Stock: 2 -> 5",
"State: archived -> on sale" - and only the fields that changed are sent (with
the title, which is how the plugin finds the listing), so an edit can never put
back a value that was changed in the dashboard while this panel was open. It
writes on CanadianShopper only: your website's title, price and stock are not
touched, and nothing is deleted - an archived listing is put away, and the
other button brings it back.

The listing's own page opens for the details this panel does not edit - its
description and photos. Plugin 1.0.29 sends an absolute address for every
listing the vendor data has one for, and any spelling of that address (url,
link, permalink, href, productUrl) is understood; when a listing really has
none, your store opens instead and the card and its listing id go on the
clipboard, so there is something to search for rather than a dead end.

Reading the catalogue needs the plugin's stock reader (1.0.25 or newer reports
the listings that are not on sale too), and editing needs plugin 1.0.28 or
newer (marketplace.listing_update). Without it, the panel says so and changes
nothing rather than pretending.

The list on screen says which plugin read it, and how much of it can be
edited: "12 listings read; 12 with a product id, so 12 can be edited here" -
because a listing the vendor gives no product id for can be found and read
but not written, and it is better to know that before choosing one.

A row without a product id among rows that have one gets a re-read: the panel
reads the catalogue again, re-plans the same change from the fresh row, and
asks once more before writing it. A reading in which **no** listing carries a
product id is a different thing and is said differently - that is the reader
not reporting them, not a shop full of cards to fix by hand - so the panel
says so once, does not offer a second pointless read, and opens the listing's
own page for the change to be made there."""

DOCS["square"] = """\
Square up a photo (or a whole folder) by padding it onto a white
square - for the occasional card you upload by hand through the
dashboard instead of through a batch. The square copy is written next
to the original; the original is never touched. No cookie needed."""

DOCS["quote"] = """\
Price a batch of cards for a customer without creating an order yet.

Search your stock for a player, a year or a set - \"Batman\" - and
**Add all the matches** puts one of each card on the quote in a single
press. Only cards the shop says are **in stock** are listed, because a quote
is an offer to sell; the line above the list says how many were left out
because they are out of stock. **Sort the matches** puts the list in name
order, cheapest first, dearest first, or newest first - it only re-orders
what is already on screen and reads nothing from the shop. A single card can
be added on its own, and a card that is not in your stock can be typed in
with its own price; nothing here guesses which card was meant.

The quote is a file. It carries a number (Q-2026-0001), the customer's name,
address, email and phone, a discount as a percentage or a flat amount, and
the notes printed under the total. It adds up the cards' prices from the
website, shows how many cards and how many items, and prints as a PDF on A4
with your logo, your colour and a signature line - or arrives on the
clipboard as text for an email.

Quotes are saved in the quotes folder, one file each, and can be opened
again, edited, re-priced or printed. **Re-price from the website** reads
today's prices and shows every one that moved before changing anything,
because a quote is a promise to a customer.

**Turn into an order** creates a pending order on the website from the quote
- nothing is charged and no email is sent - and then reads the total back:
if a price moved since the quote was written, the difference is named
instead of being hidden. Without WooCommerce keys in woo-keys.txt the quote
still saves and prints; only reading the stock and creating the order need
them, and the report says so.

When the customer says yes, **Turn into an order...** makes the order; the
sheet that gets packed against - the same paper with a picture of every card
on it - is printed from **Print an order**, at the end of the After a sale
section, where it can also find an order by the customer's name or a card's
name.

Nothing here changes a price, a listing or a stock count on any site. A
quote is a document; only the last button writes, and only when confirmed."""

DOCS["ordertext"] = """\
A customer texts you a list of cards. Paste it here and Alex Collect
creates the order on your website, with each line matched to a real
product.

One card per line, in either order - "1970-71 O-Pee-Chee Paul Henderson
#217" or "#217 Paul Henderson 1970-71 O-Pee-Chee". Numbering ("1."),
bullets, quotes, bracketed notes and a trailing price are ignored. A
line that starts with a card number is a card, not a comment; a line
that starts with a hash and a space ("# a note") is a comment.

A line repeated word for word becomes one row of quantity 2. The same
card listed at two different grades stays two rows, because those are
two different cards.

You are asked whether to start a new order or add to an existing one
(enter its order number). A line Alex Collect is not sure about opens a
search where you pick the card - nothing is guessed. Leave the discount
box empty for full price, or type a percentage to put one discount line
on the order.

The order is created as PENDING: nothing is charged and no email is
sent. Open it in the dashboard to check it and take payment.

Without website API keys the order list opens instead, and the pasted
list is copied to the clipboard so you can paste it there.

**Print an order**, the last button of the After a sale section, prints any
order once it exists: find it by its number, the customer's name, or a card's
name.
"""

DOCS["orderedit"] = """\
Load the order by number or ID (for example #1042). Check the name, billing
email, payment state and total. You need your store's HTTPS address and
Read/Write WooCommerce keys in woo-keys.txt. No marketplace plugin is needed.

**Pickup to shipping** replaces pickup with a delivery service. Confirm the
address with the buyer first: a pickup location is not a shipping address.
**Change shipping rate** takes the NEW rate before tax, not the difference.
Use 0 for free shipping. **Product discount** takes an amount or a percentage
off one line's current total, not off each copy or the product in your stock.

**Preview changes** shows what will be saved. An unpaid order is updated
in place. Its link is for the full new total. If the sale is already paid,
only the extra shipping goes on a separate pending order. Its link collects
only that charge and applicable tax. A private note on the original points
to that order: check its payment and delivery address before shipping. The
original paid invoice still records the checkout method. For a reduction on
a paid sale, make the refund in WooCommerce, then press **Check refund**.

Saving never sends the email. Review the final total and message, then use
ONE method: send it as a WooCommerce customer note (your store controls the
subject and delivery), open an editable draft in your mail app, or copy it.
To resend without editing, load the unpaid order, including the separate
shipping order if there is one, and choose **Email current order**. Treat
customer links as private; only share them with the buyer. For testing, open
payment links while logged out or in a private browser window: a shop admin or
another customer account may not be allowed to pay a guest order."""

DOCS["ordersheet"] = """\
Print any order on the quote's own paper - your logo, your colour and a
picture of every card - by finding it first.

One search box takes all three ways an order is remembered: the number on
the dashboard (1042 or #1042), the customer's name, or the name of a card
that was in it. Press **Find the orders** - or just Return - and every match
is listed with the reason it is there: the number matched, the shop's own
search answered, a card's name matched, or it is a quote saved in your
quotes folder.

The website is asked when the WooCommerce keys are saved: its order search
covers numbers and customer names, and a card's name is looked up among your
products first, then each match is asked which orders hold it. The quotes
folder is read either way, because a quote carries the customer's name and
the name of every card on it - and it can be printed from its own record when
the shop will not answer or the keys are missing, with a note saying so.

Click a row and press **Save the order as a PDF...** (or double-click it).
The sheet carries the order's own number, its state and the day it was paid,
the customer's name and address, every card with its picture, the totals and
the notes - and it is saved beside the quotes in the orders folder, then
opened. The pictures are downloaded once and kept, so printing the same order
again reads nothing at all; a card whose picture cannot be fetched is printed
as a "no photo" box and counted in the report rather than stopping the sheet.

If the order already has a tracking number, a TRACKING box under the notes adds
a clickable link for each tracking number - such as "Track Canada Post shipment
#..." - opening your tracking plugin's own link when it saved one, otherwise the
carrier's own tracking page (and a carrier-neutral tracking page when the order
does not name the carrier). An order with no tracking number gets no tracking
box and no link, and printing still changes nothing on the website.

Nothing here changes an order, a price or a stock count. Without keys the
order list on the website can be opened from the same row.
"""

DOCS["newphotos"] = """\
New pictures for one card - a rescan, a condition change, a cracked slab - or
for every card on an order that still needs them, nine at a time.

The panel is three steps, in the order the work happens:

1. The cards. Type an order's number and press "Build the queue from this
   order..." to get the cards that sold but can still be bought, nine at a
   time, rearranged with Move up and Move down when the scans come off the
   sheet in another order. "Mark these photographed" remembers them, so the
   next sitting starts at the tenth card. For one card on its own, skip to
   step 3 and type its name or SKU.
2. The photographs. "Add sheets..." loads the scan sheets - the front one and
   the back one, in any order, more than one at a time. Each is split into its
   nine positions, the empty (black) slots are ignored, and the pictures stay
   loaded for the whole sitting: the sheet is shown on the panel, not just
   counted, so what is loaded can be seen at a glance. "Assign photos to
   cards..." lines a whole sheet up with cards and replaces them in a batch.
3. Replace. Type the card's name or SKU and press "Find the card...". With the
   website keys saved the product is found and its edit page opens; without
   them the filtered product list opens and the app offers to set the keys up,
   which makes this one click next time.

Then one window decides everything. It shows the product's own photos beside
the two pictures that were chosen, names the three places with what each will
do, and has one button:

* Your website - the front becomes the main photo and the back follows it.
  That needs the WordPress username and Application Password as lines 4-5 of
  woo-keys.txt; without them the pictures are saved in replacements/ and you
  upload them yourself. The old front and back come off the product (the files
  stay in your media library) unless "keep those photos" is ticked, and every
  other gallery photo is left alone. The new files are also filed under the
  product in the media library, so they stop reading as Unattached.
* CanadianShopper - the same press replaces that one listing's photos, with no
  staged CSV. Plugin 1.0.16 or newer replaces the back as well; 1.0.15 is sent
  the front alone and the window says so, because its back would be added
  beside the old one. A listing's main photo is kept apart from its gallery, so
  when the old back cannot be identified from its filename the panel asks
  rather than guessing - by showing every photo the gallery holds, each as the
  picture itself with the shop's name for it underneath, so the row to replace
  is clicked rather than read about. When the read taken on the way in already
  proves there is no old back (a gallery holding nothing but the front), it
  does not ask at all: the new back is added beside it.
* Facebook - by hand, always: its selling page opens with the two pictures in
  the replacements folder beside it, ready to drag on. Nothing is uploaded
  there and nothing is submitted anywhere.

The result window then shows the two pictures again with one line per place,
so "did it work" is a picture and a sentence rather than a console to read.
Where a screen cannot draw a picture at all, the panel asks the same questions
in plain text and does exactly the same work.

The CanadianShopper store, eBay active listings and Facebook selling pages
open in the same pass, and the replacements folder opens with them. Whole-batch
wiring stays a separate action in its own panel."""

DOCS["markets"] = """\
Redo ONE marketplace without repeating the AI, split, or image steps.
Each button rebuilds only its own output and leaves every other file
alone - the renamed images are never moved or renamed again.

* WooCommerce CSV - rebuilds woocommerce_import_<time>.csv from the AI
  reply already saved on your PC.
* CanadianShopper CSV - rebuilds the CanadianShopper import CSV; when the
  plugin is installed it also stages the square front and back photos.
* Facebook feed + xlsx - asks the publish question again, refreshes the
  live feed, and writes the Marketplace delta xlsx. No CSV or image work.
* eBay Quick List - rebuilds the Quick List page for the same cards.

The panel checks for the AI text (the newest _card_input.txt the app
wrote beside card_pipeline.py). Use "Choose a different AI text..." to
point at another reply; if none is found the button asks for the file
before it starts. Only the marketplace you choose is rewritten, so a
mistyped answer at one step no longer means re-running the whole batch."""

DOCS_CORE = {
    "cookie": """\
Set your store URL, marketplace page links, AI page URL, store name, batch
folder, and scanner folder here. The scanner folder is where replacement
photos land. WooCommerce credentials stay in the
private woo-keys.txt file. CanadianShopper connection controls appear when its
optional plugin is installed.""",
    "pipeline": """\
Use this for a new batch of cards. Alex Collect remembers and opens your AI
chat page URL. Choose the matching prompt, upload the FRONT and optional
BACK scans, and paste the prompt manually. When you copy the full AI reply, the app detects
it and asks whether to split and build or split only. Alex Collect matches
descriptions to images and prepares import files and the Facebook feed in your
batch folder. Review them and import manually; nothing is published
automatically. Without the plugin, photo staging and back-photo wiring remain
manual.""",
    "importpanel": """\
Now the actual import happens on the website - the one step that always
runs behind your login in the browser (with or without the add-on):

  1. Open CanadianShopper (button below) and log in.
  2. Vendor dashboard -> Products -> upload / import the CSV.
     (A listing made from the stock panel writes the same file and can
     import it as drafts itself, when the plugin supports it.)
  3. Use the newest file from the cs-ready folder or your batch folder.
  4. Keep each file under 500 rows (that is what Combine ensures).
  5. When the import shows the products, publish them.

Photo staging and the back-photo wiring are the CanadianShopper
add-on's job - without it, square photos by hand with SquareImages.""",
    "sold": """\
A card sold. Choose where it sold; the checklist covers every other place the
card is advertised. Your cards can exist as several copies, so enter the
quantity sold—or mark the last copy—to get the right follow-up. For one typed
card, remaining seller pages open in Edge; the CanadianShopper store-search,
eBay and Facebook searches are manual (the title is copied for pasting).
Without the CanadianShopper plugin, its stock update stays a manual checklist task.""",
}

DOCS["logs"] = """\
Everything the GUI and the tools print is kept so a crash is never a
mystery: gui-log.txt (this window's runs), sold-cards-report.csv
(every stock change: before/after, order numbers), and the
image-sync reports from the staging/wiring runs."""


def elapsed_text(seconds):
    """How long a run has been going, short enough for a status line."""
    seconds = int(max(0.0, float(seconds or 0)))
    if seconds < 60:
        return "%d s" % seconds
    minutes, rest = divmod(seconds, 60)
    if minutes < 60:
        return ("%d min %d s" % (minutes, rest)) if rest else "%d min" % minutes
    hours, minutes = divmod(minutes, 60)
    return ("%d h %d min" % (hours, minutes)) if minutes else "%d h" % hours


def console_lines_for(screen_height):
    """How many lines of output the window can spare.

    The console is a fixed number of lines of text, so on a small screen it
    used to take half the window and leave the page above it with almost
    nothing. It keeps its size on a big screen and gives room back on a small
    one - the console scrolls, the page needs the space.
    """
    return 8 if screen_height < 800 else (12 if screen_height < 1000 else 16)


def theme_background(widget):
    """The window colour the current ttk theme paints, so nothing is white."""
    try:
        style = ttk.Style(widget)
        for name in ("TFrame", "Frame", "TLabel"):
            colour = style.lookup(name, "background")
            if colour:
                return colour
    except Exception:
        pass
    for colour in (lambda: widget.winfo_toplevel().cget("background"),
                   lambda: widget.cget("background")):
        try:
            found = colour()
            if found and str(found).lower() not in ("white", "#ffffff"):
                return found
        except Exception:
            continue
    return "#f0f0f0"


class ScrollFrame(ttk.Frame):
    """A vertically scrollable container: tall content scrolls, the console
    below never gets squeezed out of view."""

    #  How often the page is asked whether it has grown. Tk fires Configure
    #  when a widget's *actual* size changes and says nothing at all when only
    #  its content does, which is exactly the case here.
    WATCH_MS = 400

    def __init__(self, parent):
        super().__init__(parent)
        #  A Tk canvas is white unless told otherwise, and this one fills the
        #  whole page area - so every panel that was shorter than the window
        #  left a white band under it, and the area looked empty rather than
        #  like the end of the page. Matching the theme's own background makes
        #  the page end where its content ends.
        self.canvas = tk.Canvas(self, highlightthickness=0, bd=0,
                                background=theme_background(self))
        self.vsb = ttk.Scrollbar(self, orient="vertical",
                                 command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas, padding=(2, 2))
        self._last_size = (0, 0)
        self._last_view = None
        self._natural = -1
        self._watch_job = None
        self.inner.bind("<Configure>", self._resize)
        self.canvas.create_window((0, 0), window=self.inner, anchor="nw",
                                  tags="inner")
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self.canvas.pack(fill="both", expand=True, side="left")
        self.vsb.pack(fill="y", side="right")
        #  The page is stretched to at least the height of the window, not
        #  only to its own content. Without that a page shorter than the
        #  window left a dead band above the console, and a panel that itself
        #  expands - the settings form did - only claimed the height its
        #  widgets asked for, leaving most of the window unused.
        self.canvas.bind("<Configure>", self._resize)
        self.bind("<Map>", self._on_map)
        self.bind("<Enter>", lambda e: self._wheel(True))
        self.bind("<Leave>", lambda e: self._wheel(False))
        #  The page is built after this frame is, so the measurement taken
        #  while the window is still being mapped is taken before there is
        #  anything on it. Measure again once Tk's idle work is done - and
        #  keep watching, because a page can grow later too.
        try:
            self.after_idle(self._resize)
        except Exception:
            pass
        self._watch()

    # ---------------------------------------------------------------- drawing
    def _on_scroll(self, first, last):
        """Tk's own view report, passed straight on to the scroll bar.

        Keeping the bar named and fed here means the two can never be left
        disagreeing - a bar whose thumb was never set looks like no bar at
        all, which is what a freshly opened window used to show.
        """
        try:
            self.vsb.set(first, last)
        except Exception:
            pass

    def _on_map(self, _event=None):
        """Measure once the page is actually on screen, not while it maps."""
        try:
            self.after_idle(self._resize)
        except Exception:
            pass

    def _resize(self, _event=None):
        """Stretch the page to fill the window, then say how tall it is."""
        try:
            width = int(self.canvas.winfo_width() or 0)
            height = int(self.canvas.winfo_height() or 0)
            natural = int(self.inner.winfo_reqheight() or 0)
        except Exception:
            return
        if width <= 1 or height <= 1:
            #  A window that has not been given its size yet measures as one
            #  pixel; sizing the page to that would make every later
            #  measurement wrong in the same direction.
            return
        self._natural = natural
        content = max(natural, height)
        if (width, content) != self._last_size:
            self._last_size = (width, content)
            try:
                self.canvas.itemconfigure("inner", width=width,
                                          height=content)
            except Exception:
                pass
        #  The region is stated in numbers rather than read back from the
        #  canvas: bbox("all") only knows about work Tk has already done, and
        #  this is the moment it may not have done it yet.
        try:
            self.canvas.configure(scrollregion=(0, 0, width, content))
        except Exception:
            pass
        self._show_thumb(content, height)

    def _show_thumb(self, content, view):
        """Point the scroll bar at the part of the page that is on screen."""
        if not content:
            return
        try:
            top = max(0.0, float(self.canvas.canvasy(0)))
        except Exception:
            top = 0.0
        first = min(1.0, max(0.0, top / content))
        last = min(1.0, max(first, (top + max(view, 0)) / content))
        if (first, last) != self._last_view:
            self._last_view = (first, last)
            try:
                self.vsb.set(first, last)
            except Exception:
                pass

    def _watch(self):
        """Measure again whenever the page's own content changes size.

        Tk fires Configure when a widget's actual size changes. This frame
        pins the page to the height of the window, so a page that grows - a
        panel built a moment after the page, photos that arrive later - never
        makes the frame any bigger, and nothing is fired. The scroll bar then
        sat at (0.0, 1.0) with no thumb in it until the window itself was
        resized, which is the missing scroll bar that opening the window
        non-maximised used to show. Asking the page how tall it wants to be
        costs one question every few hundred milliseconds and closes that.
        """
        self._watch_job = None
        try:
            if not self.winfo_exists():
                return
            natural = int(self.inner.winfo_reqheight() or 0)
        except Exception:
            return
        if natural != self._natural:
            self._resize()
        try:
            self._watch_job = self.after(self.WATCH_MS, self._watch)
        except Exception:
            self._watch_job = None

    def destroy(self):
        """Stop watching before the widgets being watched are gone."""
        job = self._watch_job
        self._watch_job = None
        if job:
            try:
                self.after_cancel(job)
            except Exception:
                pass
        super().destroy()

    def _wheel(self, on):
        def scroll(e):
            try:
                w = self.winfo_containing(e.x_root, e.y_root)
                while w is not None:
                    if w is self.canvas:
                        break
                    if isinstance(w, (tk.Text, tk.Listbox, tk.Canvas)):
                        return      # let nested text/list/canvas widgets scroll
                    w = w.master
            except Exception:
                pass
            self.canvas.yview_scroll(-1 * (getattr(e, "delta", 120) // 120
                                           or 1), "units")

        def scroll_lin(e):
            self.canvas.yview_scroll(-1 if e.num == 4 else 1, "units")
        try:
            if on:
                self.canvas.bind_all("<Mousewheel>", scroll)
                self.canvas.bind_all("<Button-4>", scroll_lin)
                self.canvas.bind_all("<Button-5>", scroll_lin)
            else:
                for seq in ("<Mousewheel>", "<Button-4>", "<Button-5>"):
                    self.canvas.unbind_all(seq)
        except tk.TclError:
            pass


class ToolTip:
    """Small, delayed Tk tooltip that does not steal focus or block input."""

    def __init__(self, widget, text, delay=500):
        self.widget = widget
        self.text = str(text or "").strip()
        self.delay = delay
        self.job = None
        self.window = None
        if self.text:
            widget.bind("<Enter>", self._schedule, add="+")
            widget.bind("<Leave>", self.hide, add="+")
            widget.bind("<ButtonPress>", self.hide, add="+")
            widget.bind("<Destroy>", self._destroyed, add="+")

    def _schedule(self, _event=None):
        self._cancel_job()
        self.job = self.widget.after(self.delay, self.show)

    def _cancel_job(self):
        if self.job is not None:
            try:
                self.widget.after_cancel(self.job)
            except tk.TclError:
                pass
            self.job = None

    def show(self):
        self.job = None
        if self.window is not None or not self.widget.winfo_exists():
            return
        try:
            x = self.widget.winfo_rootx() + 12
            y = self.widget.winfo_rooty() + self.widget.winfo_height() + 4
            self.window = tk.Toplevel(self.widget)
            self.window.wm_overrideredirect(True)
            self.window.wm_geometry("+%d+%d" % (x, y))
            ttk.Label(self.window, text=self.text, justify="left",
                      wraplength=300, padding=(7, 4),
                      relief="solid").pack()
        except tk.TclError:
            self.window = None

    def hide(self, _event=None):
        self._cancel_job()
        if self.window is not None:
            try:
                self.window.destroy()
            except tk.TclError:
                pass
            self.window = None

    def _destroyed(self, _event=None):
        self.hide()


def add_tooltip(widget, text):
    # Keep an explicit reference for clarity and for alternative Tk bindings.
    widget._alex_tooltip = ToolTip(widget, text)
    return widget


#  What every button does, in one place. The task page has had hover notes
#  since it was written; everywhere else the explanation lived only in the
#  panel's help text, so a button had to be pressed to find out what it did.
#  Keys are the button's text; a formatted one ("Put one back on sale...")
#  matches on its prefix, so a variant does not need its own entry.
TOOLTIPS = {
    # -- moving around ----------------------------------------------------
    "<- All tasks": "Go back to the list of task groups",
    "<- Back": "Go back to the previous wizard step",
    "Next step ->": "Save this step and continue the wizard",
    "Skip the wizard (task menu)": "Close the wizard and go straight to the task menu",
    "Finish": "Save the startup choice and open the task menu",
    "What this panel does": "Show what this panel is for, without leaving it",
    "Hide this help": "Fold the explanation away again",
    # -- connecting and settings -----------------------------------------
    "Test connection": "Check the saved store address and keys answer, without changing anything",
    "Save cookie": "Save the pasted cookie so the CanadianShopper tools can sign in",
    "Save user settings": "Save every field on this panel to gui-settings.json",
    "Save & open AI page": "Save the AI address and open it in your browser",
    "Open WooCommerce API keys": "Open woo-keys.txt so the store keys can be edited; the file persists across updates",
    "Open WordPress media upload": "Open the WordPress media library to upload by hand",
    "Pick a folder...": "Choose a folder and save it in the settings",
    "Browse...": "Choose a file or folder and save its path",
    "Use this browser": "Use the selected browser for every page Alex Collect opens",
    # -- selling to a customer -------------------------------------------
    "Build the order": "Match the pasted list to products and preview the order before writing it",
    "Load order": "Read the WooCommerce order by its number or ID; this does not change it",
    "Open in WooCommerce": "Open the loaded order in your store's dashboard, not the customer payment page",
    "Use billing address": "Copy the billing name and address into the delivery fields for you to check",
    "Preview changes...": "Review the change, total and payment plan before anything is written",
    "Check refund": "Read the order again to verify the refund you made in WooCommerce; never issues one",
    "Email current order": "Prepare a message for this order without changing it or creating another charge",
    "Send via WooCommerce...": "Confirm a customer note that asks WooCommerce to email the displayed body to the billing address",
    "Open email draft": "Open the addressed message in your default email app for you to edit and send",
    "Copy email": "Copy the recipient, subject and message including the private customer links",
    "Copy customer link": "Copy the private payment link, or the order link when no payment is due",
    # -- quoting ----------------------------------------------------------
    "Search the stock": "Search your website for the card and list every match, ready to add",
    "Add all the matches": "Put one of each card in the search results on the quote, skipping any already there",
    "Add the selected card": "Put the one card selected in the search results on the quote",
    "Type a card in by hand": "Add a card that is not in your stock, with its own price - works without keys",
    "Remove the selected row": "Take the selected card off this quote; nothing on the website changes",
    "Change the quantity...": "Set how many of the selected card the customer is asking about",
    "Change a price...": "Give the selected card a different price on this quote only",
    "Re-price from the website...": "Read today's prices and show every one that moved before changing anything",
    "Save the quote": "Write the quote to the quotes folder as a file that can be opened next week",
    "Print the PDF...": "Draw the quote as a PDF with the logo and colour, save it, and open it",
    "Turn into an order...": "Create a pending order on the website from this quote, after showing every card and the total",
    "Copy it as text": "Put the whole quote on the clipboard, to paste into an email or a message",
    "Save the order as a PDF...": "Print an order as a PDF on the quote's own paper - same logo and colour - with a picture of every card; the order is read from the website, so its number, state and paid date are current, and nothing is changed",
    "Open the quotes folder": "Open the folder every quote and its PDF is saved in",
    "Open this quote": "Load the quote selected in the list so it can be edited or printed",
    "Start a new quote": "Begin a fresh quote with the next number, keeping the logo, colour and business name",
    "Pick a colour...": "Choose the colour the quote is printed in",
    "No logo": "Print the quote without a logo",
    "Create the order": "Write the previewed order to the store as pending; nothing is charged",
    "Open the order list": "Open the WooCommerce order screen in your browser - to paste a card list by hand, or to find an order yourself; nothing is changed",
    "Find the orders": "Look for the order on the website and in the saved quotes - by its number, a customer's name, or a card's name - and list every match; nothing is changed",
    "Search": "Search the store for the typed card and list the matches",
    # -- a sale -----------------------------------------------------------
    "A card sold": "Open the sold panel: type what sold and tick off the other marketplaces",
    "Add to the checklist (and fix CS if ticked)": "Record the sale and add the other listings to the tick-off checklist",
    "CanadianShopper only: preview the stock change": "Show what the CanadianShopper plugin would change, without writing anything",
    "What is outstanding? (--status)": "List the cards still waiting to be ticked off",
    "Open the checklist viewer (tick things off)": "Open the checklist window and tick off what has been done",
    "Open the checklist (sold-cards-checklist.csv)": "Open the checklist file itself in your spreadsheet",
    "Open the stock report (sold-cards-report.csv)": "Open the report of sales that were applied",
    "Put one back on sale (--reactivate is in SoldCards.bat)": "Take a card off the checklist and put it back on sale",
    # -- a new batch ------------------------------------------------------
    "Run the card pipeline": "Open the pipeline dialog: choose the scans and run split then listing",
    "Split the scans and build the CSV": "Split the scans and run the listing step with the AI answer on the clipboard",
    "Continue": "Start the batch with the choice selected above; nothing has been written to your website yet",
    "Split the scans only": "Split the scans into card images and stop, so the AI steps can be done on their own",
    "Combine CSVs": "Join the marketplace CSVs into one import batch",
    "Combine now": "Join the CSVs now, after the preview",
    "Stage the photos": "Square, host and wire the batch photos through the plugin",
    "Stage the photos (square + host + rewrite CSVs)": "Square the photos, host them and rewrite the CSVs with their URLs",
    "Preview the staging (no upload)": "Ask the plugin what it would do with this batch - which front it finds for each row, which is already staged and which would fail - without uploading anything; no CSV is changed",
    "Import / publish drafts": "Import the batch and preview or publish the vendor drafts",
    "Preview drafts": "Show what would be published; nothing is changed",
    "Publish ready drafts": "Publish the ready drafts after typing PUBLISH to confirm",
    "Wire the photos": "Set the batch photos on their listings without rebuilding anything",
    "Wire for real": "Apply the wiring instead of only reporting what it would do",
    "Re-point photos": "Point the listings at photos that are already hosted, from the cache",
    "Preview cached changes": "Show what the re-point would change, using cached URLs only",
    "Preview (--dry-run)": "Report what the combine would write, without creating the CSV",
    "Apply the previewed change": "Write exactly what the preview listed",
    "Clear": "Empty this list; the files on disk are left alone",
    "Type the cards...": "Open the editor for typing what sold, one card per line",
    "Add these": "Add only the orders shown above to the checklist - the rest of the website is left alone",
    "Compare stock": "Read both catalogues and list only the cards whose counts disagree; nothing is changed",
    "Sort by:": "Re-read the list below in this order; nothing is compared or written again",
    "Compare this card": "Open the stock panel pointed at the one card this sale is about",
    "Compare the whole catalogue instead": "Drop the one-card filter and compare everything",
    "Find a product and set its stock...": "Search your website's products by the card's name, its SKU or its product id, see the count the shop holds, and change it - one product at a time, and the count that comes back from the website is the one reported",
    "Set this count on the website": "Change this one product's stock count, then read it back from the website and report the number it kept; nothing else on the product is touched",
    "Find": "Filter the products already read - the card's name, a SKU, or a product id; nothing is sent to the website by searching",
    "Check the website's SKUs": "Read every product on the website and name the ones whose SKU does not say which printing the title is - the products that keep a card of the same name from being created; a bar says which page it is reading and which product it is fixing; nothing is changed until the fixes are shown and agreed to",
    "Find products with no brand": "Read every product on the website and name the ones with nothing in the shop's Brands list, with the brand each one's own title names; a brand the shop does not have yet is created there, and nothing is written until the list is shown and agreed to",
    "Find products with no keyword": "Read every product on the website and name the ones with no Rank Math focus keyword, with the search phrase each one's own title states - the year, the maker and the player, never the whole title; nothing is written until the list is shown and agreed to, and a keyword a product already has is never replaced",
    "Find products with no category": "Read every product on the website and name the ones in no category of their own, with the category the sport in their own words picks - the same rule the batch uses; a category the shop does not have is created under the same parent, and nothing is written until the list is shown and agreed to",
    "Find products with no SKU": "Read every product on the website and name the ones with no SKU, with the SKU the batch would give them from the card's own title - and for a title that says too little for that, an SKU made up from what it does say plus random digits, which is shown before anything is written; a SKU another product already holds is left out of the list, and nothing is written until it is shown and agreed to",
    "Find products with no tags": "Read every product on the website and name the ones with no tags at all, with the words their own title already states - the year, the maker, the player and the number; nothing is written until the list is shown and agreed to, and a tag anybody typed is never replaced",
    "Compare the last read instead (no new read)": "Compare now against the CanadianShopper list already on disk from an earlier read - it is named with its age wherever its counts appear, so nothing is mistaken for a fresh count, and no read is started",
    "Save the limit": "Remember this number in User Settings, where the same value is used by Fill your eBay store every time it chooses",
    "Open the last list": "Open the page written by the last selection (or the newest one on disk); nothing is read again",
    "Skip the selected card...": "Mark the selected card to skip: it comes off this page now and out of every eBay Quick List after it - here and in the batch - because this card is never going to be listed; nothing on any site is changed, and Skipped cards... puts it back",
    "Skipped cards...": "The cards marked to skip, with the SKU each is known by and when it was marked - a card put back here is offered again by the next selection",
    "Put the selected card back": "Stop skipping the selected card: the next selection offers it again; nothing on any site is changed",
    "Save a read diagnosis...": "Write one small text file for a plugin report: the read's own output, the progress phases it reported, one listing row and the detail response its lookup would have read - sanitised, with no cookie, token or password in it",
    "Find and edit a CanadianShopper listing...": "Open the listing panel on this same section's job: search CanadianShopper by card name, SKU or id, and change one listing there - title, price, stock, state, and the fields a saved proof has settled",
    "Archive listings already at 0...": "Sweep CanadianShopper for listings sitting at quantity 0 and archive them one at a time, without deleting anything",
    "Open the %s cookie file": "Open the private file this marketplace's session cookie goes in - the whole Cookie header can be pasted at once, on one line or several, and the file never leaves this computer",
    "Read the saved %s page": "Read the newest page saved from a browser signed in to this marketplace - found in the app's folder and in Downloads, recognised by what is in it - and compare that, for when the site refuses the app's own request",
    "Copy what needs changing": "Put the rows on the clipboard as a worklist - one card per line with both counts and the site's own state - for pasting into that site's own editor, because nothing is written there from here",
    "Write the proof": "Write one field on the selected CanadianShopper listing, read the record back, and put the old value back - a real change for the seconds it takes, and the only way to prove the site honours that field; one field, one listing, and nothing on your website",
    "Prove every field...": "Prove every field this app can write on the selected listing in one job: each field is written, read back and put back before the next is touched, an already-settled field is skipped, and a field that does not settle is reported with what to do about it; one confirmed click, and nothing unattended",
    "Add a photo to the gallery...": "Put one photo you choose into the selected listing's gallery - the second picture a card listing should have. The gallery is its own collection of rows (productImage), keyed by the listing's record id, not a field on that record, so the photo is added as a row of its own and the gallery is read back: if the site does not show it, nothing changed and the answer says so. The photo stays, because a gallery photo is what you asked for - the proof is the one that adds a row and removes that same row again",
    "Use this picture": "Host the squared picture on CanadianShopper and put it in the photo's place - the front as the main photo, the back as the second one, with the old back replaced rather than doubled",
    "Use these pictures": "Host both squared pictures on CanadianShopper in one run: the front becomes position 1 and the back position 2, the back is replaced rather than doubled, and nothing else on the listing is touched",
    "Replace this listing's pictures...": "Choose where the replacement pictures are, then pick them by looking at them. The file you choose can be a scan of nine cards - cut into the same nine slots the batch tools use - or one card photographed on its own; either way every picture is shown and clicked rather than typed. Click the card's new front and its new back, see both padded onto a white square in one window with one button, and the CanadianShopper plugin hosts them and puts them at position 1 and 2. A back on its own is sent with the front the listing shows now, unchanged, because a back is only replaced as one half of a pair; the old back is replaced, never doubled, and nothing is written until you have confirmed it",
    "Choose the front sheet or picture...": "Where the new front pictures are: a scan of nine cards, which is cut into nine pictures to click, or one card photographed on its own, which is shown as the single picture on it. Nothing is written from here",
    "Choose the back sheet or picture...": "Where the new back pictures are: the same sort of scan or single picture as the front. The back in the slot of the clicked front is offered first, because the two sheets are usually one sitting, and clicking another back replaces that offer",
    "This is one picture": "Read this file again as one card photographed on its own: the whole file is the picture to click, not nine slots cut out of it",
    "This is a sheet of nine cards": "Read this file again as a scan of nine cards: it is cut into nine pictures to click, the same slots the batch tools use - the empty ones are left out",
    "Remove a photo from the gallery...": "Take one photo off the selected listing's gallery. The gallery is read first so you choose from the photos it really holds, and the photo comes off by the id of its own row - then the gallery is read back again to show it gone. Nothing else on the listing is touched, and no proof is needed: the removal is shown by that second read.",
    "Edit the record's fields...": "Edit this listing's own record - price, title, description, stock count and main photo, each one open only when a saved proof shows the site keeps it, and only the fields you change are sent, then read back; the gallery's photos are listed below them with their own addresses, and are added or removed from there; no product id is used and your website is never touched",
    "Set the selected listing's price...": "Set the price on the selected listing's own record - one field, at the record's own id, with the new price read back afterwards; offered only for a field a proof has settled, so it works on listings that carry no product id, and your website is never touched",
    "Choose the cards:": "What decides which unlisted cards come first - dearest, newest, oldest, cheapest, or in the order typed below; the choice is remembered",
    "Only this category:": "Leave blank to choose from the whole catalogue; type part of a category's name (hockey) to choose only from products filed under it",
    "These cards first:": "Titles, SKUs or product ids separated by commas, in the order you want them listed - used by \u201cIn the order I type\u201d, and anything not found is named on the console",
    "Create an eBay card set...": "Choose in-stock website cards and prepare a manual eBay variation listing handoff - each card choice is the card number, player, grade and team, built to fit eBay's 50-character value, with a bracketed note kept only to tell two cards apart; nothing is published or synced",
    "Find the cards to list next": "Read your website's catalogue and your eBay active listings, keep the dearest cards that are not on eBay yet and fit under your limit, and open the Quick List page for them - nothing is listed or changed",
    "Active listings eBay allows:": "How many active listings your eBay account may hold (250 on a free store); the number of cards chosen is this minus what is already listed",
    "Open the eBay listing page": "Open your eBay active-listings page in the browser, where the readings come from and where a listing is made",
    "Compare stock with eBay": "Read your eBay active listings with your session cookie and list only the cards whose numbers disagree",
    "Compare stock with Facebook": "Read your Facebook selling page with your session cookie and list only the cards whose numbers disagree",
    "Set CanadianShopper to the website's prices...": "For every compared card whose price differs, set CanadianShopper's price to the website's - always shown and confirmed first, written to each listing's own record, and only for a field a proof has settled; your website is never touched",
    "Reprice the selected cards...": "Set CanadianShopper's price to the website's for just the rows selected, after a confirmation listing them",
    "Put the archived cards back on sale...": "For every card this comparison found archived on CanadianShopper with stock on your website, write that one field at each listing's own record - shown and confirmed first, read back afterwards, and nothing else about the listing is touched; a draft is published instead, and your website is never changed",
    "Put the selected cards back on sale...": "The same write for just the archived cards selected in the list, after a confirmation listing them",
    "Archive the selected cards...": "Put the selected cards away on CanadianShopper by writing that one field at each listing's own record, read back afterwards - your website is not changed, so the card stays on sale there",
    "Delete the selected cards...": "Delete the selected listings from CanadianShopper itself - the record, not a state - after typing DELETE beside the cards it will delete; each record is read, deleted and read again, so a site that only bins a listing says so, and your website is never touched",
    "Delete the selected listing...": "Delete the clicked listings from CanadianShopper itself, one record at a time, after typing DELETE beside them; nothing on your website is changed, and a site that only moves a listing to its bin is reported as that rather than as deleted",
    "Set CanadianShopper to the website's counts...": "The usual fix: for every card whose two counts differ, set CanadianShopper's count to the website's count - always shown and confirmed first, write permission only",
    "Fix the selected cards...": "Set CanadianShopper to the website's count for just the rows selected in the list, after a confirmation listing them",
    "Set the website to the selected cards' counts...": "The reverse fix: set the website's stock count to the count the other site reports, for the selected cards - always shown and confirmed first; needs WooCommerce keys with Read/Write access",
    "Open the selected cards on the website": "Open the website's own product edit page for the selected cards - for a count a plugin owns, a variable product, or anything the stock panel should not touch",
    "List the selected cards on CanadianShopper...": "Write the CanadianShopper import file for the selected website-only cards from the website product - title, price, its own photo and stock count - then offer to import it as drafts and to publish them",
    "Create website products for the selected cards...": "Create a draft product on your website for each selected CanadianShopper-only card, with its title, price and stock, and its photos cropped back off their square to the card's own shape",
    "Create website products for every CanadianShopper-only card...": "The same, for every card this comparison found on CanadianShopper and not on your website",
    "List every website-only card...": "The same file for every card that is on the website and not on CanadianShopper, then the same offer to import and publish the drafts",
    "Ignore the selected cards": "Stop comparing the selected cards: a card that is no longer sold on one site disappears from the list until it is restored; nothing on either site changes",
    "Publish the ready drafts...": "Scan CanadianShopper's drafts and activate only the ones that pass every readiness check - for cards whose listing exists but was never published; PUBLISH still has to be typed",
    "Restore ignored cards...": "Put every ignored card back into comparisons, after showing which ones they are",
    "Read the saved eBay page": "Read the newest eBay page saved from your own signed-in browser, found automatically in this folder or Downloads - the way round eBay's \"Pardon our interruption\" check, using the same reader",
    "Read the saved Facebook page": "Read the newest Facebook selling page saved from your own signed-in browser, found automatically in this folder or Downloads - the way round Facebook's HTTP 400, using the same reader",
    "Choose a saved page...": "Pick a particular saved eBay or Facebook page by hand when the newest one is not the one you mean; the page says which site it belongs to",
    # -- finding and editing one CanadianShopper listing -------------------
    "Find a listing by card name:": "The words you remember from the card - "
                                    "a name, a card number, a set or a SKU; "
                                    "the search weighs them, so it does not "
                                    "have to be the exact title",
    "Read CanadianShopper's listings": "Read every listing on CanadianShopper, with its state and stock, so it can be searched here; nothing is changed",
    "Edit the selected listing...": "Open the selected listing's own details - title, price, quantity in stock, whether it is on sale or archived, and the photos in its gallery, each with its own address - in one form filled with what they are now; only the fields you change are sent, and your website is not touched",
    "Put on sale": "Move the clicked listings from archived (or draft) back to on sale on CanadianShopper - one row, or every row you have Ctrl-clicked, named in one confirmation and sent in one run; their titles, prices and stock stay as they are",
    "Archive": "Put the clicked listings away on CanadianShopper - one row, or every row you have Ctrl-clicked, named in one confirmation and sent in one run. Nothing is deleted, everything can be put back on sale, and your website is not changed",
    "Open the selected listing on CanadianShopper": "Open the selected listing's own page on CanadianShopper for the details this panel does not edit - its description and photos; if the plugin sent no address for it, your store is opened and the card goes on the clipboard to search for; nothing is changed",
    "Save the change": "Send the fields that changed to CanadianShopper, after showing exactly what changes; the listing is not deleted and your website is not touched",
    "Open the eBay cookie file": "Open ebay-cookie.txt so the eBay session cookie can be pasted; the file stays on this computer",
    "Open the Facebook cookie file": "Open fb-cookie.txt so the Facebook session cookie can be pasted; the file stays on this computer",
    "Preview new orders": "Read the orders that came in since you last looked, and write nothing",
    "Open plugins folder": "Open the folder plugins are installed into",
    "Open the tools folder": "Open the folder holding this app's tools",
    "Dry-run (writes nothing)": "Report what would happen without writing anything",
    # -- after a sale / archives -----------------------------------------
    "Preview: what sits at 0?": "List the CanadianShopper listings already at zero stock",
    "Archive listings at 0": "Archive those listings, one at a time, without deleting them",
    "Archive them": "Archive the listed zero-stock listings",
    "Refresh list": "Read the file again and rebuild this list",
    "Refresh": "Read the plugin list again",
    # -- photos -----------------------------------------------------------
    "Replace card photos": "Open the photo panel: find the card and replace its pictures",
    "Find the card...": "Look the card up on the store and start the replacement",
    "Search the stock...": "Read every in-stock card on the website once and list the ones that answer what was typed - a misspelling, a card number, part of a name or a SKU",
    "Read the stock again": "Throw the remembered in-stock list away and read it from the website again, for cards added since the first search",
    "Replace this card's photos...": "Take the card selected in this list and choose its new front and back pictures, the same way the order's cards are done",
    "Add sheets...": "Load the scan sheets for this sitting; they stay loaded for the next card too",
    "Build the queue from this order...": "Read an order and list the cards that sold but can still be bought, nine at a time",
    "Move up": "Move the selected card up in this sitting, to match the order the scan holds them",
    "Move down": "Move the selected card down in this sitting, to match the order the scan holds them",
    "Mark these photographed": "Remember these cards as done and show the next nine; nothing on the website changes",
    "Start this order again": "Forget which of this order's cards have been photographed and offer them from the first again",
    "Assign photos to cards...": "Line a whole sheet up with cards and replace them in a batch",
    "Read these": "Read the pasted titles or cards and fill one row per image",
    "Choose a card for this row": "Search the store for the card this image belongs to",
    "Apply the ready ones": "Replace the photos for every row that is unambiguously matched",
    "Square up a photo": "Crop one photo to the card and save a square copy for manual upload",
    "Pick photo(s)...": "Choose the photos this panel works on",
    "Use this image": "Take the picture selected above as this card's image",
    "Another scan...": "Load a different scan when the image is not on these sheets",
    "Replace the photos": "Do everything listed on this window: upload the new front and back to your website, then replace this listing's photos on CanadianShopper - the ones left ticked",
    "Save the pictures": "Write the two pictures into the replacements folder and open the pages to upload them by hand, because nothing here can upload them",
    "Open the folder with the pictures": "Open the replacements folder so the same two files can be dragged onto the Facebook listing",
    # -- dialogs ----------------------------------------------------------
    "Use this photo": "Write the photo selected above to this listing's main photo for the seconds the proof runs, read the record back, then put the old photo back",
    "Paste an address...": "Type the address of a photo of this card - a staged one, or one CanadianShopper already hosts - instead of choosing from the list",
    "Write the changed fields": "Send the fields you changed to this listing's own record on CanadianShopper, then read them back; fields you left alone are not sent",
    "Prove this field...": "Close this form and prove the field chosen beside \"Write the proof\" - one value written, read back, and put back; a proof is what opens the field here",
    "Cancel": "Close this window and change nothing",
    "Close": "Close this window",
    "Not now": "Skip this offer; nothing is changed",
    "Use this card": "Take the selected card as the one being replaced",
    "Use this product": "Take the selected product as the one whose photos change",
    "Use selected listing": "Use the listing selected above",
    "Replace the selected photo": "Replace that photo, already on the listing, with the new back",
    "Remove this photo from the product": "Take that row off the product; the image file stays in the media library",
    "Keep every existing photo": "Add the new photo beside the old ones instead of replacing any",
    "No old back - keep every row and add the new back": "Leave the gallery as it is and add the new back beside it",
    "Leave this card unmatched": "Skip this card; nothing is written for it",
    "Leave remaining unmatched": "Finish with the cards matched so far and skip the rest",
    "Apply these changes": "Write the changes listed above",
    "Skip this one": "Leave this card for later and move to the next",
    "Cancel this card": "Stop this card; anything already written stays written",
    "Cancel all": "Stop the whole run; anything already written stays written",
    "Tick the selected ones": "Mark the selected checklist rows as done",
    "Tick EVERYTHING": "Mark every outstanding row as done, after a confirmation",
    "Open the selected row's link": "Open the marketplace page for the selected checklist row",
    # -- re-runs ----------------------------------------------------------
    "WooCommerce CSV": "Rebuild only the WooCommerce import CSV from the AI answer on disk",
    "CanadianShopper CSV": "Rebuild only the CanadianShopper CSV and its staged photos",
    "Facebook feed + xlsx": "Rebuild only the Facebook feed and the Marketplace delta workbook",
    "eBay Quick List": "Rebuild only the eBay Quick List page",
    "Choose a different AI text...": "Point this re-run at a different saved AI answer",
    "Re-run a marketplace": "Open the panel that rebuilds one marketplace at a time",
    # -- logs, reports and plugins ---------------------------------------
    "Preview old pipeline files": "List the older output files and where they would be moved",
    "Move old files into folders": "Move those files after a confirmation; nothing is deleted or overwritten",
    "Open the GUI log (gui-log.txt)": "Open this app's own log",
    "Open the pipeline output-file audit": "Open the list of every file the pipeline writes",
    "Open the publish report": "Open the report from the last draft publish",
    "Open the image-sync report": "Open the report from the last photo wiring",
    "Open the stock report (sold-cards-report.csv)": "Open the report of applied sales",
    "Open the CSV file": "Open this batch's CSV in your spreadsheet",
    "Open the CSV": "Open that CSV in your spreadsheet",
    "Open the batch folder": "Open the folder holding this batch's files",
    "Open the cs-ready folder": "Open the folder of photos prepared for CanadianShopper",
    "Open the Facebook feed folder (the delta xlsx lives here)": "Open the folder holding the Facebook feed and workbook",
    "Open the plugins folder": "Open the folder plugins are installed into",
    "Open the scanner folder": "Open the folder your scans are saved to",
    "Open the report (cs-image-report.csv)": "Open the report from the last image sync",
    "Open canadianshopper.ca": "Open the CanadianShopper site in your browser",
    "Your eBay listings": "Open your active eBay listings",
    "Your Facebook listings": "Open your Facebook Marketplace selling page",
    "Install from ZIP...": "Install a plugin from a ZIP you trust; plugin code runs as you",
    "Enable": "Turn this plugin back on",
    "Disable": "Turn this plugin off without uninstalling it",
    "Remove...": "Uninstall this plugin after a confirmation",
    "Remove selected": "Remove the selected item from this list",
    "New command": "Add a custom AI command button for the pipeline dialog",
    "Add / update button": "Save this command as a new button, or update the selected one",
    "Run the Facebook feed updater": "Run the Facebook feed companion on its own",
    "Split the scans and build the CSV": "Split the scans and run the listing step",
    # -- empty tiles ------------------------------------------------------
    "Delete the ticked images": "Delete the images left ticked here - they are only the background, with no card on them",
    "Keep them all": "Delete nothing; these images are moved with the rest",
    "Tick everything": "Tick every image here, so all of them would be deleted",
    "Untick everything": "Untick every image here, so none of them would be deleted",
    # -- console ----------------------------------------------------------
    "Send": "Send what you typed to the running tool",
    "Enter": "Send a bare Enter to the running tool",
    "Stop": "Stop the running tool; anything already written stays written",
}


def tip_for(text):
    """The hover explanation for a button's text, or "" when there is none."""
    text = str(text or "").strip()
    if text in TOOLTIPS:
        return TOOLTIPS[text]
    best = ""
    for key in TOOLTIPS:
        if text.startswith(key) and len(key) > len(best):
            best = key
    return TOOLTIPS[best] if best else ""


def _descendants(widget):
    """Every widget under ``widget``, parents before children."""
    try:
        children = widget.winfo_children()
    except Exception:
        return
    for child in children:
        yield child
        yield from _descendants(child)


def tips_missing(root):
    """Button texts under ``root`` that have no hover explanation."""
    missing = []
    for widget in _descendants(root):
        text = button_text(widget)
        if text is None:
            continue
        existing = getattr(widget, "_alex_tooltip", None)
        if existing is not None and getattr(existing, "text", ""):
            continue
        if not tip_for(text):
            missing.append(text)
    return missing


def button_text(widget):
    """A button's caption, or None when the widget is not a button."""
    try:
        if not isinstance(widget, (ttk.Button, tk.Button)):
            return None
        return str(widget.cget("text") or "")
    except Exception:
        return None


def attach_tooltips(root):
    """Give every button under ``root`` a hover explanation it does not have.

    Called once a window or panel is built. A button that already carries an
    explanation (the task menu's own, or one written for a specific case) is
    left alone, so nothing is explained twice.
    """
    added = 0
    for widget in _descendants(root):
        text = button_text(widget)
        if text is None:
            continue
        existing = getattr(widget, "_alex_tooltip", None)
        if existing is not None and getattr(existing, "text", ""):
            continue
        tip = tip_for(text)
        if tip:
            add_tooltip(widget, tip)
            added += 1
    return added


# --------------------------------------------------------------------- app
class App(tk.Tk):
    def __init__(self, settings=None, scans=None):
        super().__init__()
        self.settings = settings or load_settings()
        self.cs_addon = cs_addon_present()
        self._boot_scans = [str(x) for x in (scans or [])
                            if Path(str(x)).is_file()]
        self.title("%s v%s" % (APP_NAME, VERSION))
        try:    # the card-pair icon, in the window and on the taskbar
            from PIL import Image as _Img, ImageTk as _ImgTk
            self._icon_img = _ImgTk.PhotoImage(
                _Img.open(BASE / "icon-256.png"))
            self.iconphoto(True, self._icon_img)
        except Exception:
            pass
        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()
        #  Small screens get a small window: the old minimums (940x660) were
        #  larger than an 800x600 display, so the app opened bigger than the
        #  screen and the bottom of every panel was off it.
        width = min(1160, max(760, screen_width - 60))
        height = min(920, max(540, screen_height - 70))
        self.geometry("%dx%d" % (width, height))
        self.minsize(min(720, width), min(500, height))
        self.runner = Runner(self)
        self._saw_dangling_prompt = False
        self._hinted = set()
        self._build_styles()
        self._build_menu()
        self._build_statusbar()
        self._build_console()
        self._build_topbar()
        self._build_body()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        after = self.settings.get("startup_mode", "menu")
        if not self.settings.get("seen_wizard"):
            self.show_mode("wizard")
        elif after == "wizard":
            self.show_mode("wizard")
        elif after == "tabs":
            self.show_mode("tabs")
        else:
            self.show_mode("menu")
        self._poll_job = self.after(120, self._poll)
        self._boot_job = None
        if self._boot_scans:
            self._boot_job = self.after(400, self.open_pipeline_with_scans,
                                        self._boot_scans)

    # ---------------------------------------------------------- chrome
    def _build_styles(self):
        st = ttk.Style(self)
        try:
            if "vista" in st.theme_names():
                st.theme_use("vista")
            elif "clam" in st.theme_names():
                st.theme_use("clam")
        except Exception:
            pass
        st.configure("H1.TLabel", font=("TkDefaultFont", 14, "bold"))
        st.configure("H2.TLabel", font=("TkDefaultFont", 10, "bold"))
        st.configure("Dim.TLabel", foreground="#666666")
        st.configure("Task.TButton", padding=(7, 3))
        st.configure("TaskGroup.TLabelframe", padding=(10, 7),
                     borderwidth=2, relief="groove")
        #  One bordered box per panel in the tabs view: a heavier border than
        #  a group box, so the boundary between two panels is unmistakable.
        st.configure("PanelSection.TLabelframe", padding=(8, 6),
                     borderwidth=2, relief="groove")
        st.configure("PanelSection.TLabelframe.Label",
                     font=("TkDefaultFont", 10, "bold"),
                     foreground="#24476b")
        st.configure("TaskGroup.TLabelframe.Label",
                     font=("TkDefaultFont", 10, "bold"),
                     foreground="#24476b")
        st.configure("TaskMenu.TButton", padding=(9, 6), width=25)
        st.configure("TNotebook.Tab", padding=(8, 3))
        st.configure("TLabelframe", padding=4)
        try:
            st.configure("Task.TButton", wraplength=220)
        except Exception:
            pass

    def _build_menu(self):
        m = tk.Menu(self, tearoff=0)
        view = tk.Menu(m, tearoff=0)
        self._mode_var = tk.StringVar(
            value=self.settings.get("startup_mode", "menu"))
        view.add_radiobutton(label="Wizard on startup", variable=self._mode_var,
                             value="wizard", command=self._save_startup)
        view.add_radiobutton(label="Task menu on startup",
                             variable=self._mode_var, value="menu",
                             command=self._save_startup)
        view.add_radiobutton(label="Tabs on startup", variable=self._mode_var,
                             value="tabs", command=self._save_startup)
        view.add_separator()
        view.add_command(label="Show the wizard now",
                         command=lambda: self.show_mode("wizard"))
        view.add_command(label="Task menu", command=lambda: self.show_mode("menu"))
        view.add_command(label="Tabs", command=lambda: self.show_mode("tabs"))
        m.add_cascade(label="View", menu=view)
        m.add_command(label="User Settings", command=self.show_user_settings)
        m.add_command(label="Plugins", command=lambda: self.show_panel("plugins"))
        m.add_command(label="Logs & reports",
                      command=lambda: self.show_panel("logs"))
        help = tk.Menu(m, tearoff=0)
        help.add_command(label="Open README.md",
                         command=lambda: open_path(BASE / "README.md"))
        help.add_command(label="About",
                         command=lambda: messagebox.showinfo(
                             "Alex Collect Control Panel",
                             "One window for every tool.\n"
                             "Every button runs the same tested command as "
                             "the .bat launchers.\nVersion " + VERSION))
        m.add_cascade(label="Help", menu=help)
        self.config(menu=m)

    def _save_startup(self):
        self.settings["startup_mode"] = self._mode_var.get()
        save_settings(self.settings)

    def show_panel(self, panel_id):
        """Open a panel from the menu bar, regardless of current view."""
        self.show_mode("menu")
        self.update_idletasks()
        try:
            tasks = self._mode_frame.inner.winfo_children()[0]
            tasks.show_panel(panel_id)
        except (AttributeError, IndexError, tk.TclError):
            log("could not open %s panel" % panel_id)

    def show_user_settings(self):
        """Open the central settings panel from the menu bar."""
        self.show_panel("cookie")

    def _build_topbar(self):
        bar = ttk.Frame(self, padding=(8, 3, 8, 2))
        bar.pack(fill="x")
        ttk.Label(bar, text="Alex Collect", style="H1.TLabel").pack(side="left")
        for text, mode, tip in (("Wizard", "wizard", "Guided setup and workflow"),
                                ("Tasks", "menu", "Compact task launcher"),
                                ("Tabs", "tabs", "Show task panels as tabs")):
            button = ttk.Button(bar, text=text, width=8,
                                command=lambda m=mode: self.show_mode(m))
            button.pack(side="right", padx=(4, 0))
            add_tooltip(button, tip)

    def _build_body(self):
        # built BEFORE the console so the console keeps its space (Tk packs
        # in order); the body takes whatever is left and scrolls inside.
        self.body = ttk.Frame(self, padding=(6, 2))
        self.body.pack(fill="both", expand=True)
        self._mode_frame = None

    def _build_console(self):
        box = ttk.LabelFrame(self, text="Output (scrollback)",
                             padding=(4, 2))
        box.pack(fill="x", side="bottom", padx=6, pady=(1, 2))
        #  The console is a fixed number of lines, and on a small screen
        #  twenty of them were half the window - the page above got what was
        #  left. It keeps its share on a big screen and gives the page its
        #  room back on a small one; it still scrolls to everything.
        try:
            screen = self.winfo_screenheight()
        except Exception:
            screen = 900
        lines = console_lines_for(screen)
        self.console = tk.Text(
            box, height=lines, state="disabled", wrap="word", bg="#141414",
            fg="#e8e8e8", insertbackground="#e8e8e8",
            font=("Consolas", 9) if sys.platform == "win32"
                 else "TkFixedFont")
        ysb = ttk.Scrollbar(box, orient="vertical", command=self.console.yview)
        self.console.configure(yscrollcommand=ysb.set)
        self.console.bind("<Control-End>", self._console_scroll_end)
        self.console.grid(row=0, column=0, sticky="nsew")
        ysb.grid(row=0, column=1, sticky="ns")
        add_tooltip(ysb, "Scroll the output history; new output and entered replies stay visible at the bottom.")
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        self.console.tag_configure("cmd", foreground="#9fd0ff")
        self.console.tag_configure("err", foreground="#ff9d9d")
        self.console.tag_configure("ok", foreground="#9de0a8")
        #  Not every outcome is a failure or a success: "the file was read and
        #  there was nothing new in it" is neither, and painting it red sends
        #  the person looking for a fault that is not there.
        self.console.tag_configure("warn", foreground="#ffd08a")
        self.console.tag_configure("dim", foreground="#8a8a8a")

        #  Where a long step says how far along it is. Hidden until a tool
        #  actually reports progress, so nothing changes for the steps that
        #  finish in a second.
        self.progress_row = ttk.Frame(box)
        self.progress_row.grid(row=1, column=0, columnspan=2, sticky="ew",
                               pady=(2, 0))
        self.progress_bar = ttk.Progressbar(self.progress_row, length=260,
                                            mode="determinate", maximum=100,
                                            value=0)
        self.progress_bar.pack(side="left", fill="x", expand=True)
        self.progress_label = ttk.Label(self.progress_row, text="",
                                        style="Dim.TLabel")
        self.progress_label.pack(side="left", padx=(6, 0))
        add_tooltip(self.progress_bar,
                    "How many of this run's items are done; the words beside "
                    "it say which part is running.")
        self.progress_row.grid_remove()
        #  Whether the bar is on screen, and whether the run that owns it is
        #  still going. Both are kept here, not asked of Tk, so the bar can be
        #  cleared from anywhere without a call that might raise.
        self._progress_shown = False
        self._progress_closed = True
        self._progress_finished = False

        row = ttk.Frame(box)
        row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(2, 0))
        ttk.Label(row, text="Reply:").pack(side="left")
        self.inp = ttk.Entry(row)
        self.inp.pack(side="left", fill="x", expand=True, padx=4)
        self.inp.bind("<Return>", lambda e: self._send_input())
        send_button = ttk.Button(row, text="Send", command=self._send_input)
        send_button.pack(side="left")
        add_tooltip(send_button, "Send your typed answer to the running tool")
        enter_button = ttk.Button(row, text="Enter", command=self._send_enter)
        enter_button.pack(side="left", padx=(3, 0))
        add_tooltip(enter_button, "Send a blank Enter response")
        stop_button = ttk.Button(row, text="Stop", command=self.runner.stop)
        stop_button.pack(side="left", padx=4)
        add_tooltip(stop_button, "Stop the currently running tool")
        self._input_enable(False)
        #  The version is the first line of the console on purpose: a pasted
        #  console then says which build produced it, which a question about
        #  "still broken after the rebuild" needs to be answerable.
        self.console_line("Alex Collect %s" % VERSION, "dim")
        plugin = plugin_version()
        if plugin:
            self.console_line("CanadianShopper plugin %s" % plugin, "dim")
        self.console_line(
            "Ready. Pick a task above. Nothing changes on any website "
            "without a preview and a confirmation.", "dim")

    def _build_statusbar(self):
        bar = ttk.Frame(self, padding=(8, 0, 8, 3))
        bar.pack(fill="x", side="bottom")
        bar.lower()
        self.status = ttk.Label(bar, text="Ready.")
        self.status.pack(side="left")
        ttk.Label(bar, text="v%s  -  previews first, asks before writing"
                  % VERSION, style="Dim.TLabel").pack(side="right")

    # -------------------------------------------------------- console io
    def _input_enable(self, on):
        state = "normal" if on else "disabled"
        self.inp.config(state=state)
        self.console.tag_configure("hint", foreground="#8a8a8a")

    def _console_scroll_end(self, _event=None):
        self.console.see("end")
        return "break"

    def console_write(self, chunk):
        """Insert tool output, and follow it only if the reader is at the end.

        A long read prints for minutes. Scrolling to the bottom on every line
        is right while the newest line is what a person wants to see, and
        wrong the moment they scroll up to read something: the view then keeps
        yanking itself back down, and there is no way to read a line while the
        run is going. So the end is followed only when the end was already in
        view - the same rule a terminal has.
        """
        follow = at_end_of_console(self.console.yview())
        self.console.config(state="normal")
        self.console.insert("end", chunk)
        self.console.config(state="disabled")
        if follow:
            self.console.see("end")

    def console_line(self, text, tag=None):
        follow = at_end_of_console(self.console.yview())
        self.console.config(state="normal")
        self.console.insert("end", text + "\n", tag or ())
        # colour obvious problems
        if tag is None:
            low = text.lower()
            if low.startswith(("error", "traceback", "  error")) or \
                    "authentication required" in low:
                self.console.tag_add("err", "end-2linestart", "end-1linestart")
            elif low.startswith(("ok ", "done", "session ok", "all checks")):
                self.console.tag_add("ok", "end-2linestart", "end-1linestart")
        self.console.config(state="disabled")
        if follow:
            self.console.see("end")

    def _send_input(self):
        text = self.inp.get().strip()
        if self.runner.busy():
            self.runner.send(text)      # an empty box = a bare Enter
            self.console_line("> " + (text if text else "(Enter)"), "cmd")
            self.status.config(text="Answer sent - " + self.runner.title +
                               " carries on.")
        self.inp.delete(0, "end")

    def _send_enter(self):
        """Send Enter by itself - some questions expect exactly that."""
        if self.runner.busy():
            self.runner.send("")
            self.console_line("> (Enter)", "cmd")
            self.status.config(text="Enter sent - " + self.runner.title +
                               " carries on.")

    def _poll(self):
        if not self.winfo_exists():
            return
        self.runner.drain()
        #  Whatever any of that did, a bar cannot outlive the process it
        #  describes: this is the one place every run passes through, and it
        #  costs one flag test.
        if getattr(self, "_progress_shown", False) and not self.runner.busy():
            self.progress_hide()
        try:
            self._poll_job = self.after(120, self._poll)
        except tk.TclError:
            self._poll_job = None

    def progress_show(self, done, total, words):
        """Draw the console bar: how many of how many, and what is running."""
        try:
            self.progress_bar.configure(maximum=max(1, int(total)),
                                        value=max(0, int(done)))
            self.progress_label.config(text=words)
            self.progress_row.grid()
            self._progress_shown = True
        except (AttributeError, tk.TclError):
            pass          # a headless run, or the window has gone

    def progress_hide(self):
        self._progress_shown = False
        try:
            self.progress_row.grid_remove()
            self.progress_bar.configure(value=0)
            self.progress_label.config(text="")
        except (AttributeError, tk.TclError):
            pass

    def on_progress(self, event):
        """A running tool's report: move the bar and name the stage.

        Every field is treated as optional and unknown stages are shown as
        they arrive: a progress display must never be able to stop the work
        it is describing, and a new stage name added to a tool should appear
        on screen even before this dictionary learns the words for it.

        Two things end the bar, and both are needed:

        * ``finish`` - the tool says the *step* is over. Creating the
          products is one step of a batch, and the batch goes on to
          CanadianShopper, eBay and Facebook for minutes afterwards; a bar
          frozen at the last card through all of that reads as work that has
          stopped. Nothing later in the same run redraws it unless a new item
          ``start``s, which is a new piece of work saying so.
        * the end of the run - nothing at all may redraw it afterwards, so a
          finished run stays finished.
        """
        event = event if isinstance(event, dict) else {}
        stage = str(event.get("stage") or "")
        if getattr(self, "_progress_closed", True):
            self.progress_hide()
            return        # the run is over; no late event may redraw this
        #  The stage names a tool reports are evidence, not decoration: a
        #  plugin's own phases are how "the lookups ran" is told apart from
        #  "they never started", and that question has cost one round trip
        #  with the plugin's author already. Kept for the whole run, in the
        #  order they arrived, without repeats.
        stages = getattr(self, "_run_stages", None)
        if stages is None:
            #  A bar that cannot be drawn must never stop the work it is
            #  describing, and that includes the bookkeeping beside it: an app
            #  built without on_run_start (a headless run, or a harness that
            #  carries only what the bar needs) would otherwise raise here and
            #  have the whole event dropped by the protocol's own guard.
            stages = self._run_stages = []
        if stage and stage not in stages:
            stages.append(stage)
        if stage == "finish":
            self.progress_hide()
            self._progress_finished = True
            try:
                self.status.config(
                    text="Products done - the rest of the batch is still "
                         "running: " + (self.runner.title or ""))
            except (AttributeError, tk.TclError):
                pass
            return
        if getattr(self, "_progress_finished", False):
            if stage != "start":
                return    # that step ended; its leftover events say nothing
            self._progress_finished = False
        try:
            total = int(event.get("total") or 0)
            index = int(event.get("index") or 0)
        except (TypeError, ValueError):
            return
        if total <= 0 or index <= 0:
            return
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        name = str(item.get("name") or "")
        #  A tool that says why it is waiting is more use than the name of
        #  its stage: "the website is slow - trying again (2 of 4)" is the
        #  sentence that stops a slow batch looking like a hung one.
        phrase = (str(event.get("note") or "").strip()
                  or PROGRESS_WORDS.get(stage, stage or "working"))
        #  "done"/"publish" finish an item; anything else is that item being
        #  worked on, so the bar sits one short of it.
        done = index if stage in ("done", "publish") else index - 1
        words = "[%d/%d] %s%s" % (index, total, phrase,
                                  (" - " + name) if name else "")
        self.progress_show(done, total, words)
        try:
            self.status.config(text=words)
        except (AttributeError, tk.TclError):
            pass

    def stages_seen(self):
        """The stage names the last run reported, in order; [] if it said none."""
        return list(getattr(self, "_run_stages", []) or [])

    def on_run_start(self, title, cmd):
        self._saw_dangling_prompt = False
        self._run_stages = []
        self._hinted = set()
        self._progress_closed = False
        self._progress_finished = False
        self.progress_hide()
        self.console_line("")
        self.console_line("---- " + title + " " + "-" * max(0, 60 - len(title)),
                          "cmd")
        self.console_line("$ " + cmd, "dim")
        self.status.config(text="Running: " + title)
        self._input_enable(True)

    def on_run_end(self, title, rc):
        ok = (rc == 0)
        by_user = bool(getattr(self.runner, "stopped", False)) and not ok
        self._progress_closed = True
        self.progress_hide()
        if by_user:
            #  A run the person ended is not a problem with the program, and
            #  calling it one makes the next dialog sound like a defect.
            self.console_line(
                "---- stopped (by you, after %s) " %
                elapsed_text(time.time() - getattr(self.runner, "started_at",
                                                    time.time())) + "-" * 20,
                "warn")
        else:
            self.console_line(
                "---- finished (%s, exit code %s) " %
                ("OK" if ok else "PROBLEM", rc) + "-" * 30,
                "ok" if ok else "err")
        self.status.config(
            text=(("Stopped: " + title) if by_user else
                  ("Finished: " if ok else "Stopped with a problem: ") + title) +
            ("  -  the log keeps everything: " + LOG_FILE.name))
        self._input_enable(False)

    # ------------------------------------------------------------ modes
    def clear_action_bar(self):
        """Empty the pinned strip; a stale Save button is worse than none."""
        bar = getattr(self, "_action_bar", None)
        if bar is not None:
            try:
                if bar.winfo_exists():
                    bar.destroy()
            except Exception:
                pass
        self._action_bar = None

    def show_mode(self, mode):
        self.clear_action_bar()
        if self._mode_frame is not None:
            self._mode_frame.destroy()
        wrap = ScrollFrame(self.body)
        wrap.pack(fill="both", expand=True)
        self._mode_frame = wrap
        self._current_wizard = None
        if mode == "wizard":
            self._current_wizard = WizardFrame(wrap.inner, self)
            self._mark_wizard_seen_soon()
        elif mode == "tabs":
            TabsFrame(wrap.inner, self)
        else:
            TasksFrame(wrap.inner, self)

    def _mark_wizard_seen_soon(self):
        def mark():
            if not self.settings.get("seen_wizard"):
                self.settings["seen_wizard"] = True
                save_settings(self.settings)
        self.after(1500, mark)

    def destroy(self):
        """Cancel Tk polling/boot callbacks before destroying the root."""
        for name in ("_poll_job", "_boot_job"):
            job = getattr(self, name, None)
            if job:
                try:
                    self.after_cancel(job)
                except tk.TclError:
                    pass
                setattr(self, name, None)
        super().destroy()

    def _on_close(self):
        if self.runner.busy():
            if not messagebox.askyesno(
                    "Still running",
                    "\"%s\" is still running. Close anyway and stop it?"
                    % self.runner.title):
                return
            self.runner.stop()
        self.destroy()

    # --------------------------------------------- dropped-scan entry point
    def open_pipeline_with_scans(self, scans):
        """Started with scan files on the command line (drag-and-drop onto
        the desktop icon): the pipeline dialog opens pre-filled."""
        script = find_pipeline_script(self.settings)
        if script is None:
            self.console_line(
                "Scans received, but card_pipeline.py was not found - open "
                "the pipeline panel and browse for it once.", "err")
            self.show_mode("menu")
            return

        def on_run(args, on_done, title):
            return self.run_tool(str(script), args, title,
                                 cwd=str(script.parent), on_done=on_done)
        self.show_mode("menu")
        dlg = PipelineDialog(self, script, on_run,
                             front=scans[0] if len(scans) >= 1 else "",
                             back=scans[1] if len(scans) >= 2 else "")
        dlg.lift()
        dlg.focus_force()
        return dlg

    # -------------------------------------------------------- run helper
    def run_tool(self, tool, args, title, cwd=None, on_done=None, confirm=None):
        tool = str(tool)
        script = tool if os.path.isabs(tool) else TOOL(tool)
        return self.runner.start(script, args, cwd or self.settings.get(
            "pipeline_dir", WORK), title, on_done=on_done, confirm=confirm)

    def handle_tool_dialog(self, request):
        """Handle a structured CanadianShopper picker/approval from a tool."""
        kind = request.get("type")
        if kind == "confirm_cs":
            rows = request.get("rows", [])
            missing = request.get("unmatched", [])
            lines = []
            for row in rows:
                title = row.get("title") or "(untitled listing)"
                action = row.get("action", "change")
                before = row.get("inventory_before")
                after = row.get("inventory_after")
                detail = "stock %s -> %s" % (before, after)
                if row.get("status_after") and row.get("status_after") != row.get("status_before"):
                    detail += "; status %s -> %s" % (
                        row.get("status_before") or "?", row.get("status_after"))
                pid = str(row.get("product_id") or "")
                if pid:
                    detail += "; ID …%s" % pid[-8:]
                lines.append("• %s — %s (%s)" % (title, action, detail))
            if missing:
                lines.append("\nNot matched (will remain unchanged): " +
                             "; ".join(str(x)[:80] for x in missing))
            question = ("Apply these CanadianShopper changes?\n\n" +
                        "\n".join(lines) +
                        "\n\nOnly the listed changes will be written.")
            if len(rows) > 12 or len(question) > 1400:
                approved = self._confirm_cs_dialog(question)
            else:
                approved = messagebox.askyesno(
                    "Confirm CanadianShopper changes", question, parent=self)
            return {"answer": "yes" if approved else "no"}
        if kind == "match_cs":
            matches = self._pick_cs_matches(request)
            return {"matches": matches}
        if kind == "pick_back":
            known = self._known_old_back(request)
            if known is not None:
                return known
            return self._pick_cs_back(request)
        return {}

    def _confirm_cs_dialog(self, text):
        """Scrollable, full-list approval dialog for large CS write plans."""
        top = tk.Toplevel(self)
        top.title("Confirm CanadianShopper changes")
        top.transient(self)
        top.geometry("680x460")
        top.grab_set()
        ttk.Label(top, text="Review every CanadianShopper stock/status change "
                  "below before applying:", wraplength=650).pack(
                      anchor="w", padx=8, pady=(8, 4))
        body = ttk.Frame(top)
        body.pack(fill="both", expand=True, padx=8, pady=3)
        view = tk.Text(body, wrap="word", height=16, state="normal")
        scroll = ttk.Scrollbar(body, orient="vertical", command=view.yview)
        view.configure(yscrollcommand=scroll.set)
        view.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        view.insert("1.0", text)
        view.configure(state="disabled")
        result = tk.BooleanVar(master=top, value=False)
        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=8, pady=6)
        ttk.Button(buttons, text="Apply these changes",
                   command=lambda: (result.set(True), top.destroy())).pack(
                       side="right")
        ttk.Button(buttons, text="Cancel",
                   command=lambda: (result.set(False), top.destroy())).pack(
                       side="right", padx=8)
        top.protocol("WM_DELETE_WINDOW",
                     lambda: (result.set(False), top.destroy()))
        self.wait_variable(result)
        return bool(result.get())

    def _pick_cs_matches(self, request):
        """Let the user resolve unmatched titles against ranked/searchable CS items."""
        products = request.get("products", [])
        unmatched = request.get("unmatched", [])
        chosen = {}
        if not unmatched or not products:
            return chosen
        top = tk.Toplevel(self)
        top.title("Find CanadianShopper listing")
        top.transient(self)
        top.geometry("680x500")
        top.grab_set()
        current = {"index": 0, "filtered": []}
        title_var = tk.StringVar(master=top)
        search_var = tk.StringVar(master=top)
        ttk.Label(top, textvariable=title_var, wraplength=650,
                  font=("TkDefaultFont", 10, "bold")).pack(
                      anchor="w", padx=8, pady=(8, 3))
        ttk.Label(top, text="Top suggestions appear first. Search by typing a "
                  "different title fragment; choose a listing to use.",
                  wraplength=650).pack(anchor="w", padx=8, pady=(0, 4))
        entry = ttk.Entry(top, textvariable=search_var)
        entry.pack(fill="x", padx=8, pady=(0, 4))
        listing = tk.Listbox(top, height=14, exportselection=False)
        listing.pack(fill="both", expand=True, padx=8, pady=3)
        status = ttk.Label(top, text="", style="Dim.TLabel")
        status.pack(anchor="w", padx=8)
        row = ttk.Frame(top)
        row.pack(fill="x", padx=8, pady=6)
        def render(*_):
            item = unmatched[current["index"]]
            query = search_var.get().strip().lower()
            title_var.set("Card %d of %d: %s" % (
                current["index"] + 1, len(unmatched), item.get("title", "")))
            suggestions = item.get("suggestions", [])
            by_id = {str(p.get("id")): p for p in products}
            ordered = [by_id[str(pid)] for pid in suggestions if str(pid) in by_id]
            if query:
                seen = {str(p.get("id")) for p in ordered}
                ordered.extend(p for p in products if str(p.get("id")) not in seen and
                               query in str(p.get("title", "")).lower())
            current["filtered"] = ordered[:100]
            listing.delete(0, "end")
            for p in current["filtered"]:
                inv = p.get("inventory")
                stock = "stock ?" if inv is None else "stock %s" % inv
                listing.insert("end", "%s  [ID …%s; %s; %s]" % (
                    p.get("title") or "(untitled)",
                    str(p.get("id") or "")[-8:], stock,
                    p.get("status") or "unknown status"))
            status.config(text=("%d result(s) shown" % len(current["filtered"]))
                          if current["filtered"] else
                          "No likely match yet - search the catalog above.")
        def use_selected():
            sel = listing.curselection()
            if not sel:
                messagebox.showinfo("Choose a listing",
                                    "Select a CanadianShopper listing first.",
                                    parent=top)
                return
            item = unmatched[current["index"]]
            product = current["filtered"][sel[0]]
            chosen[str(item["index"])] = str(product["id"])
            advance()
        def skip_one():
            advance()
        def advance():
            current["index"] += 1
            if current["index"] >= len(unmatched):
                top.destroy()
                return
            search_var.set("")
            render()
        def leave_rest():
            top.destroy()
        search_var.trace_add("write", render)
        ttk.Button(row, text="Use selected listing", command=use_selected
                   ).pack(side="left")
        ttk.Button(row, text="Leave this card unmatched", command=skip_one
                   ).pack(side="left", padx=8)
        ttk.Button(row, text="Leave remaining unmatched", command=leave_rest
                   ).pack(side="right")
        top.protocol("WM_DELETE_WINDOW", leave_rest)
        render()
        entry.focus_set()
        attach_tooltips(top)
        self.wait_window(top)
        return chosen

    def _known_old_back(self, request):
        """The answer the listing read already gave, when it proved there is none.

        The plugin asks which row is the old back when it cannot tell, and that
        is the right question for a gallery of rows nothing identifies. But the
        read this app takes on the way in sometimes settles it: when every
        photo in the gallery is the listing's own main photo, no row can be an
        old back. The answer is then "keep them and add the new one", and
        asking anyway offers the front as though it were a back - the pop-up
        in the report, a text list holding only the front, with the back
        impossible to choose.

        Returns the answer, or ``None`` when the app does not know and the
        seller really has to look at the photos.
        """
        read = getattr(self, "_photo_read", None) or {}
        held = read.get("rows")
        if held is None:                       # nobody read the gallery
            return None
        if str(read.get("title") or "") != str(request.get("title") or ""):
            return None                        # a different listing
        current = str(read.get("current") or "")
        if [row for row in held
                if str(row.get("imageUrl") or "") != current]:
            return None                        # a row that could be a back
        #  And the plugin is asking about the same photos, not a gallery this
        #  app never saw: an answer about rows it did not read would be a guess.
        known = {str(row.get("id")) for row in held if row.get("id") is not None}
        asked = [row for row in (request.get("rows") or [])
                 if isinstance(row, dict)]
        if (not asked and held) or {str(row.get("id")) for row in asked
                                    if row.get("id") is not None} - known:
            return None
        if request.get("allow_add") is False:
            return {"cancel": True}
        self.console_line(
            "CanadianShopper asked which photo is the old back. The listing "
            "was read on the way in and every photo in its gallery is its main "
            "photo, so there is no old back to replace: the new back is added "
            "beside it.", "dim")
        return {"row": None}

    def _pick_cs_back(self, request):
        """Ask which photo already on the listing is the card's old back.

        CanadianShopper keeps a listing's main front apart from its gallery, so
        a listing with one gallery row is not a one-photo listing: that row can
        be an old back, a certificate, or packaging. The plugin asks rather than
        guessing, and this is the real dialog; without a handler for this type
        the app would answer {} and the plugin would fall back to numbered
        console choices.

        The rows are **shown**, not listed. Their names come from the shop -
        ``IMG_2231.jpg`` - so a name says nothing about whether it is a back,
        and answering by filename is how a seller ended up with a text list in
        which the back could not be chosen at all. Every row is a picture to
        click; a row whose picture cannot be fetched is still a cell carrying
        its name, so the choice is never missing.

        Answers ``{"row": <id>}`` (replace that row), ``{"row": None}`` (keep
        every row and add the new back), or ``{"cancel": True}``.
        """
        rows = [row for row in (request.get("rows") or [])
                if isinstance(row, dict)]
        allow_add = request.get("allow_add", True)
        title = str(request.get("title") or "this card")
        #  "Untouched" must not look like "add a back": a window that was never
        #  answered cancels, so no listing is changed by a stray click.
        answer = {"choice": "cancel", "row": None}
        chosen = {"index": None}
        width = min(1000, max(700, self.winfo_screenwidth() - 80))
        top = tk.Toplevel(self)
        top.title("Which photo is the old back?")
        top.transient(self)
        top.geometry("%dx%d" % (width, 640))
        top.grab_set()
        ttk.Label(top, text=title, font=("TkDefaultFont", 10, "bold"),
                  wraplength=width - 50, justify="left").pack(
                      anchor="w", padx=10, pady=(10, 2))
        sent = " / ".join(str(request.get(key)) for key in ("front", "back")
                          if request.get(key))
        if sent:
            ttk.Label(top, text="Replacing them with: %s" % sent,
                      style="Dim.TLabel", wraplength=width - 50,
                      justify="left").pack(anchor="w", padx=10)
        ttk.Label(top, text="These photos are already on the listing. "
                  "CanadianShopper cannot tell which of them is the card's old "
                  "back, and it will not guess. Click the photo that is the "
                  "old back and the new back replaces it. If none of them is a "
                  "back - the front copied in, a certificate, packaging - keep "
                  "every photo and the new back is added beside them.",
                  wraplength=width - 50, justify="left").pack(
                      anchor="w", padx=10, pady=(6, 6))
        buttons = ttk.Frame(top)
        buttons.pack(side="bottom", fill="x", padx=10, pady=8)
        hint = ttk.Label(top, text="Click the photo that is the old back.",
                         style="Dim.TLabel", wraplength=width - 50,
                         justify="left")
        hint.pack(side="bottom", anchor="w", padx=10)
        body = ttk.Frame(top)
        body.pack(fill="both", expand=True, padx=10, pady=2)

        def words(row):
            """One row in a few words: the shop's name, then where it sits."""
            name = str(row.get("filename") or row.get("name") or "").strip()
            sort = str(row.get("sortOrder") or "").strip()
            where = "position %s" % sort if sort else ""
            return name or "(no filename)", where

        items = []
        for row in rows:
            name, position = words(row)
            items.append({"caption": name, "note": position})
        if not rows:
            ttk.Label(body, text="CanadianShopper sent no gallery photos for "
                      "this listing, so there is no old back to replace.",
                      wraplength=width - 50, justify="left").pack(anchor="w")
        keep = []
        cells = {}

        def note_for(index, picked):
            """The line under a photo: what it is called, and whether it is it.

            The name is written under the picture rather than on it: a label
            given an image says nothing else, and the shop's name for a photo
            is what the seller recognises it by in the site's own media list.
            """
            name, position = words(rows[index])
            parts = ["OLD BACK" if picked else "", position, name]
            return " \u00b7 ".join(part for part in parts if part)

        def mark():
            """Show on every cell which photo is the chosen one."""
            for index, (cell, _label, note) in cells.items():
                picked = index == chosen["index"]
                cell.configure(
                    highlightthickness=3 if picked else 1,
                    highlightbackground="#2f6fd0" if picked else "#d8dce2")
                note.configure(text=note_for(index, picked))

        def clicked(index):
            """One click on one photo: choose it, or say why it cannot be."""
            row = rows[index]
            name, _position = words(row)
            if row.get("id") in (None, ""):
                chosen["index"] = None
                mark()
                hint.configure(
                    text="CanadianShopper did not send an ID for %s, so it "
                         "cannot be replaced safely. Keep every photo instead "
                         "and the new back is added beside them." % name)
                return
            chosen["index"] = index
            mark()
            hint.configure(
                text="The old back is %s. Press \"Replace the selected photo\" "
                     "and the new back takes its place." % name)

        cells.update(picture_cells(
            body, items, max(3, min(6, (width - 90) // 150)), clicked))
        mark()

        def load():
            """Every row's photo, downloaded so it can be looked at."""
            folder = (Path(self.settings.get("pipeline_dir") or WORK)
                      / "replacements" / "old-photos")
            cookie = load_cookie_text() or ""
            drawn = {}
            for index, row in enumerate(rows):
                url = str(row.get("url") or row.get("imageUrl") or "").strip()
                if not url:
                    continue
                try:
                    drawn[index] = cs_picture.row_picture(
                        url, folder, row.get("filename") or "",
                        fetch=lambda address: cs_products.fetch_bytes(
                            address, cookie=cookie))
                except Exception:   # noqa: BLE001 - a name is still a choice
                    continue
            return drawn

        def painted(pictures, error):        # noqa: ARG001 - the error is words
            """Put each photo in its cell; a failed one keeps its name."""
            try:
                for index, path in sorted((pictures or {}).items()):
                    if index in cells:
                        show_in_cell(cells, index, path, keep)
                mark()
            except Exception:      # noqa: BLE001 - the window closed meanwhile
                return

        def take_row(*_event):
            if chosen["index"] is None:
                hint.configure(text="Click the photo that is the old back "
                               "first - nothing has been chosen yet.")
                return
            row = rows[chosen["index"]]
            answer["choice"] = "row"
            answer["row"] = str(row["id"])
            top.destroy()

        def add_new(*_event):
            answer["choice"] = "add"
            answer["row"] = None
            top.destroy()

        def cancel(*_event):
            answer["choice"] = "cancel"
            answer["row"] = None
            top.destroy()

        ttk.Button(buttons, text="Replace the selected photo",
                   command=take_row).pack(side="left")
        if allow_add:
            ttk.Button(buttons, text="No old back - keep every row and add "
                       "the new one",
                       command=add_new).pack(side="left", padx=8)
        ttk.Button(buttons, text="Cancel this card",
                   command=cancel).pack(side="right")
        top.protocol("WM_DELETE_WINDOW", cancel)
        attach_tooltips(top)
        in_background(self, load, painted)
        self.wait_window(top)
        if answer["choice"] == "row" and answer["row"] is not None:
            return {"row": answer["row"]}
        if answer["choice"] == "add":
            return {"row": None}
        return {"cancel": True}

    def set_setting(self, key, value):
        self.settings[key] = value
        save_settings(self.settings)

    # ---------------------------------------------------- the image store
    def image_store_dir(self):
        """The folder older card images are moved to, or ``""`` when unset."""
        return str(self.settings.get("image_store_dir", "") or "").strip()

    def ask_image_store(self, folder):
        """Ask where older card images should go, and remember the answer.

        Asked when the setting has never been set and there is really a pile
        to move - a person who has never run a batch has nothing to decide
        yet. Declining is remembered **for this sitting only**: the pile is
        still there next time the app opens, so the question is worth asking
        again then, and never twice in one session.
        """
        if getattr(self, "_image_store_declined", False):
            return ""
        try:
            worth_it = messagebox.askyesno(
                "Where should finished card images go?",
                "Card images from earlier batches are still in\n%s\n\n"
                "Alex Collect can move them out of the way to a folder you "
                "choose before it writes this batch's images - nothing is "
                "deleted, every image keeps its name, and nothing is moved "
                "without asking.\n\n"
                "Choose that folder now? (You can change it any time in "
                "User Settings.)" % folder, parent=self)
        except Exception:
            return ""
        if not worth_it:
            self._image_store_declined = True
            return ""
        try:
            chosen = filedialog.askdirectory(
                title="Where should finished card images go?",
                initialdir=str(Path(folder).parent), parent=self)
        except Exception:
            chosen = ""
        if not chosen:
            return ""
        problem = image_store.check_store(chosen, folder)
        if problem:
            messagebox.showwarning(
                "That folder will not do",
                "The older card images cannot be kept there, because %s.\n\n"
                "Pick a folder outside %s." % (problem, folder), parent=self)
            return ""
        self.set_setting("image_store_dir", str(Path(chosen)))
        self.console_line(
            "Card images: from now on, the older ones are moved to %s."
            % chosen, "ok")
        return str(Path(chosen))

    def prepare_image_folder(self, folder, keep=(), what="this batch"):
        """Make room for this batch's images, with the person's say-so.

        Called **before** anything is written, because that is the only moment
        the older images can be moved out of the way without touching the new
        ones. Returns True to carry on, and False only when the person
        cancelled - a question they did not answer is never allowed to look
        like a decision to throw their work away.
        """
        folder = Path(folder)
        older = image_store.images_in(folder, keep=keep)
        store = self.image_store_dir()
        if store:
            problem = image_store.check_store(store, folder)
            if problem:
                #  Said, not silently ignored: a setting that cannot work is
                #  the one thing that makes the pile come back unexplained.
                self.console_line("Card images: the saved folder is not "
                                  "usable - %s. Set it again in User Settings "
                                  "(Working folders)." % problem, "warn")
                store = ""
        if not store:
            if not older:
                return True
            store = self.ask_image_store(folder)
            if not store:
                self.console_line(
                    "Card images: %s from earlier batches stay in %s. Set "
                    "\"Older card images go to\" in User Settings to have "
                    "them moved next time."
                    % (image_store.plural(len(older), "image"), folder), "dim")
                return True
            #  Choosing the folder is its own answer to "move them"; asking
            #  again straight away would be the same question twice.
            return self._move_older_images(folder, store, older, what, asked=False)
        return self._move_older_images(folder, store, older, what, asked=True)

    def _move_older_images(self, folder, store, older, what, asked=True):
        """Ask, then move - the two lines both callers share."""
        if not older:
            return True
        plan = image_store.plan(folder, store)
        if asked:
            try:
                answer = messagebox.askyesnocancel(
                    "Move the older card images?",
                    "%s from earlier batches are still in\n%s\n\n"
                    "Move them to\n%s\nbefore %s writes its own images?\n\n"
                    "Any of them that are only the background are shown to "
                    "you first, and the ones you leave ticked are deleted "
                    "rather than filed.\n\n"
                    "Yes: move them and carry on.\n"
                    "No: keep them where they are and carry on.\n"
                    "Cancel: do not start this run."
                    % (image_store.plural(len(older), "card image"), folder,
                       plan["target"], what), parent=self)
            except Exception:
                answer = True
            if answer is None:
                self.console_line(
                    "Nothing was started: the older card images were left "
                    "where they are and this run was cancelled.", "dim")
                return False
            if answer is False:
                self.console_line(
                    "Card images: keeping the %s from earlier batches in %s."
                    % (image_store.plural(len(older), "image"), folder), "dim")
                return True
        #  Before anything is moved: the pictures that are only background
        #  are offered for deletion, laid out so they can be looked at first.
        #  An image that is really a card is unticked there and moves with
        #  the rest, and nothing is deleted without that answer.
        try:
            self.ask_delete_blank_images(folder, plan["files"])
        except Exception as exc:
            self.console_line("Card images: could not look for empty images "
                              "(%s)." % exc, "warn")
        plan = image_store.forget_missing(plan)
        result = image_store.move(plan)
        for line in image_store.result_text(result):
            self.console_line("Card images: " + line,
                              "warn" if result["failed"] else "ok")
        return True

    def ask_delete_blank_images(self, folder, files):
        """Show the images that look empty, and delete only the ticked ones.

        A blank slot on a scan is near-black, and its tile is a photograph of
        nothing: carrying it into the store would file it, and finding it
        again later is a job for nothing. So before the older images are
        moved, the ones that look empty are laid out as pictures to be looked
        at - a deleted picture does not come back, so the decision is made by
        eye and not by a file name - and only the ones left ticked are
        deleted. An unticked picture is simply moved with the rest.

        Returns the images that were deleted.
        """
        files = [Path(path) for path in files or ()]
        if not files:
            return []

        #  Measuring hundreds of images is not instant; say so rather than
        #  leaving the window looking hung before it has opened.
        progress = None
        try:
            if len(files) >= 24:
                progress = ProgressWindow(
                    self, title="Looking for empty images",
                    text="Checking %s for ones that are only the background..."
                    % image_store.plural(len(files), "image"),
                    total=len(files))
        except Exception:
            progress = None

        def step(done, total):
            if progress is not None:
                try:
                    progress.step(done=done, total=total)
                    progress.pump()
                except Exception:
                    pass

        try:
            blanks = image_store.blank_images(files, on_step=step)
        finally:
            if progress is not None:
                try:
                    progress.close()
                except Exception:
                    pass
        if not blanks:
            return []

        top = tk.Toplevel(self)
        top.title("Images with nothing on them")
        top.transient(self)
        try:
            top.grab_set()
        except Exception:
            pass
        width = min(900, max(560, self.winfo_screenwidth() - 60))
        height = min(640, max(430, self.winfo_screenheight() - 90))
        try:
            top.geometry("%dx%d" % (width, height))
        except Exception:
            pass

        ticks = {str(path): tk.BooleanVar(master=top, value=True)
                 for path in blanks}
        answer = {"delete": False, "files": []}

        def ticked_now():
            chosen = []
            for key, var in ticks.items():
                try:
                    wanted = bool(var.get())
                except Exception:
                    wanted = True       # an unreadable tick never deletes
                if wanted:
                    chosen.append(Path(key))
            return chosen

        #  Actions first, pictures under them, the explanation last - the
        #  buttons must never scroll away under a long grid.
        bar = ttk.Frame(top)
        bar.pack(fill="x", padx=10, pady=(10, 2))
        count_line = ttk.Label(bar, text="", style="Dim.TLabel")
        count_line.pack(side="left")
        ttk.Button(bar, text="Keep them all",
                   command=lambda: finish(False)).pack(side="right", padx=8)
        ttk.Button(bar, text="Delete the ticked images",
                   command=lambda: finish(True)).pack(side="right")

        ticks_row = ttk.Frame(top)
        ticks_row.pack(fill="x", padx=10, pady=(0, 4))

        def refresh_count():
            try:
                count_line.configure(
                    text="%d of %d ticked for deleting"
                    % (len(ticked_now()), len(blanks)))
            except Exception:
                pass

        def set_all(value):
            for var in ticks.values():
                try:
                    var.set(value)
                except Exception:
                    pass
            refresh_count()

        ttk.Button(ticks_row, text="Tick everything",
                   command=lambda: set_all(True)).pack(side="left")
        ttk.Button(ticks_row, text="Untick everything",
                   command=lambda: set_all(False)).pack(side="left", padx=8)

        holder = ScrollFrame(top)
        holder.pack(fill="both", expand=True, padx=10, pady=(0, 4))
        thumbs = photo_thumbs.Thumbnails()
        keep_pictures = {}                 # Tk frees an unreferenced image
        for row in photo_thumbs.rows(blanks):
            line = ttk.Frame(holder.inner)
            line.pack(anchor="w", pady=4)
            for path in row:
                key = str(path)
                cell = tk.Frame(line, highlightthickness=1,
                                highlightbackground="#d8dce2")
                cell.pack(side="left", padx=6)
                label = ttk.Label(cell, text="(no picture)")
                picture = photo_thumbs.as_photo(thumbs.get(path))
                if picture is not None:
                    keep_pictures[key] = picture
                    label.configure(image=picture, text="")
                label.pack(padx=2, pady=(2, 0))
                ttk.Checkbutton(cell, text=short_file_name(path),
                                variable=ticks[key],
                                command=refresh_count).pack(padx=2, pady=(0, 2))
        refresh_count()

        ttk.Label(top, text="These %s look empty - only the background, no "
                  "card. They are the ones in %s.\n\n"
                  "Look at them before you delete: a deleted picture cannot be "
                  "brought back. Ticked ones are deleted; unticked ones are "
                  "moved to the image store with the others. The other %s are "
                  "cards and are moved as they are. Closing this window "
                  "deletes nothing."
                  % (image_store.plural(len(blanks), "image"), folder,
                     image_store.plural(len(files) - len(blanks), "image")),
                  wraplength=max(500, width - 40), justify="left",
                  style="Dim.TLabel").pack(anchor="w", padx=10, pady=(0, 8))

        def finish(delete):
            answer["delete"] = bool(delete)
            answer["files"] = ticked_now() if delete else []
            try:
                top.destroy()
            except Exception:
                pass

        try:
            top.protocol("WM_DELETE_WINDOW", lambda: finish(False))
        except Exception:
            pass
        attach_tooltips(top)
        self.wait_window(top)

        if not answer["delete"]:
            self.console_line(
                "Card images: keeping the %s that look empty - they are moved "
                "with the rest." % image_store.plural(len(blanks), "image"),
                "dim")
            return []
        chosen = answer["files"]
        if not chosen:
            self.console_line("Card images: nothing was ticked, so nothing "
                              "was deleted.", "dim")
            return []
        result = image_store.delete(chosen)
        for line in image_store.delete_text(result):
            self.console_line("Card images: " + line,
                              "warn" if result["failed"] else "ok")
        return [item["path"] for item in result["deleted"]]

    def _choose_browser(self):
        """Ask once, on first use, which installed browser should open URLs."""
        choices = available_browsers()
        labels = [label for _key, label in choices]
        top = tk.Toplevel(self)
        top.title("Choose a browser")
        top.transient(self)
        top.resizable(False, False)
        ttk.Label(top, text="Which browser should Alex Collect use for web pages?",
                  wraplength=380, justify="left").pack(
                      anchor="w", padx=10, pady=(10, 5))
        labels.insert(0, "Ask me again next time")
        label_var = tk.StringVar(master=top, value=(
            labels[1] if len(labels) > 1 else labels[0]))
        ttk.Combobox(top, textvariable=label_var, values=labels,
                     state="readonly", width=34).pack(
                         fill="x", padx=10, pady=3)
        result = {"browser": None}
        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=10, pady=(5, 10))

        def choose():
            label = label_var.get()
            if label != "Ask me again next time":
                result["browser"] = next(
                    (key for key, name in choices if name == label), "system")
            top.destroy()

        ttk.Button(buttons, text="Use this browser", command=choose).pack(
            side="right")
        ttk.Button(buttons, text="Cancel", command=top.destroy).pack(
            side="right", padx=(0, 8))
        top.protocol("WM_DELETE_WINDOW", top.destroy)
        top.grab_set()
        attach_tooltips(top)
        self.wait_window(top)
        return result["browser"]

    def open_webpages(self, urls, new_window=False):
        """Open one or more URLs using the saved browser preference."""
        urls = [str(url).strip() for url in urls if str(url).strip()]
        if not urls:
            return ""
        browser = self.settings.get("browser_name", "")
        if not browser:
            browser = self._choose_browser()
            if browser:
                self.settings["browser_name"] = browser
                save_settings(self.settings)
                field = getattr(self, "_user_setting_vars", {}).get(
                    "browser_name")
                if field is not None:
                    field.set(browser_label(browser))
            else:
                # Cancel leaves the setting unset and uses the OS default for
                # this one launch; the preference prompt will appear next time.
                browser = "system"
        return launch_urls(urls, browser, new_window=new_window)


# ----------------------------------------------------------------- panels
#  A panel = title + doc + controls. The same builder is used by the task
#  menu, the tabs view and the wizard pages.
PANEL_ORDER = ["cookie", "pipeline", "combine", "ebayfill", "stage",
               "importpanel",
               "wire", "rerun", "sold", "checklist", "woostock", "stock",
               "editfb", "editeb", "csedit", "zerostock", "orderedit",
               "ordersheet",
               "square", "newphotos", "ordertext", "quote", "markets",
               "logs", "plugins"]
#  Four jobs, in the order a batch goes through them: sell something, make the
#  batch, deal with the aftermath, photograph the cards. The staging, import
#  and wiring panels are no longer offered here - the pipeline does that work
#  itself now, and anything it missed has its own re-run - but they are still
#  built (PANEL_ORDER, PANEL_BUILDERS) so an old shortcut or a plugin that
#  opens one by id keeps working.
GROUPS_FULL = [("Sell to a customer", ["ordertext", "quote"]),
               ("Sell a new batch", ["pipeline", "combine", "ebayfill",
                                     "markets"]),
               ("After a sale", ["sold", "checklist", "orderedit", "ordersheet"]),
               #  One section per place, because comparing and editing are the
               #  same job: your website first (its products, their SKUs and,
               #  later, the words they are missing), then the shop, then the
               #  two sites the app can only read. Finding a CS listing and
               #  archiving the ones at zero live inside the shop's place.
               #  Replacing a card's pictures ends the section rather than
               #  hiding in the shop's place: it writes to the website first
               #  and then to the shop, so it belongs to no single one of
               #  them - and a seller looking for it looked under Edit stock.
               ("Edit stock", ["woostock", "stock", "editfb", "editeb",
                               "newphotos"])]


#: Panels that belong *inside* another group's tab without being a task of
#: their own. The shop's place in Edit stock is the whole of the shop's own
#: editing - comparing, finding one listing, sweeping the zeros, squaring a
#: photo and re-pointing the photos that are already hosted - so the tabs view
#: stacks those inside the one tab, where the task menu reaches them from the
#: buttons on the panel itself. Without the add-on none of them exists.
#:
#: Replacing a card's pictures is NOT in here. It used to be, and that is where
#: it could not be found: the job writes to the website first and to the shop
#: after, so it is not the shop's own work, and a seller looking for "replace
#: the photos" looked under Edit stock and saw only the per-site panels. It is
#: a panel of its own in that section now, in both the tabs and the task menu.
TAB_EXTRA = {"Edit stock": ["csedit", "zerostock", "square", "rerun"]}


def groups_for(has_cs):
    """Compact task groups. Settings, plugins, and logs live in the menu bar.

    Without the CanadianShopper add-on, its API steps disappear and the
    pipeline writes import files for manual upload instead.
    """
    if has_cs:
        return GROUPS_FULL
    #  eBay and Facebook need none of the plugin - they are read with a
    #  signed-in session - so their half of the Edit stock section is offered
    #  in the core menu too. Only the shop's own place needs the plugin.
    #  With the add-on the photo tools live inside the shop's place in Edit
    #  stock, where the shop's photos are. Without it there is no shop place
    #  to put them in, and squaring a photo and replacing a card's pictures
    #  need no plugin - so they go at the top of the same Edit stock section
    #  rather than back into a section of their own. A "Photos" section was a
    #  fifth heading for two buttons that are stock work, and it appeared
    #  exactly when the add-on was not seen - which is the case a bare
    #  checkout and a first run both hit.
    return [("Sell to a customer", ["ordertext", "quote"]),
            ("Sell a new batch", ["pipeline", "combine", "ebayfill",
                                  "markets"]),
            ("After a sale", ["sold", "checklist", "orderedit", "ordersheet"]),
            ("Edit stock", ["woostock", "square", "newphotos", "editfb",
                            "editeb"])]
TITLES = {
    "cookie": "User settings",
    "pipeline": "Run the card pipeline (new batch)",
    "combine": "Combine CSVs into import batches",
    "ebayfill": "Fill your eBay store",
    "stage": "Stage the photos for the batch",
    "importpanel": "Import drafts / publish ready items",
    "wire": "Wire the photos (after the import)",
    "rerun": "Re-point photos",
    "sold": "A card sold - mark it everywhere",
    "checklist": "The tick-off checklist",
    "woostock": "Edit stock - WooCommerce",
    "stock": "Edit stock - CanadianShopper",
    "editfb": "Edit stock - Facebook",
    "editeb": "Edit stock - eBay",
    "csedit": "Find and edit a CanadianShopper listing",
    "zerostock": "Archive CanadianShopper listings already at 0",
    "orderedit": "Edit a WooCommerce order",
    "ordersheet": "Print an order as a PDF",
    "square": "Square up a photo (manual upload)",
    "plugins": "Plugins",
    "newphotos": "Replace a card's photos",
    "ordertext": "Make an order from a card list",
    "quote": "Make a quote for a customer",
    "markets": "Re-run a marketplace step",
    "logs": "Logs and reports",
}
MENU_LABELS = {
    "cookie": "User settings",
    "pipeline": "Run the card pipeline",
    "combine": "Combine CSVs",
    "ebayfill": "Fill the eBay store",
    "stage": "Stage the photos",
    "importpanel": "Import / publish drafts",
    "wire": "Wire the photos",
    "rerun": "Re-point photos",
    "sold": "A card sold",
    "checklist": "The checklist",
    "woostock": "WooCommerce",
    "stock": "CanadianShopper",
    "editfb": "Facebook",
    "editeb": "eBay",
    "csedit": "Find a CS listing",
    "zerostock": "Archive listings at 0",
    "orderedit": "Edit an order",
    "ordersheet": "Print an order",
    "square": "Square up a photo",
    "newphotos": "Replace card photos",
    "ordertext": "Order from a text list",
    "quote": "Quote for a customer",
    "markets": "Re-run a marketplace",
    "logs": "Logs & reports",
    "plugins": "Plugins",
}
BLURBS = {
    "cookie": "Set your store, AI, marketplace, and folder preferences; manage connections.",
    "pipeline": "Turn card scans and AI descriptions into listing files.",
    "combine": "Merge the month's CSVs into 500-row import files.",
    "ebayfill": "Pick the dearest cards that are not on eBay yet, up to your limit, and open the page that lists them.",
    "stage": "Square + host fronts and backs, rewrite the CSVs into cs-ready.",
    "importpanel": "Import the staged CSV on CanadianShopper, then preview drafts and publish ready items directly from Alex Collect.",
    "wire": "Attach the back photos and fix the main images after an import.",
    "rerun": "CanadianShopper plugin: restore cached front/back photos after an import. No Woo export or image uploads needed; preview before applying.",
    "sold": "Record where the sale happened and follow up on the other listings.",
    "checklist": "See what is still outstanding and tick it off.",
    "editfb": "Compare stock with Facebook and mark what needs changing "
              "there, without changing anything on either site.",
    "editeb": "Compare stock with eBay and mark what needs changing there, "
              "without changing anything on either site.",
    "woostock": "The website's own products: check the SKUs that hold a "
                "printing back, and fill in the brand, keyword, category, SKU "
                "and tags a product is missing - from its own title, one "
                "field at a time, shown before it is written.",
    "stock": "Find the cards whose counts disagree between your website "
             "and CanadianShopper, sort the list, and fix what needs it.",
    "csedit": "Search CanadianShopper by card name, then rename, reprice, "
              "recount, put a listing back on sale or archive it.",
    "zerostock": "Sweep: archive everything sitting at quantity 0.",
    "orderedit": "Switch pickup to shipping, revise a rate or discount a "
                 "product, then email the customer the appropriate link.",
    "ordersheet": "Find an order by its number, the customer's name, or a "
                  "card's name, and print it with a picture of every card.",
    "square": "Pad a photo onto a white square for a manual dashboard upload.",
    "plugins": "Install and manage optional plugins.",
    "newphotos": "Photograph a card - or an order's cards, nine at a time - and refresh its pages.",
    "ordertext": "Paste the list a customer texted you and turn it into a website order.",
    "quote": "Price cards for a customer, print the quote as a PDF, and make it an order when they say yes.",
    "markets": "Redo just one marketplace (Woo, CanadianShopper, Facebook, eBay) without repeating the AI or image steps.",
    "logs": "Where every run is recorded.",
}


def action_bar(app, parent=None):
    """The strip above the page that does not scroll with it.

    A panel that puts its title row in here keeps its buttons in view however
    far down the page the reader is - the scrolling area is packed below this
    strip, so the header cannot be scrolled away. It is created only when a
    panel asks for it, so pages that do not pin anything keep every pixel.
    """
    bar = getattr(app, "_action_bar", None)
    try:
        if bar is not None and bar.winfo_exists():
            return bar
    except Exception:
        pass
    body = getattr(app, "body", None)
    if body is None or parent is None:
        return None
    try:
        bar = ttk.Frame(body)
        where = {"fill": "x", "side": "top", "padx": 6, "pady": (2, 3)}
        mode_frame = getattr(app, "_mode_frame", None)
        if mode_frame is not None and mode_frame is not body:
            where["before"] = mode_frame
        bar.pack(**where)
    except Exception:
        return None
    app._action_bar = bar
    return bar


def panel_header(parent, app, pid, with_doc=True, pin=False):
    """Title and its help button on one row; the help opens right below it.

    Two earlier arrangements were wrong for the same reason. The help used to
    sit under the title as eight lines of always-on prose, which pushed the
    buttons it explains off the bottom of the window; then it went to the
    bottom edge with its button, which meant the button that opens it was
    itself at the bottom of the panel, several screens below the title on a
    long one.

    Now the button sits beside the title, where a reader looks for "more about
    this", and the text it opens appears directly beneath that row - so
    clicking it always shows something at the point where the click happened.
    It still starts folded: a panel is opened to do something with it.
    """
    core = not getattr(app, "cs_addon", True)
    titles = TITLES
    docs = {**DOCS, **(DOCS_CORE if core else {})}
    #  Inside a section the frame itself carries the title, and printing it
    #  again would give the panel two headings a few pixels apart.
    sectioned = getattr(parent, "_section_titled", False)
    #  A wizard page already has its own step heading, so pinning the panel's
    #  title above it would stack two headings and put the button above the
    #  step it belongs to.
    pinned = (pin and not getattr(parent, "_wizard_page", False) and
              action_bar(app, parent) is not None)
    holder = action_bar(app, parent) if pinned else parent
    top = ttk.Frame(holder)
    top.pack(fill="x", pady=(0, 2))
    parent._title_row = top
    if not sectioned:
        ttk.Label(top, text=titles[pid], style="H2.TLabel").pack(side="left")
    if with_doc:
        text = docs.get(pid, DOCS.get(pid, "")).strip()
        #  Builders put their own explanations here (panel_note), so they end
        #  up below the work rather than between it and the title.
        notes = ttk.Frame(parent)
        notes.pack(side="bottom", fill="x", pady=(4, 0))
        #  The help lives in its own frame under the title row, and closing it
        #  takes the whole frame away. Hiding just the text used to leave the
        #  frame behind holding the space the text had taken, so the panel
        #  kept a gap where the words had been.
        held = ttk.Frame(parent)
        doc = ttk.Label(held, text=text, style="Dim.TLabel", wraplength=760,
                        justify="left")
        doc.pack(fill="x")
        open_now = pid in getattr(app, "_docs_open", set())

        def open_help():
            """Put the help right under the title row.

            The row is only a sibling of the help when the panel is not
            pinned. A pinned row lives in the strip above the page, and
            asking Tk to pack after a widget in another container raises -
            which is how the button on User Settings came to do nothing at
            all. There the help goes to the top of the page instead, which is
            still directly under the strip and so still under the title.
            """
            if held.master is top.master:
                held.pack(fill="x", pady=(0, 3), after=top)
                return
            siblings = [w for w in parent.winfo_children() if w is not held]
            if siblings:
                held.pack(fill="x", pady=(0, 3), before=siblings[0])
            else:
                held.pack(fill="x", pady=(0, 3))

        def toggle():
            showing = pid in getattr(app, "_docs_open", set())
            if showing:
                app._docs_open = getattr(app, "_docs_open", set()) - {pid}
                held.pack_forget()
                help_button.configure(text="What this panel does")
                return
            app._docs_open = getattr(app, "_docs_open", set()) | {pid}
            #  A Tk error here would leave the button doing nothing, which is
            #  exactly the failure this is fixing - so it is never silent.
            try:
                open_help()
                help_button.configure(text="Hide this help")
            except Exception as exc:
                app._docs_open = getattr(app, "_docs_open", set()) - {pid}
                messagebox.showwarning(
                    "Could not show the help",
                    "The explanation could not be shown in this window:\n%s"
                    % exc, parent=app)

        help_button = ttk.Button(top, text="Hide this help" if open_now else
                                 "What this panel does", command=toggle)
        help_button.pack(side="right")
        if open_now:
            try:
                open_help()
            except Exception:
                pass
        parent._notes_frame = notes
        parent._help_frame = held
        app._doc_label = doc          # the text itself, for tests and reading
        app._doc_button = help_button
    return top


def panel_section(parent, app, pid, expand=True):
    """Build one panel inside its own bordered, titled section.

    The tabs view used to stack a group's panels one after another with
    nothing between them but a heading, so five panels read as one long page
    and it was hard to tell where one job ended and the next began. Each panel
    now lives in its own groove-bordered box, the panel's own title on the
    border, a gap between boxes - so scrolling the group still shows several
    panels, but every one of them is visibly its own thing.
    """
    section = ttk.LabelFrame(parent, text=TITLES[pid],
                             style="PanelSection.TLabelframe",
                             padding=(8, 4, 8, 6))
    section.pack(fill="both" if expand else "x", expand=expand,
                 padx=2, pady=(0, 10))
    section._section_titled = True      # panel_header keeps its heading off
    PANEL_BUILDERS[pid](section, app)
    attach_tooltips(section)
    return section


SETTINGS_DOCS = {
    "startup": (
        "Which view opens when Alex Collect starts. The task menu is the "
        "shortest way to a job; the tabs view shows a whole group of panels at "
        "once; the wizard is for a first run. It can be changed at any time "
        "from the View menu."),
    "store": (
        "The store itself and the AI chat page. Store name, currency prefix, "
        "currency name, description word count and tag count are substituted "
        "into the AI prompts as {{STORE_NAME}}, {{CURRENCY_PREFIX}} and so on, "
        "so changing them changes what the AI is asked for. The browser choice "
        "is used for every page Alex Collect opens; \"Ask me the first "
        "time\" means it asks once and remembers. Nothing here is uploaded or "
        "written to the shop."),
    "store_pages": (
        "Three shortcuts that save this form first, then open a page: the "
        "WordPress media uploader, your AI chat, and woo-keys.txt itself. They "
        "only open a page - no listing, photo or product is changed."),
    "custom_ai": (
        "Extra copy-to-clipboard buttons for the pipeline dialog. Each one "
        "needs a name, a hover note and the command text, and they accept the "
        "same {{STORE_NAME}}, {{CURRENCY_PREFIX}}, {{CURRENCY_NAME}}, "
        "{{DESCRIPTION_MIN_WORDS}}, {{TAG_COUNT}} and {{LISTING_CONTEXT}} "
        "placeholders as the built-in prompts. A custom button copies its "
        "command - it never sends anything to the AI by itself."),
    "markets": (
        "The pages opened after a sale and by the photo panels: your eBay "
        "active listings, the Facebook selling page, and the CanadianShopper "
        "vendor page. They are only opened in the browser."),
    "ebay": (
        "Defaults for the generated eBay Quick List page. The template URLs "
        "point at the HTML you already use; the defaults fill in the fields an "
        "AI answer does not name. Nothing is submitted to eBay from this app - "
        "the page is a copy-and-drag helper."),
    "ebay_variations": (
        "The eBay variations template opened alongside a card set handoff. "
        "Change the address here, or leave it blank to disable opening it. "
        "The supplied link edits the template; listing remains manual."),
    "facebook": (
        "The columns of the Facebook workbook. The templates accept "
        "{placeholders} filled in per card from the live feed; the description "
        "is the long text, and its {product_url} is filled with each card's "
        "own address. Leave the price template as {price} to use the feed's "
        "price."),
    "cs_csv": (
        "Defaults for the CanadianShopper import CSV that the pipeline writes: "
        "category, where it ships from, and the shipping defaults. They are "
        "written into the CSV as column values, so the import needs no editing "
        "afterwards."),
    "folders": (
        "Where the tools write and where the scans are read from. The batch "
        "folder holds card_pipeline.py and its outputs; the scanner folder is "
        "where the scan dialog opens; the quotes folder is where the quote "
        "panel saves each quote and its PDF, and blank keeps them in the "
        "app's own quotes folder. All are used by the GUI and by the "
        "command-line tools."),
    "cs_login": (
        "The CanadianShopper session cookie from a signed-in browser. It is a "
        "live login: it is stored locally in this folder, it can change stock "
        "on that site, and it should not be shared. Refresh it when the plugin "
        "reports that authentication has expired. Without the plugin none of "
        "these controls appear and CanadianShopper stays a manual import."),
}


def settings_section(app, parent, key, title, doc=""):
    """One titled group of settings, with its own explanation button.

    The settings page is ten unrelated jobs in one form - the store address,
    the AI page, the Facebook templates, the eBay defaults, the folders - and
    one explanation for the whole page described none of them well. Each group
    now has its own heading, its own rule underneath it, and its own "What
    this panel does" button for the part it actually covers.
    """
    section = ttk.Frame(parent)
    section.pack(fill="x", pady=(0, 2))
    header = ttk.Frame(section)
    header.pack(fill="x", pady=(8, 3))
    ttk.Label(header, text=title, style="H2.TLabel").pack(side="left")
    body = ttk.Frame(section)
    body.pack(fill="x")
    if doc:
        held = ttk.Frame(section)
        label = ttk.Label(held, text=doc, style="Dim.TLabel", wraplength=740,
                          justify="left")
        label.pack(fill="x")
        open_now = key in getattr(app, "_docs_open", set())
        #  The command is bound through a lambda because toggle() is defined
        #  below it - and a button whose command is set afterwards is exactly
        #  the bug this page already had once.
        button = ttk.Button(header, text="Hide this help" if open_now else
                            "What this panel does",
                            command=lambda: toggle())

        def toggle():
            showing = key in getattr(app, "_docs_open", set())
            if showing:
                app._docs_open = (getattr(app, "_docs_open", set()) -
                                  {key})
                held.pack_forget()
                button.configure(text="What this panel does")
            else:
                app._docs_open = getattr(app, "_docs_open", set()) | {key}
                held.pack(fill="x", pady=(0, 3), before=body)
                button.configure(text="Hide this help")

        button.pack(side="right")
        if open_now:
            held.pack(fill="x", pady=(0, 3), before=body)
        app._doc_labels = list(getattr(app, "_doc_labels", [])) + [label]
        app._doc_buttons = list(getattr(app, "_doc_buttons", [])) + [button]
        section._help_frame = held
        section._doc_button = button
    ttk.Separator(section).pack(fill="x", pady=(7, 0))
    return body


def panel_note(parent, text, wraplength=780):
    """An explanation, in the panel's help area below the actions.

    Anything the panel needs to *say* goes here rather than above the buttons:
    reading is what you do after the job, not before it.
    """
    holder = getattr(parent, "_notes_frame", parent)
    label = ttk.Label(holder, text=text, style="Dim.TLabel",
                      wraplength=wraplength, justify="left")
    label.pack(anchor="w", pady=(1, 0))
    return label


class ProgressWindow:
    """A small "working..." window for a step that takes seconds.

    Splitting a high-resolution scan is slow, and the app used to do it with
    nothing on screen at all: no dialog, no bar, no change - which is exactly
    what a hung program looks like. This puts the step on screen and moves a
    bar as it goes, pumping the event loop so Windows keeps painting the
    window instead of greying it out as "Not Responding".

    It never blocks and it never fails the job: anything it cannot draw (a
    headless test run, a window that will not open) is dropped on the floor,
    because a progress display must not be able to stop the work.
    """

    def __init__(self, parent, title="Working...", text="", total=None):
        self.window = None
        self.bar = None
        self.label = None
        try:
            self.window = tk.Toplevel(parent)
            self.window.title(title)
            self.window.transient(parent)
            self.window.resizable(False, False)
            try:
                self.window.grab_set()
            except Exception:
                pass
            frame = ttk.Frame(self.window, padding=14)
            frame.pack(fill="both", expand=True)
            self.label = ttk.Label(frame, text=text or title, wraplength=420,
                                   justify="left")
            self.label.pack(anchor="w", pady=(0, 8))
            mode = "determinate" if total else "indeterminate"
            self.bar = ttk.Progressbar(frame, length=380, mode=mode,
                                       maximum=100)
            self.bar.pack(fill="x")
            self.window.geometry("+%d+%d" % self._corner(parent))
            if total:
                self.bar.configure(value=0)
            else:
                try:
                    self.bar.start(12)
                except Exception:
                    pass
            self.pump()
        except Exception:
            self.window = None

    @staticmethod
    def _corner(parent):
        """Near the middle, so it is noticed without covering the window."""
        try:
            x = parent.winfo_rootx() + max(0, (parent.winfo_width() - 440) // 2)
            y = parent.winfo_rooty() + max(0, (parent.winfo_height() - 120) // 2)
            return int(x), int(y)
        except Exception:
            return 200, 200

    def pump(self):
        """Let Tk draw and answer the OS, without entering its main loop."""
        try:
            self.window.update_idletasks()
            self.window.update()
        except Exception:
            pass

    def step(self, text=None, done=None, total=None):
        """Say what is happening now, and how far along it is."""
        if self.window is None:
            return
        try:
            if text:
                self.label.configure(text=text)
            if done is not None and total:
                self.bar.configure(mode="determinate", maximum=total,
                                   value=done)
        except Exception:
            pass
        self.pump()

    def close(self):
        try:
            if self.bar is not None:
                self.bar.stop()
        except Exception:
            pass
        try:
            if self.window is not None:
                self.window.destroy()
        except Exception:
            pass
        self.window = None


# ---- individual panel builders (parent = container frame) ----------------

def build_cookie(parent, app):
    #  Pinned: the settings page is the longest form in the app, and its Save
    #  button used to be at the very bottom of it - so saving meant scrolling
    #  past every field first. The title row goes in the strip above the page
    #  and the Save button sits on that row, so both stay put as the fields
    #  scroll underneath.
    #  No panel-wide explanation: each group below has its own, next to the
    #  fields it describes. One button for ten unrelated jobs explained none
    #  of them.
    panel_header(parent, app, "cookie", pin=True, with_doc=False)
    #  This page owns its help per section, so it starts the list afresh
    #  rather than adding to whatever the last panel left behind.
    app._doc_buttons = []
    app._doc_labels = []
    #  The sections go straight into the page. This used to add a second
    #  scroll area inside the page's own, and a nested canvas only claims the
    #  height its own widgets ask for - so the settings stopped a third of the
    #  way down the window and the rest of it sat empty above the console.
    page = ttk.Frame(parent)
    page.pack(fill="both", expand=True)
    box = page

    def group(key, title):
        """Start a section; everything packed into ``box`` after this goes in it."""
        nonlocal box
        box = settings_section(app, page, key, title,
                               SETTINGS_DOCS.get(key, ""))
        return box

    fields = {}
    app._user_setting_vars = fields
    def field_row(container, row, label, key, width=68, hint=None):
        ttk.Label(container, text=label).grid(row=row, column=0, sticky="w",
                                              padx=(0, 5), pady=1)
        var = tk.StringVar(master=container,
                           value=str(app.settings.get(key, "")))
        fields[key] = var
        ttk.Entry(container, textvariable=var, width=width).grid(
            row=row, column=1, sticky="ew", padx=2, pady=1)
        if hint:
            ttk.Label(container, text=hint, style="Dim.TLabel").grid(
                row=row + 1, column=1, sticky="w", padx=2, pady=(0, 2))
        return var

    group("startup", "When Alex Collect opens")
    startup_var = tk.StringVar(
        master=box, value=app.settings.get("startup_mode", "menu"))
    startup_row = ttk.Frame(box)
    startup_row.pack(fill="x", pady=(0, 3))
    ttk.Label(startup_row, text="Startup view:").pack(side="left")
    ttk.Combobox(startup_row, textvariable=startup_var, state="readonly",
                 values=("menu", "tabs", "wizard"), width=14).pack(
                     side="left", padx=6)

    group("store", "Store and AI")
    general = ttk.Frame(box)
    general.pack(fill="x", pady=(1, 4))
    general.columnconfigure(1, weight=1)
    store_var = field_row(general, 0, "Store name (used in AI prompts):",
                          "store_name")
    currency_prefix_var = field_row(general, 1, "Price currency prefix:",
                                    "currency_prefix", width=18)
    currency_name_var = field_row(general, 2, "Currency name:",
                                  "currency_name")
    description_words_var = field_row(
        general, 3, "Minimum AI description words:", "description_min_words",
        width=12)
    tag_count_var = field_row(general, 4, "AI tags per product:",
                              "tag_count", width=12)
    listing_context_var = field_row(
        general, 5, "AI listing-specific notes:", "listing_context")
    woo_var = field_row(general, 6, "WooCommerce site URL:", "woo_site_url",
                        hint="Example: https://shop.example.com")
    ai_var = field_row(general, 8, "AI chat page URL:", "ai_agent_url")
    browser_row = ttk.Frame(general)
    browser_row.grid(row=9, column=0, columnspan=2, sticky="ew", pady=2)
    ttk.Label(browser_row, text="Browser for webpages opened by Alex Collect:").pack(
        side="left")
    browser_choices = available_browsers()
    browser_labels = [label for _key, label in browser_choices]
    browser_labels.insert(0, "Ask me the first time")
    saved_browser = app.settings.get("browser_name", "")
    browser_value = (browser_label(saved_browser) if saved_browser else
                     "Ask me the first time")
    browser_var = tk.StringVar(master=browser_row, value=browser_value)
    ttk.Combobox(browser_row, textvariable=browser_var,
                 values=browser_labels, state="readonly", width=26).pack(
                     side="left", padx=6)
    fields["browser_name"] = browser_var
    feed_var = field_row(general, 11, "Product feed URL (optional override):",
                         "woo_feed_url")
    refresh_var = field_row(general, 12, "Feed refresh URL (optional override):",
                            "woo_feed_refresh_url")

    group("store_pages", "Open the store pages")
    row = ttk.Frame(box)
    row.pack(fill="x", pady=(0, 4))
    def open_media_page():
        if not save_user_settings():
            return
        url = site_admin_url("wp-admin/media-new.php", app.settings)
        if not url:
            messagebox.showinfo("WooCommerce site URL needed",
                                "Set and save your WooCommerce site URL first.")
            return
        app.open_webpages([url])
        output_dir = Path(app.settings.get("pipeline_dir") or str(WORK)) / "output"
        try:
            output_dir.mkdir(parents=True, exist_ok=True)
            open_path(output_dir)
        except OSError as exc:
            log("could not open output image folder %s: %s" % (output_dir, exc))
    def open_ai_page():
        if not save_user_settings():
            return
        url = normalize_web_url(app.settings.get("ai_agent_url", ""))
        if not url:
            messagebox.showinfo("AI page URL needed",
                                "Set and save your AI chat page URL first.")
            return
        app.open_webpages([url])
    ttk.Button(row, text="Open WordPress media upload",
               command=open_media_page).pack(side="left")
    ttk.Button(row, text="Save & open AI page",
               command=open_ai_page).pack(side="left", padx=(6, 0))
    ttk.Button(row, text="Open WooCommerce API keys",
               command=lambda: open_woo_keys_file(app, fields["woo_site_url"].get())
               ).pack(side="left", padx=(6, 0))

    group("custom_ai", "Custom AI commands")
    custom_frame = ttk.Frame(box)
    custom_frame.pack(fill="x", pady=(0, 6))
    custom_frame.columnconfigure(1, weight=1)
    custom_items = [dict(item) for item in custom_ai_commands(app.settings)]
    custom_list = tk.Listbox(custom_frame, height=5, width=28,
                             exportselection=False)
    custom_list.grid(row=0, column=0, rowspan=5, sticky="nsw", padx=(0, 8))
    custom_name_var = tk.StringVar(master=custom_frame)
    custom_tip_var = tk.StringVar(master=custom_frame)
    ttk.Label(custom_frame, text="Button name:").grid(
        row=0, column=1, sticky="w")
    custom_name_entry = ttk.Entry(custom_frame, textvariable=custom_name_var)
    custom_name_entry.grid(row=0, column=2, sticky="ew", padx=3, pady=1)
    ttk.Label(custom_frame, text="Hover note:").grid(
        row=1, column=1, sticky="w")
    ttk.Entry(custom_frame, textvariable=custom_tip_var).grid(
        row=1, column=2, sticky="ew", padx=3, pady=1)
    ttk.Label(custom_frame, text="AI command:").grid(
        row=2, column=1, sticky="nw")
    custom_prompt_text = tk.Text(custom_frame, height=6, wrap="word")
    custom_prompt_text.grid(row=2, column=2, sticky="ew", padx=3, pady=1)
    custom_frame.columnconfigure(2, weight=1)

    def refresh_custom_list(selected=None):
        custom_list.delete(0, "end")
        for item in custom_items:
            custom_list.insert("end", item["name"])
        if selected is not None and 0 <= selected < len(custom_items):
            custom_list.selection_set(selected)
            custom_list.activate(selected)
            custom_list.see(selected)
            load_custom_item()

    def load_custom_item(_event=None):
        selection = custom_list.curselection()
        if not selection:
            return
        item = custom_items[selection[0]]
        custom_name_var.set(item["name"])
        custom_tip_var.set(item.get("tooltip", ""))
        custom_prompt_text.delete("1.0", "end")
        custom_prompt_text.insert("1.0", item["prompt"])

    def clear_custom_fields():
        custom_list.selection_clear(0, "end")
        custom_name_var.set("")
        custom_tip_var.set("")
        custom_prompt_text.delete("1.0", "end")
        custom_name_entry.focus_set()

    def save_custom_item():
        name = custom_name_var.get().strip()
        tooltip_text = custom_tip_var.get().strip()
        prompt_text = custom_prompt_text.get("1.0", "end-1c").strip()
        if not name or not prompt_text:
            messagebox.showwarning(
                "Custom command needs a name and prompt",
                "Enter a button name and the AI command text.", parent=app)
            return
        selected = custom_list.curselection()
        index = selected[0] if selected else None
        for i, item in enumerate(custom_items):
            if i != index and item["name"].casefold() == name.casefold():
                messagebox.showwarning(
                    "Duplicate command name",
                    "Each custom AI button needs a different name.", parent=app)
                return
        record = {"id": custom_items[index]["id"] if index is not None else
                         uuid.uuid4().hex,
                  "name": name,
                  "tooltip": tooltip_text or
                             "Custom AI command. Copies this command to the clipboard.",
                  "prompt": prompt_text}
        if index is None:
            custom_items.append(record)
            index = len(custom_items) - 1
        else:
            custom_items[index] = record
        refresh_custom_list(index)

    def remove_custom_item():
        selected = custom_list.curselection()
        if not selected:
            return
        index = selected[0]
        custom_items.pop(index)
        refresh_custom_list(min(index, len(custom_items) - 1)
                            if custom_items else None)
        if not custom_items:
            clear_custom_fields()

    ttk.Button(custom_frame, text="New command", command=clear_custom_fields).grid(
        row=3, column=1, sticky="w", padx=2, pady=3)
    ttk.Button(custom_frame, text="Add / update button",
               command=save_custom_item).grid(row=3, column=2, sticky="w",
                                               padx=3, pady=3)
    ttk.Button(custom_frame, text="Remove selected",
               command=remove_custom_item).grid(row=4, column=1, sticky="w",
                                                 padx=2, pady=1)
    custom_list.bind("<<ListboxSelect>>", load_custom_item)
    refresh_custom_list()
    app._custom_ai_editor = {
        "items": custom_items, "list": custom_list,
        "name": custom_name_var, "tooltip": custom_tip_var,
        "prompt": custom_prompt_text, "add": save_custom_item,
        "remove": remove_custom_item,
    }

    group("markets", "Marketplace pages")
    market = ttk.Frame(box)
    market.pack(fill="x", pady=(1, 4))
    market.columnconfigure(1, weight=1)
    field_row(market, 0, "eBay active listings URL:", "ebay_selling_url")
    #  Stock comparison reads these pages. The label says which one, because
    #  the create-a-listing page is the one a person lands on first and it has
    #  no stock on it at all.
    field_row(market, 1, "Facebook selling page URL:",
              "facebook_selling_url")
    field_row(market, 2, "CanadianShopper vendor page URL:",
              "canadianshopper_store_url")
    #  The page the exported CSVs are uploaded through. Kept apart from the
    #  selling page above: one is read for stock, the other is written to.
    field_row(market, 3, "Facebook bulk-create page URL:",
              "facebook_bulk_create_url")

    group("ebay", "eBay Quick List handoff")
    ebay_box = ttk.Frame(box)
    ebay_box.pack(fill="x", pady=(1, 4))
    ebay_box.columnconfigure(1, weight=1)
    ebay_quicklist_var = tk.BooleanVar(
        master=ebay_box,
        value=bool(app.settings.get("ebay_quicklist_enabled", True)))
    ttk.Checkbutton(
        ebay_box,
        text="Ask which cards to prepare for eBay after each card-listing run",
        variable=ebay_quicklist_var).grid(
            row=0, column=1, sticky="w", padx=3, pady=2)
    #  How many cards "Fill your eBay store" may choose. It is the account's
    #  own ceiling - 250 on a free store - so it is asked for once here and
    #  read by that panel, which shows the same number beside its button.
    field_row(ebay_box, 1, "Active listings the account allows:",
              "ebay_listing_limit", width=8,
              hint="250 on a free eBay store; used to work out how many cards "
                   "are still worth listing.")
    field_row(ebay_box, 2, "Football template URL:", "ebay_template_football_url")
    field_row(ebay_box, 3, "Baseball template URL:", "ebay_template_baseball_url")
    field_row(ebay_box, 4, "Hockey template URL:", "ebay_template_hockey_url")
    field_row(ebay_box, 5, "Basketball template URL (optional):",
              "ebay_template_basketball_url")
    field_row(ebay_box, 6, "Default template URL:", "ebay_template_default_url")
    field_row(ebay_box, 7, "Image URL base (optional):", "ebay_image_base_url")
    field_row(ebay_box, 8, "Default condition:", "ebay_default_condition")
    field_row(ebay_box, 9, "Default year:", "ebay_default_year")
    field_row(ebay_box, 10, "Default manufacturer:", "ebay_default_manufacturer")
    field_row(ebay_box, 11, "Default card number:", "ebay_default_card_number")
    field_row(ebay_box, 12, "Default player:", "ebay_default_player")
    field_row(ebay_box, 13, "Default set:", "ebay_default_set")
    field_row(ebay_box, 14, "Default grade:", "ebay_default_grade")
    field_row(ebay_box, 15, "Default autographed value:",
              "ebay_default_autographed")
    field_row(ebay_box, 16, "Fallback description:", "ebay_default_description")
    ttk.Label(ebay_box, text=(
        "The eBay helper gathers copyable/draggable listing details and opens "
        "the selected sport template(s). It does not submit or publish listings."),
        style="Dim.TLabel", wraplength=720, justify="left").grid(
            row=17, column=1, sticky="w", padx=3, pady=(0, 3))

    group("ebay_variations", "eBay card set handoff")
    variations_box = ttk.Frame(box)
    variations_box.pack(fill="x", pady=(1, 4))
    variations_box.columnconfigure(1, weight=1)
    field_row(variations_box, 0, "Variations template URL:",
              "ebay_variations_template_url",
              hint="Opened when a card set handoff is created. Blank disables opening it.")
    ttk.Label(variations_box, text=(
        "The template opens separately from the handoff page. The supplied URL "
        "edits your eBay template; creating and publishing a listing is manual."),
        style="Dim.TLabel", wraplength=720, justify="left").grid(
            row=1, column=1, sticky="w", padx=3, pady=(0, 3))

    group("facebook", "Facebook Marketplace export fields")
    facebook_box = ttk.Frame(box)
    facebook_box.pack(fill="x", pady=(1, 4))
    facebook_box.columnconfigure(1, weight=1)
    field_row(facebook_box, 0, "Title template:",
              "facebook_feed_title_template")
    field_row(facebook_box, 1, "Price template:",
              "facebook_feed_price_template", width=28)
    field_row(facebook_box, 2, "Condition:", "facebook_feed_condition",
              width=28)
    field_row(facebook_box, 3, "Category:", "facebook_feed_category")
    field_row(facebook_box, 4, "Product ID template:",
              "facebook_feed_id_template", width=40)
    field_row(facebook_box, 5, "Image URL template:",
              "facebook_feed_image_link_template", width=60)
    ttk.Label(facebook_box, text="Description template:").grid(
        row=6, column=0, sticky="nw", padx=(0, 6), pady=2)
    description_template = tk.Text(facebook_box, height=4, wrap="word")
    description_template.grid(row=6, column=1, sticky="ew", padx=3, pady=2)
    description_template.insert(
        "1.0", str(app.settings.get("facebook_feed_description_template", "")))
    fields["facebook_feed_description_template"] = description_template
    ttk.Label(facebook_box, text=(
        "Placeholders: {title}, {description}, {product_url}, {price}, {id}, "
        "{image_link}. Leave Price template as {price} to use the live-feed "
        "price."), style="Dim.TLabel",
        wraplength=720, justify="left").grid(
            row=7, column=1, sticky="w", padx=3, pady=(0, 3))

    group("cs_csv", "CanadianShopper CSV defaults")
    cs_config = ttk.Frame(box)
    cs_config.pack(fill="x", pady=(1, 4))
    cs_config.columnconfigure(1, weight=1)
    field_row(cs_config, 0, "Category:", "canadianshopper_category")
    field_row(cs_config, 1, "Ship-from province/region:",
              "canadianshopper_ship_from_province", width=16)
    field_row(cs_config, 2, "Flat shipping amount:",
              "canadianshopper_shipping_flat", width=16)
    cs_free_var = tk.BooleanVar(
        master=cs_config,
        value=bool(app.settings.get("canadianshopper_free_shipping", False)))
    ttk.Checkbutton(cs_config, text="Offer free shipping by default",
                    variable=cs_free_var).grid(row=3, column=1, sticky="w",
                                               padx=3, pady=2)
    field_row(cs_config, 4, "Handling days:",
              "canadianshopper_handling_days", width=16)
    field_row(cs_config, 5, "Transit days:",
              "canadianshopper_transit_days", width=16)

    group("folders", "Working folders")
    grid = ttk.Frame(box)
    grid.pack(fill="x", pady=(1, 4))
    grid.columnconfigure(1, weight=1)
    app._pipeline_var = tk.StringVar(
        master=grid, value=app.settings.get("pipeline_dir", str(WORK)))
    app._scan_var = tk.StringVar(
        master=grid, value=app.settings.get("scan_dir", DEFAULT_SCAN_DIR))
    app._quotes_var = tk.StringVar(
        master=grid, value=app.settings.get("quotes_dir", ""))
    fields["pipeline_dir"] = app._pipeline_var
    fields["scan_dir"] = app._scan_var
    fields["quotes_dir"] = app._quotes_var
    app._image_store_var = tk.StringVar(
        master=grid, value=app.settings.get("image_store_dir", ""))
    fields["image_store_dir"] = app._image_store_var
    for r, (label, var, start) in enumerate((
            ("Batch folder (card_pipeline.py):", app._pipeline_var, WORK),
            ("Scanner folder:", app._scan_var, Path.home()),
            ("Quotes folder (blank = the app's own):", app._quotes_var,
             Path.home()),
            ("Older card images go to (blank = ask):",
             app._image_store_var, Path.home()))):
        ttk.Label(grid, text=label).grid(row=r, column=0, sticky="w",
                                         padx=(0, 6), pady=2)
        ttk.Entry(grid, textvariable=var).grid(row=r, column=1, sticky="ew",
                                               padx=3, pady=2)
        def browse_dir(v=var, initial=start):
            directory = filedialog.askdirectory(initialdir=v.get() or str(initial))
            if directory:
                v.set(directory)
        ttk.Button(grid, text="Browse...", command=browse_dir).grid(
            row=r, column=2, padx=(3, 0))

    def setting_value(key):
        widget = fields[key]
        if isinstance(widget, tk.Text):
            return widget.get("1.0", "end-1c").strip()
        return widget.get().strip()

    def save_user_settings():
        template_keys = (
            "facebook_feed_title_template", "facebook_feed_price_template",
            "facebook_feed_description_template", "facebook_feed_id_template",
            "facebook_feed_image_link_template")
        allowed_placeholders = {
            "title", "description", "product_url", "price", "id", "image_link"
        }
        for key in template_keys:
            template = setting_value(key)
            try:
                found = {
                    field.split(".", 1)[0].split("[", 1)[0]
                    for _literal, field, _format, _conversion
                    in string.Formatter().parse(template) if field
                }
            except ValueError:
                found = {"<invalid>"}
            unknown = found - allowed_placeholders
            if unknown:
                messagebox.showwarning(
                    "Invalid Facebook feed template",
                    "%s uses unsupported placeholder(s): %s.\n\nUse only: "
                    "{title}, {description}, {product_url}, {price}, {id}, "
                    "{image_link}." % (key, ", ".join(sorted(unknown)))
                )
                return False

        url_keys = ("woo_site_url", "ai_agent_url", "woo_feed_url",
                    "woo_feed_refresh_url", "ebay_selling_url",
                    "ebay_template_football_url", "ebay_template_baseball_url",
                    "ebay_template_hockey_url", "ebay_template_basketball_url",
                    "ebay_template_default_url", "ebay_variations_template_url",
                    "ebay_image_base_url",
                    "facebook_selling_url", "canadianshopper_store_url",
                    "facebook_bulk_create_url")
        normalized = {}
        for key in url_keys:
            value = fields[key].get().strip()
            if value:
                value = normalize_web_url(value)
                if not value:
                    messagebox.showwarning(
                        "Invalid URL", "Check the URL in the %s field. "
                        "Use an http:// or https:// web address." % key.replace(
                            "_", " "))
                    return False
            normalized[key] = value
        for key, value in normalized.items():
            app.settings[key] = value
        app.settings["startup_mode"] = startup_var.get()
        browser_display = setting_value("browser_name")
        app.settings["browser_name"] = next(
            (key for key, label in available_browsers()
             if label == browser_display), "")
        for key in (
                "facebook_feed_title_template", "facebook_feed_price_template",
                "facebook_feed_condition", "facebook_feed_description_template",
                "facebook_feed_category", "facebook_feed_id_template",
                "facebook_feed_image_link_template"):
            app.settings[key] = setting_value(key)
        for key in (
                "ebay_default_condition", "ebay_default_year",
                "ebay_default_manufacturer", "ebay_default_card_number",
                "ebay_default_player", "ebay_default_set",
                "ebay_default_grade", "ebay_default_autographed",
                "ebay_default_description"):
            app.settings[key] = setting_value(key)
        app.settings["ebay_quicklist_enabled"] = ebay_quicklist_var.get()
        listing_text = fields["ebay_listing_limit"].get().strip()
        try:
            #  Blank is the free-store number, not an error: the field is
            #  filled from the saved setting, and a settings file written
            #  before this setting existed has nothing to fill it with.
            listing_limit = (int(listing_text) if listing_text
                             else ebay_fill.limit_of(""))
            if listing_limit <= 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning(
                "Invalid eBay listing limit",
                "Active listings the account allows must be a positive whole "
                "number - 250 on a free eBay store.")
            return False
        app.settings["ebay_listing_limit"] = listing_limit
        if hasattr(app, "_mode_var"):
            app._mode_var.set(startup_var.get())
        app.settings["store_name"] = store_var.get().strip()
        app.settings["currency_prefix"] = currency_prefix_var.get().strip() or "$"
        app.settings["currency_name"] = currency_name_var.get().strip() or "your currency"
        try:
            description_words = int(description_words_var.get().strip())
            tag_count = int(tag_count_var.get().strip())
            if description_words <= 0 or tag_count <= 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning(
                "Invalid AI prompt settings",
                "Description word count and tag count must be positive whole numbers.")
            return False
        app.settings["description_min_words"] = description_words
        app.settings["tag_count"] = tag_count
        app.settings["listing_context"] = listing_context_var.get().strip()
        app.settings["custom_ai_commands"] = [dict(item)
                                              for item in custom_items]
        try:
            shipping = float(fields["canadianshopper_shipping_flat"].get().strip())
            handling = int(fields["canadianshopper_handling_days"].get().strip())
            transit = int(fields["canadianshopper_transit_days"].get().strip())
            if shipping < 0 or handling < 0 or transit < 0:
                raise ValueError
        except ValueError:
            messagebox.showwarning(
                "Invalid shipping defaults",
                "Shipping must be a non-negative amount; handling and transit "
                "days must be non-negative whole numbers.")
            return False
        app.settings["canadianshopper_shipping_flat"] = "%.2f" % shipping
        app.settings["canadianshopper_handling_days"] = handling
        app.settings["canadianshopper_transit_days"] = transit
        app.settings["canadianshopper_free_shipping"] = cs_free_var.get()
        app.settings["canadianshopper_category"] = fields[
            "canadianshopper_category"].get().strip()
        app.settings["canadianshopper_ship_from_province"] = fields[
            "canadianshopper_ship_from_province"].get().strip()
        app.settings["pipeline_dir"] = app._pipeline_var.get().strip() or str(WORK)
        app.settings["scan_dir"] = app._scan_var.get().strip() or DEFAULT_SCAN_DIR
        app.settings["quotes_dir"] = app._quotes_var.get().strip()
        store = app._image_store_var.get().strip()
        if store:
            batch = Path(app._pipeline_var.get().strip() or WORK)
            for folder in (batch / "output", batch / "replacements"):
                problem = image_store.check_store(store, folder)
                if problem:
                    messagebox.showwarning(
                        "That folder will not do",
                        "The older card images cannot be kept in the folder "
                        "you chose, because %s.\n\nLeave the box blank to be "
                        "asked each time, or pick a folder outside %s."
                        % (problem, batch))
                    return False
        app.settings["image_store_dir"] = store
        save_settings(app.settings)
        sync_site_url_to_woo_keys(app.settings["woo_site_url"])
        app.console_line("User settings saved.", "ok")
        return True

    app._save_user_settings_callback = save_user_settings
    #  Beside the title, not at the end of the form: everything above this
    #  line is the page the button applies to. In the wizard, where the title
    #  row is not pinned, it stays the plain button under the fields.
    title_row = getattr(parent, "_title_row", None)
    save_button = ttk.Button(title_row if title_row is not None else box,
                             text="Save user settings",
                             command=save_user_settings,
                             style="Task.TButton")
    if title_row is not None:
        save_button.pack(side="right", padx=(0, 6))
    else:
        save_button.pack(anchor="w", pady=(1, 4))
    add_tooltip(save_button, tip_for("Save user settings"))
    app._save_button = save_button

    if app.cs_addon:
        group("cs_login", "CanadianShopper connection")
        ttk.Label(box, text="Session cookie (private login; stored locally):"
                  ).pack(anchor="w", pady=(2, 0))
        txt = tk.Text(box, height=3, wrap="char", font=("Consolas", 9))
        txt.pack(fill="x", pady=4)

        def test_cookie():
            app.console_line("Testing the CanadianShopper connection...", "cmd")
            def work():
                ok, msg = test_connection()
                try:
                    app.after(0, lambda: (
                        app.console_line(msg, "ok" if ok else "err"),
                        messagebox.showinfo("Connection", msg) if ok else
                        messagebox.showwarning("Connection", msg)))
                except RuntimeError:
                    log("connection test finished (%s): %s" %
                        ("ok" if ok else "failed", msg))
            threading.Thread(target=work, daemon=True).start()

        def save_cookie():
            raw = txt.get("1.0", "end").strip()
            if not raw:
                messagebox.showinfo("Nothing pasted",
                                    "Paste the cookie value or whole row first.")
                return
            cookie = clean_cookie_row(raw)
            if not cookie or len(cookie) < 20:
                messagebox.showwarning(
                    "Does not look like a cookie",
                    "Copy the Value of __Secure-better-auth.session_token.")
                return
            CS_COOKIE_FILE.write_text(cookie + "\n", encoding="utf-8")
            log("cookie.txt saved (%d chars)" % len(cookie))
            txt.delete("1.0", "end")
            test_cookie()

        cookie_row = ttk.Frame(box)
        cookie_row.pack(fill="x", pady=(0, 6))
        ttk.Button(cookie_row, text="Save cookie", command=save_cookie).pack(
            side="left")
        ttk.Button(cookie_row, text="Test connection", command=test_cookie).pack(
            side="left", padx=6)
    else:
        ttk.Label(box, text="CanadianShopper cookie controls appear when the "
                  "optional plugin is installed.", style="Dim.TLabel").pack(
                      anchor="w", pady=(4, 8))


def in_background(app, work, done):
    """Run a slow call off the window thread, then draw with its answer.

    A website read can take a few seconds, and doing it inline froze the whole
    window - which on Windows is painted as "Not Responding" and reads as a
    hung program. The work runs on a daemon thread and its result (or its
    error) comes back through ``app.after``, so every Tk call still happens on
    the thread that owns the widgets.
    """
    def runner():
        try:
            result, error = work(), None
        except Exception as exc:      # the caller draws the message
            result, error = None, exc
        try:
            app.after(0, lambda: done(result, error))
        except Exception:
            #  The window was closed while the call was out; there is nobody
            #  left to draw for, and a progress display must never be able to
            #  turn a finished read into a traceback in the log.
            pass

    threading.Thread(target=runner, daemon=True).start()


def picture_cells(parent, items, columns, on_click, size=(112, 150)):
    """A grid of photos a seller clicks, with a line of words under each.

    ``items`` is one dict per photo: ``caption`` is the shop's own name for it
    and ``note`` the few words underneath that say where it sits. A photo that
    cannot be drawn is still a cell carrying its name - a list of filenames
    where a picture was expected is the defect this replaces, so a choice is
    never missing, only unpictured.

    Returns ``{index: (cell, label, note)}`` so the caller can mark the chosen
    one and put its picture in when it arrives.
    """
    cells = {}
    columns = max(1, int(columns))
    for start in range(0, len(items), columns):
        line = ttk.Frame(parent)
        line.pack(anchor="w", pady=2)
        for index in range(start, min(start + columns, len(items))):
            item = items[index]
            cell = tk.Frame(line, highlightthickness=1,
                            highlightbackground="#d8dce2")
            cell.pack(side="left", padx=4)
            label = ttk.Label(cell, text=item.get("caption") or "(no name)",
                              wraplength=size[0], justify="left")
            label.pack(padx=2, pady=(2, 0))
            note = ttk.Label(cell, text=item.get("note") or "",
                             style="Dim.TLabel", wraplength=size[0])
            note.pack(padx=2, pady=(0, 2))
            for widget in (cell, label, note):
                widget.bind("<Button-1>", lambda _event, i=index: on_click(i))
            cells[index] = (cell, label, note)
    return cells


def show_in_cell(cells, index, path, keep, size=(112, 150)):
    """Draw one cell's photo, if this build can. True when it did.

    ``keep`` holds the ``PhotoImage`` objects: one nothing references is
    collected and leaves an empty box where the picture should be.
    """
    try:
        picture = photo_thumbs.as_photo(photo_thumbs.thumbnail(str(path), size))
    except Exception:                  # noqa: BLE001 - a picture is a bonus
        return False
    if picture is None:
        return False
    keep.append(picture)
    _cell, label, _note = cells[index]
    try:
        label.configure(image=picture, text="")
    except Exception:                  # noqa: BLE001 - the window closed
        return False
    return True


def open_market_cookie(app, site_id):
    """Create/open the private cookie file for eBay or Facebook.

    The file is a paste target, not a form: the shipped lines explain what to
    copy, and every line starting with '#' is ignored when it is read, so the
    explanation cannot end up inside the cookie.
    """
    info = market_stock.SITES[site_id]
    path = BASE / info["cookie"]
    if not path.exists():
        path.write_text(
            "# Paste your %s session cookie below, then save this file.\n"
            "#\n"
            "# A signed-in site sends MANY cookies, not one - paste all of them.\n"
            "# In the browser: sign in, press F12, open the Network tab, reload\n"
            "# the page, click the page request itself, and copy the whole value\n"
            "# of the 'Cookie' request header. It is one long line of\n"
            "# name=value pairs separated by semicolons; paste it as it is.\n"
            "#\n"
            "# Several lines work too: each is joined into the same header, and a\n"
            "# line may start with 'Cookie:' - that part is removed for you.\n"
            "#\n"
            "# Lines starting with # are ignored, so this explanation is safe to\n"
            "# leave in place. The file stays on this computer and is never\n"
            "# included in the app or in a report.\n" % info["label"],
            encoding="utf-8")
    restrict_file_permissions(path)
    open_path(path)
    app.console_line("Opened the private %s cookie file; keep it out of public "
                     "repos and messages." % info["label"], "dim")


def open_woo_keys_file(app, current_site_url=""):
    """Create/open the local Woo REST-key file without exposing keys in GUI."""
    path = BASE / "woo-keys.txt"
    if not path.exists():
        example = BASE / "woo-keys.txt.example"
        if example.exists():
            text = example.read_text(encoding="utf-8")
            site = normalize_web_url(current_site_url)
            if site:
                text = text.replace("https://your-store.example", site, 1)
            path.write_text(text, encoding="utf-8")
        else:
            path.write_text((normalize_web_url(current_site_url) or "") +
                            "\nck_replace_with_your_consumer_key\n"
                            "cs_replace_with_your_consumer_secret\n"
                            "# Optional lines 4 and 5 for uploading photos:\n"
                            "wp_replace_with_your_wordpress_username\n"
                            "wp_replace_with_your_application_password\n",
                            encoding="utf-8")
    # Credentials belong to this Windows account only.
    restrict_file_permissions(path)
    open_path(path)
    app.console_line("Opened private WooCommerce credentials file; keep it "
                     "out of public repos and messages.", "dim")


class CreateProductsDialog(tk.Toplevel):
    """Asks whether this batch's cards become products on the website.

    The answer is one of ``"draft"``, ``"publish"`` or ``"none"``; closing the
    window answers ``None``, which cancels the batch instead of quietly
    choosing for the user.
    """

    def __init__(self, parent, site, keys_ready, cards=None):
        super().__init__(parent)
        self.answer = None
        self.title("Create the products on your website?")
        self.transient(parent.winfo_toplevel())
        self.resizable(False, False)
        self.grab_set()
        box = ttk.Frame(self, padding=(12, 10))
        box.pack(fill="both", expand=True)
        ttk.Label(box, text="The cards become products on your website",
                  style="H2.TLabel").pack(anchor="w")
        site_text = site or "your website"
        if cards:
            what = "This batch's %d card%s" % (cards, "" if cards == 1 else "s")
        else:
            what = "This batch's cards"
        ttk.Label(box, text=(
            "%s can be created directly on %s, without "
            "WP All Import.\n\n"
            "Each product is made as an UNPUBLISHED DRAFT with its front and "
            "back photos uploaded first, and every one is read back from the "
            "site before it is reported as created. A card whose SKU is "
            "already there is skipped, so running the same batch twice never "
            "duplicates it.\n\n"
            "The WooCommerce CSV is written either way: it stays the record, "
            "the WP All Import fallback, and what the Facebook and "
            "CanadianShopper steps read."
            % (what, site_text)),
            wraplength=620, justify="left").pack(anchor="w", pady=(4, 0))
        if not keys_ready:
            ttk.Label(box, text=(
                "No WooCommerce keys are saved yet, so nothing can be created "
                "until they are in woo-keys.txt."),
                wraplength=620, justify="left",
                foreground="#b26a00").pack(anchor="w", pady=(6, 0))
        self.choice = tk.StringVar(master=self, value="draft"
                                   if keys_ready else "none")
        for value, text, tip in (
                ("draft", "Create them as drafts - I will publish when ready",
                 "Safest choice: the products are unpublished, so the shop "
                 "never shows a card before its photos and price are right."),
                ("publish", "Create them and put them on sale once the photos "
                            "are on",
                 "Only products whose front/back photos uploaded are put on "
                 "sale; one without photos stays a draft and the report says "
                 "why."),
                ("none", "Only build the CSV - no products are created",
                 "Use WP All Import as before. Nothing is written to the "
                 "website.")):
            row = ttk.Frame(box)
            row.pack(anchor="w", pady=(6, 0))
            button = ttk.Radiobutton(row, text=text, value=value,
                                     variable=self.choice)
            button.pack(side="left")
            add_tooltip(button, tip)
        ttk.Label(box, text=(
            "Publishing is always a second step, after the photos land: a "
            "product is never put on sale with an empty gallery."),
            style="Dim.TLabel", wraplength=620,
            justify="left").pack(anchor="w", pady=(8, 0))
        buttons = ttk.Frame(box)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Not now",
                   command=self.destroy).pack(side="right")
        go = ttk.Button(buttons, text="Continue", style="Task.TButton",
                        command=self.accept)
        go.pack(side="right", padx=(0, 8))
        add_tooltip(go, "Start the batch with the choice selected above; "
                        "nothing has been written to your website yet")
        self.protocol("WM_DELETE_WINDOW", self.destroy)
        attach_tooltips(self)

    def accept(self):
        self.answer = self.choice.get()
        self.destroy()


def ask_create_products(app, cards=None):
    """Ask about creating this batch on the website; None means don't run.

    Missing keys are put in front of the user instead of falling back to the
    CSV silently: the keys file is opened, and the answer is waiting for them
    when they come back.
    """
    site, key, secret = read_woo_credentials(BASE / "woo-keys.txt")
    ready = bool(site and key and secret)
    if not ready:
        enter = messagebox.askyesno(
            "Enter your WooCommerce keys?",
            "Alex Collect can create this batch's products directly on your "
            "website.\n\n"
            "That needs the WooCommerce keys in woo-keys.txt (lines 1-3), and "
            "the WordPress username and Application Password (lines 4-5) so "
            "the front and back photos upload with each product.\n\n"
            "Enter them now? Answer No to build only the CSV, which WP All "
            "Import can still use.", parent=app)
        if not enter:
            return "none"
        open_woo_keys_file(app, app.settings.get("woo_site_url", ""))
        messagebox.showinfo(
            "Save the keys, then continue",
            "woo-keys.txt is open. Fill in the site address, the consumer key "
            "and secret, and - if the photos should upload - the WordPress "
            "username and Application Password. Save the file, then continue.",
            parent=app)
        site, key, secret = read_woo_credentials(BASE / "woo-keys.txt")
        ready = bool(site and key and secret)
        if not ready:
            only_csv = messagebox.askyesno(
                "The keys are still missing",
                "woo-keys.txt does not hold a complete key pair yet, so no "
                "product can be created.\n\n"
                "Build the CSV only for now?", parent=app)
            return "none" if only_csv else None
    dialog = CreateProductsDialog(app, site, ready, cards)
    app.wait_window(dialog)
    return dialog.answer


class WooStockDialog(tk.Toplevel):
    """Find one product on the website, and change the count it holds.

    One product at a time, on purpose: a count is usually one correction -
    a card came back in, a box was found, a listing was counted wrong - and
    reading a catalogue of a few thousand products to make it is a detour.
    The catalogue is read once, in the background, and the search then filters
    what was read, so typing costs nothing and every row on screen is a
    product the website actually sent.

    Nothing is written until the button is pressed on a product that is
    picked, and what is reported afterwards is the number the website
    answered with - not the number that was typed.
    """

    def __init__(self, app, site="", key="", secret="", products=None,
                 reader=None, writer=None, opener=None):
        super().__init__(app)
        self.app = app
        self.site, self.key, self.secret = site, key, secret
        self.opener = opener
        self.reader = reader
        self.writer = writer or woo_edit.set_count
        self.products = None if products is None else list(products)
        self.matches = []
        self.chosen = None
        self.busy = False
        self.status_text = ""

        self.title("Edit a website product")
        try:
            self.transient(app.winfo_toplevel())
        except Exception:
            pass
        self.resizable(True, False)
        frame = ttk.Frame(self, padding=(12, 10))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Find a product and set its stock",
                  style="H2.TLabel").pack(anchor="w")
        ttk.Label(frame, text=(
            "Search your website's own products by the card's name, its SKU "
            "or its product id, pick the one you mean, then type the count the "
            "website should show. Only that product's stock count is sent, and "
            "the number it kept is read back before it is reported."),
            style="Dim.TLabel", wraplength=640,
            justify="left").pack(anchor="w", pady=(2, 8))

        search_row = ttk.Frame(frame)
        search_row.pack(fill="x")
        ttk.Label(search_row, text="Find").pack(side="left")
        self.query = tk.StringVar(master=self, value="")
        self.search = ttk.Entry(search_row, textvariable=self.query, width=46)
        self.search.pack(side="left", padx=(6, 6))
        self.search.bind("<Return>", lambda _event: self.refresh())
        #  Filtering what was already read is instant, so it happens on every
        #  keystroke - but the button and Return do it too, because a trace is
        #  not something a person can see.
        try:
            self.query.trace_add("write", lambda *_args: self.refresh())
        except Exception:
            pass
        find_btn = ttk.Button(search_row, text="Find", command=self.refresh)
        find_btn.pack(side="left")
        add_tooltip(find_btn, "Filter the products already read - the card's "
                              "name, a SKU, or a product id")

        listing_row = ttk.Frame(frame)
        listing_row.pack(fill="both", expand=True, pady=(8, 0))
        self.listing = tk.Listbox(listing_row, height=12, activestyle="none",
                                  exportselection=False)
        scroll = ttk.Scrollbar(listing_row, orient="vertical",
                               command=self.listing.yview)
        self.listing.configure(yscrollcommand=scroll.set)
        self.listing.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.listing.bind("<<ListboxSelect>>",
                          lambda _event: self.pick())

        self.summary = ttk.Label(frame, text="No product picked yet.",
                                 wraplength=640, justify="left")
        self.summary.pack(anchor="w", pady=(8, 0))

        count_row = ttk.Frame(frame)
        count_row.pack(fill="x", pady=(6, 0))
        ttk.Label(count_row, text="Stock count").pack(side="left")
        self.count = tk.StringVar(master=self, value="")
        self.count_entry = ttk.Entry(count_row, textvariable=self.count,
                                     width=8)
        self.count_entry.pack(side="left", padx=(6, 6))
        self.count_entry.bind("<Return>", lambda _event: self.write())
        self.set_button = ttk.Button(
            count_row, text="Set this count on the website",
            style="Task.TButton", command=self.write)
        self.set_button.pack(side="left")
        add_tooltip(self.set_button,
                    "Change this one product's stock count, then read it back "
                    "from the website and report the number it kept")

        #  Named rather than left to be guessed at, because this window is
        #  where the shop's editing grows: the same find-one-product,
        #  change-one-field path carries the card's missing words next.
        ttk.Label(frame, text="The next fields to land here are the keywords "
                  "and tags a product is missing - the same job on the same "
                  "product, found the same way.",
                  style="Dim.TLabel", wraplength=640,
                  justify="left").pack(anchor="w", pady=(8, 0))

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(10, 0))
        ttk.Button(buttons, text="Close",
                   command=self.destroy).pack(side="right")

        self.status = ttk.Label(frame, text="", wraplength=640,
                                justify="left")
        self.status.pack(anchor="w", pady=(6, 0))

        self.protocol("WM_DELETE_WINDOW", self.destroy)
        attach_tooltips(self)
        self.start()

    #  ---------------------------------------------------------------- words
    def say(self, text):
        """The window's own line, kept where a check can read it back."""
        self.status_text = str(text or "")
        try:
            self.status.configure(text=self.status_text)
        except Exception:
            pass

    def run(self, work, done):
        """Do the slow call off the window thread, then draw with its answer.

        One place for the read and the write, so a window that is closed
        mid-call is never drawn on from a dead thread.
        """
        in_background(self.app, work, done)

    #  --------------------------------------------------------------- reading
    def start(self):
        if self.products is not None:
            self.say("%d products read. Type a card's name, a SKU or a product "
                     "id." % len(self.products))
            self.refresh()
            return
        if not (self.site and self.key and self.secret):
            self.say("No WooCommerce keys are saved, so the website's products "
                     "cannot be read.")
            return
        self.say("Reading every product on %s..." % self.site)
        self.run(lambda: self.read(self.page_read), self.read_done)

    def read(self, progress=None):
        """Every product the shop has - or the caller's own reader, in a test."""
        if self.reader is not None:
            return self.reader(progress)
        return woo_create.read_all_products(self.site, self.key, self.secret,
                                            opener=self.opener,
                                            progress=progress)

    def page_read(self, page_done, total_pages, products):
        if total_pages:
            text = ("Reading the website's products: page %d of %d, %d read..."
                    % (page_done, total_pages, products))
        else:
            text = ("Reading the website's products: page %d, %d read so far..."
                    % (page_done, products))
        try:
            self.after(0, lambda: self.say(text))
        except Exception:
            pass          # the window went away; the read still finishes

    def read_done(self, products, error):
        if error is not None:
            message = getattr(error, "message", str(error))
            self.say("The website's products could not be read: %s" % message)
            self.app.console_line("Could not read the website's products: %s"
                                  % message, "err")
            return
        self.products = [row for row in (products or [])
                         if isinstance(row, dict)]
        self.say("%d products read. Type a card's name, a SKU or a product id."
                 % len(self.products))
        self.refresh()

    #  -------------------------------------------------------------- finding
    def refresh(self):
        """Filter what was read, and say how much of the shop the list is."""
        if self.products is None:
            return
        self.matches = woo_edit.find(self.products, self.query.get())
        self.chosen = None
        try:
            self.summary.configure(text="No product picked yet.")
            self.listing.delete(0, "end")
        except Exception:
            pass
        width = len(str(len(self.matches)))
        for number, product in enumerate(self.matches, start=1):
            try:
                self.listing.insert("end", woo_edit.label(
                    product, number=number, width=width))
            except Exception:
                break
        typed = str(self.query.get() or "").strip()
        self.say("%d of %d products match." % (len(self.matches),
                                              len(self.products)) if typed
                 else "%d products read." % len(self.products))

    def pick(self):
        chosen = self.listing.curselection()
        if not chosen:
            self.chosen = None
            self.say("No product picked yet.")
            return
        try:
            index = int(chosen[0])
        except (IndexError, TypeError, ValueError):
            return
        self.choose(index)

    def choose(self, index):
        """Pick the product at that row - the one the count will be set on."""
        if not 0 <= index < len(self.matches):
            return
        self.chosen = self.matches[index]
        count = woo_edit.count_of(self.chosen)
        self.summary.configure(text=woo_edit.describe(self.chosen))
        self.count.set("" if count is None else str(count))
        #  A product the shop does not count has no number to edit, and the
        #  window knows it before the button is pressed - so it says it there
        #  and then, with the setting that fixes it, rather than sending a
        #  count the site would ignore.
        self.say(woo_edit.uncounted_note() if count is None else "")

    #  -------------------------------------------------------------- writing
    def write(self):
        if self.busy:
            return
        if self.chosen is None:
            self.say("Pick a product from the list first.")
            return
        if woo_edit.count_of(self.chosen) is None:
            self.say(woo_edit.uncounted_note())
            return
        typed = self.count.get()
        try:
            wanted = woo_edit.parse_count(typed)
        except woo_edit.WooEditError as exc:
            self.say(exc.message + ("  " + exc.hint if exc.hint else ""))
            return
        product = self.chosen
        self.busy = True
        try:
            self.set_button.configure(state="disabled")
        except Exception:
            pass
        self.say("Setting the count to %d on %s..."
                 % (wanted, product.get("name") or "the product"))

        def work():
            return self.writer(self.site, self.key, self.secret, product,
                               typed, self.opener)

        self.run(work, lambda result, error: self.written(product, result,
                                                          error))

    def written(self, product, result, error):
        self.busy = False
        try:
            self.set_button.configure(state="normal")
        except Exception:
            pass
        if error is not None:
            message = getattr(error, "message", str(error))
            hint = getattr(error, "hint", "")
            self.say(message + ("  " + hint if hint else ""))
            self.app.console_line("The count was not changed: %s" % message,
                                  "err")
            return
        result = result if isinstance(result, dict) else {}
        #  The product in the list is the one that was just written, so the
        #  next search shows the count the website now holds instead of the
        #  one this window opened with.
        for row in self.products or []:
            if str(row.get("id")) == str(product.get("id")):
                row["stock_quantity"] = result.get("after")
        note = result.get("note") or woo_edit.written_note(
            product, result.get("before"), result.get("after"))
        self.refresh()
        for index, row in enumerate(self.matches):
            if str(row.get("id")) == str(product.get("id")):
                self.choose(index)
                try:
                    self.listing.selection_clear(0, "end")
                    self.listing.selection_set(index)
                    self.listing.see(index)
                except Exception:
                    pass
                break
        self.say(note)
        self.app.console_line(note, "ok")


def edit_website_stock(app):
    """Open the product-and-count window, if there is a website to open it on.

    The keys are checked here rather than inside the window, so a missing
    pair is answered with the same sentence the SKU check gives instead of a
    window that can only read nothing.
    """
    site, key, secret = read_woo_credentials(BASE / "woo-keys.txt")
    if not (site and key and secret):
        messagebox.showinfo(
            "Edit a website product",
            "This reads and changes your website's own products, so it needs "
            "the WooCommerce keys in woo-keys.txt (lines 1-3).")
        app.console_line("No WooCommerce keys saved, so the website's stock "
                         "cannot be edited here.", "dim")
        return None
    dialog = WooStockDialog(app, site, key, secret)
    app.wait_window(dialog)
    return dialog


def build_woostock(parent, app):
    """Edit stock - WooCommerce: the shop's own products and the tools for them.

    The website is where a card is created, priced, counted and given its SKU,
    so its place comes first in Edit stock - and it needs no plugin, because
    the shop's own API is the WooCommerce one.
    """
    panel_header(parent, app, "woostock")
    box = ttk.Frame(parent)
    box.pack(fill="x")
    site, key, secret = read_woo_credentials(BASE / "woo-keys.txt")
    if site and key and secret:
        ttk.Label(box, text="Your website: %s" % site,
                  style="Dim.TLabel").pack(anchor="w")
    else:
        ttk.Label(box, text="No WooCommerce keys are saved yet, so the "
                  "website's products cannot be read. Save them in User "
                  "settings, or in woo-keys.txt in the app folder (lines 1-3: "
                  "the site, the key, the secret).",
                  style="Dim.TLabel", wraplength=680,
                  justify="left").pack(anchor="w", pady=(0, 4))

    #  The everyday half of this section: one product, one count. It sits
    #  above the SKU check because it is the job done most often, and it opens
    #  its own window so this section stays a list of jobs with room to grow
    #  rather than a form that has run out of space.
    edit_row = ttk.Frame(box)
    edit_row.pack(anchor="w", pady=(2, 6))
    edit_btn = ttk.Button(edit_row, text="Find a product and set its stock...",
                          command=lambda: edit_website_stock(app))
    edit_btn.pack(side="left")
    add_tooltip(edit_btn,
                "Search your website's products by name, SKU or id, see the "
                "count the shop holds, and change it - one product at a time, "
                "read back from the website")

    build_sku_check(box, app)

    #  The shop's other half: the fields a product created before that field
    #  was part of the batch is missing. It sits under the SKU check because
    #  it is the same kind of work on the same products, and one button per
    #  field because a person fixes one field at a time.
    build_missing_fields(box, app)


def build_sku_check(parent, app):
    """The website's SKU check, as a block a panel can hold.

    A product made before the printing joined its SKU holds the SKU
    of the card sold without that printing, and the website allows
    one product per SKU - so the other card can never be created.
    This finds them all, and changes nothing until the fixes have
    been shown and agreed to.

    One definition, used by two panels: **Run the card pipeline**,
    where a batch is about to create products, and **Edit stock ->
    WooCommerce**, where the shop's own products are fixed. Two
    copies of this would drift apart, and one of them would be the
    one that stops reading a status.
    """
    #  A product made before the printing joined its SKU holds the SKU of the
    #  card sold without that printing, and the website allows one product per
    #  SKU - so the other card can never be created. This finds them all, and
    #  changes nothing until the fixes have been shown and agreed to.
    sku_state = {"found": []}

    def check_skus():
        if sku_state.get("running"):
            app.console_line("A SKU check is already running; letting that "
                             "one finish.", "dim")
            return
        site, key, secret = read_woo_credentials(BASE / "woo-keys.txt")
        if not (site and key and secret):
            messagebox.showinfo(
                "Check the website's SKUs",
                "This reads your website's products, so it needs the "
                "WooCommerce keys in woo-keys.txt (lines 1-3).")
            app.console_line("No WooCommerce keys saved, so the website's "
                             "SKUs cannot be read.", "dim")
            return
        sku_state["running"] = True
        app.console_line("Reading every product on %s to check its SKU..."
                         % site, "cmd")
        #  A whole catalogue is 25 pages, and the fixes are one call each on
        #  top of that, so the check says where it is the whole way: a page
        #  count while reading, a product count while fixing. Both drawn from
        #  whichever thread is asking, and neither able to fail the work.
        sku_progress("Reading every product on %s..." % site)

        def page_read(page_done, total_pages, products):
            if total_pages:
                text = ("Checking the website's SKUs: page %d of %d, %d "
                        "products read..." %
                        (page_done, total_pages, products))
            else:
                text = ("Checking the website's SKUs: page %d, %d products "
                        "read so far..." % (page_done, products))
            try:
                app.after(0, lambda: sku_progress(text, page_done,
                                                  total_pages))
            except Exception:
                pass          # the window went away; the read still finishes

        def reading():
            return woo_create.read_all_products(site, key, secret,
                                                progress=page_read)

        def read(products, error):
            sku_progress_hide()
            if error is not None:
                sku_state["running"] = False
                message = getattr(error, "message", str(error))
                app.console_line("Could not read the website's products: %s"
                                 % message, "err")
                return
            found = woo_create.stale_printing_skus(products)
            sku_state["found"] = found
            if not found:
                sku_state["running"] = False
                app.console_line(
                    "Every one of the %d products on the website has a SKU "
                    "that names its printing." % len(products), "ok")
                return
            app.console_line(
                "%d of %d products have a title that names a printing their "
                "SKU does not, so the same card without that printing cannot "
                "be created until they are fixed:"
                % (len(found), len(products)), "warn")
            for entry in found[:20]:
                app.console_line(
                    "  %s  ->  %s   %s" % (entry["sku"], entry["should_be"],
                                           entry["name"]), "dim")
            if len(found) > 20:
                app.console_line("  ... and %d more." % (len(found) - 20),
                                 "dim")
            report = BASE / ("sku-audit-%s.csv" % datetime.now().strftime(
                "%Y%m%d-%H%M"))
            try:
                report.write_text(
                    "\n".join(["id,title,current SKU,SKU it should have"] +
                               ['%s,"%s","%s","%s"' % (
                                   entry["id"],
                                   str(entry["name"]).replace('"', "'"),
                                   entry["sku"], entry["should_be"])
                                for entry in found]),
                    encoding="utf-8")
                app.console_line("Written: %s" % report, "dim")
            except OSError as exc:
                app.console_line("Could not write the list: %s" % exc, "dim")
            body = "\n".join("%s  ->  %s\n      %s" % (
                entry["sku"], entry["should_be"], entry["name"])
                for entry in found[:10])
            if len(found) > 10:
                body += "\n... and %d more (see the console)." % (
                    len(found) - 10)
            if not messagebox.askyesno(
                    "Give these products the SKU their printing calls for?",
                    "%d product%s on your website: the title names a printing "
                    "their SKU does not, so the otherwise identical card "
                    "cannot be created - the website holds one product per "
                    "SKU.\n\n%s\n\nOnly the SKU field of each product is "
                    "changed: title, price, stock, photos and state are "
                    "untouched, and nothing is added or removed."
                    % (len(found), "" if len(found) == 1 else "s", body),
                    parent=parent.winfo_toplevel()):
                sku_state["running"] = False
                app.console_line("The SKUs were left as they are.", "dim")
                return

            #  One call per product, on a shop that takes a moment each: the
            #  bar counts them, and the product being written is named so a
            #  slow one is visibly slow rather than apparently stuck.
            total = len(found)
            sku_progress("Giving %d product%s the SKU its printing calls "
                         "for..." % (total, "" if total == 1 else "s"),
                         0, total)

            def fixing():
                changed, refused = [], []
                for index, entry in enumerate(found, start=1):
                    #  Said before the call, not after it: the product being
                    #  written is what a slow shop is slow at, and naming it
                    #  while it waits is the point of the bar.
                    text = ("Changing SKU %d of %d: %s" %
                            (index, total, str(entry.get("name") or "")[:60]))
                    try:
                        app.after(0, lambda t=text, i=index:
                                  sku_progress(t, i - 1, total))
                    except Exception:
                        pass       # the window went away; the fix carries on
                    try:
                        woo_create.set_sku(site, key, secret, entry["id"],
                                           entry["should_be"])
                    except Exception as exc:
                        refused.append((entry,
                                        getattr(exc, "message", str(exc))))
                    else:
                        changed.append(entry)
                return changed, refused

            def fixed(result, error):
                sku_progress_hide()
                sku_state["running"] = False
                if error is not None:
                    app.console_line("The SKU fix stopped: %s" % error, "err")
                    return
                changed, refused = result
                app.console_line("%d SKU%s changed; the website's answer was "
                                 "read back for each." %
                                 (len(changed), "" if len(changed) == 1
                                  else "s"), "ok")
                for entry, why in refused:
                    app.console_line("  %s was not changed: %s"
                                     % (entry["sku"], why), "err")
                if changed:
                    app.console_line(
                        "Run the batch again and the cards those SKUs were "
                        "holding back are created.", "dim")

            in_background(app, fixing, fixed)

        in_background(app, reading, read)

    row_sku = ttk.Frame(parent)
    row_sku.pack(anchor="w", pady=(2, 0))
    ttk.Button(row_sku, text="Check the website's SKUs",
               command=check_skus).pack(side="left")

    #  -- what the check is doing -------------------------------------------
    #  Reading a whole catalogue is a minute or two of a window that otherwise
    #  looks idle, and the fixes are one call each on top of it. The row is
    #  always in the layout and holds nothing until a check starts, so nothing
    #  below it moves when it fills, and it is taken down by the same function
    #  that put it up - an error path included.
    sku_row = ttk.Frame(parent)
    sku_row.pack(anchor="w", pady=(3, 0))
    sku_bar = ttk.Progressbar(sku_row, length=240, maximum=100)
    sku_text = ttk.Label(sku_row, text="", style="Dim.TLabel",
                         wraplength=420, justify="left")
    sku_drawn = {"shown": False, "sweeping": False}

    def sku_progress(text, done=None, total=None):
        """Show how far the SKU check has got; never raise.

        A page count the site stated is drawn as a fraction, an unknown one
        sweeps - a bar parked at 100% while it waits says less than one still
        moving. Called from the window thread and from the reading thread, so
        it touches nothing but its own widgets.
        """
        try:
            if not sku_drawn["shown"]:
                sku_bar.pack(side="left", padx=(0, 8))
                sku_text.pack(side="left")
                sku_drawn["shown"] = True
            if total:
                if sku_drawn["sweeping"]:
                    sku_bar.stop()
                    sku_drawn["sweeping"] = False
                sku_bar.configure(mode="determinate",
                                  maximum=max(1, int(total)),
                                  value=min(int(done or 0), int(total)))
            else:
                sku_bar.configure(mode="indeterminate", value=0)
                if not sku_drawn["sweeping"]:
                    sku_bar.start(12)      # sweeps until a count arrives
                    sku_drawn["sweeping"] = True
            sku_text.configure(text=text)
        except Exception:
            pass

    def sku_progress_hide():
        """Take the bar down; whatever it said, the console says next."""
        try:
            if sku_drawn["sweeping"]:
                sku_bar.stop()
            sku_drawn["sweeping"] = False
            if sku_drawn["shown"]:
                sku_bar.pack_forget()
                sku_text.pack_forget()
                sku_drawn["shown"] = False
            sku_text.configure(text="")
        except Exception:
            pass


#: The five fields a website product can be missing, and the button that finds
#: them, in the order the shop's place offers them. One button per field rather
#: than one button for all five: each is a separate decision about a live shop,
#: and a person fills in the one they came for.
MISSING_FIELDS = (("brand", "Find products with no brand"),
                  ("keyword", "Find products with no keyword"),
                  ("categories", "Find products with no category"),
                  ("sku", "Find products with no SKU"),
                  ("tags", "Find products with no tags"))

#: The plural of each field's word, for the sentences that count products.
MISSING_PLURALS = {"brand": "brands", "keyword": "focus keywords",
                   "categories": "categories", "sku": "SKUs", "tags": "tags"}

#: What each check asks before it writes, and what it promises to leave alone.
MISSING_QUESTIONS = {
    "brand": "Give these products the brand their own title names?",
    "keyword": "Give these products the focus keyword their own title gives?",
    "categories": "Put these products in the category their own words name?",
    "sku": "Give these products the SKU the batch would give them?",
    "tags": "Give these products the tags their own title states?",
}

MISSING_PROMISES = {
    "brand": "A brand the shop does not have is created in its Brands list. "
             "Only the brand is written: title, price, stock, photos, "
             "category and state are untouched.",
    "keyword": "Only the Rank Math focus keyword is written, and a keyword "
               "the product already had is never replaced - a product with "
               "no keyword is the only one on the list.",
    "categories": "A category the shop does not have is created under the "
                  "same parent the batch uses. Only the category is written: "
                  "a product with none gets one, and nothing else moves.",
    "sku": "Only the SKU is written, and only on a product that has none - its "
           "title, price, stock, photos and state are untouched. The website "
           "holds one product per SKU, so a SKU another product already has "
           "is left out of the list rather than fought over, and a made-up "
           "SKU is only ever a value nothing else on the shop holds.",
    "tags": "Only products with no tags at all are on the list, so no tag "
            "anybody typed is replaced.",
}


def build_missing_fields(parent, app):
    """The five checks that fill in what a website's products are missing.

    A product created before a field was part of the batch sits on the site
    without it - no brand in the shop's Brands list, no focus keyword, no
    category, no SKU, no tags. Each button reads the catalogue once, lists the
    products that have nothing in that field, and shows, product by product,
    the words that would fill it: the card's own title, read with the batch's
    rules (``product_fields``/``card_words``), so a value filled in here and a
    value a batch writes are the same value.

    A SKU is the exception to "a title that does not say it gets nothing":
    a product without one cannot be addressed by the shop, the CSV or the
    comparison, so a title that states too little is still given a SKU made
    from what it does say plus random digits (``product_fields.loose_sku``) -
    shown with the rest, explained, and never one another product holds.

    Nothing is written until the list has been shown and agreed to, a product
    that already has the field is never on the list, and a title that does not
    state the fact gets no value at all - those are counted and named rather
    than given a guess.
    """
    state = {"running": False}

    ttk.Label(parent, text="What a product is missing, filled in from its own "
              "title - one field at a time, shown before it is written:",
              style="Dim.TLabel", wraplength=680,
              justify="left").pack(anchor="w", pady=(0, 1))

    #  Two rows of buttons, so five of them fit a narrow window. Each opens the
    #  same check with its own field, which is what keeps the five from turning
    #  into five copies of the same code.
    rows = [ttk.Frame(parent), ttk.Frame(parent)]
    for row in rows:
        row.pack(anchor="w", pady=(2, 0))

    #  -- what the check is doing -------------------------------------------
    #  Reading a catalogue is a minute or two, and the writes are one call each
    #  on top of it, so the bar says which of the two it is doing. Always in
    #  the layout and empty until a check starts, so nothing below it moves.
    bar_row = ttk.Frame(parent)
    bar_row.pack(anchor="w", pady=(3, 0))
    bar = ttk.Progressbar(bar_row, length=240, maximum=100)
    text_label = ttk.Label(bar_row, text="", style="Dim.TLabel",
                           wraplength=420, justify="left")
    drawn = {"shown": False, "sweeping": False}

    def show_progress(text, done=None, total=None):
        """Show how far a check has got; never raise."""
        try:
            if not drawn["shown"]:
                bar.pack(side="left", padx=(0, 8))
                text_label.pack(side="left")
                drawn["shown"] = True
            if total:
                if drawn["sweeping"]:
                    bar.stop()
                    drawn["sweeping"] = False
                bar.configure(mode="determinate",
                              maximum=max(1, int(total)),
                              value=min(int(done or 0), int(total)))
            else:
                bar.configure(mode="indeterminate", value=0)
                if not drawn["sweeping"]:
                    bar.start(12)
                    drawn["sweeping"] = True
            text_label.configure(text=text)
        except Exception:
            pass

    def hide_progress():
        """Take the bar down; whatever it said, the console says next."""
        try:
            if drawn["sweeping"]:
                bar.stop()
            drawn["sweeping"] = False
            if drawn["shown"]:
                bar.pack_forget()
                text_label.pack_forget()
                drawn["shown"] = False
            text_label.configure(text="")
        except Exception:
            pass

    def report_file(field, entries):
        """Write the list beside the app, the way the SKU audit does."""
        path = BASE / ("%s-missing-%s.csv" % (
            field, datetime.now().strftime("%Y%m%d-%H%M")))
        lines = ["id,title,%s" % product_fields.FIELD_WORDS.get(field, field)]
        for entry in entries:
            lines.append('%s,"%s","%s"' % (
                entry.get("id"),
                str(entry.get("name") or "").replace('"', "'"),
                product_fields.describe(entry).replace('"', "'")))
        try:
            path.write_text("\n".join(lines), encoding="utf-8")
        except OSError as exc:
            app.console_line("Could not write the list: %s" % exc, "dim")
            return None
        app.console_line("Written: %s" % path, "dim")
        return path

    def check_field(field):
        """Read the catalogue and fill in one field, if the person agrees."""
        word = product_fields.FIELD_WORDS.get(field, field)
        plural = MISSING_PLURALS.get(field, word + "s")
        if state["running"]:
            app.console_line("A check is already running; letting that one "
                             "finish.", "dim")
            return
        site, key, secret = read_woo_credentials(BASE / "woo-keys.txt")
        if not (site and key and secret):
            messagebox.showinfo(
                dict(MISSING_FIELDS).get(field,
                                         "Check the website's " + word),
                "This reads your website's products, so it needs the "
                "WooCommerce keys in woo-keys.txt (lines 1-3).")
            app.console_line("No WooCommerce keys saved, so the website's "
                             "%s cannot be read." % word, "dim")
            return
        state["running"] = True
        app.console_line("Reading every product on %s to check its %s..."
                         % (site, word), "cmd")
        show_progress("Reading every product on %s..." % site)

        def page_read(page_done, total_pages, products):
            if total_pages:
                text = ("Reading the website: page %d of %d, %d products "
                        "read..." % (page_done, total_pages, products))
            else:
                text = ("Reading the website: page %d, %d products read so "
                        "far..." % (page_done, products))
            try:
                app.after(0, lambda: show_progress(text, page_done,
                                                   total_pages))
            except Exception:
                pass      # the window went away; the read still finishes

        def reading():
            return woo_create.read_all_products(site, key, secret,
                                                progress=page_read)

        def read(products, error):
            hide_progress()
            if error is not None:
                state["running"] = False
                message = getattr(error, "message", str(error))
                app.console_line("Could not read the website's products: %s"
                                 % message, "err")
                return
            found = product_fields.audit(products, field)
            if not found["supported"]:
                state["running"] = False
                app.console_line(
                    "The website's products report no Brands list at all, so "
                    "there is no brand field on it to fill in. WooCommerce 9.6 "
                    "(January 2025) and newer have one; this shop does not.",
                    "err")
                messagebox.showinfo(
                    "The website has no Brands list",
                    "Its products come back without a Brands list, so there is "
                    "nowhere on this shop to put a brand.\n\nWooCommerce 9.6 "
                    "(January 2025) made Brands part of the shop; anything "
                    "older has no such field. Nothing was written.")
                return
            if not found["missing"]:
                state["running"] = False
                app.console_line(
                    "Every one of the %d products on the website has a %s."
                    % (found["products"], word), "ok")
                return

            app.console_line(product_fields.summary(found), "warn")
            for entry in found["ready"][:20]:
                app.console_line("  %s  ->  %s%s" % (
                    str(entry.get("name") or "")[:70],
                    product_fields.describe(entry),
                    "  (made up from its title)" if entry.get("loose")
                    else ""), "dim")
            if len(found["ready"]) > 20:
                app.console_line("  ... and %d more." %
                                 (len(found["ready"]) - 20), "dim")
            for entry in found["unsure"][:10]:
                app.console_line("  left alone: %s - %s"
                                 % (str(entry.get("name") or "")[:60],
                                    entry.get("note") or "its title does not "
                                    "say"), "dim")
            if len(found["unsure"]) > 10:
                app.console_line("  ... and %d more left alone."
                                 % (len(found["unsure"]) - 10), "dim")
            report_file(field, found["missing"])

            if not found["ready"]:
                state["running"] = False
                app.console_line(
                    "Nothing is offered to write: none of the products above "
                    "can be given a %s that is not a guess." % word, "dim")
                return

            made = [entry for entry in found["ready"]
                    if entry.get("loose")]
            body = "\n".join("%s\n      ->  %s%s" % (
                str(entry.get("name") or "")[:70],
                product_fields.describe(entry),
                "   (made up from its title)" if entry.get("loose") else "")
                for entry in found["ready"][:10])
            if len(found["ready"]) > 10:
                body += "\n... and %d more (see the console)." % (
                    len(found["ready"]) - 10)
            asked = ("%d product%s on your website have no %s. This is what "
                     "would be written:\n\n%s\n\n" % (
                         len(found["ready"]),
                         "" if len(found["ready"]) == 1 else "s", word, body))
            if made:
                #  A made-up SKU is the one value here that is not read out of
                #  the title, so the question says plainly where it comes from
                #  and what it can never be.
                asked += (
                    "%d of those have a title that says too little for a "
                    "whole SKU, so %s is made up from what the title does say "
                    "- the maker, year, number, player or grade it names - "
                    "plus %d random digits, checked against every SKU the "
                    "website already holds so no product can be given "
                    "another's.\n\n"
                    % (len(made), "its SKU" if len(made) == 1 else "their SKUs",
                       product_fields.LOOSE_DIGITS))
            if found["unsure"]:
                if field == "sku":
                    asked += (
                        "%d more have no %s either and are left alone: the SKU "
                        "they work out to is another product's already, or two "
                        "products here work out to the same one - the console "
                        "names each.\n\n"
                        % (len(found["unsure"]), word))
                else:
                    asked += ("%d more have no %s either, and their titles do "
                              "not say what to fill in - they are left alone.\n\n"
                              % (len(found["unsure"]), word))
            asked += MISSING_PROMISES.get(field, "")
            if not messagebox.askyesno(MISSING_QUESTIONS.get(
                    field, "Fill in the missing %s?" % word), asked,
                    parent=parent.winfo_toplevel()):
                state["running"] = False
                app.console_line("The %s were left as they are." % plural,
                                 "dim")
                return

            total = len(found["ready"])
            show_progress("Writing the %s of %d product%s..."
                          % (plural, total, "" if total == 1 else "s"),
                          0, total)
            terms = {}

            def writing():
                changed, refused = [], []
                for index, entry in enumerate(found["ready"], start=1):
                    text = ("Writing %s %d of %d: %s" % (
                        word, index, total,
                        str(entry.get("name") or "")[:60]))
                    try:
                        app.after(0, lambda t=text, i=index:
                                  show_progress(t, i - 1, total))
                    except Exception:
                        pass       # the window went away; the write carries on
                    try:
                        answer = product_fields.write(site, key, secret, field,
                                                      entry, cache=terms)
                    except Exception as exc:
                        refused.append((entry,
                                        getattr(exc, "message", str(exc))))
                    else:
                        if answer.get("kept"):
                            changed.append(entry)
                        else:
                            refused.append((entry,
                                            "the website answered but still "
                                            "shows %r"
                                            % (answer.get("kept_text") or
                                               "nothing")))
                return changed, refused

            def written(result, error):
                hide_progress()
                state["running"] = False
                if error is not None:
                    app.console_line("The %s write stopped: %s"
                                     % (word, error), "err")
                    return
                changed, refused = result
                app.console_line(
                    "%d %s written; the website's answer was read back for "
                    "each." % (len(changed),
                               word if len(changed) == 1 else plural), "ok")
                for entry, why in refused:
                    app.console_line("  %s was not written: %s"
                                     % (str(entry.get("name") or "")[:60], why),
                                     "err")
                if found["unsure"]:
                    app.console_line(
                        "%d product%s still have no %s, %s"
                        % (len(found["unsure"]),
                           "" if len(found["unsure"]) == 1 else "s", word,
                           "because the SKU each works out to is spoken for by "
                           "another product - see the console above."
                           if field == "sku" else
                           "because their own titles do not say what to put "
                           "there."),
                        "dim")

            in_background(app, writing, written)

        in_background(app, reading, read)

    for index, (field, label) in enumerate(MISSING_FIELDS):
        button = ttk.Button(rows[index // 3], text=label,
                            command=lambda f=field: check_field(f))
        button.pack(side="left", padx=(0, 6))
        add_tooltip(button, tip_for(label))


def build_pipeline(parent, app):
    panel_header(parent, app, "pipeline")
    box = ttk.Frame(parent)
    box.pack(fill="x")
    pdir = app.settings.get("pipeline_dir", str(WORK))
    ttk.Label(box, text="Batch folder: %s" % pdir, style="Dim.TLabel").pack(
        anchor="w")

    def browse_for_pipeline():
        f = filedialog.askopenfilename(
            title="Find card_pipeline.py",
            initialdir=app.settings.get("pipeline_dir") or str(BASE))
        if not f:
            return None
        f = Path(f)
        if f.name != "card_pipeline.py":
            messagebox.showwarning(
                "Wrong file",
                "That is %s - I need the file named card_pipeline.py."
                % f.name)
            return None
        app.set_setting("pipeline_dir", str(f.parent))
        app.console_line("Batch folder set to %s" % f.parent, "ok")
        return f

    def run_pipeline():
        script = find_pipeline_script(app.settings)
        if script is None:
            if messagebox.askyesno(
                    "card_pipeline.py not found",
                    "I could not find card_pipeline.py in the batch "
                    "folder\n%s\n\nBrowse for it now?"
                    % app.settings.get("pipeline_dir", "")):
                script = browse_for_pipeline()
            if script is None:
                return

        def on_run(args, on_done, title):
            return app.run_tool(str(script), args, title,
                                cwd=str(script.parent), on_done=on_done)
        PipelineDialog(app, script, on_run)

    ttk.Button(box, text="Run the card pipeline", style="Task.TButton",
               command=run_pipeline).pack(anchor="w", pady=4)

    build_sku_check(box, app)


    if app.cs_addon:
        ttk.Label(box, text="CanadianShopper drafts", style="H2.TLabel").pack(
            anchor="w", pady=(6, 1))
        _build_draft_publisher_controls(box, app)

    def run_feed_updater():
        feed = BASE / "pipeline" / "facebook_merchant_products" / \
            "facebook_feed.py"
        if not feed.is_file():
            messagebox.showinfo(
                "Not shipped",
                "facebook_feed.py is not in app\\pipeline\\"
                "facebook_merchant_products\\ - it builds the Marketplace "
                "delta xlsx from the live feed.")
            return
        app.run_tool(str(feed), [], "Facebook feed updater",
                     cwd=str(feed.parent))

    row_fb = ttk.Frame(box)
    row_fb.pack(anchor="w", pady=(2, 0))
    ttk.Button(row_fb, text="Run the Facebook feed updater",
               command=run_feed_updater).pack(side="left")
    ttk.Label(box, text="For AFTER the new cards are live on your "
               "website: it fetches the feed, diffs it against the "
               "history, and writes facebook_delta_<date>.xlsx for the "
               "Marketplace upload. Answer its Enter prompt in the "
               "console. The xlsx lands in app\\pipeline\\"
               "facebook_merchant_products (Logs panel has a shortcut).",
               style="Dim.TLabel", wraplength=680,
               justify="left").pack(anchor="w")
    ttk.Label(box, text="For a new batch: choose the FRONT scan and optional "
               "BACK scan. Alex Collect opens your saved AI page and copies "
               "the selected prompt; upload the scans and paste it manually. "
               "When you copy the complete reply, the app asks whether to "
               "split and build or split only.",
               style="Dim.TLabel", wraplength=680, justify="left").pack(
                   anchor="w")
    ttk.Label(box, text="Before it runs, it asks what to do with the "
               "products. With your WooCommerce keys saved it creates them "
               "straight on your website - drafts first, front and back "
               "photos uploaded with each one, and a card whose SKU is "
               "already there is skipped. Put them on sale as they are "
               "created, or leave them as drafts and publish when the price "
               "and photos look right. Without the keys it offers to open "
               "woo-keys.txt instead of quietly leaving you at the CSV.",
               style="Dim.TLabel", wraplength=680, justify="left").pack(
                   anchor="w", pady=(2, 0))
    next_steps = ("Next: combine pending batches if needed, stage the photos, "
                  "confirm the CanadianShopper draft import, then answer the "
                  "pipeline's v/y/n draft prompt (or use the controls above). "
                  "The CSV stays the record either way." if app.cs_addon else
                  "Next: combine pending batches if needed, then review and "
                  "publish what was created (or import the CSV with WP All "
                  "Import). Photo staging and back-photo wiring require the "
                  "CanadianShopper plugin.")
    ttk.Label(box, text=next_steps, style="Dim.TLabel", wraplength=680,
              justify="left").pack(anchor="w", pady=(4, 0))


def build_ebayfill(parent, app):
    """Which cards go on eBay next, and the page that lists them.

    eBay holds a fixed number of active listings, and the store is worth more
    with the dearest cards in it. The two things that job needs - the
    website's catalogue and the store's active listings - are both read here
    already, so the panel does the choosing and writes the same drag-and-drop
    page the batch's Quick List writes. Nothing is listed from here, and no
    site is changed by any of it.
    """
    panel_header(parent, app, "ebayfill")
    box = ttk.Frame(parent)
    box.pack(fill="x")

    #  ``skips`` is read once and kept in step with the file by the two
    #  buttons below, so what the panel shows is what the next selection will
    #  leave out.
    state = {"running": False, "page": None, "chosen": [], "note": "",
             "skips": ebay_skip.load(ebay_skip.path_for(BASE))}

    #  -- what the pass is doing --------------------------------------------
    progress_row = ttk.Frame(box)
    progress_row.pack(anchor="w", pady=(3, 0))
    progress = ttk.Progressbar(progress_row, length=240, maximum=100)
    progress_text = ttk.Label(progress_row, text="", style="Dim.TLabel",
                              wraplength=520, justify="left")
    drawn = {"shown": False, "sweeping": False}

    def show_progress(text, done=None, total=None):
        """Put the bar on screen and say where the pass is; never raise."""
        try:
            if not drawn["shown"]:
                progress.pack(side="left", padx=(0, 8))
                progress_text.pack(side="left")
                drawn["shown"] = True
            if total:
                if drawn["sweeping"]:
                    progress.stop()
                    drawn["sweeping"] = False
                progress.configure(mode="determinate",
                                   maximum=max(1, int(total)),
                                   value=min(int(done or 0), int(total)))
            else:
                progress.configure(mode="indeterminate", value=0)
                if not drawn["sweeping"]:
                    progress.start(12)      # sweeps until a count arrives
                    drawn["sweeping"] = True
            progress_text.configure(text=text)
        except Exception:
            pass

    def hide_progress():
        try:
            if drawn["sweeping"]:
                progress.stop()
            drawn["sweeping"] = False
            if drawn["shown"]:
                progress.pack_forget()
                progress_text.pack_forget()
                drawn["shown"] = False
            progress_text.configure(text="")
        except Exception:
            pass

    summary = ttk.Label(box, text="Nothing chosen yet.", style="Dim.TLabel",
                        wraplength=780, justify="left")
    summary.pack(anchor="w", pady=(3, 0))

    def say(text, tag=""):
        app.console_line(text, tag)

    #  -- what decides which cards come first -------------------------------
    #  Dearest is the default - a fixed number of listings is worth the most
    #  money that way - but a shop filling a hole in a set wants the cards it
    #  names, and a shop restocking wants the newest. The choice is remembered
    #  with the other settings, and the category and typed boxes are read on
    #  every run because they change with what is being listed today.
    order_row = ttk.Frame(box)
    order_row.pack(anchor="w", pady=(4, 0))
    ttk.Label(order_row, text="Choose the cards:").pack(side="left")
    sort_var = tk.StringVar(
        master=order_row,
        value=ebay_fill.sort_label(app.settings.get("ebay_fill_sort")))
    sort_box = ttk.Combobox(order_row, textvariable=sort_var,
                            state="readonly", width=22,
                            values=ebay_fill.sort_labels())
    sort_box.pack(side="left", padx=(6, 0))
    add_tooltip(sort_box, TOOLTIPS["Choose the cards:"])

    def remember_sort(_event=None):
        """Store the order the moment it changes; choosing changes nothing else."""
        key = ebay_fill.sort_key(str(sort_var.get() or ""))
        if app.settings.get("ebay_fill_sort") == key:
            return
        app.settings["ebay_fill_sort"] = key
        try:
            save_settings(app.settings)
        except Exception as exc:          # a read-only settings file
            log("could not remember the eBay order: %s" % exc)

    sort_box.bind("<<ComboboxSelected>>", remember_sort)

    filter_row = ttk.Frame(box)
    filter_row.pack(anchor="w", pady=(2, 0))
    ttk.Label(filter_row, text="Only this category:").pack(side="left")
    category_var = tk.StringVar(master=filter_row, value="")
    category_entry = ttk.Entry(filter_row, textvariable=category_var, width=22)
    category_entry.pack(side="left", padx=6)
    add_tooltip(category_entry, TOOLTIPS["Only this category:"])

    wanted_row = ttk.Frame(box)
    wanted_row.pack(anchor="w", pady=(2, 0))
    ttk.Label(wanted_row, text="These cards first:").pack(side="left")
    wanted_var = tk.StringVar(master=wanted_row, value="")
    wanted_entry = ttk.Entry(wanted_row, textvariable=wanted_var, width=52)
    wanted_entry.pack(side="left", padx=6)
    add_tooltip(wanted_entry, TOOLTIPS["These cards first:"])

    #  -- the store's own listing limit -------------------------------------
    limit_row = ttk.Frame(box)
    limit_row.pack(anchor="w", pady=(4, 0))
    ttk.Label(limit_row, text="Active listings eBay allows:").pack(side="left")
    limit_var = tk.StringVar(
        master=limit_row,
        value=str(ebay_fill.limit_of(app.settings.get("ebay_listing_limit"))))
    limit_entry = ttk.Entry(limit_row, textvariable=limit_var, width=6)
    limit_entry.pack(side="left", padx=6)
    add_tooltip(limit_entry, TOOLTIPS["Active listings eBay allows:"])

    def save_limit(quiet=False):
        """Remember the limit where every other setting lives."""
        number = ebay_fill.limit_of(limit_var.get())
        limit_var.set(str(number))
        app.settings["ebay_listing_limit"] = number
        try:
            save_settings(app.settings)
        except Exception as exc:          # a read-only settings file
            log("could not remember the eBay listing limit: %s" % exc)
        if not quiet:
            summary.configure(text="eBay's limit is now %d active listings. "
                                   "Choose the next cards to fill it."
                                   % number)
        return number

    limit_save = ttk.Button(limit_row, text="Save the limit",
                            command=lambda: save_limit())
    limit_save.pack(side="left")
    add_tooltip(limit_save, TOOLTIPS["Save the limit"])

    #  -- choosing -----------------------------------------------------------
    def ebay_items(cookie):
        """The store's active listings, live first and a saved page after.

        eBay refuses scripted reads often enough that the saved page is a
        first-class source here, exactly as it is in the stock panel: a store
        that cannot be read live is not a store with nothing in it.
        """
        url = str(app.settings.get("ebay_selling_url")
                  or EBAY_ACTIVE_URL).strip()
        try:
            items, _pages, _text = market_stock.read_ebay(
                market_stock.fetch, url, cookie)
            return {"items": items, "source": "live"}
        except market_stock.MarketError as exc:
            found = market_stock.saved_page(
                "ebay", market_stock.saved_page_dirs(BASE))
            if found is None:
                raise market_stock.MarketError(
                    "eBay could not be read (%s), and no saved page of your "
                    "active listings was found." % getattr(exc, "message",
                                                           str(exc)),
                    "Open your eBay active-listings page in the browser and "
                    "save it (Ctrl+S); this panel finds the saved page itself.",
                    kind=getattr(exc, "kind", ""))
            #  Named with how many listings it holds and when it was saved: a
            #  page from last week can miss cards listed since, and the list
            #  that follows it would offer them again.
            return {"items": found["items"],
                    "source": "the saved page %s"
                              % market_stock.describe_page(found)}

    def find_cards():
        if state["running"]:
            say("A selection is already running; letting it finish.", "dim")
            return
        site, key, secret = read_woo_credentials(BASE / "woo-keys.txt")
        if not (site and key and secret):
            messagebox.showinfo(
                "Fill your eBay store",
                "This reads your website's products, so it needs the "
                "WooCommerce keys in woo-keys.txt (lines 1-3).")
            say("No WooCommerce keys saved, so the website's products cannot "
                "be read.", "dim")
            return
        limit = save_limit(quiet=True)
        #  The boxes are read here, on the window's own thread, and the values
        #  travel to the background work: a Tk variable touched from another
        #  thread is not a thing to do, however harmless a string looks.
        criteria = {"sort": str(sort_var.get() or ""),
                    "category": str(category_var.get() or ""),
                    "wanted": str(wanted_var.get() or "")}
        cookie_path = BASE / market_stock.site("ebay")["cookie"]
        cookie = market_stock.read_cookie(cookie_path) if cookie_path.is_file() \
            else ""
        if not cookie:
            messagebox.showinfo(
                "Fill your eBay store",
                "Reading your eBay listings needs the session cookie in %s.\n\n"
                "Paste it there (User Settings has a button that opens the "
                "file), or save your eBay active-listings page from the "
                "browser: a saved page is read when the live page refuses."
                % cookie_path.name)
        state["running"] = True
        say("Finding the cards your eBay store should hold next...", "cmd")
        show_progress("Reading your eBay listings...")

        def page_read(page_done, total_pages, products):
            if total_pages:
                text = ("Reading your website's products: page %d of %d, %d "
                        "read..." % (page_done, total_pages, products))
            else:
                text = ("Reading your website's products: page %d, %d read so "
                        "far..." % (page_done, products))
            try:
                app.after(0, lambda: show_progress(text, page_done,
                                                   total_pages))
            except Exception:
                pass          # the window went away; the read still finishes

        def work():
            store = ebay_items(cookie)
            try:
                app.after(0, lambda: show_progress(
                    "Reading your website's products..."))
            except Exception:
                pass
            products = woo_create.read_all_products(
                site, key, secret, progress=page_read)
            #  The matching is the slow part: a catalogue against a store is
            #  hundreds of thousands of cheap comparisons, and a second of it
            #  on the window's own thread is a window that stops repainting.
            try:
                app.after(0, lambda: show_progress(
                    "Choosing the cards that are not on eBay yet..."))
            except Exception:
                pass
            #  Read again here, not only when the panel was built: a card the
            #  batch marked to skip since then must be left out of this list
            #  too, and the file is the one thing both of them write.
            skips = ebay_skip.load(ebay_skip.path_for(BASE))
            answer = ebay_fill.plan(
                products, store["items"], limit, sort=criteria["sort"],
                only_category=criteria["category"],
                wanted=criteria["wanted"], skips=skips)
            return {"store": store, "products": products, "answer": answer,
                    "skips": skips}

        def done(result, error):
            hide_progress()
            state["running"] = False
            if error is not None:
                message = getattr(error, "message", str(error))
                hint = getattr(error, "hint", "")
                say("Could not choose the cards: %s %s" % (message, hint), "err")
                summary.configure(text="Nothing was chosen: %s" % message)
                return
            products = result["products"]
            items = result["store"]["items"]
            answer = result["answer"]
            say("eBay: %d active listing(s) from %s; website: %d products."
                % (len(items), result["store"]["source"], len(products)), "dim")
            text = ebay_fill.summary(answer)
            summary.configure(text=text)
            say(text, "warn" if not answer["chosen"] else "ok")
            if isinstance(result.get("skips"), dict):
                state["skips"] = result["skips"]
            state["chosen"] = list(answer["chosen"])
            state["note"] = text
            redraw_cards()
            if not answer["chosen"]:
                return
            values = [ebay_fill.values(product, app.settings)
                      for product in answer["chosen"]]
            page, _templates = ebay_fill.render(
                answer["chosen"], app.settings, note=text)
            #  The templates this selection uses: one per sport, in card order,
            #  de-duplicated by render() itself.
            path = ebay_fill.write_page(page, BASE / "ebay_fill")
            state["page"] = path
            say("Written: %s" % path, "dim")
            for index, row in enumerate(values[:20], 1):
                say("  %2d. $%-9s %s" % (index, row["price"], row["title"]),
                    "dim")
            if len(values) > 20:
                say("  ... and %d more on the page." % (len(values) - 20), "dim")
            if open_path(path):
                say("Opened the page: one card at a time, copy the fields into "
                    "an eBay template. Nothing was listed.", "ok")
            else:
                say("The page is written beside the app; open it from the "
                    "button below.", "dim")
            #  The templates are opened too, because that is where the fields
            #  are pasted and the batch's own Quick List already does it: at
            #  most one tab per sport the chosen cards belong to, never one per
            #  card. Nothing is submitted by opening a page.
            if _templates:
                try:
                    app.open_webpages(list(_templates))
                    say("Opened %d eBay template page%s: %s. Nothing is "
                        "submitted there without you." %
                        (len(_templates), "" if len(_templates) == 1 else "s",
                         ", ".join(sorted({ebay_fill.sport_of(product).title()
                                           or "default"
                                           for product in answer["chosen"]}))),
                        "ok")
                except Exception as exc:
                    say("Could not open the template pages: %s" % exc, "err")
            elif answer["chosen"]:
                say("No eBay template is set for these cards: add one in User "
                    "Settings (eBay) and the page opens it next time.", "dim")

        in_background(app, work, done)

    row = ttk.Frame(box)
    row.pack(anchor="w", pady=(2, 0))
    choose = ttk.Button(row, text="Find the cards to list next",
                        style="Task.TButton", command=find_cards)
    choose.pack(side="left")
    add_tooltip(choose, TOOLTIPS["Find the cards to list next"])

    def open_last():
        page = state["page"]
        if page is None or not Path(page).is_file():
            folder = BASE / "ebay_fill"
            pages = sorted(folder.glob("ebay_fill_*.html")) \
                if folder.is_dir() else []
            page = pages[-1] if pages else None
        if page is None:
            messagebox.showinfo("No list yet",
                                "Choose the next cards first; the page is "
                                "written then.", parent=box.winfo_toplevel())
            return
        open_path(page)

    last_button = ttk.Button(row, text="Open the last list",
                             command=open_last)
    last_button.pack(side="left", padx=8)
    add_tooltip(last_button, TOOLTIPS["Open the last list"])
    ttk.Button(row, text="Open the eBay listing page",
               command=lambda: app.open_webpages(
                   [str(app.settings.get("ebay_selling_url")
                        or EBAY_ACTIVE_URL)])).pack(side="left")
    add_tooltip(row.winfo_children()[-1], TOOLTIPS["Open the eBay listing page"])

    set_button = ttk.Button(box, text="Create an eBay card set...",
                            command=lambda: ebay_card_set.open_builder(
                                box, app, BASE, open_path))
    set_button.pack(anchor="w", pady=6)
    add_tooltip(set_button, TOOLTIPS["Create an eBay card set..."])

    #  -- the cards on the page, and the ones that are never offered ---------
    #  The page holds every chosen card, so the list holds every chosen card:
    #  a list that stopped at twenty is a list the twenty-first card cannot be
    #  marked from. Marking writes a note in the app folder, not a site change.
    cards_label = ttk.Label(box, text="No cards chosen yet.",
                            style="Dim.TLabel", wraplength=780,
                            justify="left")
    cards_label.pack(anchor="w", pady=(8, 2))
    cards_frame = ttk.Frame(box)
    cards_frame.pack(fill="x")
    cards_list = tk.Listbox(cards_frame, height=8, exportselection=False)
    cards_scroll = ttk.Scrollbar(cards_frame, orient="vertical",
                                 command=cards_list.yview)
    cards_list.configure(yscrollcommand=cards_scroll.set)
    cards_list.pack(side="left", fill="both", expand=True)
    cards_scroll.pack(side="right", fill="y")

    skip_row = ttk.Frame(box)
    skip_row.pack(anchor="w", pady=(4, 0))
    skip_note = ttk.Label(box, text="", style="Dim.TLabel", wraplength=780,
                          justify="left")
    skip_note.pack(anchor="w", pady=(2, 0))

    def skip_text():
        """The line under the buttons: what the next list will leave out."""
        count = len(state["skips"])
        if not count:
            return ("No card is marked to skip. Select a card above to leave "
                    "it out of this list and every later one.")
        return ("%s %s left out of every list, here and in the batch."
                % (ebay_skip.summary(state["skips"]).rstrip("."),
                   "is" if count == 1 else "are"))

    def redraw_cards():
        """Show the page's cards, every one of them, and the skips beside them."""
        try:
            cards_list.delete(0, "end")
            chosen = state["chosen"]
            width = len(str(len(chosen)))
            for index, product in enumerate(chosen, 1):
                cards_list.insert("end", ebay_fill.row_text(
                    product, number=index, width=width))
            if chosen:
                cards_label.configure(text=(
                    "%d card%s on this page, in the order they are listed. "
                    "Select the one to leave out of this list and every later "
                    "one." % (len(chosen), "" if len(chosen) == 1 else "s")))
            elif state["note"]:
                cards_label.configure(text="No card is on this page.")
            else:
                cards_label.configure(text="No cards chosen yet.")
            skip_note.configure(text=skip_text())
        except Exception:
            pass          # the window went away; the file is still right

    def rewrite_page(note):
        """Write the page again, in the file this selection wrote.

        The same file on purpose: one page per selection, and a card marked to
        skip is gone from the one that is already open in the browser's tab
        the moment it is reloaded - not only from the next page.
        """
        page = state["page"]
        if not page or not Path(page).is_file():
            return ""
        text, _templates = ebay_fill.render(state["chosen"], app.settings,
                                            note=note)
        try:
            Path(page).write_text(text, encoding="utf-8")
        except OSError as exc:
            say("The page could not be written again: %s" % exc, "err")
            return ""
        return page

    def skip_selected():
        """Mark the selected card to skip, and take it off this page."""
        picked = cards_list.curselection()
        if not picked:
            messagebox.showinfo(
                "Pick a card first",
                "Select the card on the list above - the one that should never "
                "be offered for eBay again.")
            return
        index = int(picked[0])
        if not 0 <= index < len(state["chosen"]):
            return
        product = state["chosen"][index]
        key = ebay_skip.key_of(product)
        if not key:
            messagebox.showinfo(
                "That card cannot be marked",
                "It has no SKU and no product id, so there is nothing a later "
                "list could recognize it by.\n\nNothing was changed.")
            return
        if not messagebox.askyesno(
                "Mark this card to skip?",
                "%s\n\nIt comes off this page now, and out of every eBay Quick "
                "List after this one - in this panel and in the batch.\n\n"
                "Nothing on any site is changed: this is one line in "
                "ebay-skips.json beside the app, and Skipped cards... puts it "
                "back.\n\nMark it now?" % (ebay_fill.title_of(product)
                                            or "That card"),
                parent=box.winfo_toplevel()):
            say("Nothing was marked.", "dim")
            return
        marked = ebay_skip.mark(state["skips"], key, product)
        path = ebay_skip.path_for(BASE)
        saved = ebay_skip.save(path, marked)
        say(ebay_skip.marked_sentence(product, saved, path),
            "ok" if saved else "err")
        if not saved:
            return          # a mark that was not saved is not a skip
        state["skips"] = marked
        state["chosen"] = [row for position, row in enumerate(state["chosen"])
                           if position != index]
        note = ("%s is marked to skip, so it is not on this page and will not "
                "be offered again. %d card%s on the page now."
                % (ebay_fill.title_of(product) or "That card",
                   len(state["chosen"]), "" if len(state["chosen"]) == 1
                   else "s"))
        state["note"] = note
        summary.configure(text=note)
        page = rewrite_page(note)
        if page:
            say("The page was written again without it: %s" % page, "dim")
        redraw_cards()

    def show_skipped():
        """The cards marked to skip, and the way to put one back."""
        top = tk.Toplevel(app)
        top.title("Cards marked to skip")
        top.transient(app)
        top.geometry("780x420")
        frame = ttk.Frame(top, padding=(12, 10))
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="These cards are never offered on an eBay Quick "
                             "List - not here, and not in the batch.",
                  wraplength=740, justify="left").pack(anchor="w")
        listing = tk.Listbox(frame, height=12, exportselection=False)
        listing.pack(fill="both", expand=True, pady=(8, 0))
        note = ttk.Label(frame, text="", wraplength=740, justify="left")
        note.pack(anchor="w", pady=(6, 0))

        def fill():
            listing.delete(0, "end")
            rows = ebay_skip.rows(state["skips"])
            width = len(str(len(rows)))
            for index, row in enumerate(rows, 1):
                listing.insert("end", "%s. %s  [%s]  marked %s" % (
                    str(index).rjust(width or 1), row["title"], row["key"],
                    row["at"] or "earlier"))
            note.configure(text=("%d card%s marked to skip."
                                 % (len(rows), "" if len(rows) == 1 else "s"))
                           if rows else
                           "No card is marked to skip: every unlisted card is "
                           "offered.")

        def put_back():
            picked = listing.curselection()
            if not picked:
                note.configure(text="Select the card to put back first.")
                return
            rows = ebay_skip.rows(state["skips"])
            index = int(picked[0])
            if not 0 <= index < len(rows):
                return
            row = rows[index]
            kept = ebay_skip.unmark(state["skips"], row["key"])
            path = ebay_skip.path_for(BASE)
            saved = ebay_skip.save(path, kept)
            if saved:
                state["skips"] = kept
            say(ebay_skip.unmarked_sentence({"title": row["title"]}, saved,
                                            path), "ok" if saved else "err")
            fill()
            skip_note.configure(text=skip_text())
            note.configure(text=(("%s is offered again - press Find the cards "
                                 "to list next to include it." % row["title"])
                                if saved else note.cget("text")))

        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(8, 0))
        back_btn = ttk.Button(buttons, text="Put the selected card back",
                              command=put_back)
        back_btn.pack(side="left")
        add_tooltip(back_btn, TOOLTIPS["Put the selected card back"])
        ttk.Button(buttons, text="Close", command=top.destroy).pack(
            side="right")
        fill()
        attach_tooltips(top)

    skip_btn = ttk.Button(skip_row, text="Skip the selected card...",
                          command=skip_selected)
    skip_btn.pack(side="left")
    add_tooltip(skip_btn, TOOLTIPS["Skip the selected card..."])
    skipped_btn = ttk.Button(skip_row, text="Skipped cards...",
                             command=show_skipped)
    skipped_btn.pack(side="left", padx=6)
    add_tooltip(skipped_btn, TOOLTIPS["Skipped cards..."])
    redraw_cards()

    panel_note(box, (
        "Reads your website's whole catalogue and your eBay store's active "
        "listings, then keeps the cards that are not on eBay yet and fit "
        "under your limit - in the order chosen above: dearest, newest, oldest, "
        "cheapest, or the cards you type, one after another. A card already "
        "there is matched by SKU first and then by title, so it is not offered "
        "twice. *Only this category* narrows the catalogue to one category of "
        "the website, and is blank for all of it.\n\n"
        "The page it opens is the eBay Quick List for those cards: click a "
        "field to copy it, drag it onto the eBay form, open the matching "
        "template, and submit. The template pages for the sports your cards "
        "belong to are opened too - at most a handful, never one per card. "
        "Nothing is listed or changed by this panel.\n\n"
        "Left out, and said on the console: cards with no price, cards the "
        "website has none of, unpublished products, anything outside the "
        "category you named, and anything already listed. The order and the "
        "limit are remembered in User Settings.\n\n"
        "A card that must never be listed - damaged, kept, photographed "
        "wrong - can be marked once: select it on the list above and press "
        "*Skip the selected card...*. It comes off the page that is already "
        "open and out of every later Quick List, in this panel and in the "
        "batch, because both read the same small file beside the app. "
        "*Skipped cards...* lists them and puts one back. Nothing on any site "
        "is changed by either button."))


def build_combine(parent, app):
    panel_header(parent, app, "combine")
    box = ttk.Frame(parent)
    box.pack(fill="x")

    def go(dry):
        app.run_tool("combine-cs-csvs.py", ["--dry-run"] if dry else [],
                     "Combine import CSVs" + (" (preview)" if dry else ""),
                     cwd=app.settings.get("pipeline_dir", str(WORK)))

    row = ttk.Frame(box)
    row.pack(anchor="w", pady=4)
    ttk.Button(row, text="Preview (--dry-run)", command=lambda: go(True)).pack(
        side="left")
    ttk.Button(row, text="Combine now", command=lambda: go(False)).pack(
        side="left", padx=8)
    ttk.Button(box, text="Open the batch folder",
               command=lambda: open_path(app.settings.get("pipeline_dir",
                                                          WORK))).pack(
        anchor="w")


def _rerun_input_for(app, script, choose=False):
    """The AI reply a re-run should reuse; asks for a file when none exists."""
    text = None if choose else newest_ai_text(app, script)
    if text is None:
        picked = filedialog.askopenfilename(
            title="Which AI listing text should the re-run use?",
            initialdir=str(script.parent),
            filetypes=[("AI listing text", "*.txt"), ("All files", "*.*")],
            parent=app)
        if not picked:
            messagebox.showinfo(
                "Re-run cancelled",
                "This step rebuilds a CSV from the AI reply used for the "
                "batch.\n\nRun the card pipeline once (it saves "
                "_card_input.txt beside card_pipeline.py), or press the "
                "button again and choose the text file.", parent=app)
            return None
        text = Path(picked)
    return text


def _rerun_market(app, market, input_path=None):
    """Start `card_pipeline.py rerun --market <market>` for one marketplace."""
    label = MARKET_RERUNS[market][0]
    script = find_pipeline_script(app.settings)
    if script is None:
        messagebox.showwarning(
            "Batch folder not found",
            "I could not find card_pipeline.py. Set your batch folder in "
            "User settings, then try this button again.", parent=app)
        return
    args = ["rerun", "--market", market]
    if market in RERUN_NEEDS_CARDS:
        text = input_path or _rerun_input_for(app, script)
        if text is None:
            return
        args += ["--input", str(text)]
    if market == "woocommerce":
        #  This button rebuilds the CSV. Creating the products from it is an
        #  extra that is only offered once the keys are there - asking a
        #  person to set up keys for a CSV rebuild would be the app mistaking
        #  what they pressed. The batch itself still asks every time.
        site, key, secret = read_woo_credentials(BASE / "woo-keys.txt")
        choice = "none" if not (site and key and secret) \
            else ask_create_products(app)
        if choice is None:
            return
        args += {
            "draft": ["--create-products", "--draft-products", "--confirmed"],
            "publish": ["--create-products", "--publish-products",
                        "--confirmed"],
            "none": ["--no-create-products", "--confirmed"],
        }[choice]
    app.run_tool(str(script), args, "Re-run: " + label,
                 cwd=str(script.parent))


def build_markets(parent, app):
    panel_header(parent, app, "markets")
    box = ttk.Frame(parent)
    box.pack(fill="x")
    chosen = {"path": None}

    status = ttk.Label(box, text="", style="Dim.TLabel", wraplength=780,
                       justify="left")
    status.pack(anchor="w", pady=(0, 4))

    def refresh():
        path = chosen["path"]
        if path is None or not Path(path).is_file():
            found = newest_ai_text(app)
            path = str(found) if found else None
            chosen["path"] = path
        status.config(text=(
            "AI listing text for re-runs: %s" % path if path else
            "No AI listing text found yet. The CSV re-runs will ask for the "
            "file; run the card pipeline once and it saves _card_input.txt "
            "beside card_pipeline.py."))

    def choose():
        script = find_pipeline_script(app.settings)
        if script is None:
            messagebox.showwarning(
                "Batch folder not found",
                "I could not find card_pipeline.py. Set your batch folder "
                "in User settings, then try again.", parent=app)
            return
        text = _rerun_input_for(app, script, choose=True)
        if text is not None:
            chosen["path"] = str(text)
            refresh()

    row = ttk.Frame(box)
    row.pack(anchor="w", pady=2)
    for index, market in enumerate(MARKET_RERUNS):
        label, tip = MARKET_RERUNS[market]
        button = ttk.Button(row, text=label,
                            command=lambda m=market: _rerun_market(
                                app, m, chosen["path"]))
        button.pack(side="left", padx=(0 if index == 0 else 6, 0))
        add_tooltip(button, tip)

    tools = ttk.Frame(box)
    tools.pack(anchor="w", pady=(6, 2))
    ttk.Button(tools, text="Choose a different AI text...",
               command=choose).pack(side="left")
    ttk.Button(tools, text="Open the batch folder",
               command=lambda: open_path(app.settings.get("pipeline_dir",
                                                          str(WORK)))
               ).pack(side="left", padx=8)
    ttk.Label(box, text="Images are never moved or renamed here, and the "
              "marketplace you do not choose is left untouched.",
              style="Dim.TLabel", wraplength=780,
              justify="left").pack(anchor="w", pady=(4, 0))
    refresh()


def canadianshopper_results_dir(app):
    return Path(app.settings.get("pipeline_dir") or str(WORK)) / "canadianshopper_products"


def canadianshopper_ready_dir(app):
    return canadianshopper_results_dir(app) / "cs-ready"


def canadianshopper_cache_path(app):
    return canadianshopper_results_dir(app) / "cs-image-cache.json"


def _build_draft_publisher_controls(parent, app):
    """Embed the preview/apply controls wherever the CS pipeline is shown."""
    report = canadianshopper_results_dir(app) / "cs-publish-report.csv"

    def run_publisher(apply=False):
        args = ["--cookie-file", str(CS_COOKIE_FILE), "--report", str(report)]
        confirm = None
        title = "Preview CanadianShopper drafts"
        if apply:
            args.append("--apply")
            title = "Publish ready CanadianShopper drafts"
            confirm = (
                "Scan your CanadianShopper drafts and offer to activate only "
                "products that pass all readiness checks?\n\nNothing is "
                "activated unless you also type PUBLISH in the output console.")
        app.run_tool("cs-publish-drafts.py", args, title,
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     confirm=confirm)

    publish_row = ttk.Frame(parent)
    publish_row.pack(anchor="w", pady=(2, 2))
    preview_button = ttk.Button(
        publish_row, text="Preview drafts",
        command=lambda: run_publisher(False))
    preview_button.pack(side="left")
    add_tooltip(preview_button,
                "Read the vendor's drafts and write a readiness report; no products change.")
    publish_button = ttk.Button(
        publish_row, text="Publish ready drafts",
        command=lambda: run_publisher(True))
    publish_button.pack(side="left", padx=(6, 0))
    add_tooltip(publish_button,
                "Two confirmations are required. Only drafts passing every readiness check are activated.")
    ttk.Button(parent, text="Open the publish report",
               command=lambda: open_path(report) if report.is_file() else
               messagebox.showinfo("No report yet",
                                   "Preview drafts first to create the report.",
                                   parent=app)).pack(anchor="w", pady=(1, 0))


def consolidate_cs_staged_history(ready_dir, current_csvs, app):
    try:
        pipeline_tools = str(BASE / "pipeline")
        if pipeline_tools not in sys.path:
            sys.path.insert(0, pipeline_tools)
        from output_history import consolidate_csv_history
        result = consolidate_csv_history(
            ready_dir, "canadianshopper_import_*.csv",
            "canadianshopper_staged_history.csv",
            exclude_paths=current_csvs, key_fields=("title",))
        if result["files"]:
            app.console_line(
                "Staged CS history updated: %s (%d rows); removed %d old file(s)." %
                (result["history"], result["rows"], result["deleted"]), "ok")
        return result
    except Exception as exc:
        app.console_line("Could not consolidate older staged CSVs: %s" % exc, "err")
        app.console_line("Older files were kept; the current batch remains separate.", "dim")
        return None


def build_stage(parent, app):
    panel_header(parent, app, "stage")
    box = ttk.Frame(parent)
    box.pack(fill="x")

    def go(dry=False):
        results = canadianshopper_results_dir(app)
        ready = canadianshopper_ready_dir(app)
        sources = sorted(results.glob("canadianshopper_import_*.csv"))
        if not sources:
            messagebox.showinfo(
                "No CanadianShopper batch",
                "Run the card pipeline first. Its current CSV batch will be "
                "saved in %s." % results, parent=app)
            return
        action = TOOL_ACTION(cs_stage.ACTION)
        if action:
            #  The plugin reports every row now, so the panel names the cards
            #  that failed instead of only what the exit code said. Its answer
            #  is written beside the batch and read once the run is over.
            stage_out = results / "photo-stage.json"
            try:
                stage_out.unlink()
            except FileNotFoundError:
                pass
            args = cs_stage.args(
                results, stage_out, ready_dir=ready,
                cookie_file=(CS_COOKIE_FILE if CS_COOKIE_FILE.is_file()
                             else None), dry_run=dry)
            app.console_line(
                ("Checking %d CSV%s - nothing will be uploaded..."
                 % (len(sources), "" if len(sources) == 1 else "s"))
                if dry else
                ("Staging %d CSV%s: squaring each front, uploading it and "
                 "rewriting the ready CSVs..."
                 % (len(sources), "" if len(sources) == 1 else "s")), "cmd")
            app.run_tool(action, args,
                         "Preview the photos" if dry else "Stage the photos",
                         cwd=app.settings.get("pipeline_dir", str(WORK)),
                         on_done=lambda rc: arrived(rc, stage_out, sources, dry))
            return
        #  A plugin older than 1.0.40 answers with an exit code and no per-row
        #  report; the command it documents is the one that still works.
        args = ["--mode", "prepare", "-y",
                "--cookie-file", str(CS_COOKIE_FILE),
                "--ready-dir", str(ready),
                "--cache", str(canadianshopper_cache_path(app)),
                "--report", str(results / "cs-image-report.csv")]
        for source in sources:
            args += ["--csv", str(source)]
        app.run_tool(TOOL_ACTION(CS_PHOTO_STAGE) or "cs-image-sync.py",
                     args, "Stage the photos",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=lambda rc: rc == 0 and _after_stage(sources))

    def arrived(rc, stage_out, sources, dry):
        """Say what the plugin reported, per card, and go on when it may.

        A partial batch (exit 1) is not a failed batch: the rows it staged are
        on the site and their CSVs are written, so the history is updated and
        only the failed rows are named. Exit 2 is fatal - the plugin then puts
        its own reason in the same file, quoted rather than guessed at.
        """
        stage = cs_stage.read_stage(stage_out)
        said = cs_stage.report(stage, rc, dry_run=dry)
        for tag, text in said["lines"]:
            app.console_line(text, tag)
        if not said["known"]:
            app.console_line(
                "The staging step finished (exit %s) without writing its "
                "answer to %s, so nothing can be said per card."
                % (rc, stage_out), "err")
        if dry:
            app.console_line(
                "Nothing was uploaded and no CSV was changed. When the preview "
                "looks right, press \"Stage the photos (square + host + "
                "rewrite CSVs)\" without the preview.", "dim")
            return False
        if not cs_stage.exit_is_ok(rc):
            return False
        _after_stage(sources, cs_stage.output_paths(stage, stage_out.parent))
        return True

    def _after_stage(sources, outputs=None):
        ready = canadianshopper_ready_dir(app)
        if outputs:
            #  The plugin said which CSVs it wrote; a name guessed from the
            #  source would miss a batch it renamed or an output it refused.
            paths = [Path(path) for path in outputs]
            staged = [path for path in paths if path.is_file()]
            missing = [path for path in paths if not path.is_file()]
            for path in missing:
                app.console_line(
                    "The staging step reported %s as written, but it is not "
                    "there." % path, "err")
        else:
            staged = [ready / source.name for source in sources
                      if (ready / source.name).is_file()]
        if not staged:
            app.console_line("Staging finished but no current CSVs were found in %s." % ready,
                             "err")
            return
        consolidate_cs_staged_history(ready, staged, app)
        app.console_line(
            "Staged. Next: import the current CSV batch from %s on the website, "
            "then come back and press Wire." % ready, "ok")

    row = ttk.Frame(box)
    row.pack(anchor="w", pady=4)
    ttk.Button(row, text="Stage the photos (square + host + rewrite CSVs)",
               style="Task.TButton", command=go).pack(side="left")
    if TOOL_ACTION(cs_stage.ACTION):
        preview = ttk.Button(row, text="Preview the staging (no upload)",
                             command=lambda: go(dry=True))
        preview.pack(side="left", padx=(8, 0))
        add_tooltip(preview, TOOLTIPS["Preview the staging (no upload)"])
    ttk.Button(box, text="Open the cs-ready folder",
               command=lambda: open_path(canadianshopper_ready_dir(app))).pack(
                   anchor="w")
    ttk.Label(box, text="Cookie expired? The tool will ask right in the "
              "console - paste the answer there, or save it in the "
              "Connection panel first.", style="Dim.TLabel").pack(
                  anchor="w", pady=(4, 0))


def build_importpanel(parent, app):
    panel_header(parent, app, "importpanel")
    box = ttk.Frame(parent)
    box.pack(fill="x")
    row = ttk.Frame(box)
    row.pack(anchor="w", pady=4)
    ttk.Button(row, text="Open canadianshopper.ca",
               command=lambda: app.open_webpages([CS_HOME])).pack(side="left")
    ttk.Button(row, text="Open the cs-ready folder",
               command=lambda: open_path(canadianshopper_ready_dir(app))).pack(
                   side="left", padx=8)
    if getattr(app, "cs_addon", True):
        _build_draft_publisher_controls(box, app)
        ttk.Label(box, text=(
            "Preview changes nothing. Publishing uses the saved "
            "CanadianShopper cookie and requires the app confirmation plus "
            "typing PUBLISH in the console."),
            style="Dim.TLabel", wraplength=700, justify="left").pack(
                anchor="w", pady=(4, 0))
    else:
        ttk.Label(box, text="Photo staging and back-photo wiring are "
                  "provided by the CanadianShopper add-on. Until it is "
                  "installed, upload CSVs and photos in the website dashboard.",
                  style="Dim.TLabel", wraplength=640,
                  justify="left").pack(anchor="w", pady=(6, 0))


def build_wire(parent, app):
    panel_header(parent, app, "wire")
    box = ttk.Frame(parent)
    box.pack(fill="x")

    def go(dry):
        results = canadianshopper_results_dir(app)
        args = ["--mode", "wire", "--cookie-file", str(CS_COOKIE_FILE),
                "--ready-dir", str(canadianshopper_ready_dir(app)),
                "--cache", str(canadianshopper_cache_path(app))]
        if dry:
            args.append("--dry-run")
        app.run_tool(TOOL_ACTION(CS_PHOTO_WIRE) or "cs-image-sync.py", args,
                     "Wire the photos" + (" - DRY RUN" if dry else ""),
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     confirm=None if dry else
                     "Attach the hosted front + back gallery photos to the "
                     "listings you just imported?\n\nRun the Dry-run first "
                     "if you have not seen the plan yet.")

    row = ttk.Frame(box)
    row.pack(anchor="w", pady=4)
    ttk.Button(row, text="Dry-run (writes nothing)", command=lambda: go(True)
               ).pack(side="left")
    ttk.Button(row, text="Wire for real", command=lambda: go(False)).pack(
        side="left", padx=8)
    rep = first_existing(canadianshopper_results_dir(app) / "cs-image-report.csv",
                         BASE / "cs-image-report.csv",
                         WORK / "cs-image-report.csv")
    if rep:
        ttk.Button(box, text="Open the report (cs-image-report.csv)",
                   command=lambda: open_path(rep)).pack(anchor="w")
    ttk.Label(box, text="ok = attached | skip = already right | unmatched = "
              "title not found (check spelling) | no-back = no back photo "
              "staged", style="Dim.TLabel").pack(anchor="w", pady=(4, 0))


def build_rerun(parent, app):
    panel_header(parent, app, "rerun")
    box = ttk.Frame(parent)
    box.pack(fill="x")

    def go(dry):
        results = canadianshopper_results_dir(app)
        args = ["--mode", "upload", "--repoint-cache", "--images", "front,back",
                "--cookie-file", str(CS_COOKIE_FILE),
                "--cache", str(canadianshopper_cache_path(app)),
                "--report", str(results / "cs-repoint-report.csv")]
        if dry:
            args.append("--dry-run")
        app.run_tool("pad-and-upload.py", args,
                     "CanadianShopper: Re-point photos" +
                     (" - DRY RUN" if dry else ""),
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     confirm=None if dry else
                     "Re-point cached CanadianShopper listings to their "
                     "square front + back gallery photos?\n\nThe tool uses "
                     "the hosted URLs in the image cache; it needs no Woo "
                     "export and uploads no images. Review the dry-run first.")

    row = ttk.Frame(box)
    row.pack(anchor="w", pady=4)
    dry_button = ttk.Button(row, text="Preview cached changes",
                            command=lambda: go(True))
    dry_button.pack(side="left")
    add_tooltip(dry_button,
                "CanadianShopper plugin: create a review report; no listing changes or image uploads are made.")
    apply_button = ttk.Button(row, text="Re-point photos",
                              command=lambda: go(False))
    apply_button.pack(side="left", padx=8)
    add_tooltip(apply_button,
                "CanadianShopper plugin: apply the cached front/back photo URLs to matched listings.")


def build_sold(parent, app):
    #  The panel used to lead with two rows of radios and end with the buttons,
    #  so the first thing a person saw was configuration and the thing they
    #  actually came to do was below the fold - "I can't see how to run this".
    #  It now opens with the action: read what sold, look at it, then add it.
    panel_header(parent, app, "sold")
    box = ttk.Frame(parent)
    box.pack(fill="x")
    src = tk.StringVar(master=parent, value="typed")
    onch = tk.StringVar(master=parent, value="website")
    do_cs = tk.BooleanVar(master=parent, value=False)
    state = {"path": None, "preview": []}

    channel_names = {"website": "your website",
                     "canadianshopper": "CanadianShopper",
                     "facebook": "Facebook", "ebay": "eBay",
                     "inperson": "an in-person sale",
                     "other": "another place"}

    # ---------------------------------------------------------- credentials
    def keys_path():
        return BASE / "woo-keys.txt"

    def creds_or_offer():
        """(site, key, secret) or None, offering the one-time file when absent.

        The key file is the difference between a sale being one click and it
        being retyped by hand, so it is offered once, with that reason
        attached - and only when it is actually missing.
        """
        site, key, secret = read_woo_credentials()
        site = site or app.settings.get("woo_site_url", "")
        if site and key and secret:
            return site, key, secret
        if messagebox.askyesno(
                "One-time setup: your website's API keys",
                "I can read new orders straight from your website, so a sale "
                "is one click instead of retyping its title.\n\n"
                "That needs two lines in a private file beside the app:\n"
                "  woo-keys.txt\n"
                "  1. your website's address\n"
                "  2. a READ-ONLY WooCommerce key (Settings > Advanced > "
                "REST API > Add key)\n\n"
                "It is a one-time step, and it makes every later check one "
                "click. Fill it in now?"):
            open_woo_keys_file(app, app.settings.get("woo_site_url", ""))
            app.console_line("Fill in woo-keys.txt, save it, then press "
                             "Preview new orders again.", "dim")
        else:
            app.console_line("No website keys, so nothing can be read yet: "
                             "type the cards instead, or use the orders CSV.",
                             "dim")
        return None

    # ------------------------------------------------------------- preview
    def seen_numbers():
        return sale_preview.load_seen(SOLD_ORDERS_SEEN)

    def show_preview(rows, source_name, source="website"):
        """Put the previewed cards on screen. Writes nothing anywhere."""
        state["preview"] = rows
        state["preview_source"] = source
        listing.delete(0, "end")
        for row in rows:
            listing.insert("end", sale_preview.label(row))
        if rows:
            summary.configure(text=sale_preview.headline(rows))
            list_frame.pack(anchor="w", fill="x", pady=(3, 4))
            add_preview_btn.configure(
                text="Add these %d card%s to the checklist%s" % (
                    len(rows), "" if len(rows) == 1 else "s",
                    " and fix CanadianShopper" if do_cs.get() else ""))
            add_preview_btn.pack(anchor="w", pady=(0, 4))
            for line in sale_preview.describe(rows):
                app.console_line(line, "dim")
            app.console_line(
                "%s  (read from %s - nothing has been written yet)" %
                (sale_preview.headline(rows), source_name), "ok")
        else:
            list_frame.pack_forget()
            add_preview_btn.pack_forget()
            summary.configure(text="No new orders: everything %s has is "
                                   "already on the checklist." % source_name)
            app.console_line("No new orders on %s." % source_name, "ok")

    def preview_arrived(orders, error, source_name, source="website",
                        statuses=sale_preview.DEFAULT_STATUSES):
        """Draw what a read turned up - the only place a preview is decided."""
        if error is not None:
            message = getattr(error, "message", str(error))
            hint = getattr(error, "hint", "")
            messagebox.showerror("Could not read your orders",
                                 message +
                                 ("\n\n" + hint if hint else ""),
                                 parent=box.winfo_toplevel())
            app.console_line("Preview failed: %s %s" % (message, hint), "err")
            #  A failed read empties the list: an old preview must never stay
            #  on screen looking like today's answer, ready to be added.
            state["preview"] = []
            state["preview_source"] = ""
            listing.delete(0, "end")
            list_frame.pack_forget()
            add_preview_btn.pack_forget()
            summary.configure(text="Could not read your orders: " + message)
            return
        rows = sale_preview.unseen(
            sale_preview.order_rows(orders, statuses=statuses, source=source),
            seen_numbers())
        show_preview(rows, source_name, source)

    def read_website(creds):
        site, key, secret = creds
        summary.configure(text="Reading orders from %s..." % site)
        app.console_line("Reading orders from %s..." % site, "cmd")
        in_background(
            app,
            lambda: sale_preview.read_orders(woo_get, site, key, secret),
            lambda orders, error: preview_arrived(orders, error, "your website"))

    def read_canadianshopper():
        action = TOOL_ACTION(CS_ORDERS_ACTION)
        if not action:
            messagebox.showinfo(
                "CanadianShopper order list",
                "Reading CanadianShopper's own orders needs the plugin's order "
                "reader, and the installed plugin does not have it yet.\n\n"
                "Until it does, either choose \"my website\" if the sale went "
                "through the website, type the card with \"Type the cards...\", "
                "or search the store yourself - that is the secondary route "
                "and it needs no plugin at all.")
            app.console_line(
                "This CanadianShopper plugin has no order reader yet (%s). "
                "Website orders can still be previewed." % CS_ORDERS_ACTION,
                "dim")
            return
        out = BASE / "cs-orders.json"
        try:
            out.unlink()      # so an old answer can never be mistaken for this one
        except FileNotFoundError:
            pass
        args = ["--orders-out", str(out),
                "--days", str(sale_preview.DEFAULT_DAYS)]
        if CS_COOKIE_FILE.is_file():
            args += ["--cookie-file", str(CS_COOKIE_FILE)]
        summary.configure(text="Asking CanadianShopper for its orders...")

        def done(rc):
            if rc != 0:
                app.console_line("The CanadianShopper order read failed "
                                 "(exit %s); nothing was previewed." % rc, "err")
                summary.configure(text="CanadianShopper could not be read.")
                return False
            #  No status filter: WooCommerce's statuses are not
            #  CanadianShopper's, and the plugin already returns the orders it
            #  considers sold. Filtering here would silently drop every one.
            orders = sale_preview.read_orders_file(out)
            if orders is None:
                #  Exit 0 with no readable file is a failure, not an empty
                #  day: the plugin promised an answer and did not give one.
                preview_arrived(None, sale_preview.PreviewError(
                    "The CanadianShopper plugin finished but left no order "
                    "list to read.",
                    "Nothing was changed. The console above shows what the "
                    "plugin said."),
                    "CanadianShopper", source="canadianshopper",
                    statuses=())
                return False
            preview_arrived(orders, None, "CanadianShopper",
                            source="canadianshopper", statuses=())
            return True

        app.run_tool(action, args, "CanadianShopper orders",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=done)

    def preview_new():
        kind = sale_preview.channel_kind(onch.get())
        if kind == "plugin":
            read_canadianshopper()
            return
        if kind == "manual":
            messagebox.showinfo(
                "No order list to read",
                "%s keeps no order list this app can read, so there is nothing "
                "to preview.\n\nType the card with \"Type the cards...\", or "
                "search the title in the seller pages the checklist links to."
                % channel_names.get(onch.get(), "That channel").capitalize())
            return
        creds = creds_or_offer()
        if creds:
            read_website(creds)

    def add_previewed():
        """The previewed orders only - not everything the website has."""
        rows = state["preview"]
        if not rows:
            return
        if state.get("preview_source") == "canadianshopper":
            #  CanadianShopper's order numbers mean nothing to WooCommerce, so
            #  the cards go in by title - the same list the typed route uses,
            #  written from the preview instead of retyped by hand.
            card_list = BASE / "cs-sold-preview.txt"
            card_list.write_text("\n".join(
                row["card"] if int(row.get("qty") or 1) == 1
                else "%s, %d" % (row["card"], row["qty"])
                for row in rows) + "\n", encoding="utf-8")
            args = ["--list", str(card_list), "--sold-on", "canadianshopper",
                    "--checklist", str(CHECKLIST)]
        else:
            #  Only the website route needs the keys; a CanadianShopper sale
            #  is added by title and must not be blocked by a missing file.
            if not keys_path().is_file() and creds_or_offer() is None:
                return
            wanted = sorted({row["id"] or row["order"] for row in rows
                             if row["id"] or row["order"]})
            args = ["--woo-keys", str(keys_path()),
                    "--orders", ",".join(wanted),
                    "--checklist", str(CHECKLIST)]
        if do_cs.get():
            args.extend(["--cs", "--gui-dialogs", "--cs-tool",
                         TOOL("sold-cards.py"), "--cookie-file",
                         str(CS_COOKIE_FILE)])
        added = list(rows)

        def done(rc):
            #  Remembered only once the checklist tool says it succeeded: a
            #  preview whose sale was never written must come back next time.
            if rc != 0:
                app.console_line("The checklist tool did not finish (exit %s); "
                                 "these orders will still be previewed next "
                                 "time." % rc, "err")
                return False
            sale_preview.save_seen(SOLD_ORDERS_SEEN,
                                   sale_preview.remember(seen_numbers(), added))
            app.console_line("Added %s to the checklist." %
                             sale_preview.headline(added).rstrip("."), "ok")
            state["preview"] = []
            listing.delete(0, "end")
            list_frame.pack_forget()
            add_preview_btn.pack_forget()
            summary.configure(text="Added those cards. Press Preview new orders "
                                   "again for anything newer.")
            return True

        app.run_tool("sold-everywhere.py", args,
                     "Mark the sale(s) everywhere",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=done)

    def source_hint():
        """One line saying what Preview will read, for the chosen source."""
        kind = sale_preview.channel_kind(onch.get())
        if kind == "api":
            return ("Preview reads your website's orders since the last time "
                    "you added them. It uses the WooCommerce keys in "
                    "woo-keys.txt - reading needs no special permission - and "
                    "it is offered only when the keys are missing.")
        if kind == "plugin":
            if TOOL_ACTION(CS_ORDERS_ACTION):
                return ("Preview asks the CanadianShopper plugin for its own "
                        "orders, through the session cookie it already uses.")
            return ("The installed CanadianShopper plugin has no order reader "
                    "yet, so this source cannot be previewed - use your website "
                    "or type the card.")
        return ("%s has no order list this app can read: type the card, or "
                "search the title in that site." %
                channel_names.get(onch.get(), "That channel").capitalize())

    ttk.Label(box, text="New orders", style="H2.TLabel").pack(anchor="w")
    row_top = ttk.Frame(box)
    row_top.pack(anchor="w", pady=(2, 0))
    ttk.Button(row_top, text="Preview new orders", style="Task.TButton",
               command=preview_new).pack(side="left")

    summary = ttk.Label(box, text="Nothing previewed yet.", style="Dim.TLabel",
                        wraplength=680, justify="left")
    summary.pack(anchor="w", pady=(2, 0))

    list_frame = ttk.Frame(box)
    listing = tk.Listbox(list_frame, height=6, exportselection=False)
    scroll = ttk.Scrollbar(list_frame, orient="vertical",
                           command=listing.yview)
    listing.configure(yscrollcommand=scroll.set)
    listing.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")

    add_preview_btn = ttk.Button(box, text="Add these to the checklist",
                                 command=add_previewed)
    add_preview_btn.pack_forget()

    hint = ttk.Label(box, text=source_hint(), style="Dim.TLabel",
                     wraplength=680, justify="left")
    hint.pack(anchor="w", pady=(4, 0))

    def chosen_changed():
        hint.configure(text=source_hint())

    # --------------------------------------------------- where did it sell?
    ttk.Label(box, text="Where did it sell?", style="H2.TLabel").pack(
        anchor="w", pady=(10, 0))
    row = ttk.Frame(box)
    row.pack(anchor="w", pady=(2, 0))
    for txt, val in (("my website", "website"),
                     ("CanadianShopper", "canadianshopper"),
                     ("Facebook", "facebook"), ("eBay", "ebay"),
                     ("in person", "inperson"), ("somewhere else", "other")):
        ttk.Radiobutton(row, text=txt, value=val, variable=onch,
                        command=chosen_changed).pack(side="left", padx=(8, 0))

    # ------------------------------------------------------ how they are named
    ttk.Label(box, text="Name the cards", style="H2.TLabel").pack(
        anchor="w", pady=(10, 0))
    row2 = ttk.Frame(box)
    row2.pack(anchor="w", pady=(2, 0))
    for txt, val in (("type them", "typed"),
                     ("my website's orders CSV", "orders"),
                     ("website API key (woo-keys.txt)", "keys")):
        ttk.Radiobutton(row2, text=txt, value=val, variable=src).pack(
            side="left", padx=(8, 0))
    ttk.Label(
        box,
        text="These choices name the cards for the checklist below too; they "
             "are not plugin-only. Preview is the shortcut when the sale came "
             "from a site: it already knows the titles.",
        style="Dim.TLabel", wraplength=680, justify="left").pack(
            anchor="w", pady=(3, 0))

    # -------------------------------------------------- CanadianShopper stock
    if app.cs_addon:
        ttk.Label(box, text="CanadianShopper stock", style="H2.TLabel").pack(
            anchor="w", pady=(10, 0))
        ttk.Checkbutton(
            box, variable=do_cs,
            text="Also fix CanadianShopper now (separate from the sale source; "
                 "preview and approve before writing)",
            command=lambda: add_preview_btn.configure(
                text="Add these %d card%s to the checklist%s" % (
                    len(state["preview"]),
                    "" if len(state["preview"]) == 1 else "s",
                    " and fix CanadianShopper" if do_cs.get() else ""))
        ).pack(anchor="w", pady=(2, 2))
        ttk.Label(
            box,
            text="A stock comparison is a separate job: nothing here counts "
                 "your stock on other sites during a sale. The match picker "
                 "appears only after a valid session is loaded and a title is "
                 "unmatched or ambiguous.",
            style="Dim.TLabel", wraplength=680, justify="left").pack(
                anchor="w", pady=(0, 2))
    else:
        ttk.Label(box, text="Without the plugin, CanadianShopper stock changes "
                  "remain manual checklist tasks.", style="Dim.TLabel",
                  wraplength=680, justify="left").pack(anchor="w", pady=(10, 2))

    def source_args():
        """(args-for-sold-everywhere, args-for-sold-cards) or None."""
        if src.get() == "typed":
            if not state["path"]:
                messagebox.showinfo(
                    "Type the cards first",
                    "Press \"Type the cards...\" first - one card per "
                    "line:\n\n  Card title\n  Card title, 2        (two "
                    "copies sold)\n  Card title, last    (that was the "
                    "final copy - end listings)\n  Card title @facebook "
                    " (sold on Facebook, not the website)")
                return None
            se = ["--list", state["path"], "--sold-on", onch.get()]
            sc = ["--list", state["path"]]
            return se, sc
        if src.get() == "orders":
            f = filedialog.askopenfilename(
                title="Choose the orders CSV from your website",
                initialdir=app.settings.get("pipeline_dir", str(WORK)),
                filetypes=[("CSV files", "*.csv"), ("All files", "*.*")])
            if not f:
                return None
            a = ["--woo-orders-csv", f]
            return a, a
        kf = keys_path()
        if not kf.exists():
            ex = BASE / "woo-keys.txt.example"
            if ex.exists() and messagebox.askyesno(
                    "No woo-keys.txt yet",
                    "Copy woo-keys.txt.example to woo-keys.txt and fill it "
                    "in?\nIt holds your website's address and a READ-ONLY "
                    "REST key (WooCommerce -> Settings -> Advanced -> REST "
                    "API -> Add key)."):
                open_woo_keys_file(
                    app, app.settings.get("woo_site_url", ""))
            else:
                messagebox.showinfo("Needed",
                                    "Save your website's url + ck_.../cs_... "
                                    "key as %s first." % kf)
            return None
        return ["--woo-keys", str(kf)], ["--woo-keys", str(kf)]

    def add_rows():
        got = source_args()
        if not got:
            return
        se, sc = got
        args = se + ["--checklist", str(CHECKLIST)]
        if do_cs.get():
            args.extend(["--cs", "--gui-dialogs", "--cs-tool",
                         TOOL("sold-cards.py"), "--cookie-file",
                         str(CS_COOKIE_FILE)])

        # Keep the title as this sale's durable input, then help find the
        # remaining listings. Woo opens the orders list. CanadianShopper,
        # eBay and Facebook have seller pages, but no reliable search URL is
        # assumed; copy the title so the user can paste it into each search.
        source_was_typed = src.get() == "typed"
        sale_channel = onch.get()
        typed_text = ""
        if source_was_typed and state["path"]:
            try:
                typed_text = Path(state["path"]).read_text(
                    encoding="utf-8", errors="replace")
            except Exception as exc:
                log("could not read typed sale list: %s" % exc)

        started = app.run_tool("sold-everywhere.py", args,
                               "Mark the sale(s) everywhere",
                               cwd=app.settings.get("pipeline_dir", str(WORK)))
        # Launch search/follow-up pages as soon as the sale command starts,
        # independently of the optional plugin run. The CS leg can be waiting
        # for a cookie, a match choice, or explicit approval; don't make that
        # delay suppress the other follow-up channels.
        if started and source_was_typed:
            title = typed_sale_title(typed_text)
            if not title:
                app.console_line(
                    "Several cards were entered; use the checklist links one "
                    "card at a time to avoid opening many Edge tabs.", "dim")
            else:
                if not to_clipboard(app, title):
                    log("could not copy sale title")
                browser = app.open_webpages(
                    sale_followup_urls(title, sale_channel, app.settings),
                    new_window=True)
                app.console_line(
                    "Opened the follow-up pages in %s. WooCommerce opens the "
                    "orders list. Paste the copied title into the "
                    "CanadianShopper store search and eBay/Facebook manually. "
                    "The optional CanadianShopper stock preview/approval runs "
                    "separately; no listing was changed by opening these pages." %
                    browser, "ok")

    def fix_cs(apply):
        got = source_args()
        if not got:
            return
        _se, sc = got
        # Preview mode is read-only but should still offer the interactive
        # title matcher when a sale title is fuzzy/unmatched.
        args = sc + ["--cookie-file", str(CS_COOKIE_FILE), "--gui-dialogs"]
        if apply:
            args.append("--apply")
        app.run_tool("sold-cards.py", args,
                     "CanadianShopper stock - " + ("APPLY" if apply else
                                                   "preview"),
                     cwd=app.settings.get("pipeline_dir", str(WORK)))

    def compare_this_card():
        """Hand one card to the stock panel, which does the comparing."""
        card = ""
        if len(state["preview"]) == 1:
            card = state["preview"][0]["card"]
        elif state["path"]:
            try:
                lines = [line.strip() for line in Path(state["path"]).read_text(
                    encoding="utf-8", errors="replace").splitlines()]
            except Exception as exc:
                log("could not read typed sale list: %s" % exc)
                lines = []
            lines = [line for line in lines
                     if line and not line.startswith("##")]
            if len(lines) == 1:
                card = lines[0].split(",")[0].strip()
        if not card:
            messagebox.showinfo(
                "Which card?",
                "This opens the stock panel for ONE card. Either preview the "
                "sale first (so the card is known), or type the card on its "
                "own with \"Type the cards...\".\n\nFor the whole catalogue "
                "at once, use the Stock panel from the After a sale menu.")
            return
        app._stock_filter = card
        app.show_panel("stock")

    def type_cards():
        Editor(self_toplevel=box, title="Cards that sold",
               hint="One card per line:\n"
                    "  Card title\n"
                    "  Card title, 2        two copies sold\n"
                    "  Card title, last     final copy -> end the listings\n"
                    "  Card title @facebook sold on Facebook\n"
                    "  Card title @cs       sold on CanadianShopper\n"
                    "  Card title @ebay     sold on eBay\n"
                    "  Card title @inperson sold in person\n"
                    "A card number such as #254 is part of the title; use ## for comments.",
               initial="",
               save_to=BASE / "sold-cards.txt",
               save_label="Save title",
               save_hint="Enter adds another card line. Ctrl+Enter saves this "
                         "title and returns; then click Add to the checklist.",
               on_saved=lambda p: state.update(path=str(p)))

    # --------------------------------------------------------- manual route
    ttk.Label(box, text="Type it instead", style="H2.TLabel").pack(
        anchor="w", pady=(10, 0))
    row3 = ttk.Frame(box)
    row3.pack(anchor="w", pady=(2, 0))
    ttk.Button(row3, text="Type the cards...", command=type_cards).pack(
        side="left")
    ttk.Button(row3, text="Add to the checklist (and fix CS if ticked)",
               style="Task.TButton", command=add_rows).pack(side="left", padx=8)
    ttk.Button(row3, text="Compare this card's stock...",
               command=compare_this_card).pack(side="left")
    if app.cs_addon:
        row4 = ttk.Frame(box)
        row4.pack(anchor="w", pady=(4, 0))
        ttk.Button(row4, text="CanadianShopper only: preview the stock "
                   "change", command=lambda: fix_cs(False)).pack(side="left")
        ttk.Button(row4, text="Apply the previewed change",
                   command=lambda: fix_cs(True)).pack(side="left", padx=8)

    ttk.Label(box,
              text="This route is for a sale the app cannot read: enter the "
                   "cards, save the list, then add it to the checklist. One "
                   "typed card opens the remaining seller pages in the "
                   "browser, with the title copied for pasting. The "
                   "plugin-only CanadianShopper stock checkbox is independent; "
                   "no listing is changed automatically.",
              style="Dim.TLabel", wraplength=680, justify="left").pack(
                  anchor="w", pady=(6, 0))


def build_stock(parent, app, site_id="cs"):
    """Compare the website with one marketplace, and edit that marketplace.

    The comparison engine is the same for all three, so the panel is: built
    once for CanadianShopper (where the correction can be written) and once
    each for eBay and Facebook (where it cannot - neither publishes an API, and
    the app reads the page the seller is signed in to). What differs is the
    site's own read, the actions that site can take, and the words - so one
    panel with a site beside it, rather than three copies of the same list that
    would drift apart the first time one of them was fixed.
    """
    site_id = str(site_id or "cs")
    market_site = site_id if site_id in market_stock.SITES else ""
    is_cs = not market_site
    site_info = market_stock.SITES.get(market_site) or {}
    site_label = site_info.get("label") or "CanadianShopper"
    market_panel = {"ebay": "editeb", "facebook": "editfb"}.get(market_site, "")
    #  One job, on demand: which cards have a different number on two sites,
    #  and then the correction. Nothing here runs during a sale - the sale
    #  panel says plainly that comparing is a separate job.
    #
    #  The list is the place the work happens, not a report: the usual answer
    #  is "the website is right", so setting the other site to the website's
    #  count is one confirmed click for the whole list, a selection for the
    #  exceptions, and a card that only exists on one side can be dismissed so
    #  it stops coming back.
    panel_header(parent, app, market_panel or "stock")
    box = ttk.Frame(parent)
    box.pack(fill="x")

    #  A one-shot hand-off from the sale panel: "this card, please". It is
    #  consumed here so reopening the panel from the menu compares everything.
    focus = str(getattr(app, "_stock_filter", "") or "").strip()
    app._stock_filter = ""
    #  The order the list is read in is remembered with the other preferences:
    #  a person who sorts the comparison by card name wants it that way next
    #  time too, and the default is still what needs attention first.
    saved_sort = str(app.settings.get("stock_sort") or "").strip()
    if saved_sort not in dict(stock_compare.SORTS):
        saved_sort = stock_compare.DEFAULT_SORT
    state = {"card": focus, "rows": [], "pairs": [], "only_woo": [],
             "only_other": [], "label": site_label, "mode": "count",
             "skipped": 0, "catalog": {}, "items": [], "sort": saved_sort,
             "stale": None, "started": None}
    statuses = {}

    def credentials():
        site, key, secret = read_woo_credentials()
        site = site or app.settings.get("woo_site_url", "")
        if site and key and secret:
            return site, key, secret
        messagebox.showinfo(
            "One-time setup: your website's API keys",
            "Comparing stock reads your website's catalogue with the same "
            "WooCommerce keys as everything else. Changing a count on the "
            "website needs a key pair with Read/Write access; a read-only "
            "pair can still compare and can still fix CanadianShopper.\n\n"
            "woo-keys.txt is about to open. Fill it in, save it, then press "
            "Compare again.")
        open_woo_keys_file(app, app.settings.get("woo_site_url", ""))
        return None

    # --------------------------------------------------------- the ignore list
    def ignored_path():
        return BASE / stock_compare.IGNORED_FILE

    def ignored_entries():
        return stock_compare.load_ignored(ignored_path())

    def hide(rows):
        """Dismiss these cards so they are not compared again."""
        if not rows:
            messagebox.showinfo("Nothing selected",
                                "Select one or more rows in the list first.")
            return
        entries = stock_compare.remember_ignored(ignored_entries(), rows)
        if not stock_compare.save_ignored(ignored_path(), entries):
            messagebox.showerror(
                "Could not save the list",
                "The list of cards to stop asking about could not be written "
                "to %s." % ignored_path(), parent=box.winfo_toplevel())
            return
        for row in rows:
            app.console_line("Ignoring %s - it will not be compared again."
                             % row["card"], "dim")
        app.console_line("%d card%s now ignored. Restore them with \"Restore "
                         "ignored cards...\"." %
                         (len(rows), "" if len(rows) == 1 else "s"), "ok")
        redraw()

    def restore_ignored():
        entries = ignored_entries()
        if not entries:
            messagebox.showinfo("Nothing is ignored",
                                "No card has been dismissed, so there is "
                                "nothing to restore.")
            return
        names = [entry.get("title") or entry.get("key") for entry in entries]
        shown = "\n".join("  " + name[:80] for name in names[:12])
        if len(names) > 12:
            shown += "\n  ... and %d more" % (len(names) - 12)
        if not messagebox.askyesno(
                "Restore %d ignored card%s?" % (len(names),
                                                "" if len(names) == 1 else "s"),
                "These cards are being left out of comparisons:\n\n%s\n\n"
                "Restore all of them, so they are compared again?" % shown,
                parent=box.winfo_toplevel()):
            return
        stock_compare.save_ignored(ignored_path(), [])
        app.console_line("%d ignored card%s restored; press Compare again to "
                         "see them." % (len(names),
                                        "" if len(names) == 1 else "s"), "ok")
        summary.configure(text="Ignored cards restored. Press Compare again.")

    # ------------------------------------------------------------- the list
    def selected_rows():
        try:
            indexes = list(listing.curselection())
        except Exception:
            indexes = []
        rows = state["rows"]
        return [rows[i] for i in indexes if 0 <= i < len(rows)]

    def redraw():
        rows = stock_compare.sort_rows(
            stock_compare.action_list(state["pairs"], state["only_woo"],
                                      state["only_other"],
                                      stock_compare.ignored_keys(
                                          ignored_entries()),
                                      state["label"]),
            state["sort"])
        state["rows"] = rows
        listing.delete(0, "end")
        width = len(str(len(rows)))
        for position, row in enumerate(rows, start=1):
            listing.insert("end", stock_compare.label_action(
                row, state["label"], state["mode"], number=position,
                width=width))
        if rows:
            list_frame.pack(anchor="w", fill="x", pady=(3, 4))
            action_row.pack(anchor="w", pady=(0, 4))
        else:
            list_frame.pack_forget()
            action_row.pack_forget()
        hidden = stock_compare.hidden_count(state["pairs"], state["only_woo"],
                                            state["only_other"],
                                            stock_compare.ignored_keys(
                                                ignored_entries()))
        fixable = len([row for row in rows
                       if row["kind"] == stock_compare.FIX])
        text = stock_compare.summary([row for row in rows
                                      if row["kind"] == stock_compare.FIX],
                                     state["pairs"], state["only_woo"],
                                     state["only_other"], state["label"])
        if rows and not fixable:
            no_count = len(stock_compare.no_count_rows(rows))
            one_sided = len(rows) - no_count
            if no_count and one_sided:
                text = ("No counts disagree; %d card%s only on one side, %d "
                        "with no count on %s." %
                        (one_sided, "" if one_sided == 1 else "s", no_count,
                         state["label"]))
            elif no_count:
                text = ("No counts disagree; %d card%s on %s count nothing." %
                        (no_count, "" if no_count == 1 else "s",
                         state["label"]))
            else:
                text = "No counts disagree; %d card%s only on one side." % (
                    len(rows), "" if len(rows) == 1 else "s")
        no_count = len(stock_compare.no_count_rows(rows))
        if fixable and no_count:
            text += ("  %d more card%s on %s counting no stock." %
                     (no_count, "" if no_count == 1 else "s", state["label"]))
        sold_out_note = stock_compare.sold_out_note(state["only_woo"],
                                                    state["label"])
        if sold_out_note:
            text += "  " + sold_out_note
        archived_note = stock_compare.archived_note(state["pairs"],
                                                    state["label"])
        if archived_note:
            text += "  " + archived_note
        if hidden:
            text += "  %d ignored." % hidden
        if state["card"]:
            text = "%s  (only this card)" % text.rstrip(".")
        if state.get("stale"):
            #  Said with the counts, not only in the console: a comparison of
            #  yesterday's list is still useful, and must never read as though
            #  it were today's.
            text = ("%s  %s list read %s (%s) - not a fresh read."
                    % (text.rstrip("."), state["label"],
                       state["stale"]["stamp"], state["stale"]["age"]))
        summary.configure(text=text)
        return rows

    # ------------------------------------------------------- writing a change
    def copy_plan(plan):
        lines = ["%s -> %s %d" % (item["card"], state["label"], item["to"])
                 for item in plan]
        return to_clipboard(app, "\n".join(lines))

    def set_arrived(rc, plan, out, action):
        answer = {}
        if out.is_file():
            try:
                answer = json.loads(out.read_text(encoding="utf-8"))
            except Exception:
                answer = {}
        report = stock_compare.plugin_write_report(plan, answer)
        for entry in report["failed"]:
            app.console_line("Not changed: %s - %s" %
                             (entry["card"] or "a card", entry["why"]), "err")
        if rc != 0:
            #  The plugin's contract is "attempt nothing" on a non-zero exit, so
            #  the list is left exactly as it was.
            app.console_line("The stock change did not finish (exit %s). "
                             "Nothing was changed." % rc, "err")
            summary.configure(text="The stock change did not finish (exit %s)."
                                   % rc)
            return False
        changed = report["changed"]
        unknown = report["unknown"]
        if unknown:
            #  A card the plugin did not report on is not called fixed: it
            #  stays on the list and the console says why it is there.
            app.console_line(
                "%d card%s was not reported on by the plugin, so %s left on "
                "the list: compare again to see where it stands." %
                (len(unknown), "" if len(unknown) == 1 else "s",
                 "it is" if len(unknown) == 1 else "they are"), "err")
        if changed:
            #  The direction is spelled out in the success line too: this is
            #  the write that must never be mistaken for the opposite one.
            text = ("%d CanadianShopper count%s set to the website's count "
                    "(the website was not changed)" %
                    (len(changed), "" if len(changed) == 1 else "s"))
            if report["failed"]:
                text += "; %d could not be changed" % len(report["failed"])
            app.console_line(text + ". Press Compare again to confirm.", "ok")
            summary.configure(text=text + ". Compare again to confirm.")
        elif not unknown:
            app.console_line(
                "The plugin finished but reported no card as written, so the "
                "list is unchanged.", "err")
            summary.configure(text="The plugin reported no card as written.")
        #  Only the rows the plugin said it wrote leave the list, and only if
        #  the card really is no longer one this panel has anything to do about.
        done = {stock_compare.card_key(row["card"]) for row in changed}
        state["rows"] = [row for row in state["rows"]
                         if stock_compare.card_key(row["card"]) not in done]
        listing.delete(0, "end")
        width = len(str(len(state["rows"])))
        for position, row in enumerate(state["rows"], start=1):
            listing.insert("end", stock_compare.label_action(
                row, state["label"], state["mode"], number=position,
                width=width))
        if not state["rows"]:
            list_frame.pack_forget()
            action_row.pack_forget()
        return bool(changed)

    def run_set(rows):
        plan = stock_compare.plan_set(rows)
        if not plan:
            messagebox.showinfo(
                "Nothing to set",
                "Only a card that is on both sites can have its count set. "
                "Select one of the rows where the two numbers differ, or use "
                "\"Set CanadianShopper to the website's counts...\".")
            return
        lines = stock_compare.describe_plan(plan, state["label"])
        body = "\n".join(lines[:12])
        if len(lines) > 12:
            body += "\n  ... and %d more" % (len(lines) - 12)
        question = ("Direction: your website's count  ->  %s. Your website is "
                    "not changed.\n\n%s\n\n%s\n\nOnly those counts change: "
                    "nothing is added, removed or repriced. Write them now?" %
                    (state["label"],
                     stock_compare.plan_summary(plan, state["label"]), body))
        if state.get("stale"):
            question = "%s\n\n%s" % (stock_compare.stale_note(
                state["stale"], state["label"]), question)
        if not messagebox.askyesno("Set CanadianShopper to these counts?",
                                   question, parent=box.winfo_toplevel()):
            app.console_line("The stock change was not confirmed; nothing was "
                             "written.", "dim")
            return
        action = TOOL_ACTION(CS_STOCK_SET_ACTION)
        if not action:
            copied = copy_plan(plan)
            messagebox.showinfo(
                "This plugin cannot set stock yet",
                "The installed CanadianShopper plugin can list its stock but "
                "not write it, so nothing was changed.\n\nThe exact changes "
                "are in the console%s. Update the plugin to 1.0.21 or newer "
                "and this button will set them for you."
                % (" and on your clipboard" if copied else ""))
            for line in lines:
                app.console_line(line, "dim")
            app.console_line(
                "stock.set is not declared by the installed plugin (%s)." %
                CS_STOCK_SET_ACTION, "dim")
            return
        plan_path = BASE / "cs-stock-set.json"
        out = BASE / "cs-stock-set-result.json"
        try:
            out.unlink()
        except FileNotFoundError:
            pass
        plan_path.write_text(
            json.dumps({"items": plan}, indent=1, ensure_ascii=False),
            encoding="utf-8")
        args = ["--set-file", str(plan_path), "--set-out", str(out)]
        if CS_COOKIE_FILE.is_file():
            args += ["--cookie-file", str(CS_COOKIE_FILE)]
        summary.configure(text="Setting %d %s count%s..." %
                               (len(plan), state["label"],
                                "" if len(plan) == 1 else "s"))
        app.console_line(
            "Setting %d %s count%s from your website (your website is not "
            "changed)..." % (len(plan), state["label"],
                             "" if len(plan) == 1 else "s"), "cmd")
        app.run_tool(action, args, "Set CanadianShopper stock",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=lambda rc: set_arrived(rc, plan, out, action))

    # ---------------------------------------------------------- the state
    def change_state(rows_wanted, to):
        """Put cards back on sale, or archive them, at their own records.

        The comparison is where a card archived on the shop and still stocked
        on the website shows up - and until this button existed the only road
        to it was the listing panel, one card at a time. A listing's state is
        on the record ``/api/data/product/<listing-id>``, the address its
        proven fields are written to, keyed by the id the comparison already
        holds - so no product id is needed, and each write is one field, read
        back afterwards (``cs_state``).

        ``rows_wanted`` is the selection, or ``None`` for the whole list.
        """
        label = state["label"]
        put_back = str(to or "").lower() == "active"
        rows = state["rows"] if rows_wanted is None else rows_wanted
        if rows_wanted is None and not rows:
            messagebox.showinfo(
                "Nothing compared yet",
                "Press Compare first: the list is what names the cards, and "
                "it is empty.", parent=box.winfo_toplevel())
            return
        plan = stock_compare.state_plan(rows, to)
        if not plan:
            if rows_wanted is None:
                messagebox.showinfo(
                    "Nothing to %s" % ("put back on sale" if put_back
                                       else "archive"),
                    "No card on this list is %s on %s.\n\n"
                    "A card that is a draft is activated with \"Publish the "
                    "ready drafts...\"; a card that only exists on your "
                    "website is listed with \"List the selected cards on %s"
                    "...\"; and a card archived there with nothing left on "
                    "your website has nothing to put back on sale."
                    % ("archived" if put_back else "on sale", label, label),
                    parent=box.winfo_toplevel())
                return
            messagebox.showinfo(
                "Which cards?",
                "None of the selected cards is %s on %s. Select %s in the "
                "list first - the row says which state that listing is in."
                % ("archived" if put_back else "on sale", label,
                   "an archived one" if put_back else "one that is on sale"),
                parent=box.winfo_toplevel())
            return
        if not cs_plugin_installed(app):
            messagebox.showinfo(
                "The CanadianShopper plugin is not installed",
                cs_plugin_note("Putting cards back on sale on CanadianShopper"),
                parent=box.winfo_toplevel())
            app.console_line(
                "No state was changed: the CanadianShopper plugin is not "
                "installed, and it is the piece that talks to the shop.", "err")
            return
        body = "\n".join(stock_compare.state_lines(plan, limit=12))
        question = (
            "Direction: %s  ->  %s.\n\n%s\n\n%s\n\n"
            "Only that one field changes: each listing's own record - the "
            "address its stock count and price are written to - is written "
            "and read back afterwards. Your website is not changed%s. No "
            "price, count, title or photo is touched. Write %s now?"
            % (label, "on sale" if put_back else "archived",
               stock_compare.state_summary(plan, label), body,
               "" if put_back else (", so the card is still on sale there"
                                    if len(plan) == 1 else
                                    ", so the cards are still on sale there"),
               "it" if len(plan) == 1 else "them"))
        asked = ("Put %d card%s back on sale on %s?") if put_back else \
                ("Archive %d card%s on %s?")
        if not messagebox.askyesno(
                asked % (len(plan), "" if len(plan) == 1 else "s", label),
                question, parent=box.winfo_toplevel()):
            app.console_line("The state change was not confirmed; nothing was "
                             "written.", "dim")
            return
        cookie = load_cookie_text() or ""
        summary.configure(
            text="%s %d card%s on %s, then reading %s back..."
            % ("Putting" if put_back else "Archiving", len(plan),
               "" if len(plan) == 1 else "s", label,
               "it" if len(plan) == 1 else "each"))
        app.console_line(
            "%s %d card%s at %s own record on %s, then reading %s back..."
            % ("Putting" if put_back else "Archiving", len(plan),
               "" if len(plan) == 1 else "s",
               "that listing's" if len(plan) == 1 else "each listing's",
               label, "it" if len(plan) == 1 else "each"), "cmd")

        def work():
            answers = []
            for item in plan:
                listing_id = str(item["id"])
                answers.append((item, cs_state.change(
                    cs_record.url_for(listing_id, CS_HOME), cookie,
                    item["to"], expect=item["expect"], listing_id=listing_id,
                    listing={"name": item["card"]})))
            return answers

        def arrived(answers, error):
            if error is not None:
                app.console_line(
                    "The state could not be changed: %s. Nothing was changed "
                    "by this attempt." % error, "err")
                summary.configure(text="The state could not be changed: %s"
                                       % error)
                return
            moved = 0
            for item, result in answers:
                app.console_line(
                    cs_state.sentence(result, item.get("card") or ""),
                    "ok" if cs_state.changed(result) else "err")
                if not cs_state.changed(result):
                    continue
                moved += 1
                #  The comparison's own picture of the card moves with the
                #  site, so the list stops offering a change that is done.
                for pair in state.get("pairs") or []:
                    if str((pair.get("other") or {}).get("id")) == item["id"]:
                        pair["other"]["status"] = result["to"]
                for listing_item in state.get("only_other") or []:
                    if str(listing_item.get("id")) == item["id"]:
                        listing_item["status"] = result["to"]
            if moved:
                done = ("%s %d card%s on %s, read back after the write (your "
                        "website was not changed)" %
                        ("put back on sale" if put_back else "archived",
                         moved, "" if moved == 1 else "s", label))
                if moved < len(answers):
                    done += "; %d could not be changed" % (len(answers) - moved)
                app.console_line(done + ". Compare again to confirm.", "ok")
                summary.configure(text=done + ". Compare again to confirm.")
                redraw()
            else:
                summary.configure(text="The state was not changed.")
                app.console_line(
                    "The site did not accept the state change, so the list is "
                    "unchanged.", "err")

        in_background(app, work, arrived)

    def delete_selected():
        """Delete the selected listings from the shop, at their own records.

        Deleting is one listing's business - the card in front of you, named by
        its id - so it is never offered for the whole list. A card that only
        exists on your website has no listing there to delete, and is said to
        be that rather than sent nowhere.
        """
        rows = selected_rows()
        if not rows:
            messagebox.showinfo(
                "Which cards?",
                "Select the cards to delete in the list first: deleting is "
                "never done to a whole list from here, and each listing is "
                "named before anything is sent.",
                parent=box.winfo_toplevel())
            return
        items = [{"id": row.get("other_id"),
                  "name": row.get("card") or "",
                  "state": stock_compare.status_words(
                      {"status": row.get("state") or ""}),
                  "qty": row.get("other")}
                 for row in rows if row.get("other_id") not in (None, "")]
        if not items:
            messagebox.showinfo(
                "Nothing to delete",
                "None of the selected cards is on %s, so there is no listing "
                "there to delete." % state["label"],
                parent=box.winfo_toplevel())
            app.console_line(
                "Nothing was deleted: a card that only exists on your website "
                "has no listing on %s." % state["label"], "dim")
            return

        def then(gone):
            if not gone:
                return
            wanted = {str(item.get("id")) for item, _result in gone}
            state["pairs"] = [
                pair for pair in state.get("pairs") or []
                if str((pair.get("other") or {}).get("id")) not in wanted]
            state["only_other"] = [
                item for item in state.get("only_other") or []
                if str(item.get("id")) not in wanted]
            state["rows"] = [
                row for row in state.get("rows") or []
                if str(row.get("other_id")) not in wanted]
            redraw()
            app.console_line(
                "%d card%s deleted from %s. Compare again to confirm."
                % (len(wanted), "" if len(wanted) == 1 else "s",
                   state["label"]), "ok")

        delete_listings(app, box.winfo_toplevel(), items, summary=summary,
                        then=then)

    def put_back_all():
        change_state(None, "active")

    def put_back_selected():
        change_state(selected_rows(), "active")

    def archive_selected():
        change_state(selected_rows(), "archived")

    # ------------------------------------------------------------- repricing
    def reprice(rows_wanted):
        """Set CanadianShopper's prices to the website's - on the proven field.

        The comparison already holds both prices, so this is the one place
        where a whole run of price differences can be looked at before any of
        them is written. It writes through the listing's own record
        (``cs_record``), one listing at a time, only because a proof settled
        ``priceCad`` on this shop; and every listing is read back after its
        write, so the answer is what the site shows, not what was sent.

        ``rows_wanted`` is the pairs to consider. The counters beside the list
        are counts of stock, so a card whose counts agree but whose price does
        not is still in the pairs - which is exactly why this takes the pairs
        rather than the rows on screen.
        """
        if not cs_plugin_installed(app):
            #  The proof and the record write reach the shop's API directly,
            #  and the plugin is what owns that conversation - so this button
            #  is offered only while the plugin is installed.
            messagebox.showinfo(
                "The CanadianShopper plugin is not installed",
                cs_plugin_note("Setting prices on CanadianShopper"),
                parent=box.winfo_toplevel())
            app.console_line(
                "No price was written: the CanadianShopper plugin is not "
                "installed, and it is the piece that talks to the shop.",
                "err")
            return
        pairs = state.get("pairs") or []
        if not pairs:
            messagebox.showinfo(
                "Nothing compared yet",
                "Press Compare first: a price is written from what the two "
                "sides say about each card. Nothing was sent.",
                parent=box.winfo_toplevel())
            return
        proofs = cs_proof.load_proofs(BASE)
        if not cs_proof.settled("priceCad", proofs):
            messagebox.showinfo(
                "The price has not been proven writable yet",
                "Nothing was sent. Repricing writes each listing's own record, "
                "and that is only done for a field a proof has settled.\n\n"
                "Run \"Prove a field can be written\" with Price chosen in the "
                "CanadianShopper panel - it writes one cent more, reads the "
                "record back, and puts it back - and then this button will set "
                "prices.", parent=box.winfo_toplevel())
            app.console_line(
                "No price was written: priceCad has no saved proof on this "
                "machine. Run the Price proof first.", "err")
            return
        if rows_wanted:
            #  A row is about one website product, and the pair behind it is
            #  what holds both prices: match on the product id the row names.
            wanted = {str(row.get("woo_id")) for row in rows_wanted
                      if row.get("woo_id") is not None}
            pairs = [pair for pair in pairs
                     if str((pair.get("woo") or {}).get("id")) in wanted]
        found = cs_record.price_plan(pairs, state.get("catalog"), proofs)
        items = found["items"]
        notes = found.get("notes") or {}
        if not items:
            text = ("No compared card has a price that differs from the "
                    "website's.")
            if notes.get("no_listing_price"):
                text += (" %d listing%s reported no price at all - a reader "
                         "older than plugin 1.0.28 does not send one, and a "
                         "price is not guessed." %
                         (notes["no_listing_price"],
                          "" if notes["no_listing_price"] == 1 else "s"))
            messagebox.showinfo("Nothing to reprice", text,
                                parent=box.winfo_toplevel())
            return
        lines = cs_record.plan_lines(found)
        question = ("Direction: your website's price  ->  %s. Your website is "
                    "not changed.\n\n%s\n\n%s\n\nOnly those prices change: no "
                    "title, stock or state is sent, and each price is read back "
                    "after it is written.\n\n%s\n\nWrite them now?"
                    % (state["label"], cs_record.plan_summary(found,
                                                              state["label"]),
                       "\n".join(lines),
                       cs_record.note_for("priceCad", proofs)))
        if not messagebox.askyesno(
                "Set %s's prices to the website's?" % state["label"],
                question, parent=box.winfo_toplevel()):
            app.console_line("The prices were not confirmed; nothing was "
                             "written.", "dim")
            return
        cookie = load_cookie_text() or ""
        summary.configure(text="Setting %d price%s on %s..." %
                               (len(items), "" if len(items) == 1 else "s",
                                state["label"]))
        app.console_line(
            "Setting %d %s price%s from your website (your website is not "
            "changed)..." % (len(items), state["label"],
                             "" if len(items) == 1 else "s"), "cmd")

        def work():
            return cs_record.write_all(items, cookie, proofs=proofs)

        def arrived(results, error):
            if error is not None:
                app.console_line("The prices could not be written: %s. "
                                 "Nothing was changed by this attempt." % error,
                                 "err")
                summary.configure(text="The prices could not be written: %s"
                                   % error)
                return
            shown = 0
            for result in results:
                if result.get("written"):
                    if shown < 20:
                        app.console_line(cs_record.sentence(result), "ok")
                        shown += 1
                    continue
                app.console_line(cs_record.sentence(result), "err")
            written, unchanged, failed = cs_record.tally(results)
            if written > shown:
                app.console_line("  ... and %d more set." % (written - shown),
                                 "dim")
            text = cs_record.tally_text(results, state["label"])
            summary.configure(text=text + " Compare again to confirm.")
            app.console_line(text + " Compare again to confirm.",
                             "ok" if not failed else "err")

        in_background(app, work, arrived)

    def reprice_all():
        reprice(None)

    def reprice_selected():
        rows = selected_rows()
        if not rows:
            messagebox.showinfo(
                "Which cards?",
                "Select the cards to reprice in the list. A card whose counts "
                "agree but whose price differs is not in this list - it is not "
                "a stock difference - so selecting every row still reprices "
                "only the cards shown; to reprice everything that differs, use "
                "\"Set CanadianShopper to the website's prices...\".",
                parent=box.winfo_toplevel())
            return
        reprice(rows)

    def set_all():
        run_set([row for row in state["rows"]
                 if row["kind"] == stock_compare.FIX])

    def set_selected():
        run_set(selected_rows())

    def ignore_selected():
        hide(selected_rows())

    def set_website(rows):
        """The other direction: the website's count is the one that is wrong.

        The keys are the shop's own Read/Write pair - the same ones the photo
        wiring uses - so this writes the count the other site reports. It is
        never the default, because the website is right more often than not,
        and it is always named card by card before anything is sent.
        """
        plan = stock_write.plan_from_rows(rows, state["label"])
        if not plan:
            messagebox.showinfo(
                "Nothing to set",
                "Select a row where the two counts differ and the card exists "
                "on the website. A card that is only on the other site has "
                "nothing on the website to change.")
            return
        creds = site_creds.get("last") or credentials()
        if not creds:
            return
        site_creds["last"] = creds
        lines = stock_write.describe(plan, state["label"])
        body = "\n".join(lines[:12])
        if len(lines) > 12:
            body += "\n  ... and %d more" % (len(lines) - 12)
        question = ("Direction: %s's count  ->  your website. %s is not "
                    "changed.\n\n%s\n\n%s\n\nOnly those stock counts change: "
                    "nothing is added, removed or repriced. Write them to "
                    "the website now?" %
                    (state["label"], state["label"],
                     stock_write.summary(plan, state["label"]), body))
        if not messagebox.askyesno(
                "Write %s's counts onto your website?" % state["label"],
                question, parent=box.winfo_toplevel()):
            app.console_line("The website was not changed: the write was not "
                             "confirmed.", "dim")
            return
        summary.configure(text="Setting %d website count%s..." %
                               (len(plan), "" if len(plan) == 1 else "s"))
        app.console_line(
            "Setting %d website count%s from %s's counts (%s is not "
            "changed)..." % (len(plan), "" if len(plan) == 1 else "s",
                             state["label"], state["label"]), "cmd")
        site, key, secret = creds

        def arrived(result, error):
            if error is not None:
                message = getattr(error, "message", str(error))
                hint = getattr(error, "hint", "")
                messagebox.showerror(
                    "The website could not be changed",
                    message + ("\n\n" + hint if hint else "") +
                    "\n\nNo count was changed by this attempt.",
                    parent=box.winfo_toplevel())
                app.console_line("Website write stopped: %s %s" %
                                 (message, hint), "err")
                summary.configure(text="The website could not be changed.")
                return
            updated = result.get("updated") or []
            failed = result.get("failed") or []
            for entry in failed:
                app.console_line(
                    "Not changed: %s - %s %s" %
                    (entry.get("title") or entry.get("id"), entry.get("why"),
                     entry.get("hint") or ""), "err")
            for entry in updated:
                app.console_line("Website now shows %s: %s" %
                                 (entry.get("inventory"),
                                  entry.get("title") or entry.get("id")), "ok")
            done = {str(entry.get("id")) for entry in updated}
            state["rows"] = [row for row in state["rows"]
                             if str(row.get("woo_id")) not in done]
            listing.delete(0, "end")
            width = len(str(len(state["rows"])))
            for position, row in enumerate(state["rows"], start=1):
                listing.insert("end", stock_compare.label_action(
                    row, state["label"], state["mode"], number=position,
                    width=width))
            if not state["rows"]:
                list_frame.pack_forget()
                action_row.pack_forget()
            text = "%d website count%s changed" % (
                len(updated), "" if len(updated) == 1 else "s")
            if failed:
                text += "; %d could not be changed" % len(failed)
            text += " (%s was not changed)" % state["label"]
            summary.configure(text=text + ". Compare again to confirm.")
            app.console_line(text + ". Compare again to confirm.", "ok")

        in_background(
            app,
            lambda: stock_write.set_counts(
                site, key, secret,
                [{"id": row["id"], "quantity": row["to"],
                  "title": row["title"]} for row in plan]),
            arrived)

    def set_website_selected():
        set_website(selected_rows())

    def list_rows(rows):
        """Offer to list these cards on CanadianShopper, from the website.

        A card that sold out here but is still stocked on the website is the
        one case where the panel can put it *back* rather than change a
        number. CanadianShopper has no API this app may write listings
        through, so this writes the import CSV the pipeline already writes -
        same fourteen columns, same filename, same folder - from the website
        product itself: its title, its price, its own photo URL and its stock
        count. Nothing on either site changes until that file is imported.
        """
        rows = [row for row in rows or []
                if row.get("kind") == stock_compare.ONLY_WOO]
        if not rows:
            messagebox.showinfo(
                "Nothing to list",
                "Select one or more rows that are on the website only. A card "
                "on both sites has nothing to list, and a card that is only on "
                "the other site cannot be listed on the website from here.")
            return
        wanted, missing = cs_listing.listing_products(rows, state["catalog"])
        if missing:
            app.console_line(
                "%d selected card%s not in the comparison's catalogue; compare "
                "again to list %s." %
                (len(missing), "" if len(missing) == 1 else "s",
                 "it" if len(missing) == 1 else "them"), "err")
        if not wanted:
            messagebox.showinfo(
                "Nothing to list",
                "The products behind those rows are no longer loaded. Press "
                "Compare again, then select the cards.")
            return
        values = cs_listing.defaults(app.settings)
        built, notes = cs_listing.build_rows(wanted, values)
        if not built:
            messagebox.showinfo(
                "Nothing to list",
                "Those products have no name, so there is nothing to list.")
            return
        lines = cs_listing.describe(built)
        if len(built) > 12:
            lines.append("  ... and %d more" % (len(built) - 12))
        body = "\n".join(lines)
        if notes:
            body += "\n\nWorth knowing:\n" + "\n".join(
                "  %s - %s" % note for note in notes[:6])
            if len(notes) > 6:
                body += "\n  ... and %d more" % (len(notes) - 6)
        question = ("%s\n\n%s\n\nAlex Collect writes the CanadianShopper "
                    "import file first - the same file a batch produces - then "
                    "offers to import it as drafts and to publish them, with "
                    "the publisher's own confirmations. Write the file "
                    "now?" %
                    (cs_listing.summary(built, values), body))
        if not messagebox.askyesno("List these cards on CanadianShopper?",
                                   question, parent=box.winfo_toplevel()):
            app.console_line("Nothing was written: the listing was not "
                             "confirmed.", "dim")
            return
        folder = canadianshopper_results_dir(app)
        try:
            written = cs_listing.write_rows(built, folder)
        except OSError as exc:
            messagebox.showerror(
                "Could not write the import file",
                "The CanadianShopper import file could not be written to "
                "%s:\n\n%s\n\nNothing on either site was changed."
                % (folder, exc), parent=box.winfo_toplevel())
            app.console_line("Could not write the CanadianShopper import "
                             "file: %s" % exc, "err")
            return
        total = sum(count for _path, count in written)
        for path, count in written:
            app.console_line("Wrote %s (%d listing%s)." %
                             (path, count, "" if count == 1 else "s"), "ok")
        for note in notes:
            app.console_line("Note: %s - %s" % note, "dim")
        summary.configure(
            text="%d listing%s written to %s." %
                 (total, "" if total == 1 else "s", written[0][0].name))
        import_written(written, total)

    def import_written(written, total):
        """Finish the job: hand the file to the plugin's own importer.

        The file is written either way - it is the same CSV a batch produces -
        so an older plugin still finishes the job by hand. What this adds is
        the click: the drafts appear without opening the folder, and nothing is
        published, because an import only ever creates drafts.
        """
        folder = written[0][0].parent
        names = "\n".join("  %s (%d row%s)" %
                          (path.name, count, "" if count == 1 else "s")
                          for path, count in written)
        action = TOOL_ACTION(CS_IMPORT_ACTION)
        if not action:
            messagebox.showinfo(
                "The file is ready to import",
                "%d listing%s written:\n\n%s\n\nThis plugin cannot import "
                "a CSV itself yet, so the file has to go in by hand: "
                "CanadianShopper -> vendor dashboard -> Products -> Import "
                "from CSV.\n\nWhen the plugin declares \"%s\", this button "
                "will do that step too." %
                (total, "" if total == 1 else "s", names, CS_IMPORT_ACTION),
                parent=box.winfo_toplevel())
            if messagebox.askyesno(
                    "Import file written",
                    "Open the folder so %s can be imported on CanadianShopper?"
                    % ("it" if len(written) == 1 else "they"),
                    parent=box.winfo_toplevel()):
                open_path(folder)
            return
        if not messagebox.askyesno(
                "Import %d listing%s on CanadianShopper now?" %
                (total, "" if total == 1 else "s"),
                "%s\n\nImported listings arrive as unpublished drafts: "
                "nothing is published and nothing goes live. They can be "
                "previewed and published from Import / publish drafts when "
                "you are ready." % names,
                parent=box.winfo_toplevel()):
            app.console_line(
                "The file was written but not imported; it is in %s." % folder,
                "dim")
            if messagebox.askyesno(
                    "Import file written",
                    "Open the folder so %s can be imported by hand?" %
                    ("it" if len(written) == 1 else "they"),
                    parent=box.winfo_toplevel()):
                open_path(folder)
            return
        result = folder / "cs-import-result.json"
        try:
            result.unlink()
        except FileNotFoundError:
            pass
        args = []
        for path, _count in written:
            args += ["--csv", str(path)]
        if CS_COOKIE_FILE.is_file():
            args += ["--cookie-file", str(CS_COOKIE_FILE)]
        args += ["--result", str(result)]
        summary.configure(text="Importing %d listing%s on CanadianShopper..." %
                               (total, "" if total == 1 else "s"))
        app.console_line("Importing %d listing%s on CanadianShopper..." %
                         (total, "" if total == 1 else "s"), "cmd")

        def arrived(rc):
            answer = {}
            if result.is_file():
                try:
                    answer = json.loads(result.read_text(encoding="utf-8"))
                except Exception:
                    answer = {}
            report = cs_listing.import_report(written, answer)
            for entry in report["failed"]:
                #  The plugin's own sentence, unedited - "every listing in
                #  this file already exists" is a good outcome and must not
                #  be dressed up as one of the bad ones, and a real refusal
                #  must not be softened.
                app.console_line("No new listing from %s: %s" %
                                 (entry["file"], entry["why"]), "warn")
            if rc != 0:
                app.console_line(
                    "The import did not finish (exit %s). The file is still "
                    "in %s, so it can be imported by hand." % (rc, folder),
                    "err")
                summary.configure(text="The import did not finish (exit %s); "
                                       "the file is still there." % rc)
                return
            made = sum(entry["drafts"] for entry in report["imported"])
            if made:
                app.console_line(
                    "%d draft%s created on CanadianShopper. They are not "
                    "live: Preview drafts lists which are ready and which "
                    "need work." %
                    (made, "" if made == 1 else "s"), "ok")
            if report["imported"] and not made:
                #  The plugin took the file but says it created nothing. That
                #  is not a success to report as one: either the importer
                #  made drafts it did not count, or it silently refused every
                #  row, and only the dashboard can say which.
                app.console_line(
                    "The plugin took the file but reported no drafts. Check "
                    "CanadianShopper -> Products before importing it again.",
                    "err")
            if report["unknown"]:
                app.console_line(
                    "%d file%s was not reported on by the plugin, so it is not "
                    "known whether those drafts exist: check CanadianShopper "
                    "-> Products before importing it again." %
                    (len(report["unknown"]),
                     "" if len(report["unknown"]) == 1 else "s"), "err")
            if report["failed"] and not report["imported"]:
                #  A file the plugin read and refused, or read and found
                #  nothing to do: the file stays where it is and nothing on
                #  CanadianShopper moved because of this run.
                app.console_line(
                    "Nothing new was created: the plugin read %d file%s and "
                    "added nothing. Nothing on CanadianShopper was changed by "
                    "this import." %
                    (len(report["failed"]),
                     "" if len(report["failed"]) == 1 else "s"), "warn")
                app.console_line(
                    "That means these cards already have a listing on "
                    "CanadianShopper - and the stock comparison could not see "
                    "it. A listing the stock reader does not return is usually "
                    "one that is not active: a draft, hidden, archived, or off "
                    "sale. Publishing (offered next) looks for drafts first "
                    "and puts any ready one back on sale; anything else has "
                    "to be found in the vendor dashboard.", "dim")
            elif not report["imported"] and not report["unknown"]:
                app.console_line(
                    "Nothing was imported: the plugin reported no file as "
                    "imported. The file is in %s." % folder, "err")
            if made:
                summary.configure(
                    text="%d draft%s created on CanadianShopper. Compare "
                         "again after you publish them." %
                         (made, "" if made == 1 else "s"))
            elif report["failed"] and not report["unknown"]:
                summary.configure(
                    text="No new listings were created; the plugin's reasons "
                         "are in the console above.")
            else:
                summary.configure(
                    text="The import reported no drafts; check CanadianShopper "
                         "-> Products.")
            #  The job the person actually wants is the card on sale again,
            #  so the publish offer comes first. The read-only report is the
            #  fallback - both when they decline and when nothing new was
            #  created, because the listing may already be an unpublished
            #  draft from an earlier run.
            if (made or report["failed"]) and publish_drafts(made):
                return
            if report["imported"]:
                preview_drafts()
            elif report["failed"] and not report["unknown"]:
                preview_drafts(
                    "Preview the drafts already there?",
                    "Nothing new was created. Any listing this card already "
                    "has on CanadianShopper is still there, and may still be a "
                    "draft.\n\nRead the drafts back and write a readiness "
                    "report - which can be published and which need work? "
                    "Nothing is published by this step.")

        app.run_tool(action, args, "Import CanadianShopper listings",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=arrived)

    # ------------------------------------- the other direction: a product
    def create_website_products():
        """Create the website's product for a card that only exists elsewhere.

        The button above writes a CanadianShopper import file from a website
        product; this is the same job turned around. A listing that exists
        only on the vendor site - created there by hand, or left behind by an
        import that half finished - becomes a *draft* product here, with the
        listing's own title, price and stock, and its photos.

        The photos need the most care and are the reason this is not a
        one-line API call: CanadianShopper is given square pictures (its
        storefront crops everything into a square box), so each one is cropped
        back to the card's own shape before it is uploaded. Nothing on the
        vendor site is touched, and nothing is published.
        """
        create_from([row for row in selected_rows()
                     if row.get("kind") == stock_compare.ONLY_OTHER])

    def create_products_every_listing():
        create_from([row for row in state["rows"]
                     if row.get("kind") == stock_compare.ONLY_OTHER])

    def create_from(rows):
        if not rows:
            messagebox.showinfo(
                "Nothing to create",
                "Select one or more rows that are on %s only - the rows that "
                "say \"not on your website\". A card that is already on the "
                "website has a product there, and the buttons above this one "
                "are for it." % state["label"])
            return
        #  The row carries what the comparison showed; the listing behind it
        #  carries the price, the page address and any pictures the reader
        #  reported. Both are used, so an older reader still works.
        listings = {}
        for item in state["items"] or []:
            if item.get("id") not in (None, ""):
                listings[str(item.get("id"))] = item
        cards, unnamed = [], 0
        for row in rows:
            card = cs_products.card_from(
                row, listings.get(str(row.get("other_id"))))
            if not card["name"]:
                unnamed += 1
                continue
            cards.append(card)
        if unnamed:
            app.console_line(
                "%d selected listing%s has no title, so it cannot become a "
                "product." % (unnamed, "" if unnamed == 1 else "s"), "err")
        if not cards:
            messagebox.showinfo(
                "Nothing to create",
                "Those rows have no title on %s, so there is nothing to put "
                "on the website. Compare again to read them fresh."
                % state["label"])
            return
        creds = site_creds.get("last") or credentials()
        if not creds:
            return
        site, key, secret = creds
        _wp_site, username, app_password = read_wordpress_credentials()

        lines = cs_products.describe_cards(cards)
        body = "\n".join(lines)
        photos_note = (
            "The photos come from each listing and are cropped back to the "
            "card's own shape first - %s shows them square, which the website "
            "does not want - and the back goes into the product's gallery "
            "beside the front." % state["label"])
        warning = ""
        if not (username and app_password):
            warning = ("\n\nNo WordPress Application Password is saved, so "
                       "no photo can be uploaded: the products would be "
                       "created without pictures. The two optional lines at "
                       "the end of woo-keys.txt add that.")
        question = (
            "Each of these becomes a draft product on your website, with "
            "the listing's own title, price and stock count, and its own "
            "description, keywords and card details wherever the listing "
            "states them.\n\n%s\n\n"
            "%s\n\nNothing on %s is changed, and nothing is published - they "
            "arrive as drafts.%s\n\nCreate them?"
            % (body, photos_note, state["label"], warning))
        if not messagebox.askyesno(
                "Create website products for these cards?", question,
                parent=box.winfo_toplevel()):
            app.console_line("No products were created: the step was not "
                             "confirmed.", "dim")
            return

        site_creds["last"] = creds
        folder = (Path(app.settings.get("pipeline_dir") or WORK) / "woo-from-cs"
                  / datetime.now().strftime("%Y-%m-%d %H-%M"))
        cookie = cs_products.read_cookie(CS_COOKIE_FILE)

        def fetch(url, _cookie="", timeout=25):
            return cs_products.fetch_bytes(url, cookie=cookie, timeout=timeout)

        def fetch_page(url):
            return cs_products.fetch_text(url, cookie=cookie)

        app.console_line(
            "Getting the photos and details for %d card%s off %s - the front "
            "and back are cropped back to the card's own shape, and its own "
            "description, keywords and card details are copied across..." %
            (len(cards), "" if len(cards) == 1 else "s", state["label"]),
            "cmd")
        summary.configure(text="Getting the photos and details...")
        progress = ProgressWindow(box.winfo_toplevel(),
                                  title="Getting the card photos and details",
                                  text="Reading each listing...",
                                  total=len(cards))

        def work():
            finished = []
            for index, card in enumerate(cards, start=1):
                try:
                    saved = cs_products.save_pictures(
                        card, folder, fetch=fetch, fetch_page=fetch_page)
                except Exception as exc:          # one card, not the run
                    saved = {"files": [], "notes": [str(exc)]}
                #  The front is the product's main image and the back goes in
                #  the gallery; both are filed by the module that named them.
                cs_products.apply_pictures(card, saved)
                finished.append(card)
                try:
                    app.after(0, lambda i=index, n=card["name"]: progress.step(
                        text="%s (%d of %d)" % (n[:70], i, len(cards)),
                        done=i, total=len(cards)))
                except Exception:
                    pass
            return finished

        def photos_arrived(finished, error):
            try:
                progress.close()
            except Exception:
                pass
            if error is not None:
                messagebox.showerror(
                    "Could not get the card photos", "%s" % error,
                    parent=box.winfo_toplevel())
                app.console_line("No products were created: %s" % error, "err")
                summary.configure(text="Could not get the card photos.")
                return
            with_photo = [card for card in finished if card["photos"]]
            for card in finished:
                for line in card["notes"]:
                    app.console_line("  " + line, "dim")
                for line in cs_products.crop_text(card.get("crops")):
                    app.console_line("  " + line, "dim")
            app.console_line(
                "%d of %d card%s had a photo to use." %
                (len(with_photo), len(finished),
                 "" if len(finished) == 1 else "s"),
                "ok" if with_photo else "warn")
            missing = [card for card in finished if not card["photos"]]
            if missing and not messagebox.askyesno(
                    "Create %d product%s with no photo?" %
                    (len(missing), "" if len(missing) == 1 else "s"),
                    "No picture could be taken off these listings:\n\n%s\n\n"
                    "They can still be created as drafts, with their title, "
                    "price and stock, and photographed on the website after. "
                    "Create them without a photo?"
                    % "\n".join("  " + card["name"][:80] for card in missing),
                    parent=box.winfo_toplevel()):
                app.console_line(
                    "No products were created. The photos that were fetched "
                    "are in %s." % folder, "dim")
                summary.configure(text="No products were created.")
                return
            start_creating(finished)

        def start_creating(finished):
            built = cs_products.plan(finished, folder)
            for problem in built["problems"]:
                app.console_line("Not created: %s"
                                 % problem.get("why"), "err")
            for note in built["notes"]:
                app.console_line("Note: %s" % note, "dim")
            if not built["items"]:
                messagebox.showinfo(
                    "Nothing to create",
                    "None of those listings could be turned into a product.")
                return
            for line in cs_products.describe(built):
                app.console_line(line, "dim")
            app.console_line(cs_products.summary(built, site), "cmd")
            app.console_line(
                "Creating %d draft%s on the website..." %
                (len(built["items"]),
                 "" if len(built["items"]) == 1 else "s"), "cmd")
            summary.configure(text="Creating %d draft%s..." %
                                   (len(built["items"]),
                                    "" if len(built["items"]) == 1 else "s"))
            running = ProgressWindow(box.winfo_toplevel(),
                                     title="Creating the website products",
                                     text="Photos first, then the drafts...",
                                     total=len(built["items"]))

            def on_item(event):
                try:
                    stage = event.get("stage") or ""
                    where = (str(event.get("note") or "").strip()
                             or {"photos": "uploading the photos",
                                 "create": "creating the draft",
                                 "attach": "filing the photos"}.get(stage,
                                                                    stage))
                    index = event.get("index") or 0
                    total = event.get("total") or len(built["items"])
                    name = ((event.get("item") or {}).get("name") or "")[:70]
                    app.after(0, lambda: running.step(
                        text="%s - %s (%d of %d)" % (name, where, index, total),
                        done=index, total=total))
                except Exception:
                    pass

            def making():
                return woo_create.run(built, site, key, secret, username,
                                      app_password, publish=False,
                                      on_item=on_item)

            def created(report, error):
                try:
                    running.close()
                except Exception:
                    pass
                if error is not None:
                    message = getattr(error, "message", str(error))
                    hint = getattr(error, "hint", "")
                    messagebox.showerror(
                        "Could not create the products",
                        message + ("\n\n" + hint if hint else ""),
                        parent=box.winfo_toplevel())
                    app.console_line("Creating products stopped: %s %s"
                                     % (message, hint), "err")
                    summary.configure(text="The website could not be written.")
                    return
                for line in woo_create.report_text(report, site):
                    app.console_line(line, "ok" if report.get("created")
                                     else "warn")
                made = [entry for entry in report.get("created") or []]
                ready = [entry for entry in made if entry.get("images")]
                text = "%d draft product%s created" % (
                    len(made), "" if len(made) == 1 else "s")
                if report.get("failed"):
                    text += "; %d could not be created" % len(report["failed"])
                summary.configure(text=text + ".")
                if not made:
                    return
                app.console_line(
                    "They are drafts: nothing is live and nothing is on sale "
                    "yet. Compare again afterwards to see them paired with "
                    "their listings.", "dim")
                if ready and messagebox.askyesno(
                        "Publish the new products?",
                        "%d draft product%s can be published now - each has "
                        "its photos on the website.\n\nPublish them, so they "
                        "are live? (They stay drafts if you say no.)"
                        % (len(ready), "" if len(ready) == 1 else "s"),
                        parent=box.winfo_toplevel()):
                    publish_them(ready, site, key, secret)

            in_background(app, making, created)

        def publish_them(entries, site, key, secret):
            app.console_line("Publishing %d product%s..." %
                             (len(entries), "" if len(entries) == 1 else "s"),
                             "cmd")

            def working():
                done, failed = [], []
                for entry in entries:
                    try:
                        woo_create.publish_product(site, key, secret,
                                                   entry["id"])
                    except Exception as exc:
                        failed.append((entry, exc))
                        continue
                    done.append(entry)
                return done, failed

            def published(result, error):
                if error is not None:
                    app.console_line("Publishing stopped: %s" % error, "err")
                    return
                done, failed = result
                for entry in done:
                    app.console_line("Now live: %s" % entry.get("name"), "ok")
                for entry, exc in failed:
                    app.console_line(
                        "Created but not published: %s - %s"
                        % (entry.get("name"),
                           getattr(exc, "message", str(exc))), "err")
                text = "%d product%s published" % (
                    len(done), "" if len(done) == 1 else "s")
                if failed:
                    text += "; %d still draft" % len(failed)
                summary.configure(text=text + ".")
                app.console_line(text + ".", "ok")

            in_background(app, working, published)

        #  Started last, once every step it can reach is defined: a background
        #  job that finishes at once would otherwise call a name that is not
        #  bound yet.
        in_background(app, work, photos_arrived)

    def publish_drafts(count, reason=""):
        """Take the drafts live, through the publisher the app already has.

        The listing step left unpublished drafts; this is the rest of the job
        the person actually wants - the card on sale again. It is the existing
        publisher with --apply, so the same readiness checks decide what may
        go live and the same typed PUBLISH confirms it: nothing here weakens
        that gate, it only stops the person having to find the button in
        another panel.

        ``count`` is what the import says it created, and ``reason`` is what a
        comparison already found. When neither is known - the import created
        nothing, because every card already had a listing - nobody knows
        whether there is a draft at all, so the publisher is asked to *look*
        first and the typed PUBLISH is only asked for once there is something
        to publish. That is what stops a run ending in an empty report that
        answers nothing.
        """
        if not TOOL_ACTION("marketplace.publish_drafts"):
            return False
        if not count and not reason:
            return look_for_drafts()
        if count:
            title = ("Publish the %d new draft%s now?" %
                     (count, "" if count == 1 else "s"))
            detail = ("%d listing%s %s created as unpublished drafts. Take "
                      "%s live now?" %
                      (count, "" if count == 1 else "s",
                       "was" if count == 1 else "were",
                       "it" if count == 1 else "them"))
        else:
            title = "Publish the ready drafts now?"
            detail = reason
        if not messagebox.askyesno(
                title,
                "%s\n\nPublishing scans every draft on CanadianShopper and "
                "activates each one that passes all the readiness checks - "
                "drafts from earlier runs too. A draft that is not ready is "
                "left alone.\n\nYou will also be asked to type PUBLISH in "
                "the console, so nothing can go live on one click." % detail,
                parent=box.winfo_toplevel()):
            return False
        report = canadianshopper_results_dir(app) / "cs-publish-report.csv"
        args = ["--cookie-file", str(CS_COOKIE_FILE), "--report", str(report),
                "--apply"]
        app.console_line("Publishing the ready drafts...", "cmd")
        summary.configure(text="Publishing the ready drafts...")
        app.run_tool(
            "cs-publish-drafts.py", args,
            "Publish ready CanadianShopper drafts",
            cwd=app.settings.get("pipeline_dir", str(WORK)),
            confirm=("Scan your CanadianShopper drafts and activate only the "
                     "ones that pass all readiness checks?\n\nNothing is "
                     "activated unless you also type PUBLISH in the output "
                     "console."),
            on_done=lambda rc: published(rc, count, report))
        return True

    def look_for_drafts():
        """Ask the publisher whether there is a draft at all, before asking
        anyone to type PUBLISH.

        An import that created nothing leaves cards whose listings exist
        somewhere the stock reader cannot see. Publishing is the only thing
        the app can do about a draft, so it is worth one read-only look - and
        when that look finds nothing, "there is no draft" is the answer. What
        it must never do is ask for a typed PUBLISH and then hand back a
        report with no rows in it, which answers nothing.
        """
        report = canadianshopper_results_dir(app) / "cs-publish-report.csv"
        try:
            report.unlink()
        except FileNotFoundError:
            pass
        app.console_line(
            "Looking for drafts on CanadianShopper before asking to publish "
            "anything...", "cmd")
        summary.configure(text="Looking for drafts to publish...")
        app.run_tool(
            "cs-publish-drafts.py",
            ["--cookie-file", str(CS_COOKIE_FILE), "--report", str(report)],
            "Look for CanadianShopper drafts",
            cwd=app.settings.get("pipeline_dir", str(WORK)),
            on_done=lambda rc: found(rc, report))
        return True

    def found(rc, report):
        """What the read-only look found: publish only if there is something."""
        said = stock_compare.draft_count(last_tool_output(app))
        rows = stock_compare.report_rows(report)
        if rc != 0:
            app.console_line(
                "The look for drafts did not finish (exit %s), so nothing "
                "was published and nothing was changed." % rc, "err")
            summary.configure(text="Could not look for drafts (exit %s)." % rc)
            return
        #  The publisher's own sentence beats anything read out of its file:
        #  the file is its format, and a report with a header and a summary
        #  line in it is still "no drafts".
        if said is not None:
            rows = said
        if rows is None:
            #  Nothing readable either way is not the same as "there is no
            #  draft", and saying so would be a guess dressed as an answer.
            app.console_line(
                "The publisher finished but said nothing about how many "
                "drafts it found, so it is not known whether there is one. "
                "Nothing was published.", "err")
            summary.configure(text="The publisher did not say how many drafts "
                                   "it found.")
            return
        if not rows:
            app.console_line(
                "No drafts on CanadianShopper: there is nothing to publish, "
                "and nothing was changed.", "warn")
            app.console_line(
                "An empty report is not a missing answer: the publisher "
                "writes one row per draft, so no drafts means no rows.",
                "dim")
            app.console_line(
                "A listing that exists but is not a draft is hidden, "
                "archived, private or off sale - or a variation of a "
                "variable product, which the stock reader does not return. "
                "Those are put back on sale in the vendor dashboard, not "
                "from here.", "dim")
            #  Name the cards, so the dashboard search is a search for
            #  something rather than a hunt through 2,478 listings.
            one_sided = [row.get("card") or "" for row in state["rows"]
                         if row.get("kind") == stock_compare.ONLY_WOO]
            if one_sided:
                app.console_line(
                    "The %d card%s this comparison could not find on "
                    "CanadianShopper - search these in the vendor dashboard:"
                    % (len(one_sided), "" if len(one_sided) == 1 else "s"),
                    "dim")
                for name in one_sided[:12]:
                    app.console_line("  " + name, "dim")
                if len(one_sided) > 12:
                    app.console_line(
                        "  ... and %d more" % (len(one_sided) - 12), "dim")
            version = plugin_version()
            if version and not version_at_least(version,
                                                CS_STOCK_STATUS_VERSION):
                app.console_line(
                    "The installed CanadianShopper plugin is %s: its stock "
                    "list reports only the listings that are on sale, which "
                    "is why those cards came back one-sided. %s and later "
                    "report every listing with its own state, so the "
                    "comparison can name each one and offer publishing only "
                    "for the drafts. Update the plugin, then compare again."
                    % (version, CS_STOCK_STATUS_VERSION), "dim")
            summary.configure(text="No drafts to publish: the one-sided cards "
                                   "are not drafts.")
            return
        publish_drafts(
            0, "The publisher found %d draft%s on CanadianShopper to look "
               "at." % (rows, "" if rows == 1 else "s"))

    def published(rc, count, report):
        """Say what happened, without claiming more than the publisher did."""
        if rc != 0:
            if count:
                app.console_line(
                    "The publish step did not finish (exit %s). The %d "
                    "draft%s from this listing %s still there, unpublished." %
                    (rc, count, "" if count == 1 else "s",
                     "is" if count == 1 else "are"), "err")
                summary.configure(text="The drafts were created but not "
                                       "published (exit %s)." % rc)
            else:
                app.console_line(
                    "The publish step did not finish (exit %s). Nothing was "
                    "published and nothing was changed." % rc, "err")
                summary.configure(text="Nothing was published (exit %s)." % rc)
            return
        said = stock_compare.draft_count(last_tool_output(app))
        rows = stock_compare.report_rows(report)
        if said == 0 or rows == 0:
            #  The look said there was a draft and the publisher then found
            #  none: a race, not a failure. Say the plain thing rather than
            #  offering an empty report as if it were the answer.
            app.console_line(
                "The publisher scanned and found no drafts to look at, so "
                "nothing was published and nothing was changed.", "warn")
            summary.configure(text="No drafts to publish.")
            return
        app.console_line(
            "Publish finished. The report lists every draft it looked at and "
            "what it did: %s" % report, "ok")
        for hint in ("A draft the report leaves as a draft did not pass a "
                     "readiness check; its edit link is in the report.",
                     "Compare again: the cards that are now live on "
                     "CanadianShopper leave this list."):
            app.console_line(hint, "dim")
        summary.configure(text="Publishing finished. Compare again to confirm "
                               "the cards are on CanadianShopper.")
        if report.is_file() and messagebox.askyesno(
                "Open the publish report?",
                "The report lists every draft the publisher looked at and what "
                "it did with it.\n\n  %s\n\nOpen it?" % report,
                parent=box.winfo_toplevel()):
            open_path(report)

    def preview_drafts(title="Preview the new drafts?",
                       message="Read the drafts back and write a readiness "
                               "report - which can be published and which need "
                               "work?\n\nNothing is published by this step."):
        """Offer the read-only draft report that follows an import."""
        if not TOOL_ACTION("marketplace.publish_drafts"):
            return
        if not messagebox.askyesno(title, message,
                                   parent=box.winfo_toplevel()):
            return
        report = canadianshopper_results_dir(app) / "cs-publish-report.csv"
        args = ["--cookie-file", str(CS_COOKIE_FILE), "--report", str(report)]
        app.console_line("Reading the drafts back for a readiness report...",
                         "cmd")
        summary.configure(text="Reading the drafts back...")
        app.run_tool("cs-publish-drafts.py", args,
                     "Preview CanadianShopper drafts",
                     cwd=app.settings.get("pipeline_dir", str(WORK)))

    def list_selected():
        list_rows(selected_rows())

    def list_every_website_only_card():
        list_rows(state["rows"])

    def open_on_website():
        """Look at the product itself rather than changing its count.

        The reverse write is the button beside this one; this one is for the
        times a number is not the whole story - a variable product, a count a
        plugin owns, a price to fix while you are there. Nothing is written
        here, and the list is left alone: compare again afterwards.
        """
        rows = [row for row in selected_rows() if row.get("woo_id")]
        if not rows:
            messagebox.showinfo(
                "Nothing to open",
                "Select a row that exists on the website first. A card that is "
                "only on CanadianShopper or eBay has no website product to "
                "open, and one that is only on the website has nothing to set "
                "on the other side.")
            return
        urls = []
        for row in rows[:8]:
            url = product_edit_url(row["woo_id"], app.settings)
            if url:
                urls.append(url)
        if not urls:
            messagebox.showinfo(
                "No website address saved",
                "Set the store's address in User Settings first.")
            return
        app.open_webpages(urls)
        app.console_line(
            "Opening %d website product page%s. Change the count there, then "
            "compare again - nothing was changed by this app." %
            (len(urls), "" if len(urls) == 1 else "s"), "ok")
        if len(rows) > len(urls):
            app.console_line(
                "%d more selected card%s not opened: change those in the "
                "product list." % (len(rows) - len(urls),
                                   "" if len(rows) - len(urls) == 1 else "s"),
                "dim")

    # ---------------------------------------------------------- read results
    def clear_list():
        listing.delete(0, "end")
        list_frame.pack_forget()
        action_row.pack_forget()

    def failed(what, message, hint):
        messagebox.showerror("Could not compare with %s" % what,
                             message + ("\n\n" + hint if hint else ""),
                             parent=box.winfo_toplevel())
        app.console_line("Stock comparison stopped: %s %s" % (message, hint),
                         "err")
        summary.configure(text="Could not read %s: %s" % (what, message))
        clear_list()

    def show(rows_source, skipped):
        """Draw one comparison: ``rows_source`` is (pairs, only_woo, only_other)."""
        state["pairs"], state["only_woo"], state["only_other"] = rows_source
        state["skipped"] = skipped
        if skipped:
            app.console_line(
                "%d products were not compared: no stock count "
                "(unmanaged or variable)." % skipped, "dim")
        rows = redraw()
        fixable = [row for row in rows if row["kind"] == stock_compare.FIX]
        for row in fixable:
            app.console_line(stock_compare.describe(
                [{"card": row["card"], "woo": row["woo"], "other": row["other"],
                  "gap": row["gap"]}], other_label=state["label"],
                mode=state["mode"])[0], "dim")
        off_sale = stock_compare.off_sale_rows(rows)
        drafts = stock_compare.draft_rows(rows)
        for row in off_sale:
            app.console_line(
                "%s is on %s but not on sale (%s) - a count cannot fix that." %
                (row["card"], state["label"], row.get("state") or "not on sale"),
                "warn")
        unsold = stock_compare.out_of_stock_rows(rows)
        if unsold:
            #  The listing exists and is on sale; it simply has no stock. That
            #  is a count job, not a listing job, and saying so stops it being
            #  read as "this card is not on CanadianShopper".
            app.console_line(
                "%d of the disagreements are listings %s holds at 0: the "
                "listing exists, it just cannot be bought. \"Set "
                "CanadianShopper to the website's counts...\" puts the "
                "stock back." % (len(unsold), state["label"]), "warn")
        no_count = stock_compare.no_count_rows(rows)
        for row in no_count:
            app.console_line(
                "%s is on %s but that listing counts no stock - there is no "
                "number to compare or to write. Turn stock tracking on for "
                "that listing (or ignore the card)." %
                (row["card"], state["label"]), "warn")
        one_sided = len(rows) - len(fixable) - len(off_sale) - len(no_count)
        #  A card that is one-sided is either not listed there at all or
        #  listed under wording the pairing would not accept. Only the titles
        #  can say which, so the nearest one is shown - with the card-number
        #  rule the pairing uses, so "nothing close" means something.
        missing = [row for row in rows
                   if row["kind"] == stock_compare.ONLY_WOO]
        if missing and state.get("items"):
            near, nothing, twins = [], [], []
            for row in missing:
                item, score = stock_compare.closest(state["items"], row["card"])
                if item is None or score < 0.45:
                    nothing.append(row["card"])
                    continue
                owner = stock_compare.owner_of(state["pairs"], item)
                same = (owner is not None and
                        stock_compare.same_words(
                            row["card"], owner.get("name") or ""))
                near.append((row["card"], item.get("name") or "", score,
                             owner, same))
                if same:
                    twins.append((row["card"], owner))
            if near:
                held = [row for row in near if row[3] is not None]
                twins = [row for row in held if row[4]]
                free = [row for row in near if row[3] is None]
                if held:
                    app.console_line(
                        "%d of those %d %s a card %s already lists under a "
                        "different website product - the listing is there, so "
                        "nothing is missing:" %
                        (len(held), len(missing),
                         "names" if len(held) == 1 else "name",
                         state["label"]), "warn")
                    if twins:
                        app.console_line(
                            "  %d of them %s that product's exact title: a "
                            "duplicate on your website, not a card to list - "
                            "merge or delete it, or ignore the card here." %
                            (len(twins), "has" if len(twins) == 1 else "have"),
                            "dim")
                    others = len(held) - len(twins)
                    if others:
                        app.console_line(
                            "  %d are worded differently (another grade, copy "
                            "or condition): that copy is not listed, so it can "
                            "be listed if you sell it separately." % others,
                            "dim")
                    for card, other_name, score, owner, same in held[:8]:
                        app.console_line(
                            "  %s\n      nearest: %s (%d%%)  - held by %s" %
                            (card, other_name, round(score * 100),
                             owner.get("name") or "another product"), "dim")
                    if len(held) > 8:
                        app.console_line("  ... and %d more" % (len(held) - 8),
                                         "dim")
                if free:
                    app.console_line(
                        "%d of those %s a similar title on %s that no website "
                        "product holds yet - those are wording problems, not "
                        "missing cards:" %
                        (len(free), "has" if len(free) == 1 else "have",
                         state["label"]), "warn")
                    for card, other_name, score, owner, same in free[:6]:
                        app.console_line(
                            "  %s\n      nearest: %s (%d%%)" %
                            (card, other_name, round(score * 100)), "dim")
            if nothing:
                app.console_line(
                    "%d of those %d have nothing similar on %s: those cards "
                    "are not listed there, so the import is what creates "
                    "them." % (len(nothing), len(missing), state["label"]),
                    "dim")
        summary_line = (
            "Compared %d matched card%s against %s; %d disagree, %d not on "
            "sale there" % (len(state["pairs"]),
                            "" if len(state["pairs"]) == 1 else "s",
                            state["label"], len(fixable), len(off_sale)))
        if no_count:
            summary_line += ", %d counting no stock" % len(no_count)
        app.console_line(summary_line + ", %d only on one side. Nothing was "
                         "changed on either site yet." % one_sided, "ok")
        if one_sided and state["label"] == "CanadianShopper":
            #  A reader that only reports the listings that are on sale makes
            #  a draft or a hidden listing look missing entirely, which reads
            #  as "this card is not on CanadianShopper" - the opposite of what
            #  is true. Name the version that can tell the difference.
            version = plugin_version()
            if version and not version_at_least(version,
                                                CS_STOCK_STATUS_VERSION):
                app.console_line(
                    "The CanadianShopper reader in your plugin is %s: it "
                    "reports only the listings that are on sale, so a card "
                    "whose listing is a draft, hidden or archived looks "
                    "missing here. %s and later report every listing with "
                    "its own state. Update the plugin, then compare again." %
                    (version, CS_STOCK_STATUS_VERSION), "dim")
        if off_sale:
            #  Before 1.0.26 the reader could be handed a cached page, so a
            #  listing moved in the dashboard kept coming back in its old
            #  state. Say that here rather than let the person chase a change
            #  the app never saw.
            reader = plugin_version()
            if reader and not version_at_least(reader, CS_STOCK_CACHE_VERSION):
                app.console_line(
                    "The reader is plugin %s. It does not ask for a page the "
                    "site cannot serve from its cache, so a listing you moved "
                    "may still be reported in its old state. %s and later "
                    "re-read a repeated page once; update the plugin and "
                    "compare again before acting on the states above." %
                    (reader, CS_STOCK_CACHE_VERSION), "warn")
            if publish_ready is not None:
                publish_ready.pack(anchor="w", pady=(3, 0))
        elif publish_ready is not None:
            publish_ready.pack_forget()
        if drafts:
            app.console_line(
                "%d of those is a draft: %s can activate it once it passes the "
                "readiness checks." %
                (len(drafts), "Publishing" if len(drafts) > 1 else "publishing"),
                "dim")

    def narrow(woo, items):
        """Keep only the one card this panel was opened for, if any."""
        wanted = state["card"]
        if not wanted:
            return woo, items
        keep = lambda rows: [item for item in rows
                             if woo_orders.score(wanted, item["name"]) >= 0.5]
        return keep(woo), keep(items)

    def compare_items(items, label, mode, creds):
        """Compare a list read from somewhere against the website."""
        site, key, secret = creds
        summary.configure(text="%s: %d listings. Reading your website..." %
                               (label, len(items)))
        app.console_line("%s: %d listings. Reading your website's catalogue..."
                         % (label, len(items)), "cmd")

        def fetch(base, path, params, key, secret):
            #  The headers say how many pages there are, which is what turns
            #  the bar from a sweep into a fraction. A stand-in that cannot
            #  answer with headers still gets asked normally, so the reader
            #  works the same way without them.
            try:
                return woo_get(base, path, params, key, secret,
                               with_headers=True)
            except TypeError:
                return woo_get(base, path, params, key, secret)

        def page_read(page_done, total_pages, cards):
            """One page of the catalogue has landed - move the bar.

            Called on the reading thread, so the drawing is handed back to the
            window's own thread rather than done here.
            """
            if total_pages:
                text = ("Reading your website: page %d of %d, %d cards..." %
                        (page_done, total_pages, cards))
            else:
                text = ("Reading your website: page %d, %d cards so far..." %
                        (page_done, cards))
            try:
                app.after(0, lambda: reading(text, page_done, total_pages))
            except Exception:
                pass

        def arrived(products, error):
            read_done()
            if error is not None:
                failed("your website", getattr(error, "message", str(error)),
                       getattr(error, "hint", ""))
                return
            #  The whole product records, not just their counts: listing a
            #  card on the other site needs its price, its description and the
            #  photo URL the shop already serves.
            state["catalog"] = {str(product.get("id")): product
                                for product in products or []
                                if isinstance(product, dict)}
            woo, skipped = stock_compare.woo_items(products)
            woo, items_here = narrow(woo, items)
            pairs, only_woo, only_other = stock_compare.pair(woo, items_here)
            #  Kept for one diagnostic only: naming the nearest title on the
            #  other site when a card comes back one-sided.
            state["items"] = items_here
            show((pairs, only_woo, only_other), skipped)

        reading("Reading your website's catalogue...")
        in_background(
            app,
            lambda: stock_compare.read_woo_stock(fetch, site, key, secret,
                                                 progress=page_read),
            arrived)

    # ------------------------------------------------------- CanadianShopper
    def start_stock_read(action, out, creds, groups):
        """Run the reader with the flags it can take, most useful first."""
        args = ["--stock-out", str(out)]
        for group in groups:
            args += list(group)
        app.run_tool(action, args, "CanadianShopper stock",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=lambda rc: plugin_arrived(rc, out, creds, groups))

    def plugin_arrived(rc, out, creds, groups=None):
        groups = list(groups or [])
        if rc == 2 and groups:           # still reading: the bar keeps sweeping
            #  Exit 2 from a Python tool is a usage error: this plugin's reader
            #  does not know one of the flags it was given. Drop that one and
            #  ask again, rather than telling the person to do something about
            #  a flag - and keep the flags that were not the problem.
            dropped = list(groups[0])
            rest = groups[1:]
            app.console_line(
                "This plugin's stock reader does not take %s%s; asking it "
                "again without it." % (dropped[0],
                                       "" if len(dropped) == 1 else
                                       " " + dropped[1]), "dim")
            if dropped[0] == "--no-product-lookups":
                app.console_line(
                    "So this is the slower read: the reader looks up every "
                    "listing's product as it goes, which is where the minutes "
                    "go. Plugin 1.0.38 accepts the flag and skips them.",
                    "dim")
            start_stock_read(TOOL_ACTION(CS_STOCK_ACTION), out, creds, rest)
            return False
        read_done()
        if rc != 0:
            #  What it was, from the reader's own words rather than a guess:
            #  a run the person stopped, a refused session, a rate limit, a
            #  catalogue that could not be read, one listing's own detail
            #  lookup, a connection that never answered - or a reader that
            #  never printed a line. The runs this was written for were told
            #  to check their cookie, once while the reader had stopped on a
            #  single product lookup and once while the person had stopped it.
            stopped = bool(getattr(getattr(app, "runner", None), "stopped",
                                   False))
            version = plugin_version()
            note = stock_compare.read_failure(last_tool_output(app),
                                              stopped=stopped)
            if stopped:
                app.console_line("The CanadianShopper stock read was stopped; "
                                 "nothing was compared.", "err")
            else:
                app.console_line(
                    "The CanadianShopper stock read failed (exit %s%s); nothing "
                    "was compared." %
                    (rc, ", plugin %s" % version if version else ""), "err")
            for line in note["advice"]:
                app.console_line(line, "dim")
            if note["kind"] == "detail":
                app.console_line(stock_compare.stopped_read_note(version),
                                 "dim")
            elif note["kind"] in ("stopped", "silent", "unknown"):
                #  Nothing here says WHAT went wrong - so the one thing that
                #  can be said for certain is which plugin was running, and
                #  whether it is the version known to end a read on one bad
                #  request. Never claimed as the cause.
                older = stock_compare.older_plugin_note(version)
                if older:
                    app.console_line(older, "dim")
            if note["kind"] == "session" and CS_COOKIE_FILE.is_file():
                #  Say exactly what was sent, so a cookie problem is not a
                #  guessing game: the file, its age, and its size.
                try:
                    stamp = datetime.fromtimestamp(
                        CS_COOKIE_FILE.stat().st_mtime).strftime(
                            "%Y-%m-%d %H:%M")
                    size = CS_COOKIE_FILE.stat().st_size
                except OSError:
                    stamp, size = "?", 0
                app.console_line(
                    "The cookie sent was %s (%d bytes, saved %s). If that is "
                    "the one you just refreshed, the plugin is not reading it; "
                    "if it is old, paste a fresh one in User Settings."
                    % (CS_COOKIE_FILE.name, size, stamp), "dim")
            summary.configure(text=("CanadianShopper's read was stopped."
                                    if stopped else
                                    "CanadianShopper could not be read."))
            clear_list()
            #  A stop is the one failure where the previous list is almost
            #  certainly what the person wants: they gave up waiting.
            lead = note["line"] or ("The read was stopped before it finished."
                                    if stopped else
                                    "The reader printed nothing.")
            return offer_previous_read({"line": lead}, out, creds)
        items = stock_compare.read_stock_file(out)
        if items is None or not stock_compare.written_since(
                out, state.get("started")):
            #  Exit 0 with no list written is not a list: the file on disk is
            #  the one from before, and comparing it as though it were this
            #  run's answer would report yesterday's counts as today's.
            previous = stock_compare.previous_read(out, state.get("started"))
            why = ("The plugin finished but left no stock list to read."
                   if items is None else
                   "The plugin finished without writing a new stock list, so "
                   "the one on disk is from an earlier read.")
            app.console_line(why + " Nothing was compared.", "err")
            summary.configure(text="CanadianShopper wrote no new stock list.")
            clear_list()
            if previous is None:
                messagebox.showerror(
                    "Could not read CanadianShopper's stock",
                    why + "\n\nNothing was compared and nothing was changed.",
                    parent=box.winfo_toplevel())
                return False
            return offer_previous_read({"line": why}, out, creds)
        #  The list this run wrote is the comparison's read, and the edit panel
        #  shares the file: record which read it was beside it, or a list that
        #  was asked to skip product lookups looks exactly like a reader that
        #  forgot them (and the edit panel would report the plugin for it).
        stock_compare.write_read_meta(
            out.parent / stock_compare.READ_META_FILE,
            plugin=plugin_version(), count=len(items),
            command=runner_command(app),
            stages=(app.stages_seen() if hasattr(app, "stages_seen") else []),
            output=last_tool_output(app),
            skipped=stock_compare.skipped_lookups(
                runner_command(app),
                [flag for group in (groups or []) for flag in group]))
        state["label"], state["mode"] = "CanadianShopper", "count"
        state["stale"] = None            # this list is this run's own answer
        #  The states the reader claims, in its own words: if a listing was
        #  moved in the dashboard and this still shows the old state, the
        #  reading is stale - and that is worth knowing before acting on it.
        #  The version goes in the same line because which reader produced it
        #  decides whether a repeated page was even looked for.
        version = plugin_version()
        who = ""
        if version:
            who = " (plugin %s%s)" % (
                version, ", cache-checked" if version_at_least(
                    version, CS_STOCK_CACHE_VERSION) else "")
        began = state.get("started")
        took = (" in %s" % elapsed_text(time.time() - began)) if began else ""
        app.console_line("What the reader returned%s%s - %s."
                         % (who, took, stock_compare.tally_line(items)),
                         "dim")
        #  Plugin 1.0.36 finishes a read whose per-listing lookup failed and
        #  says how many: those listings are real, were read, and are compared
        #  like any other. Said here rather than left in the log, because a row
        #  with no product id otherwise looks like a listing that is missing.
        missed = stock_compare.failed_lookups(last_tool_output(app))
        if missed:
            app.console_line(stock_compare.lookup_note(missed, len(items)),
                             "warn")
        compare_items(items, "CanadianShopper", "count", creds)
        return True

    def offer_previous_read(note, out, creds):
        """Offer the list from an earlier read, with its age said out loud.

        Not a substitute for a fresh read and never silent: the panel would
        rather show yesterday's counts - named as yesterday's, with every
        change still confirmed card by card - than show nothing at all after a
        read that took minutes and then failed on its last listing.
        """
        previous = stock_compare.previous_read(out, state.get("started"))
        if previous is None:
            return False
        body = ("%s\n\nA CanadianShopper list read on %s (%s) holds %d "
                "listing(s). It is not a fresh read: a count may have moved "
                "since, and a card listed or delisted since is not in it. "
                "Every change is still shown and confirmed card by card.\n\n"
                "Compare your website against that list?"
                % (note.get("line") or "CanadianShopper could not be read.",
                   previous["stamp"], previous["age"], len(previous["items"])))
        if not messagebox.askyesno("Compare against the last read?",
                                   body, parent=box.winfo_toplevel()):
            app.console_line("The list from %s was not used; nothing was "
                             "compared." % previous["stamp"], "dim")
            return False
        state["stale"] = previous
        app.console_line(stock_compare.stale_note(previous), "warn")
        state["label"], state["mode"] = "CanadianShopper", "count"
        compare_items(previous["items"], "CanadianShopper", "count", creds)
        return True

    def compare_last_read():
        """Compare against the list an earlier read left on disk - now.

        A whole-shop read can take minutes, and the comparison it produces is
        worth having before a fresh one lands. Nothing here is passed off as
        fresh: the list carries the day and the age wherever its counts are
        shown, and every write still asks its own question first.
        """
        previous = stock_compare.previous_read(BASE / "cs-stock.json", None)
        if previous is None:
            app.console_line("No earlier CanadianShopper list is on disk yet, "
                             "so there is nothing to compare.", "err")
            summary.configure(text="No earlier CanadianShopper read to compare.")
            return False
        creds = credentials()
        if not creds:
            return False
        state["stale"] = previous
        state["label"], state["mode"] = "CanadianShopper", "count"
        app.console_line(stock_compare.stale_note(previous), "warn")
        compare_items(previous["items"], "CanadianShopper", "count", creds)
        return True

    def compare_cs():
        action = TOOL_ACTION(CS_STOCK_ACTION)
        if not action:
            messagebox.showinfo(
                "CanadianShopper stock list",
                "Comparing against CanadianShopper needs the plugin's stock "
                "reader, and the installed plugin does not have it yet.\n\n"
                "Nothing is wrong with the rest of the app: the plugin updates "
                "stock on a sale, it just cannot list the whole catalogue for "
                "comparison yet.")
            app.console_line(
                "This CanadianShopper plugin cannot list its stock yet (%s)."
                % CS_STOCK_ACTION, "dim")
            return
        creds = credentials()
        if not creds:
            return
        out = BASE / "cs-stock.json"
        #  The last read is left on disk rather than deleted: if this one
        #  fails, the list from before can still be offered - named with its
        #  age - instead of leaving nothing to compare at all. A stale file is
        #  never mistaken for a fresh one, because the run records when it
        #  started and only a file written after that counts as its answer.
        state["started"] = time.time()
        cookie = CS_COOKIE_FILE if CS_COOKIE_FILE.is_file() else None
        #  A comparison needs no product ids at all: a count is written to a
        #  listing, matched by its id, then SKU, then title, and nothing here
        #  reads the product a listing belongs to. So the reader is asked to
        #  skip its per-listing product lookups - the part that costs one
        #  request per listing - and that flag is dropped like any other the
        #  installed reader does not know (an unknown flag makes Python's
        #  argparse exit 2), leaving the slow read it would have done anyway.
        groups = [["--no-product-lookups"]]
        if cookie is not None:
            #  The same cookie the sale tools already use. Without this the
            #  reader falls back to whatever session the plugin itself last
            #  saw - which is why refreshing the app's cookie changed nothing.
            groups.append(["--cookie-file", str(cookie)])
        summary.configure(text="Reading CanadianShopper's stock...")
        app.console_line("Reading CanadianShopper's stock...", "cmd")
        #  Before the wait, not after it: with a plugin older than 1.0.36 one
        #  failed detail lookup can end a read that has already taken most of
        #  an hour. Said once, and never blocks anything.
        version = plugin_version()
        early = stock_compare.before_read_note(version)
        if early:
            app.console_line(early, "warn")
        elif version and version_at_least(version, "1.0.38"):
            #  The reader takes --no-product-lookups (1.0.38), so this is the
            #  read that costs one request per page instead of one per
            #  listing. Named here because it is the difference, and because
            #  silence would leave the speed unexplained either way.
            app.console_line(
                "Reading the catalogue without product lookups (plugin %s): a "
                "comparison needs none of them, so this is the read measured "
                "in seconds rather than minutes." % version, "dim")
        #  The plugin is its own program and says nothing this panel can count,
        #  so its bar sweeps: it is still an answer to "is anything happening".
        reading("Reading CanadianShopper's stock...")
        if cookie is None:
            app.console_line(
                "No %s yet: paste a CanadianShopper cookie in User Settings "
                "first." % CS_COOKIE_FILE.name, "dim")
        start_stock_read(action, out, creds, groups)

    # ------------------------------------------------------- eBay / Facebook
    #  Neither site offers a list this app can ask for, so the page the seller
    #  is already signed in to is read instead. Both sites check whether the
    #  request comes from a browser, and both can refuse it - so a saved page
    #  is a first-class route here, not a last resort.
    def saved_page_dirs():
        """The folders a page saved from a browser could be sitting in."""
        return market_stock.saved_page_dirs(BASE)

    def market_read(site_id, info, url, cookie):
        """Read the site live, and prefer a saved page that covers more.

        Facebook renders its first batch of listings and lazy-loads the rest,
        so a request sees a window; eBay hands over 250 listings at most. A
        page saved from a real browser after scrolling sees the whole shop, so
        when one is recent and holds more, it is the better source - a card
        missing from the window would be reported as missing from the site,
        which is the one wrong answer this panel must not give.
        """
        if site_id == "ebay":
            items, pages, text = market_stock.read_ebay(
                market_stock.fetch, url, cookie)
            found = {"items": items, "pages": pages, "text": text}
        else:
            status, text = market_stock.fetch(url, cookie)
            if status != 200 or market_stock.looks_like_login(text) or \
                    market_stock.looks_like_blocked(text):
                raise market_stock.describe_refusal(
                    info["label"], status, text, BASE / info["cookie"])
            found = {"items": market_stock.parse_listings(site_id, text),
                     "pages": 1, "text": text}
        found["source"] = "live"
        #  What the site itself sent, kept even when a better saved page is
        #  the one compared: this copy is the page the reader is repaired
        #  against, and it must stay the site's own answer.
        found["live_text"] = found["text"]
        window = market_stock.SITE_WINDOW.get(site_id, 0)
        if len(found["items"]) < window:
            better = market_stock.better_saved_page(
                site_id, saved_page_dirs(), found["items"])
            if better is not None:
                found.update({"items": better["items"], "text": better["text"],
                              "source": "saved", "saved": better,
                              "live_count": len(found["items"])})
        return found

    def market_done(site_id, info, result, error, creds):
        read_done()
        if error is not None and getattr(error, "kind", "") in ("session",
                                                               "blocked"):
            #  The site refused the app's own request - which is normal for
            #  both of these - so before saying anything, look for the page
            #  the person saved. The app already writes one on every read, and
            #  a browser save lands in Downloads; finding it here is what stops
            #  this from being a file-picker every time.
            found = market_stock.saved_page(site_id, saved_page_dirs())
            if found is not None:
                app.console_line(
                    "%s refused the app's request (%s); reading the saved page "
                    "%s instead." % (info["label"],
                                     getattr(error, "message", str(error)),
                                     market_stock.describe_page(found)), "cmd")
                market_done(site_id, info,
                            {"items": found["items"], "text": found["text"],
                             "pages": 1, "source": "saved", "saved": found,
                             #  The site sent nothing at all - it refused -
                             #  so there is no count to compare against.
                             "refused": True},
                            None, creds)
                return
        if error is not None:
            message = getattr(error, "message", str(error))
            hint = getattr(error, "hint", "")
            kind = getattr(error, "kind", "")
            statuses[site_id].configure(
                text={"session": "not signed in", "blocked": "blocked"
                      }.get(kind, "could not be read"))
            if kind in ("session", "blocked"):
                messagebox.showwarning(
                    "%s could not be read" % info["label"],
                    message + ("\n\n" + hint if hint else "") +
                    "\n\nNothing was read and nothing was changed.",
                    parent=box.winfo_toplevel())
                app.console_line("%s: %s %s" % (info["label"], message, hint),
                                 "err")
                summary.configure(text="%s could not be read. %s" %
                                       (info["label"],
                                        "Save the page from your browser; "
                                        "press \"Read the saved %s page\" and "
                                        "the app will find it itself."
                                        % info["label"]
                                        if kind == "blocked" else
                                        "It is not signed in."))
                clear_list()
                return
            failed(info["label"], message, hint)
            return
        source = result.get("source") or "live"
        saved = result.get("saved") or {}
        page = None
        if result.get("live_text"):
            #  The app's own copy is kept fresh with what the site really
            #  served - never with a saved page's words, which would make the
            #  copy a stale page wearing a fresh date.
            page = market_stock.save_page(BASE / info["page"],
                                          result["live_text"])
        if source == "saved" and saved and not result.get("refused"):
            app.console_line(
                "%s sent %d listing%s; the page saved on this computer holds "
                "%d, so it is what was compared (%s)." %
                (info["label"], result.get("live_count", 0),
                 "" if result.get("live_count") == 1 else "s",
                 len(result["items"]), market_stock.describe_page(saved)),
                "cmd")
        items = result["items"]
        if not items:
            #  A page with no listing in it that this reader can recognise: the
            #  page's wording changed, and the saved copy is how that gets
            #  fixed. Saying "nothing is listed" would be a lie.
            statuses[site_id].configure(text="page not understood")
            where = page or saved.get("path") or "?"
            messagebox.showwarning(
                "Nothing on the %s page could be read" % info["label"],
                "The page came back as %s, but no listing on it could be read."
                "\n\nNothing was compared and nothing was changed. The copy "
                "saved on this computer is what the reader is repaired against:"
                "\n\n  %s" % (market_stock.describe(result["text"], 200), where),
                parent=box.winfo_toplevel())
            app.console_line(
                "%s: the page loaded but no listing could be read; a copy is "
                "at %s" % (info["label"], where), "err")
            clear_list()
            summary.configure(text="%s's page could not be understood." %
                                   info["label"])
            return
        statuses[site_id].configure(text="%d listings" % len(items))
        state["label"] = info["label"]
        state["mode"] = "listed" if site_id == "facebook" else "count"
        if source == "live":
            app.console_line(
                "%s: %d listings read from %s (page copy at %s)." %
                (info["label"], len(items),
                 market_stock.describe(result["text"]), page), "cmd")
        compare_items(items, info["label"], state["mode"], creds)
        if site_id == "facebook":
            app.console_line(
                "Facebook has no quantity: an Active listing counts as 1 and a "
                "Sold one as 0, so a card listed once never matches a website "
                "stock of 2 on the number alone.", "dim")

    site_creds = {}

    def compare_market(site_id):
        info = market_stock.SITES[site_id]
        url = str(app.settings.get("%s_selling_url" % site_id, "") or "").strip()
        cookie_path = BASE / info["cookie"]
        try:
            cookie, dropped = market_stock.read_cookie_report(cookie_path)
        except Exception:
            cookie, dropped = "", []
        if cookie and dropped:
            #  A tick or a curly quote pasted in with the cookie cannot go in a
            #  request; dropping it usually still works, so it is said rather
            #  than refused - and said here, before the site claims the session
            #  is bad.
            app.console_line(
                "%s: removed %s from the saved cookie - no header can carry "
                "them. If the site then says you are signed out, copy the "
                "Cookie header again." %
                (info["label"], ", ".join(repr(ch) for ch in dropped)), "dim")
        if not cookie:
            messagebox.showinfo(
                "%s needs your session cookie" % info["label"],
                "%s publishes no list this app can ask for, so it reads the "
                "page you are already signed in to - and that needs your "
                "session cookie, pasted once into:\n\n  %s\n\n"
                "That file is about to open. Paste the whole Cookie header "
                "(all of its cookies are fine, on one line or several), save "
                "it, then press this button again."
                % (info["label"], cookie_path))
            open_market_cookie(app, site_id)
            return
        if not url:
            messagebox.showinfo(
                "No address saved for %s" % info["label"],
                "Set the %s page address in User Settings first." % info["label"])
            return
        creds = credentials()
        if not creds:
            return
        site_creds[site_id] = creds
        statuses[site_id].configure(text="reading...")
        summary.configure(text="Reading %s ..." % info["label"])
        app.console_line("Reading %s ..." % url, "cmd")
        reading("Reading %s ..." % info["label"])
        in_background(
            app,
            lambda: market_read(site_id, info, url, cookie),
            lambda result, error: market_done(site_id, info, result, error,
                                              creds))

    def read_saved_page(site_id, choose=False):
        """Read the newest page saved from a browser, without a file picker.

        This is how eBay and Facebook are read when the site refuses the app's
        own request. The page is found rather than chosen: the app looks in its
        own folder and in the folders a browser saves to, newest first, and
        takes the first one that actually holds this site's listings - the page
        is recognised by its contents, not by its filename, because a browser
        names the file after the page's title. ``choose`` opens the picker for
        the rare case of wanting a different page than the newest one.
        """
        info = market_stock.SITES[site_id] if site_id else None
        path, text, items = None, "", []
        if not choose:
            found = market_stock.saved_page(site_id, saved_page_dirs(),
                                            max_age_days=None)
            if found is not None:
                path, text, items = found["path"], found["text"], found["items"]
        if not items:
            #  Nothing recognised automatically: look at the newest page of any
            #  kind so its contents can be described, and let the person pick
            #  one when that is what they meant to do.
            recent = market_stock.saved_pages(saved_page_dirs(), limit=1)
            chosen = None
            if choose or not recent:
                chosen = filedialog.askopenfilename(
                    title="Choose the page you saved from your browser",
                    initialdir=str(BASE),
                    filetypes=[("Saved page", "*.html *.htm"),
                               ("All files", "*.*")])
                if not chosen:
                    return
            path = Path(chosen) if chosen else recent[0][0]
            text = market_stock.read_page(path)
            try:
                if not text:
                    text = Path(path).read_text(encoding="utf-8",
                                                errors="replace")
            except OSError as exc:
                messagebox.showerror("Could not open that file", str(exc),
                                     parent=box.winfo_toplevel())
                return
            if site_id:
                items = market_stock.parse_listings(site_id, text)
            else:
                #  A picked file with no site named: the page says which site
                #  it is, and saying so out loud beats asking a question the
                #  page already answers.
                detected = market_stock.detect_site(text)
                if detected is not None:
                    site_id = detected[0]
                    info = market_stock.SITES[site_id]
                    items = detected[1]
                else:
                    items = []
        if not items:
            messagebox.showwarning(
                "No listing could be read from that page",
                "%s looks like %s, but no listing in it could be read.\n\n"
                "Make sure it is the signed-in %s listing page itself, not the "
                "sign-in page or a listing form." %
                (Path(path).name, market_stock.describe(text),
                 info["label"] if info else "eBay or Facebook"),
                parent=box.winfo_toplevel())
            app.console_line("%s: %s has no listing this reader recognises."
                             % (info["label"] if info else "A saved page",
                                Path(path).name), "err")
            return
        creds = credentials()
        if not creds:
            return
        statuses[site_id].configure(text="%d listings" % len(items))
        state["label"] = info["label"]
        state["mode"] = "listed" if site_id == "facebook" else "count"
        app.console_line("%s: %d listings read from the saved page %s." %
                         (info["label"], len(items), Path(path).name), "cmd")
        compare_items(items, info["label"], state["mode"], creds)

    # --------------------------------------------------------------- layout
    ttk.Label(box, text="Compare with your website", style="H2.TLabel").pack(
        anchor="w")
    row = ttk.Frame(box)
    row.pack(anchor="w", pady=(2, 0))
    if is_cs:
        #  The site this panel edits, and the two that are compared elsewhere:
        #  each marketplace has its own section, with its own button, so a
        #  button can never compare one site and then fix another.
        ttk.Button(row, text="Compare stock (WooCommerce and CanadianShopper)",
                   style="Task.TButton", command=compare_cs).pack(side="left")
    else:
        ttk.Button(row, text="Compare stock with %s" % site_label,
                   style="Task.TButton",
                   command=lambda s=market_site: compare_market(s)).pack(
                       side="left")

    #  The page the site saved is found, not chosen: the app looks in its own
    #  folder and in Downloads, newest first, and recognises the page by what
    #  is in it. Picking a file is still there for the odd case of wanting an
    #  older or a downloaded one. CanadianShopper needs none of it - it is read
    #  through the plugin - so this row belongs to the marketplace panels.
    if not is_cs:
        row_saved = ttk.Frame(box)
        row_saved.pack(anchor="w", pady=(2, 0))
        ttk.Button(row_saved, text="Read the saved %s page" % site_label,
                   command=lambda s=market_site: read_saved_page(s)).pack(
                       side="left")
        ttk.Button(row_saved, text="Choose a saved page...",
                   command=lambda: read_saved_page(None, choose=True)).pack(
                       side="left", padx=8)

    #  A read of a whole shop takes minutes; this compares the list from the
    #  last one without starting another, and says how old it is. Its own row,
    #  because the rows above already run the width of the window.
    row_last = ttk.Frame(box)
    row_last.pack(anchor="w", pady=(2, 0))
    ttk.Button(row_last, text="Compare the last read instead (no new read)",
               command=compare_last_read).pack(side="left")

    # -- what the read is doing ---------------------------------------------
    #  Reading a catalogue of a few thousand products takes long enough that
    #  "nothing is happening" is a fair thing to think, so the read says where
    #  it is: a page count taken from the site's own headers when it gives one,
    #  and a sweeping bar when it does not. Everything here is best-effort -
    #  a display that cannot be drawn must never fail the read it describes.
    #  The row is always in the layout; it holds nothing until a read starts,
    #  and an empty row takes no height, so nothing moves when it fills.
    progress_row = ttk.Frame(box)
    progress_row.pack(anchor="w", pady=(3, 0))
    progress = ttk.Progressbar(progress_row, length=240, maximum=100)
    progress_text = ttk.Label(progress_row, text="", style="Dim.TLabel",
                              wraplength=420, justify="left")
    progress_state = {"shown": False, "sweeping": False}

    def reading(text, done=None, total=None):
        """Put the bar on screen and say what is being read.

        A known page count is drawn as a fraction; an unknown one sweeps,
        because a bar that sits at 100% and waits says less than one still
        moving. This runs on whichever thread asks, so it touches nothing
        outside its own widgets and never raises.
        """
        try:
            if not progress_state["shown"]:
                progress.pack(side="left", padx=(0, 8))
                progress_text.pack(side="left")
                progress_state["shown"] = True
            if total:
                if progress_state["sweeping"]:
                    progress.stop()
                    progress_state["sweeping"] = False
                progress.configure(mode="determinate",
                                   maximum=max(1, int(total)),
                                   value=min(int(done or 0), int(total)))
            else:
                progress.configure(mode="indeterminate", value=0)
                if not progress_state["sweeping"]:
                    progress.start(12)   # sweeps until the read says otherwise
                    progress_state["sweeping"] = True
            progress_text.configure(text=text)
        except Exception:
            pass

    def read_done():
        """Take the bar down: whatever it said, the list underneath says next."""
        try:
            if progress_state["sweeping"]:
                progress.stop()
            progress_state["sweeping"] = False
            if progress_state["shown"]:
                progress.pack_forget()
                progress_text.pack_forget()
                progress_state["shown"] = False
            progress_text.configure(text="")
        except Exception:
            pass

    if focus:
        focus_label = ttk.Label(box, text="Only this card: " + focus,
                                style="H2.TLabel", wraplength=680,
                                justify="left")
        focus_label.pack(anchor="w", pady=(4, 0))

        def compare_everything():
            state["card"] = ""
            focus_label.pack_forget()
            clear_btn.pack_forget()
            app.console_line("Comparing the whole catalogue now.", "dim")

        clear_btn = ttk.Button(box, text="Compare the whole catalogue instead",
                               command=compare_everything)
        clear_btn.pack(anchor="w", pady=(2, 0))

    summary = ttk.Label(box, text="Nothing compared yet.", style="Dim.TLabel",
                        wraplength=680, justify="left")
    summary.pack(anchor="w", pady=(2, 0))

    #  The sort chooser lives in the same frame as the list, so hiding the
    #  list hides it too and a fresh panel is not a chooser over nothing.
    list_frame = ttk.Frame(box)
    sort_row = ttk.Frame(list_frame)
    sort_row.pack(anchor="w", fill="x", pady=(0, 3))
    sort_caption = ttk.Label(sort_row, text="Sort by:")
    sort_caption.pack(side="left", padx=(0, 6))
    sort_var = tk.StringVar(master=sort_row,
                            value=stock_compare.sort_label(state["sort"]))
    sort_box = ttk.Combobox(sort_row, textvariable=sort_var, state="readonly",
                            width=30, values=stock_compare.sort_labels())
    sort_box.pack(side="left")
    add_tooltip(sort_box, TOOLTIPS["Sort by:"])

    def resort(_event=None):
        """Re-read the list in the order asked for; nothing is compared again."""
        key = stock_compare.sort_key(str(sort_var.get() or ""))
        state["sort"] = key
        app.settings["stock_sort"] = key
        try:
            save_settings(app.settings)
        except Exception as exc:           # a read-only settings file
            log("could not remember the stock sort: %s" % exc)
        redraw()

    sort_box.bind("<<ComboboxSelected>>", resort)

    list_body = ttk.Frame(list_frame)
    list_body.pack(fill="both", expand=True)
    listing = tk.Listbox(list_body, height=9, exportselection=False,
                         selectmode="extended")
    scroll = ttk.Scrollbar(list_body, orient="vertical",
                           command=listing.yview)
    listing.configure(yscrollcommand=scroll.set)
    listing.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")

    #  The actions belong to the list and sit right under it, so "fix this" is
    #  never a scroll away from what it fixes.
    def copy_changes():
        """The list as a worklist on the clipboard - the edit these sites take.

        eBay and Facebook publish no API this app can write to and the app
        never sends a change to either, so what it can do is be precise about
        what needs changing and put it one paste away from the site's own
        editor: a card per line, with the counts and the site's own state.
        """
        rows = selected_rows() or state["rows"]
        if not rows:
            messagebox.showinfo(
                "Nothing to copy",
                "Compare first: the list is what would be copied, and it is "
                "empty.", parent=box.winfo_toplevel())
            return
        lines = [stock_compare.label_action(row, state["label"], state["mode"])
                 for row in rows]
        if not to_clipboard(app, "\n".join(lines)):
            messagebox.showwarning(
                "Could not copy",
                "The list could not be put on the clipboard. The reason is in "
                "the log - the button at the bottom of the window opens it - "
                "and the rows are still in the list, so nothing was lost.",
                parent=box.winfo_toplevel())
            return
        app.console_line(
            "%d row%s copied: the cards that differ between your website and "
            "%s." % (len(rows), "" if len(rows) == 1 else "s", state["label"]),
            "ok")

    action_row = ttk.Frame(box)
    if not is_cs:
        #  The marketplace panels cannot write to the site, so their actions
        #  are the honest ones: copy the worklist, open the website side, and
        #  stop asking about a card.
        market_row = ttk.Frame(action_row)
        market_row.pack(anchor="w")
        ttk.Button(market_row, text="Copy what needs changing",
                   style="Task.TButton", command=copy_changes).pack(
                       side="left")
        ttk.Button(market_row, text="Open the selected cards on the website",
                   command=open_on_website).pack(side="left", padx=6)
        quiet_row = ttk.Frame(action_row)
        quiet_row.pack(anchor="w", pady=(3, 0))
        ttk.Button(quiet_row, text="Ignore the selected cards",
                   command=ignore_selected).pack(side="left")
        ttk.Button(quiet_row, text="Restore ignored cards...",
                   command=restore_ignored).pack(side="left", padx=6)
        action_row.pack_forget()
    #  The CanadianShopper corrections exist only on its own panel: on eBay
    #  and Facebook there is nowhere to write a count to, so the buttons are
    #  not built at all - not built and hidden, which is a widget that could
    #  still be pressed.
    if is_cs:
        cs_rows = ttk.Frame(action_row)
        cs_rows.pack(anchor="w")
        first = ttk.Frame(cs_rows)
        first.pack(anchor="w")
        ttk.Button(first, text="Set CanadianShopper to the website's counts...",
                   style="Task.TButton", command=set_all).pack(side="left")
        ttk.Button(first, text="Fix the selected cards...",
                   command=set_selected).pack(side="left", padx=6)
        second = ttk.Frame(cs_rows)
        second.pack(anchor="w", pady=(3, 0))
        ttk.Button(second, text="Set the website to the selected cards' counts...",
                   command=set_website_selected).pack(side="left")
        ttk.Button(second, text="Open the selected cards on the website",
                   command=open_on_website).pack(side="left", padx=6)
        third = ttk.Frame(cs_rows)
        third.pack(anchor="w", pady=(3, 0))
        ttk.Button(third, text="Set CanadianShopper to the website's prices...",
                   style="Task.TButton",
                   command=reprice_all).pack(side="left")
        ttk.Button(third, text="Reprice the selected cards...",
                   command=reprice_selected).pack(side="left", padx=6)
        #  The state of a listing, in the one place a card archived on the
        #  shop and still stocked on the website is already named: the same
        #  single-field write the listing panel makes, at the listing's own
        #  record, offered for the whole list and for a selection.
        state_row = ttk.Frame(cs_rows)
        state_row.pack(anchor="w", pady=(3, 0))
        ttk.Button(state_row, text="Put the archived cards back on sale...",
                   style="Task.TButton",
                   command=put_back_all).pack(side="left")
        ttk.Button(state_row, text="Put the selected cards back on sale...",
                   command=put_back_selected).pack(side="left", padx=6)
        state_row2 = ttk.Frame(cs_rows)
        state_row2.pack(anchor="w", pady=(3, 0))
        ttk.Button(state_row2, text="Archive the selected cards...",
                   command=archive_selected).pack(side="left")
        ttk.Button(state_row2, text="Delete the selected cards...",
                   command=delete_selected).pack(side="left", padx=6)
        third_l = ttk.Frame(cs_rows)
        third_l.pack(anchor="w", pady=(3, 0))
        ttk.Button(third_l, text="List the selected cards on CanadianShopper...",
                   style="Task.TButton", command=list_selected).pack(side="left")
        ttk.Button(third_l, text="List every website-only card...",
                   command=list_every_website_only_card).pack(side="left", padx=6)
        fifth = ttk.Frame(cs_rows)
        fifth.pack(anchor="w", pady=(3, 0))
        ttk.Button(fifth, text="Create website products for the selected cards...",
                   style="Task.TButton",
                   command=create_website_products).pack(side="left")
        ttk.Button(fifth, text="Create website products for every "
                               "CanadianShopper-only card...",
                   command=create_products_every_listing).pack(side="left", padx=6)
        fourth = ttk.Frame(cs_rows)
        fourth.pack(anchor="w", pady=(3, 0))
        ttk.Button(fourth, text="Ignore the selected cards",
                   command=ignore_selected).pack(side="left")
        ttk.Button(fourth, text="Restore ignored cards...",
                   command=restore_ignored).pack(side="left", padx=6)
    action_row.pack_forget()

    #  Shown only when a comparison finds listings that exist but are not on
    #  sale: a count cannot activate those, publishing can.
    if is_cs:
        publish_ready = ttk.Button(
            box, text="Publish the ready drafts...",
            command=lambda: publish_drafts(
                0, "Some of these cards have a draft listing on "
                   "CanadianShopper. Publishing activates the drafts that pass "
                   "every readiness check; a draft that is not ready is left "
                   "alone."))
        publish_ready.pack_forget()
    else:
        #  Nothing on eBay or Facebook is published from here, so the button
        #  that would is not built: a widget that cannot do its job in this
        #  panel is a defect, not a placeholder.
        publish_ready = None

    #  Inside a tab the shop's two other panels are already stacked under this
    #  one, so a button that jumped to the task menu to open them would be a
    #  button that hides the panel right below it. A sectioned parent gets the
    #  panels; the task menu, which shows one panel at a time, gets the buttons.
    sectioned = getattr(parent, "_section_titled", False)
    if is_cs:
        if not sectioned:
            #  Where the two CS jobs that used to be their own sections now
            #  live: this section is the shop's editing, so finding a listing
            #  and archiving the ones at zero belong beside the comparison
            #  rather than in two more places to remember.
            nav_row = ttk.Frame(box)
            nav_row.pack(anchor="w", pady=(8, 0))
            find_btn = ttk.Button(
                nav_row, text="Find and edit a CanadianShopper listing...",
                command=lambda: app.show_panel("csedit"))
            find_btn.pack(side="left")
            add_tooltip(find_btn,
                        "Search CanadianShopper by card name, SKU or id and "
                        "change one listing there - the same panel, opened "
                        "from this section")
            sweep_btn = ttk.Button(
                nav_row, text="Archive listings already at 0...",
                command=lambda: app.show_panel("zerostock"))
            sweep_btn.pack(side="left", padx=6)
            add_tooltip(sweep_btn,
                        "Sweep CanadianShopper for listings sitting at "
                        "quantity 0 and archive them, one at a time, without "
                        "deleting anything")
            #  The photos of the listings being edited belong here too: a
            #  square that will not upload and a listing pointing at the wrong
            #  file are the same job as the row above them. In a tab these are
            #  stacked underneath (TAB_EXTRA), so the buttons are built only
            #  where a click has somewhere to go.
            #
            #  Replacing a card's pictures is deliberately not one of them: it
            #  writes to the website first, so it is a panel of its own in the
            #  Edit stock section of the tabs and the task menu. It was here
            #  for a while, and that is exactly where it could not be found.
            photo_row = ttk.Frame(box)
            photo_row.pack(anchor="w", pady=(4, 0))
            for text, wanted, tip in (
                    ("Square up a photo...", "square",
                     "Pad one photo (or a folder of them) onto white and "
                     "save a square copy to upload by hand"),
                    ("Re-point photos...", "rerun",
                     "Point listings at photos that are already hosted, "
                     "from the cache, without uploading anything again")):
                nav = ttk.Button(photo_row, text=text,
                                 command=lambda pid=wanted:
                                 app.show_panel(pid))
                nav.pack(side="left", padx=(0, 6))
                add_tooltip(nav, tip)
        ttk.Label(box,
                  text="The list is what needs attention: a card whose two "
                       "counts differ, a card whose listing on the other site "
                       "is not on sale, or a card that exists on one side "
                       "only. A card at zero on your website that is not on "
                       "the other site is not listed: there is nothing to set "
                       "and nothing to sell. The list can be sorted from the "
                       "chooser above it, and the read shows a progress bar "
                       "while it runs. The website is usually the right one, "
                       "so the first button sets every differing count to the "
                       "website's - after showing exactly what would change "
                       "and asking. Select rows to fix or ignore just those; "
                       "ignoring a card that is not on the other site stops it "
                       "being compared again, and nothing on either site is "
                       "changed by comparing or by ignoring. When the website "
                       "is the one that is wrong, select the card and set the "
                       "website to the other side's count - the same "
                       "confirmation applies, and Read/Write keys are needed "
                       "- or open its product page and change it there. A "
                       "card that is on the website and no longer on "
                       "CanadianShopper can be put back: the listing buttons "
                       "write the same import file the batch pipeline writes, "
                       "from the website product itself, then offer to import "
                       "it and publish the drafts - all with the publisher's "
                       "own confirmations, including the typed PUBLISH. A card "
                       "archived there while your website still stocks it has "
                       "its own two buttons: Put the archived cards back on "
                       "sale... writes that one field at each listing's own "
                       "record and reads it back. And a card that should not "
                       "exist on the shop at all - a duplicate, a scrap card - "
                       "can be deleted from here: Delete the selected cards... "
                       "reads the record, deletes it and reads it again, and "
                       "asks for the word DELETE beside the cards first.",
                  style="Dim.TLabel", wraplength=680,
                  justify="left").pack(anchor="w", pady=(6, 0))
        return

    # ------------------------------------------------- eBay / Facebook only
    info = site_info
    ttk.Label(box,
              text="The list is what needs attention: a card whose count "
                   "differs, a card whose listing there is not on sale, or a "
                   "card that exists on one side only. Nothing on %s is "
                   "changed from here - the site publishes no list this app "
                   "can write to, so the list is the worklist: select the rows "
                   "you want and Copy what needs changing, then make the "
                   "change in the site's own editor; or open the card on your "
                   "website and change the count there, where the panel can "
                   "write it. Ignoring a card stops it being compared again "
                   "without changing anything anywhere." % site_label,
              style="Dim.TLabel", wraplength=680, justify="left").pack(
                  anchor="w", pady=(6, 0))

    ttk.Label(box, text="Your %s session" % site_label, style="H2.TLabel"
              ).pack(anchor="w", pady=(12, 0))
    line = ttk.Frame(box)
    line.pack(anchor="w", pady=(2, 0))
    cookie_btn = ttk.Button(
        line, text="Open the %s cookie file" % site_label,
        command=lambda s=market_site: open_market_cookie(app, s))
    cookie_btn.pack(side="left")
    add_tooltip(cookie_btn,
                "The private file the %s session cookie goes in; the app reads "
                "the page you are signed in to, and nothing is ever written "
                "back to the site" % site_label)
    label = ttk.Label(line, text="no session saved" if not (
        BASE / info["cookie"]).is_file() else "session saved",
        style="Dim.TLabel")
    label.pack(side="left", padx=(6, 0))
    statuses[market_site] = label

    ttk.Label(box,
              text="%s needs a signed-in session, and it checks whether a "
                   "request comes from a browser - eBay answers with a "
                   "\"Pardon our interruption\" page and Facebook with HTTP "
                   "400. Nothing is changed when that happens, and the "
                   "comparison does not stop: the app looks for the page saved "
                   "from a signed-in browser - in its own folder and in "
                   "Downloads, newest first, recognised by what is in it - and "
                   "reads that instead, saying which file it used. Every live "
                   "read also writes the app's own copy (%s) from the page the "
                   "site really sent. eBay is read up to 250 listings, the "
                   "whole of a free store; Facebook renders its first batch "
                   "and loads the rest as you scroll, so a page saved after "
                   "scrolling covers more than a request can - when it does, "
                   "that page is the one compared. The cookie goes in %s; the "
                   "whole Cookie header can be pasted at once, on one line or "
                   "several. Nothing on %s is ever changed from this panel."
                   % (site_label, info["page"], info["cookie"], site_label),
              style="Dim.TLabel", wraplength=680, justify="left").pack(
                  anchor="w", pady=(6, 0))



def build_csledit(parent, app):
    """Find one CanadianShopper listing by its card, and change it there.

    The comparison panel works out *where the two sites disagree*; this one
    answers the question that comes next - "where is this card on the other
    site, and can I fix it from here". A listing can be worded differently,
    archived months ago, priced from last year, and the vendor dashboard is
    the only place any of that is visible. Typing the card's name and getting
    the listing back is the difference between one edit and five minutes of
    scrolling.
    """
    panel_header(parent, app, "csedit")
    box = ttk.Frame(parent)
    box.pack(fill="both", expand=True)

    #  "skipped" is which read wrote the list on screen: True for a read that
    #  asked the reader to skip its product lookups (a comparison does, by
    #  design), False for one that looked them up, and None when nothing says.
    #  The two panels share one list file, so a row with no product id is the
    #  flag working, a reader's gap or an unknown read - and those three must
    #  never be answered with one sentence.
    state = {"items": [], "rows": [], "state": "any", "then": None,
             "read": "cache", "skipped": False, "pictures": {}}

    def say(text, tag="cmd"):
        app.console_line(text, tag)

    #  What the list on screen was read by. A catalogue read before the plugin
    #  started reporting product ids cannot be edited by a plugin that insists
    #  on one, and "press Read again" is the whole fix - so the read is
    #  described by the plugin that made it, not by when this panel opened.
    meta_file = BASE / stock_compare.READ_META_FILE

    def write_meta(count):
        """Remember which read this list is - and the run's own account of it.

        The plugin version and the count were enough to describe the list on
        screen. A diagnosis needs more: the run's output and the stages it
        reported are the two things a reader's author asks for first, and the
        two things a window cannot supply once it has closed. Kept here, beside
        the list, and capped - this is evidence, not a log file.
        """
        stock_compare.write_read_meta(
            meta_file, plugin=plugin_version(), count=count,
            command=str(state.get("command") or ""),
            stages=state.get("stages") or [],
            output=str(state.get("output") or ""),
            #  This panel never skips the lookups - a write is addressed by the
            #  product id they resolve - and saying so in the record is what
            #  lets the next read be told apart from the comparison's.
            skipped=stock_compare.skipped_lookups(
                str(state.get("command") or "")))

    def read_meta():
        return stock_compare.read_read_meta(meta_file)

    # --------------------------------------------------------------- reading
    def load(items, note):
        state["items"] = list(items or [])
        run_search()
        #  Two facts, and both belong on the line: what the read brought, and
        #  what the list is doing with it. The list used to be capped at 200
        #  rows, so this sentence is also the place that a shop of 2,596
        #  listings cannot be mistaken for a shop of 200.
        shown = str(state.get("shown") or "")
        summary.configure(text=("%s %s" % (note, shown)).strip())

    def arrived(rc, out):
        try:
            read_btn.configure(state="normal")
        except Exception:
            pass
        if rc != 0:
            #  The same diagnosis the comparison panel gives: what stopped it,
            #  and - when it was one listing's own lookup - which plugin
            #  version carries on past that instead of ending the read. A run
            #  the person stopped is not a failure and is not told it is one.
            stopped = bool(getattr(getattr(app, "runner", None), "stopped",
                                   False))
            version = plugin_version()
            note = stock_compare.read_failure(last_tool_output(app),
                                              stopped=stopped)
            summary.configure(
                text=("CanadianShopper's read was stopped." if stopped
                      else "CanadianShopper could not be read (exit %s)."
                      % rc))
            if stopped:
                say("The CanadianShopper listing read was stopped; nothing was "
                    "read and nothing was changed.", "err")
            else:
                say("The CanadianShopper listing read failed (exit %s%s); "
                    "nothing was read and nothing was changed." %
                    (rc, ", plugin %s" % version if version else ""), "err")
            for line in note["advice"]:
                say(line, "dim")
            if note["kind"] == "detail":
                say(stock_compare.stopped_read_note(version), "dim")
            elif note["kind"] in ("stopped", "silent", "unknown"):
                older = stock_compare.older_plugin_note(version)
                if older:
                    say(older, "dim")
            return False
        fresh = stock_compare.written_since(out, state.get("started"))
        items = stock_compare.read_stock_file(out) if fresh else None
        if items is None:
            #  Exit 0 with no new list is not a list: what is on disk is the
            #  read from before this run, and showing it as this run's answer
            #  would report yesterday's rows as today's.
            why = ("The plugin finished but left no list to read."
                   if not out.is_file() else
                   "The plugin finished without writing a new list, so the "
                   "one on disk is from an earlier read.")
            summary.configure(text="CanadianShopper wrote no new list.")
            say(why + " Nothing was read and nothing was changed.", "err")
            messagebox.showerror(
                "Could not read CanadianShopper's listings",
                why + "\n\nNothing was changed.", parent=box.winfo_toplevel())
            return False
        state["read"] = "live"
        state["skipped"] = False          # this panel's read never skips them
        #  The read's own words, kept for the sentence a no-id list gets: the
        #  reader's count line is quoted from here rather than from whatever
        #  run happens to be in the runner when a button is pressed. Its
        #  progress phases are kept with them, because they are what tells
        #  "the lookups ran" apart from "they never started" - and the command
        #  is kept because "no flag was passed" is a fact only if the file that
        #  says so is the one the app ran.
        state["output"] = last_tool_output(app)
        state["stages"] = app.stages_seen() if hasattr(app, "stages_seen") \
            else []
        state["command"] = str(getattr(getattr(app, "runner", None), "cmd",
                                       "") or "")
        write_meta(len(items))
        editable, total = cs_edit.product_id_counts(items)
        note = "%d listings read from CanadianShopper." % total
        load(items, note)
        say("CanadianShopper: %d listings read; %s. Type a card's name to "
            "find one." % (total, cs_edit.editable_note(
                editable, total, writable=open_field_labels())),
            "ok")
        resolution = cs_edit.resolution_counts(last_tool_output(app))
        if resolution:
            #  The reader's own counts, quoted rather than paraphrased: they
            #  are what tells "the lookups ran and the site named nothing"
            #  apart from "they never ran", and the person reading this line is
            #  the one who would otherwise have to report it.
            say("The reader's own resolution line: %s"
                % cs_edit.resolution_line(last_tool_output(app)), "dim")
            if not cs_edit.nothing_editable(items):
                note = cs_edit.resolution_note(resolution, total)
                if note:
                    say(note[:1].upper() + note[1:], "dim")
        missed = stock_compare.failed_lookups(last_tool_output(app))
        if missed:
            #  Those listings are in the list, but this panel addresses a
            #  listing by its product id, so they are the rows that cannot be
            #  edited until another read resolves them.
            say(stock_compare.lookup_note(missed, total, panel="edit"), "warn")
        no_address = cs_edit.address_gap(items)
        if no_address:
            #  Once, after the read: a whole read without addresses is the
            #  reader's gap, not something to discover by pressing Open.
            say(no_address, "warn")
        shared = cs_edit.shared_product_note(items)
        if shared:
            #  Said after every read, not before a write: plugin 1.0.35 resolves
            #  a missing id through each listing's own detail, so two listings
            #  can land on one product, and an edit addressed by that product
            #  changes what both of them show.
            say(shared[:1].upper() + shared[1:], "err")
        if cs_edit.nothing_editable(items):
            #  Nothing in the whole list can be written, which is not 2,541
            #  listings to edit by hand - it is a reading that does not carry
            #  usable product ids. Said once, plainly, where it can be read:
            #  what the reader did, which plugin version reports real ids, and
            #  what still works. A read from plugin 1.0.34 or newer that has
            #  none is called a defect, because by then it is one.
            said = cs_edit.product_id_gap(
                items, plugin=plugin_version(), needed=CS_PRODUCT_ID_VERSION,
                reader_text=last_tool_output(app),
                stages=state.get("stages") or [],
                skipped=bool(state.get("skipped")))
            if said:
                say(said[:1].upper() + said[1:], "err")
                #  The next thing anyone does with a read like this is report
                #  it, and the report needs three things that are easier to
                #  collect now than to explain later.
                say("Press \"Save a read diagnosis...\" to put that "
                    "evidence in one file for the plugin's author: the read's "
                    "output, the phases it reported, one listing and that "
                    "listing's detail response.", "dim")
        pending, state["then"] = state["then"], None
        if pending is not None:
            pending(items)
        return True

    def read_listings(then=None):
        action = TOOL_ACTION(CS_STOCK_ACTION)
        if not action:
            messagebox.showinfo(
                "CanadianShopper listings",
                "Finding a listing needs the plugin's stock reader, and the "
                "installed plugin does not have it yet.\n\nNothing is wrong "
                "with the rest of the app: update the plugin and this panel "
                "will list the whole catalogue.")
            say("This CanadianShopper plugin cannot list its listings yet "
                "(%s)." % CS_STOCK_ACTION, "dim")
            return
        state["then"] = then
        out = BASE / "cs-stock.json"
        #  The last read stays on disk when this one starts, for the same
        #  reason as in the comparison panel: a read that fails then has an
        #  earlier list to fall back on instead of leaving nothing. Which file
        #  is this run's answer is decided by when the run started, never by
        #  the file merely existing.
        state["started"] = time.time()
        args = ["--stock-out", str(out)]
        if CS_COOKIE_FILE.is_file():
            args += ["--cookie-file", str(CS_COOKIE_FILE)]
        say("Reading CanadianShopper's listings...", "cmd")
        summary.configure(text="Reading CanadianShopper's listings...")
        early = stock_compare.before_read_note(plugin_version())
        if early:
            say(early, "warn")
        try:
            read_btn.configure(state="disabled")
        except Exception:
            pass
        app.run_tool(action, args, "CanadianShopper listings",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=lambda rc: arrived(rc, out))

    # --------------------------------------------------------------- the list
    def chosen_rows():
        """Every row clicked in the list, in the order the list shows them.

        The list is multi-select because archiving a stack of cards one
        confirmation at a time is the slowest way to do the one job this panel
        is for. A plain click still replaces the selection, so everything that
        works on one listing behaves exactly as it did.
        """
        try:
            picked = sorted({int(index) for index in listing.curselection()})
        except Exception:               # noqa: BLE001 - an empty list raises
            picked = []
        rows = state["rows"]
        return [rows[index] for index in picked if 0 <= index < len(rows)]

    def select_ids(wanted):
        """Pick the rows carrying these listing ids again, after a read.

        A read rebuilds the list, and a person who picked six listings to
        archive is not going to pick them again because the app needed a
        better list first. Matching is by the listing's own id, which a read
        does not change.
        """
        wanted = {str(value) for value in wanted or () if str(value)}
        picked = [index for index, row in enumerate(state["rows"])
                  if str(row.get("id")) in wanted]
        try:
            listing.selection_clear(0, "end")
            for index in picked:
                listing.selection_set(index)
        except Exception:            # noqa: BLE001 - nothing on screen to pick
            return 0
        return len(picked)

    def unjudgeable():
        """Whether the list cannot be judged against the reader at all.

        True for the comparison's own read and for one nothing records the
        write of - neither is evidence about the plugin, and both are fixed by
        the read this panel makes.
        """
        return state.get("skipped") is not False

    def why_unjudgeable():
        """How the list came to have no product ids, in the words that fit it."""
        if state.get("skipped"):
            return ("it is the comparison's read, which asks the plugin to skip "
                    "its per-listing product lookups")
        return ("nothing beside it records which read wrote it, and the "
                "comparison's own read has no product ids by design")

    def read_for_change(rows, again, what):
        """Read the list an edit needs, then make the same change on those rows.

        The list on screen can be the comparison's read: it asks the plugin to
        skip the per-listing product lookups, so no row carries a product id
        and nothing can be sent. Reading from this panel is the one thing that
        fills them in - so it is offered where the change was asked for, and
        the rows the person picked are picked again afterwards instead of
        being lost to the rebuilt list.
        """
        wanted = [row.get("id") for row in rows
                  if isinstance(row, dict) and row.get("id") is not None]
        one = len(rows) == 1
        named = ((str(rows[0].get("name") or rows[0].get("title") or
                      "that listing")) if one else "%d listings" % len(rows))
        if not wanted:
            say("%s: nothing in this list says which listing it is, so it "
                "cannot be read again either. Nothing was sent." % named,
                "err")
            summary.configure(text="That listing cannot be read again.")
            return False
        if not messagebox.askyesno(
                "Read the listings before this change?",
                "%s cannot be %s from this list: %s - so no row carries a "
                "product id, and that is not the plugin failing.\n\n"
                "Reading the listings here does look them up. %s you picked "
                "%s still picked when the list comes back, and the change goes "
                "ahead once the read is done.\n\nNothing has been sent. Read "
                "them now?"
                % (named, what, why_unjudgeable(),
                   "The listing" if one else "The %d listings" % len(rows),
                   "is" if one else "are"),
                parent=box.winfo_toplevel()):
            say("The change was not confirmed; nothing was written.", "dim")
            return False
        say("Reading CanadianShopper's listings so %s can be %s..."
            % (named, what), "dim")

        def then(_items):
            select_ids(wanted)
            again()

        read_listings(then)
        return True

    def selected_raw():
        """The clicked listing, quietly: ``None`` when nothing is clicked.

        The diagnosis wants a row without asking a question first - a person
        who pressed it with nothing selected gets the first row, not a dialog.
        """
        picked = listing.curselection()
        if not picked or not state["rows"]:
            return None
        index = picked[0]
        return state["rows"][index] if index < len(state["rows"]) else None

    def selected():
        """The one clicked listing, or None with the reason said out loud."""
        rows = chosen_rows()
        if not rows or not state["rows"]:
            messagebox.showinfo("Which listing?",
                                "Search, then click a listing in the list "
                                "above.", parent=box.winfo_toplevel())
            return None
        if len(rows) > 1:
            #  Editing, opening and naming a photo are one listing's business.
            #  Silently taking the first clicked row would edit a listing the
            #  person is not looking at.
            messagebox.showinfo(
                "One listing at a time",
                "%d listings are clicked. This button works on one at a "
                "time - click the one you mean; a plain click replaces the "
                "other rows. The two state buttons do every clicked row at "
                "once." % len(rows), parent=box.winfo_toplevel())
            return None
        return rows[0]

    def run_search(_event=None):
        state["state"] = cs_edit.state_key(str(state_var.get() or ""))
        rows = cs_edit.search(state["items"], str(query_var.get() or ""),
                              state["state"])
        state["rows"] = rows
        listing.delete(0, "end")
        width = len(str(len(rows)))
        for position, item in enumerate(rows, start=1):
            listing.insert("end",
                           cs_edit.label(item, number=position, width=width))
        if rows:
            list_frame.pack(anchor="w", fill="x", pady=(4, 3))
            actions.pack(anchor="w", pady=(0, 3))
        else:
            list_frame.pack_forget()
            actions.pack_forget()
        if not state["items"]:
            state["shown"] = ""
            summary.configure(text="Nothing read yet. Press \"Read "
                                   "CanadianShopper's listings\" first.")
            return
        if rows and len(rows) == len(state["items"]):
            #  Nothing is being hidden: saying "2587 of 2587 shown" reads
            #  like a warning about a page that does not exist.
            state["shown"] = "All %d listing%s shown." % (
                len(rows), "" if len(rows) == 1 else "s")
        elif rows:
            state["shown"] = "%d of %d listing%s shown." % (
                len(rows), len(state["items"]),
                "" if len(state["items"]) == 1 else "s")
        elif str(query_var.get() or "").strip():
            state["shown"] = ("No listing matches %r. Try fewer words, or a "
                              "card number." % query_var.get())
        else:
            state["shown"] = "No listing is in that state right now."
        summary.configure(text=state["shown"])
        return rows

    # -------------------------------------------------------------- writing
    def apply_change(item, entry):
        """Send one edit to the plugin, after it has been confirmed."""
        if (not cs_edit.product_id(entry)
                and cs_state.changes_only_state(entry)):
            return apply_record_states([(item, entry)])
        action = TOOL_ACTION(CS_LISTING_UPDATE_ACTION)
        if not action:
            messagebox.showinfo(
                "This plugin cannot edit a listing yet",
                "The installed CanadianShopper plugin can list its catalogue "
                "and set stock, but not change a listing's own details.\n\n"
                "Nothing was changed. Update the plugin to %s or newer and "
                "this panel will make the edit for you."
                % CS_LISTING_UPDATE_VERSION)
            say("marketplace.listing_update is not declared by the installed "
                "plugin (%s)." % CS_LISTING_UPDATE_ACTION, "dim")
            return False
        plan_path = BASE / "cs-listing-update.json"
        out = BASE / "cs-listing-update-result.json"
        try:
            out.unlink()
        except FileNotFoundError:
            pass
        plan_path.write_text(
            json.dumps({"items": [entry]}, indent=1, ensure_ascii=False),
            encoding="utf-8")
        args = ["--set-file", str(plan_path), "--set-out", str(out)]
        if CS_COOKIE_FILE.is_file():
            args += ["--cookie-file", str(CS_COOKIE_FILE)]
        say("Changing one listing on CanadianShopper...", "cmd")
        summary.configure(text="Changing the listing on CanadianShopper...")
        app.run_tool(action, args, "Edit CanadianShopper listing",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=lambda rc: written(rc, item, entry, out))

    def apply_changes(pairs):
        """Send one or many confirmed changes to the plugin in one run.

        One plan file and one run, not a run per listing: the plugin's answer
        then accounts for every listing at once, and a stack of nine cards is
        one upload rather than nine.

        A row with no product id whose change is the state alone does not go
        through the plugin at all: its state is written at the listing's own
        record, which is keyed by the id the reader reports. The record writes
        happen first, one request each and read back, and the plugin's run
        follows for whatever rows it can address.
        """
        by_record = [(item, entry) for item, entry in pairs
                     if not cs_edit.product_id(entry)
                     and cs_state.changes_only_state(entry)
                     and cs_edit.listing_id(item)]
        if by_record:
            rest = [(item, entry) for item, entry in pairs
                    if not any(item is other for other, _entry in by_record)]
            apply_record_states(
                by_record,
                then=(lambda: apply_changes(rest)) if rest else None)
            return True
        action = TOOL_ACTION(CS_LISTING_UPDATE_ACTION)
        if not action:
            messagebox.showinfo(
                "This plugin cannot edit a listing yet",
                "The installed CanadianShopper plugin can list its catalogue "
                "and set stock, but not change a listing's own details.\n\n"
                "Nothing was changed. Update the plugin to %s or newer and "
                "this panel will make the edit for you."
                % CS_LISTING_UPDATE_VERSION)
            say("marketplace.listing_update is not declared by the installed "
                "plugin (%s)." % CS_LISTING_UPDATE_ACTION, "dim")
            return False
        entries = [entry for _item, entry in pairs]
        plan_path = BASE / "cs-listing-update.json"
        out = BASE / "cs-listing-update-result.json"
        try:
            out.unlink()
        except FileNotFoundError:
            pass
        plan_path.write_text(
            json.dumps({"items": entries}, indent=1, ensure_ascii=False),
            encoding="utf-8")
        args = ["--set-file", str(plan_path), "--set-out", str(out)]
        if CS_COOKIE_FILE.is_file():
            args += ["--cookie-file", str(CS_COOKIE_FILE)]
        say("Changing %s on CanadianShopper..."
            % ("one listing" if len(entries) == 1
               else "%d listings" % len(entries)), "cmd")
        summary.configure(text="Changing %s on CanadianShopper..."
                          % ("the listing" if len(entries) == 1
                             else "%d listings" % len(entries)))
        app.run_tool(action, args, "Edit CanadianShopper listing",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=lambda rc: written_many(rc, pairs, out))

    def written_many(rc, pairs, out):
        """Read the plugin's account of a run that changed one or many."""
        entries = [entry for _item, entry in pairs]
        report = cs_edit.report(entries, cs_edit.read_result(out))
        for failure in report["failed"]:
            say("Not changed: %s - %s" % (failure["card"] or "that listing",
                                          failure["why"]), "err")
        if rc != 0 or report["failed"]:
            #  A write that failed is a question about which listing was
            #  addressed, and the answer is only useful if the console says
            #  what the plan actually named the listing by.
            if len(entries) == 1:
                say("The plan named it: %s." % cs_edit.identified_by(entries[0]),
                    "dim")
            if cs_edit.wants_product_id(report):
                say("That list was read before the plugin reported product "
                    "ids, so the rows on screen have none to send. Reading "
                    "CanadianShopper's listings again is what fixes it; "
                    "nothing on the site was changed.", "err")
            reasons = " ".join(str(failure.get("why") or "")
                               for failure in report["failed"]).lower()
            if "404" in reasons or "not found" in reasons:
                say("CanadianShopper's API does not know a listing by that id: "
                    "the plugin's reader and the endpoint it writes to are "
                    "naming the listing differently. Nothing was changed on "
                    "the site - the listing is exactly as it was.", "err")
        if rc != 0:
            say("The change did not finish (exit %s). Nothing was changed."
                % rc, "err")
            summary.configure(text="The change did not finish (exit %s); "
                                   "nothing was changed." % rc)
            return False
        changed = [entry for entry in entries if entry in report["changed"]]
        for item, entry in pairs:
            if entry not in report["changed"]:
                continue
            updated = cs_edit.apply_to_item(item, entry)
            state["items"] = [
                updated if (row is item or (
                    item.get("id") is not None and
                    str(row.get("id")) == str(item.get("id")))) else row
                for row in state["items"]]
        if changed:
            run_search()
            if len(changed) == 1:
                summary.configure(text="CanadianShopper shows the change now; "
                                       "your website was not touched.")
                say("%s: the listing was changed on CanadianShopper (your "
                    "website was not touched)."
                    % (changed[0].get("title") or "That listing"), "ok")
            else:
                summary.configure(
                    text="CanadianShopper shows the change for %d listings "
                         "now; your website was not touched." % len(changed))
                say("%d listings were changed on CanadianShopper (your website "
                    "was not touched)." % len(changed), "ok")
            return True
        if report["unknown"]:
            say("The plugin did not report on %d of the %d listings sent, so "
                "this panel cannot say they were changed; read the listings "
                "again to see where they stand."
                % (len(report["unknown"]), len(entries)), "err")
            summary.configure(text="The plugin did not confirm the change.")
        elif not report["failed"]:
            say("The plugin finished but reported no change.", "err")
            summary.configure(text="The plugin reported no change.")
        return False

    def written(rc, item, entry, out):
        report = cs_edit.report([entry], cs_edit.read_result(out))
        for failure in report["failed"]:
            say("Not changed: %s - %s" % (failure["card"] or "that listing",
                                          failure["why"]), "err")
        if rc != 0 or report["failed"]:
            #  A write that failed is a question about which listing was
            #  addressed, and the answer is only useful if the console says
            #  what the plan actually named the listing by.
            say("The plan named it: %s." % cs_edit.identified_by(entry), "dim")
            reasons = " ".join(str(failure.get("why") or "")
                               for failure in report["failed"]).lower()
            if cs_edit.wants_product_id(report):
                #  Not a broken listing: an old list. The plugin only knows
                #  which product to patch if the read that produced this row
                #  reported one, and a list read before it did has no product
                #  id to give - so the fix is a fresh read, not another edit.
                say("That list was read before the plugin reported product "
                    "ids, so the row on screen has none to send. Reading "
                    "CanadianShopper's listings again is what fixes it; "
                    "nothing on the site was changed.", "err")
                if messagebox.askyesno(
                        "Read the listings again?",
                        "The list on screen was read before the plugin "
                        "started reporting product ids, so it has none to "
                        "edit with.\n\nNothing on CanadianShopper was "
                        "changed.\n\nRead the listings again now, and make "
                        "the same change to %s once they are in?"
                        % (str(item.get("name") or "that listing")),
                        parent=box.winfo_toplevel()):
                    read_listings(lambda items: retry_after_read(entry, item,
                                                                 items))
                    return False
            if "404" in reasons or "not found" in reasons:
                say("CanadianShopper's API does not know a listing by that id: "
                    "the plugin's reader and the endpoint it writes to are "
                    "naming the listing differently. Nothing was changed on "
                    "the site - the listing is exactly as it was.", "err")
        if rc != 0:
            say("The edit did not finish (exit %s). Nothing was changed." % rc,
                "err")
            summary.configure(text="The edit did not finish (exit %s); "
                                   "nothing was changed." % rc)
            return False
        if report["changed"]:
            #  The row the person was looking at becomes the listing as it now
            #  stands - matched by identity, then by id, so a re-read is not
            #  needed to see the change they just made.
            updated = cs_edit.apply_to_item(item, entry)
            state["items"] = [
                updated if (row is item or (
                    item.get("id") is not None and
                    str(row.get("id")) == str(item.get("id")))) else row
                for row in state["items"]]
            run_search()
            summary.configure(text="CanadianShopper shows the change now; "
                                   "your website was not touched.")
            say("%s: the listing was changed on CanadianShopper (your website "
                "was not touched)." % (entry.get("title") or "That listing"),
                "ok")
            return True
        if report["unknown"]:
            say("The plugin did not report on that listing, so this panel "
                "cannot say it was changed; read the listings again to see "
                "where it stands.", "err")
            summary.configure(text="The plugin did not confirm the change.")
        elif not report["failed"]:
            say("The plugin finished but reported no change.", "err")
            summary.configure(text="The plugin reported no change.")
        return False

    def apply_record_states(pairs, then=None):
        """Change each listing's state at the listing's own record.

        The road for a shop whose read names no product id: the plugin's
        ``marketplace.listing_update`` patches ``/api/products/<product_id>/``
        and refuses without one, while the record at
        ``/api/data/product/<listing-id>`` is keyed by the id the listing is
        read under and carries its state. One request per listing, read back,
        and each answer reported in its own words - a site that accepts the
        write and keeps the old state is said to have done exactly that.
        """
        pairs = [(item, entry) for item, entry in pairs
                 if cs_edit.listing_id(item)]
        if not pairs:
            if then:
                then()
            return False
        cookie = load_cookie_text() or ""
        one = len(pairs) == 1
        say("Changing the state at %s own record on CanadianShopper, then "
            "reading it back..."
            % ("that listing's" if one else "each listing's"), "cmd")
        summary.configure(text="Changing the state at the listing's own "
                               "record...")

        def work():
            answers = []
            for item, entry in pairs:
                listing_id = cs_edit.listing_id(item)
                answers.append((item, entry, cs_state.change(
                    cs_record.url_for(listing_id, CS_HOME), cookie,
                    entry.get("status"), expect=item.get("status"),
                    listing_id=listing_id, listing=item)))
            return answers

        def done(answers, error):
            if error is not None:
                say("The state could not be changed: %s. Nothing was changed."
                    % error, "err")
                summary.configure(text="The state could not be changed: %s"
                                       % error)
                if then:
                    then()
                return
            moved = 0
            for item, _entry, result in answers:
                say(cs_state.sentence(result, item.get("name") or ""),
                    "ok" if cs_state.changed(result) else "err")
                if not cs_state.changed(result):
                    continue
                moved += 1
                updated = cs_edit.apply_to_item(item, {"status": result["to"]})
                state["items"] = [
                    updated if (row is item or (
                        item.get("id") is not None and
                        str(row.get("id")) == str(item.get("id")))) else row
                    for row in state["items"]]
            if moved:
                run_search()
                summary.configure(
                    text=("CanadianShopper shows it as %s now; your website "
                          "was not touched."
                          % cs_state.label_for(answers[0][1].get("status")))
                    if moved == 1 else
                    ("CanadianShopper shows %d listings changed; your website "
                     "was not touched." % moved))
            else:
                summary.configure(text="The state was not changed.")
            if then:
                then()

        in_background(app, work, done)
        return True

    def addressable(item, entry):
        """Whether this row can be written at all - asked before confirming.

        A row with no product id is not sent: the plugin will not guess which
        product a listing id belongs to, and a write that can only fail is a
        worse answer than a question. The question is worth asking, though,
        because an old list and a listing the vendor gives no product id for
        look identical until the catalogue is read again.
        """
        if cs_edit.product_id(entry) or item.get("id") is None:
            return True
        if cs_state.changes_only_state(entry) and cs_edit.listing_id(item):
            #  A state change is written at the listing's own record, which is
            #  keyed by the id the reader reports - so the plugin's refusal is
            #  not in its way, and sending the person to the dashboard for it
            #  was the answer this replaced.
            return True
        named = str(item.get("name") or "That listing")
        if unjudgeable():
            #  The list was asked to come back without product ids, or nothing
            #  says which read wrote it. This is not a reader to report and not
            #  a shop to give up on - the read this panel makes fills the ids
            #  in, so that is what is offered, and the change the person
            #  already asked for follows it.
            said = cs_edit.product_id_gap(
                state["items"], plugin=plugin_version(),
                needed=CS_PRODUCT_ID_VERSION, works=False,
                skipped=state.get("skipped"),
                writable=open_field_labels())
            say("%s: a title, stock count or state cannot be sent through the "
                "plugin from this list: %s Nothing was sent."
                % (named, said), "warn")
            summary.configure(text="This list has no product ids because of "
                                   "the read that wrote it; reading the "
                                   "listings here gets a list an edit can "
                                   "use.")
            read_for_change([item],
                            lambda: retry_after_read(entry, item,
                                                     state["items"]),
                            "changed")
            return False
        if cs_edit.nothing_editable(state["items"]):
            #  Not one listing's problem: nothing in the whole read carries a
            #  usable product id, so another 2,541-listing read would return
            #  the same nothing. Do not offer it - offer the thing that does
            #  work, and name the plugin version that fixes it.
            said = cs_edit.product_id_gap(
                state["items"], plugin=plugin_version(),
                needed=CS_PRODUCT_ID_VERSION, works=False,
                reader_text=state.get("output") or last_tool_output(app),
                stages=state.get("stages") or [],
                writable=open_field_labels())
            say("%s: a title, stock count or state cannot be sent through the "
                "plugin for it: %s Nothing was sent." % (named, said), "err")
            summary.configure(text="No listing in this read has a product "
                                   "id, so nothing can be sent.")
            open_fields = cs_record.writable_fields(cs_proof.load_proofs(BASE))
            if open_fields:
                #  These fields do not need the product id, and leaving this
                #  question as "open the dashboard" is how a row that can be
                #  written sends its owner to another website instead.
                only_price = open_fields == ("priceCad",)
                words = cs_edit.field_words(
                    [cs_record.field_label(field) for field in open_fields])
                if messagebox.askyesno(
                        "Set the price here instead?" if only_price else
                        "Edit the record's fields here instead?",
                        "%s\n\nNo listing in this read carried a usable "
                        "product id, so a title, stock count or state cannot "
                        "be sent through the plugin - reading them again would "
                        "return the same list.\n\n%s %s written to the "
                        "listing's own record, which a proof settled, and read "
                        "back afterwards. No product id is involved, and your "
                        "website is not touched.\n\nNothing was changed. "
                        "%s now?" % (named, words[:1].upper() + words[1:],
                                     "is" if only_price else "are",
                                     "Set the price" if only_price else
                                     "Edit the fields"),
                        parent=box.winfo_toplevel()):
                    if only_price:
                        set_the_price()
                    else:
                        edit_fields()
                return False
            if messagebox.askyesno(
                    "That listing has to be changed on the site",
                    "%s\n\nNo listing in this read carried a usable product "
                    "id, so this app has nothing safe to address - and "
                    "reading them again would return the same list. Plugin "
                    "1.0.34 or newer reports each listing's real product id, "
                    "and 0 is not one (marketplace.listing_update patches "
                    "/api/products/<product_id>/).\n\nNothing was changed. "
                    "Open the listing on CanadianShopper so it can be edited "
                    "there?" % named,
                    parent=box.winfo_toplevel()):
                open_page(item)
            return False
        say("That row has no product id in the list on screen, so nothing "
            "was sent. Reading CanadianShopper's listings is what tells an "
            "old list from a listing without one.", "dim")
        if messagebox.askyesno(
                "Read the listings again?",
                "%s has no product id in the list this panel is showing.\n\n"
                "If the list is old, reading it again gives the row a "
                "product id and the change can be made straight away; if the "
                "site reports none, the listing has to be edited in the "
                "vendor dashboard.\n\nRead the listings again now?"
                % named, parent=box.winfo_toplevel()):
            read_listings(lambda items: retry_after_read(entry, item, items))
        else:
            summary.configure(text="That row has no product id, so nothing "
                                   "was sent.")
        return False

    def retry_after_read(entry, item, items):
        """The same change, planned again from what the site says now.

        The person already confirmed this change; what they did not have was a
        row the plugin could address. The new plan is built from the freshly
        read row - matched by the id that was edited - and confirmed again,
        because a price read minutes ago is not a promise either.
        """
        fresh = None
        wanted = str(item.get("id") or "")
        for candidate in items or []:
            if wanted and str(candidate.get("id")) == wanted:
                fresh = candidate
                break
        if fresh is None:
            for candidate in items or []:
                if stock_compare.same_words(candidate.get("name"),
                                            item.get("name")):
                    fresh = candidate
                    break
        if fresh is None:
            say("That listing is not in the list any more, so the change was "
                "not made. Nothing on CanadianShopper was changed.", "err")
            summary.configure(text="That listing is not in the list any more.")
            return
        replanned = cs_edit.replan(entry, fresh)
        if replanned is None:
            messagebox.showinfo(
                "Nothing changed",
                "CanadianShopper already shows that listing exactly as the "
                "change would leave it, so there is nothing to send.",
                parent=box.winfo_toplevel())
            return
        if not cs_edit.product_id(replanned):
            #  The list is current now and still has no product id for this
            #  listing, so no amount of re-reading will make it editable. Say
            #  which listing, and where the change can be made instead.
            say("%s has no product id in the list CanadianShopper returned, "
                "so this app cannot address it. Nothing was changed - that "
                "listing has to be edited in the vendor dashboard."
                % (fresh.get("name") or "That listing"), "err")
            summary.configure(text="That listing has no product id, so it "
                                   "cannot be edited from here.")
            messagebox.showinfo(
                "That listing has no product id",
                "%s\n\nThe list the plugin returned carries no product id "
                "for it, so there is nothing this app can safely address - "
                "guessing one could change a different listing.\n\nNothing "
                "was changed. Edit it in the CanadianShopper vendor "
                "dashboard." % (fresh.get("name") or "That listing"),
                parent=box.winfo_toplevel())
            return
        lines = cs_edit.describe(replanned, fresh)
        if not ask_yes(
                "Change this listing?",
                "%s\n\n%s\n\nOn CanadianShopper only: your website, its "
                "prices and its stock are not touched. Write it now?" %
                (fresh.get("name") or "That listing", "\n".join(lines))):
            say("The edit was not confirmed; nothing was written.", "dim")
            return
        apply_change(fresh, replanned)

    # --------------------------------------------------------------- actions
    def ask_yes(title, question):
        return bool(messagebox.askyesno(title, question,
                                        parent=box.winfo_toplevel()))

    def ask_edit(item):
        """The edit form: every field the plugin can change, filled in.

        Asking for the title, then the price, then the count, then the state is
        four dialogs to close before anything happens, and a field that is not
        shown is a field nobody knows can be changed. One form shows all four
        as they are now, so correcting a price and archiving the same listing
        is one visit - and only what was touched is sent.
        """
        first = cs_edit.edit_values(item)
        top = tk.Toplevel(app)
        top.title("Edit %s" % (first["title"] or "the listing"))
        top.transient(app)
        top.geometry("620x250")
        top.grab_set()
        body = ttk.Frame(top)
        body.pack(fill="both", expand=True, padx=10, pady=(10, 2))
        title_var = tk.StringVar(master=body, value=first["title"])
        price_var = tk.StringVar(master=body, value=first["price"])
        count_var = tk.StringVar(master=body, value=first["count"])
        state_var = tk.StringVar(master=body, value=first["state"])
        fields = (("Title", title_var, 56),
                  ("Price", price_var, 14),
                  ("Quantity in stock", count_var, 14))
        for row, (caption, variable, width) in enumerate(fields):
            ttk.Label(body, text=caption + ":").grid(
                row=row, column=0, sticky="w", pady=2)
            ttk.Entry(body, textvariable=variable, width=width).grid(
                row=row, column=1, sticky="w", padx=(6, 0), pady=2)
        ttk.Label(body, text="State:").grid(row=len(fields), column=0,
                                            sticky="w", pady=2)
        ttk.Combobox(body, textvariable=state_var, state="readonly", width=20,
                     values=cs_edit.edit_state_words(item)).grid(
                         row=len(fields), column=1, sticky="w", padx=(6, 0),
                         pady=2)
        ttk.Label(body, text="Only the fields you change are sent; the rest "
                             "stay exactly as CanadianShopper holds them, and "
                             "your website is never touched.",
                  style="Dim.TLabel", wraplength=580,
                  justify="left").grid(row=len(fields) + 1, column=0,
                                       columnspan=2, sticky="w", pady=(8, 0))
        result = {"done": False}

        def save():
            title = str(title_var.get() or "").strip()
            price = str(price_var.get() or "").strip()
            count = str(count_var.get() or "").strip()
            if not title:
                messagebox.showwarning(
                    "A listing needs a title",
                    "The title cannot be empty - clear it and the listing has "
                    "nothing to be found by. Nothing was changed.",
                    parent=top)
                return
            price_value = None
            if price:
                price_value = cs_edit.price_number({"price": price})
                if price_value is None:
                    messagebox.showwarning(
                        "Not a price",
                        "%r is not a price. Type the number only, such as "
                        "8.50 - nothing was changed." % price, parent=top)
                    return
            count_value = None
            if count:
                try:
                    count_value = int(count)
                except ValueError:
                    messagebox.showwarning(
                        "Not a count",
                        "%r is not a whole number of cards - nothing was "
                        "changed." % count, parent=top)
                    return
                if count_value < 0:
                    messagebox.showwarning(
                        "Not a count",
                        "A stock count cannot be negative - nothing was "
                        "changed.", parent=top)
                    return
            result.update({"done": True, "title": title, "price": price_value,
                           "inventory": count_value,
                           "status": cs_edit.edit_status(item,
                                                         str(state_var.get()))})
            top.destroy()

        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=10, pady=6)
        save_btn = ttk.Button(buttons, text="Save the change", command=save)
        save_btn.pack(side="right")
        add_tooltip(save_btn, "Send the fields that changed to CanadianShopper, "
                              "after showing exactly what will change; the "
                              "listing is not deleted and your website is not "
                              "touched")
        ttk.Button(buttons, text="Cancel", command=top.destroy).pack(
            side="right", padx=8)
        top.protocol("WM_DELETE_WINDOW", top.destroy)
        attach_tooltips(top)
        app.wait_window(top)
        return result if result["done"] else None

    def plugin_ready(what):
        """Say why a button that talks to the shop cannot run, or say yes."""
        if cs_plugin_installed(app):
            return True
        messagebox.showinfo("The CanadianShopper plugin is not installed",
                            cs_plugin_note(what),
                            parent=box.winfo_toplevel())
        say("%s needs the CanadianShopper plugin, which is not installed; "
            "nothing was sent." % what, "err")
        return False

    def choose_proof_photo(candidates, current):
        """Which photo the proof writes - chosen, not guessed.

        The squared photos on CanadianShopper were uploaded by the plugin, so
        the safest picture to prove the field with is one of those: the staging
        step's own upload for this card, or a photo this listing already shows.
        They are offered as a list, because picking a card's photo out of a
        paste box is exactly where the wrong card lands on a listing - and the
        address can still be pasted for anything the list does not know.

        Returns the address, ``""`` when the paste box was left empty, and
        ``None`` when the question was closed.
        """
        parent = box.winfo_toplevel()
        if not candidates:
            answer = simpledialog.askstring(
                "The staged photo URL",
                "The address of the staged photo of this card - the one the "
                "image staging step prepared. It replaces the listing's main "
                "photo for the seconds the proof runs and is then put back, so "
                "it has to show the same card.\n\nNothing staged was found "
                "in the batch folder for this card, and the list carries no "
                "photo it could offer: run the image staging step, or paste "
                "the address here.",
                initialvalue="", parent=parent)
            return None if answer is None else str(answer).strip()
        top = tk.Toplevel(parent)
        top.title("Which photo?")
        top.transient(parent)
        top.geometry("820x520")
        top.grab_set()
        body = ttk.Frame(top)
        body.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        ttk.Label(body, text="The listing shows this photo now:",
                  font=("", 9, "bold")).pack(anchor="w")
        ttk.Label(body, text=current or "(the list carries no photo for it)",
                  wraplength=740, justify="left").pack(anchor="w", pady=(0, 8))
        ttk.Label(body, text="A proof writes one of these, reads the record "
                  "back, and puts the old photo back. Each one is a picture of "
                  "this card, already on CanadianShopper:", wraplength=740,
                  justify="left").pack(anchor="w", pady=(0, 6))
        #  A list rather than a column of radio buttons: a batch can hold
        #  hundreds of staged photos, and the one that is this card has to be
        #  findable in it - each row says what the photo was staged for.
        picker_frame = ttk.Frame(body)
        picker_frame.pack(fill="both", expand=True)
        picker = tk.Listbox(picker_frame, height=12, exportselection=False)
        picker_scroll = ttk.Scrollbar(picker_frame, orient="vertical",
                                      command=picker.yview)
        picker.configure(yscrollcommand=picker_scroll.set)
        picker.pack(side="left", fill="both", expand=True)
        picker_scroll.pack(side="right", fill="y")
        for candidate in candidates:
            picker.insert("end", "%s  -  %s" % (candidate["source"],
                                                candidate["url"]))
        if candidates:
            picker.selection_set(0)
            picker.see(0)
        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=10, pady=(4, 10))
        chosen = {"url": None}

        def use_this():
            picked = picker.curselection()
            if not picked:
                messagebox.showinfo("Which photo?",
                                    "Click the photo to write, then press "
                                    "\"Use this photo\".", parent=top)
                return
            chosen["url"] = candidates[picked[0]]["url"]
            top.destroy()

        def paste_one():
            top.destroy()
            chosen["url"] = str(simpledialog.askstring(
                "The staged photo URL",
                "The address of a photo of this card - the staging step's own "
                "upload, or one CanadianShopper already hosts. It replaces the "
                "listing's main photo for the seconds the proof runs and is "
                "then put back, so it has to show the same card.",
                initialvalue="", parent=parent) or "").strip()

        ttk.Button(buttons, text="Use this photo",
                   command=use_this).pack(side="right")
        ttk.Button(buttons, text="Paste an address...",
                   command=paste_one).pack(side="right", padx=8)
        ttk.Button(buttons, text="Cancel", command=top.destroy).pack(
            side="right", padx=8)
        top.protocol("WM_DELETE_WINDOW", top.destroy)
        attach_tooltips(top)
        app.wait_window(top)
        return chosen["url"]

    def open_field_labels():
        """Every field a saved proof settled, by the name the form uses.

        Read from the proofs each time rather than remembered: a field proven
        while the window is open is writable on the next click, and the
        sentences that say what can be written are built from this list.
        """
        return [cs_record.field_label(field) for field in
                cs_record.writable_fields(cs_proof.load_proofs(BASE))]

    def edit_selected():
        item = selected()
        if item is None:
            return
        window = box.winfo_toplevel()
        #  The edit form writes through the plugin, which sends a product id.
        #  A row with none cannot use it - and opening the form anyway is what
        #  ends in "closed without saving". A proven field is written to the
        #  row's own record, so that is the road offered - and the sentence
        #  names every field a proof has settled, not the price alone.
        open_fields = cs_record.writable_fields(cs_proof.load_proofs(BASE))
        if not cs_edit.product_id(item) and open_fields:
            only_price = open_fields == ("priceCad",)
            words = cs_edit.field_words(
                [cs_record.field_label(field) for field in open_fields])
            named = item.get("name") or "That listing"
            say("%s has no product id, so the plugin's edit form cannot send "
                "anything for it - but %s %s written to the listing's own "
                "record." % (named, words, "is" if only_price else "are"),
                "dim")
            body = ("%s\n\nThe plugin's edit form needs a product id, and the "
                    "list has none for this listing - so a title, stock count "
                    "or state cannot be sent through it.\n\n%s %s written to "
                    "the listing's own record (proven on this shop), read back "
                    "afterwards, and your website is not touched.\n\n%s now?"
                    % (named, words[:1].upper() + words[1:],
                       "is" if only_price else "are",
                       "Set the price" if only_price else "Edit the fields"))
            if messagebox.askyesno(
                    "Set the price instead?" if only_price else
                    "Edit the record's fields instead?", body,
                    parent=box.winfo_toplevel()):
                if only_price:
                    set_the_price()
                else:
                    edit_fields()
            else:
                say("Nothing was written. \"%s\" is the button that reaches "
                    "this row." % ("Set the selected listing's price..."
                                   if only_price else
                                   "Edit the record's fields..."), "dim")
            return
        answers = ask_edit(item)
        if answers is None:
            say("The edit was closed without saving; nothing was written.",
                "dim")
            return
        entry = cs_edit.plan(item, title=answers["title"],
                             price=answers["price"],
                             inventory=answers["inventory"],
                             status=answers["status"])
        if entry is None:
            messagebox.showinfo(
                "Nothing changed",
                "Every field is exactly as it already is, so nothing would be "
                "sent.", parent=window)
            return
        if not addressable(item, entry):
            return
        lines = cs_edit.describe(entry, item)
        if not ask_yes(
                "Change this listing?",
                "%s\n\n%s\n\nOn CanadianShopper only: your website, its "
                "prices and its stock are not touched. Write it now?" %
                (item.get("name") or "That listing", "\n".join(lines))):
            say("The edit was not confirmed; nothing was written.", "dim")
            return
        apply_change(item, entry)

    def delete_selected():
        """Delete the clicked listings from the shop, at their own records.

        Deleting is the one thing here that cannot be undone from this app, so
        the word DELETE is typed beside the listings it will delete, and every
        record is read first (its own id has to be the listing clicked), then
        deleted, then read again - a site that only bins a listing is reported
        as that. A row with no listing id sends nothing.
        """
        rows = chosen_rows()
        if not rows:
            selected()                    # the question a person expects
            return
        items = [{"id": cs_edit.listing_id(item),
                  "name": item.get("name") or "",
                  "state": stock_compare.status_words(
                      {"status": item.get("status") or ""}),
                  "qty": item.get("inventory", item.get("qty"))}
                 for item in rows if cs_edit.listing_id(item)]
        if not items:
            messagebox.showinfo(
                "Nothing to delete",
                "None of the clicked listings names its own record, so there "
                "is nothing here to delete. Read the listings again first.",
                parent=box.winfo_toplevel())
            say("Nothing was deleted: no clicked row carries a listing id.",
                "dim")
            return
        if len(items) < len(rows):
            say("%d of the clicked listings name no record id, so %s left "
                "alone." % (len(rows) - len(items),
                            "it was" if len(items) == 1 else "%s were"
                            % (len(rows) - len(items))), "dim")

        def then(gone):
            if not gone:
                return
            wanted = {str(item.get("id")) for item, _result in gone}
            state["items"] = [item for item in state["items"]
                              if str(cs_edit.listing_id(item)) not in wanted]
            run_search()
            say("%d listing%s deleted from CanadianShopper. Reading the "
                "listings again is what confirms it."
                % (len(wanted), "" if len(wanted) == 1 else "s"), "ok")

        delete_listings(app, box.winfo_toplevel(), items, say=say,
                        summary=summary, then=then)

    def set_state(kind):
        """Put one listing, or every clicked one, on sale or away.

        The list is multi-select, so a stack of cards coming back out of
        storage - or going into it - is one confirmed go instead of one dialog
        per card. Every listing is named in the confirmation before anything
        is sent, one plan carries all of them and the plugin makes one run, and
        a row that cannot be addressed stops the whole change rather than
        half-doing it.
        """
        rows = chosen_rows()
        if not rows:
            selected()                    # the question a person expects
            return
        #  A state change needs no product id at all: a listing's own record
        #  carries its state and is keyed by the id the reader reports, so a
        #  shop whose records name no product can still have its cards put back
        #  on sale. The read the other edits need is not asked for here.
        pairs, already = [], []
        for item in rows:
            entry = cs_edit.plan(item, status=kind)
            if entry is None:
                already.append(item)
                continue
            if not addressable(item, entry):
                return
            pairs.append((item, entry))
        if not pairs:
            messagebox.showinfo(
                "Nothing to change",
                "%s already %s." % (
                    "That listing is" if len(rows) == 1
                    else "Every one of those %d listings is" % len(rows),
                    "on sale" if kind == "active" else "archived"),
                parent=box.winfo_toplevel())
            return
        names = [str(item.get("name") or "that listing")
                 for item, _entry in pairs]
        listed = "\n".join("  %d. %s" % (number, name)
                           for number, name in enumerate(names, 1))
        if already:
            more = len(already) > 1
            listed += ("\n\n%d other listing%s clicked %s already %s, so %s "
                       "not sent." % (
                           len(already), "s" if more else "",
                           "are" if more else "is",
                           "on sale" if kind == "active" else "archived",
                           "they are" if more else "it is"))
        by_record = [item for item, entry in pairs
                     if not cs_edit.product_id(entry)
                     and cs_state.changes_only_state(entry)]
        if by_record:
            more = len(by_record) > 1
            listed += ("\n\n%s no product id, so %s state is changed at the "
                       "listing's own record - the address its stock and price "
                       "are written to - and read back afterwards."
                       % ("%d of these listings have" % len(by_record) if more
                          else "This listing has",
                          "their" if more else "its"))
        one = len(pairs) == 1
        heading = names[0] if one else "%d listings" % len(names)
        if kind == "active":
            question = (
                "Put %s on sale on CanadianShopper?\n\n%s\n\n"
                "The state changes; %s exactly as they are, and your website "
                "is not touched."
                % (heading, listed,
                   "its title, price and stock stay" if one
                   else "their titles, prices and stock stay"))
            title = ("Put this listing on sale?" if one
                     else "Put %d listings on sale?" % len(pairs))
        else:
            question = (
                "Archive %s on CanadianShopper?\n\n%s\n\n"
                "%s put away, not deleted - %s be put back on sale later. Your "
                "website is not touched."
                % (heading, listed,
                   "The listing is" if one else "The listings are",
                   "it can" if one else "they can"))
            title = ("Archive this listing?" if one
                     else "Archive %d listings?" % len(pairs))
        if not ask_yes(title, question):
            say("The change was not confirmed; nothing was written.", "dim")
            return
        apply_changes(pairs)

    def open_page(item):
        """Open a listing's own page, or the store with what to search for."""
        url = cs_edit.link(item, CS_HOME)
        if url:
            app.open_webpages([url])
            return
        #  The plugin did not say where the listing lives. A dialog saying "no
        #  link" is a dead end; the seller's own store is where the card can be
        #  found, so that opens and what to search for goes on the clipboard.
        store = str(app.settings.get("canadianshopper_store_url") or "").strip()
        app.open_webpages([store or CS_HOME])
        wanted = "%s  (listing %s)" % (str(item.get("name") or "").strip(),
                                       item.get("id") or "?")
        to_clipboard(app, wanted)
        say("That listing's own address was not in the list the plugin sent, "
            "so %s was opened instead - %s is on the clipboard to search "
            "for. A plugin that reports each listing's url opens it directly."
            % (store or "canadianshopper.ca", wanted), "dim")
        summary.configure(text="No address for that listing in the "
                               "plugin's list; the store was opened instead.")

    def open_listing():
        item = selected()
        if item is None:
            return
        open_page(item)

    # ---------------------------------------------------------------- layout
    search_row = ttk.Frame(box)
    search_row.pack(anchor="w")
    ttk.Label(search_row, text="Find a listing by card name:").pack(side="left",
                                                                   padx=(0, 6))
    query_var = tk.StringVar(master=search_row, value="")
    query_entry = ttk.Entry(search_row, textvariable=query_var, width=42)
    query_entry.pack(side="left")
    query_entry.bind("<Return>", run_search)
    search_btn = ttk.Button(search_row, text="Search", command=run_search)
    search_btn.pack(side="left", padx=(6, 0))
    add_tooltip(search_btn, "Search CanadianShopper's listings for the words "
                            "typed - a card name, a card number or a SKU; "
                            "nothing is compared and nothing is written")

    filter_row = ttk.Frame(box)
    filter_row.pack(anchor="w", pady=(3, 0))
    ttk.Label(filter_row, text="Show:").pack(side="left", padx=(0, 6))
    state_var = tk.StringVar(master=filter_row, value=cs_edit.state_label("any"))
    state_box = ttk.Combobox(filter_row, textvariable=state_var,
                             state="readonly", width=24,
                             values=cs_edit.state_labels())
    state_box.pack(side="left")
    state_box.bind("<<ComboboxSelected>>", run_search)
    read_btn = ttk.Button(filter_row, text="Read CanadianShopper's listings",
                          command=read_listings)
    read_btn.pack(side="left", padx=(10, 0))
    add_tooltip(read_btn,
                "Read every listing on CanadianShopper, with its state and "
                "stock, so it can be searched here; nothing is changed")

    def save_diagnosis():
        """Write the three things a plugin author asks for, in one file.

        A read with no product ids came back from a reader its author could
        not fault, and the next question was *the console output, whether the
        ids phase appeared, and one row with its detail response*. The app has
        all three - the run's own output, the stages it reported, one row - and
        can read the one detail response the reader's lookup would have read.
        Everything written is sanitised, so the file can be pasted into a
        conversation without handing over a session.
        """
        if not plugin_ready("Reading a listing for a diagnosis"):
            return
        if not state["items"]:
            messagebox.showinfo(
                "Nothing read yet",
                "Read CanadianShopper's listings first: the diagnosis is made "
                "from that read's own output.",
                parent=box.winfo_toplevel())
            return
        item = selected_raw() or state["items"][0]
        if not isinstance(item, dict):
            item = {"value": item}
        listing_id = cs_edit.listing_id(item)
        plugin = plugin_version()
        #  Which read this file is about decides where its evidence comes from.
        #  A list read in this window has its run to hand; the list on disk was
        #  read by a window that may be gone, and what it printed was kept
        #  beside it - while whatever the runner holds now may belong to a
        #  different tool entirely.
        meta = read_meta()
        if state.get("read") == "live":
            output = str(state.get("output") or "")
            stages = list(state.get("stages") or [])
            command = str(state.get("command") or "")
            at = str(meta.get("at") or "").strip().replace("T", " ")
            source = ("the read this window made%s" % (" at %s" % at if at
                                                       else ""))
        else:
            output = str(meta.get("output") or "")
            stages = list(meta.get("stages") or [])
            command = str(meta.get("command") or "")
            at = str(meta.get("at") or "").strip().replace("T", " ")
            source = ("the last read on disk%s%s" %
                      (" at %s" % at if at else "",
                       ", by plugin %s" % meta["plugin"]
                       if meta.get("plugin") else ""))
            if not output:
                source += (", and this app did not keep that run's console "
                           "output, phases or command - reading the listings "
                           "again with this panel open writes all three into "
                           "the next diagnosis")
        command = command or command_from_log("CanadianShopper listings")
        editable, total = cs_edit.product_id_counts(state["items"])
        cookie = load_cookie_text() or ""
        url = cs_edit.detail_url(listing_id, CS_HOME)
        say("Reading one listing's detail to go with the diagnosis...", "dim")

        def work():
            #  Two read-only requests: the record itself, and one OPTIONS
            #  question that asks the vendor's own route which methods it
            #  accepts. The second is what settles whether that record can be
            #  written at all - and it is answered without writing anything.
            status, content_type, body = cs_edit.fetch_detail(url, cookie)
            return {"url": url, "status": status,
                    "content_type": content_type, "body": body,
                    "probe": cs_edit.fetch_options(url, cookie)}

        def done(detail, error):
            if error is not None:
                detail = {"url": url, "status": 0, "content_type": "",
                          "body": "the request failed: %s" % error}
            text = cs_edit.diagnosis_text(
                row=item, output=output, stages=stages, plugin=plugin,
                command=command, detail=detail or {}, total=total,
                editable=editable, app_version=VERSION, source=source,
                probe=(detail or {}).get("probe"))
            path = cs_edit.diagnosis_path(BASE)
            try:
                path.write_text(text, encoding="utf-8")
            except OSError as exc:
                say("Could not write the diagnosis: %s" % exc, "err")
                return
            say("Diagnosis written: %s (no cookie, token or password is in "
                "it)." % path, "ok")
            probe = (detail or {}).get("probe") or {}
            if probe.get("allow"):
                #  The answer to "can this record be written at all" is worth
                #  saying out loud, not only filing.
                say("Asked read-only, the vendor's own route for that listing "
                    "accepts: %s." % ", ".join(probe["allow"]), "dim")
            if not open_path(path):
                messagebox.showinfo(
                    "Diagnosis written",
                    "Saved to:\n%s\n\nAttach it to the plugin report."
                    % path, parent=box.winfo_toplevel())

        in_background(app, work, done)

    def set_the_price():
        """Set one listing's price on its own record - the proven field.

        This is the short road the proof opened: the listing's own id, one
        field, nothing about a product. It is offered beside the edit form
        because it is the one that works on a listing the vendor gives no
        product id for. Every rule lives in cs_record: a field no proof settled
        is not sent, the record must name the id that was asked for, and the
        price is read back after the write.
        """
        if not plugin_ready("Setting a price"):
            return
        if not state["items"]:
            messagebox.showinfo(
                "Nothing read yet",
                "Read CanadianShopper's listings first: a price is written to "
                "one listing's own record, so it needs a listing.",
                parent=box.winfo_toplevel())
            return
        item = selected()
        if item is None:
            return
        proofs = cs_proof.load_proofs(BASE)
        if not cs_proof.settled("priceCad", proofs):
            messagebox.showinfo(
                "The price has not been proven writable yet",
                "Nothing was sent. This panel writes a price only after a "
                "proof shows the site keeps it and gives the old one back.\n\n"
                "Run \"Prove a field can be written\" with Price chosen - it "
                "writes one cent more, reads it back, and puts it back - and "
                "then this button will set prices.",
                parent=box.winfo_toplevel())
            say("No price was written: priceCad has no saved proof on this "
                "machine. Run the Price proof first.", "err")
            return
        current = cs_edit.price_text(item)
        wanted = simpledialog.askstring(
            "Set the price on CanadianShopper",
            "%s\n\nNew price in CAD (numbers only, such as 8.50):"
            % (item.get("name") or "That listing"),
            initialvalue=current, parent=box.winfo_toplevel())
        if wanted is None:
            say("The price was not entered; nothing was written.", "dim")
            return
        entry = cs_record.plan(item, str(wanted).strip(), proofs)
        if entry.get("why"):
            messagebox.showinfo("Not written", entry["why"],
                                parent=box.winfo_toplevel())
            say("No price was written: %s" % entry["why"], "err")
            return
        if entry.get("old") and entry.get("old") == entry.get("price"):
            messagebox.showinfo(
                "Nothing to change",
                "%s already shows %s." % (entry["card"] or "That listing",
                                          entry["price"]),
                parent=box.winfo_toplevel())
            return
        question = ("%s\n\nThis writes one field - the price - to the "
                    "listing's own record on CanadianShopper, then reads it "
                    "back.\n\nYour website, its prices and its stock are not "
                    "touched, and no product id is involved: the record's own "
                    "id is the address.\n\n%s\n\nWrite it now?"
                    % (cs_record.describe(entry),
                       cs_record.note_for("priceCad", proofs)))
        if not ask_yes("Set this listing's price?", question):
            say("The price was not confirmed; nothing was written.", "dim")
            return
        url = cs_record.url_for(entry["id"], CS_HOME)
        cookie = load_cookie_text() or ""
        say("Setting %s to %s on CanadianShopper..."
            % (entry["card"] or "that listing", entry["price"]), "cmd")
        summary.configure(text="Setting the price on CanadianShopper...")

        def work():
            return cs_record.write(url, cookie, entry["price"],
                                   expect_id=entry["id"],
                                   expect_old=entry.get("old"),
                                   listing=item, proofs=proofs)

        def done(result, error):
            if error is not None:
                say("The price could not be written: %s. Nothing was changed."
                    % error, "err")
                summary.configure(text="The price could not be written: %s"
                                   % error)
                return
            say(cs_record.sentence(result),
                "ok" if result.get("written") else "err")
            if result.get("verdict") == "written":
                #  The row on screen becomes the listing as it now stands, the
                #  same way an edit through the plugin does, so the price the
                #  panel shows is the price the site holds.
                updated = cs_edit.apply_to_item(
                    item, {"price": cs_record.money(result.get("after")),
                           "title": str(item.get("name") or "")})
                state["items"] = [
                    updated if (row is item or (
                        str(row.get("id")) == str(item.get("id")))) else row
                    for row in state["items"]]
                run_search()
            summary.configure(text=cs_record.sentence(result))

        in_background(app, work, done)

    def edit_fields():
        """Every field this panel may write, each one behind its own proof.

        The form is the map of what a proof settled: price, title, description,
        stock count and the main photo, addressed by the record's own id and
        never by a product id. A proven field can be typed in; a field with no
        proof is shown greyed with the button that would prove it, because a
        form that hid it would say the app writes less than it does, and a form
        that let it be typed would send what the site has never kept.
        """
        if not plugin_ready("Writing a listing's fields"):
            return
        if not state["items"]:
            messagebox.showinfo(
                "Nothing read yet",
                "Read CanadianShopper's listings first: a field is written to "
                "one listing's own record, so it needs a listing.",
                parent=box.winfo_toplevel())
            return
        item = selected()
        if item is None:
            return
        listing_id = cs_edit.listing_id(item)
        if not cs_edit.is_id(listing_id):
            messagebox.showinfo(
                "That listing has no record id",
                "The list carries no id for that listing, so there is no "
                "record to address.\n\nNothing was written.",
                parent=box.winfo_toplevel())
            return
        proofs = cs_proof.load_proofs(BASE)
        open_fields = cs_record.writable_fields(proofs)
        if not open_fields:
            messagebox.showinfo(
                "No field has been proven writable yet",
                "Nothing was sent. This panel writes a field only after a "
                "proof shows the site keeps it and gives the old value "
                "back.\n\nRun \"Prove a field can be written\" with a field "
                "chosen - it writes one value, reads it back, and puts it "
                "back - and then that field opens here.",
                parent=box.winfo_toplevel())
            say("No field was written: no proof is saved on this machine. Run "
                "the proof for the field first.", "err")
            return
        top = tk.Toplevel(app)
        top.title("Edit the fields on CanadianShopper")
        top.transient(app)
        top.geometry("720x640")
        top.grab_set()
        body = ttk.Frame(top)
        body.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        body.columnconfigure(1, weight=1)
        ttk.Label(body, text=str(item.get("name") or "That listing"),
                  wraplength=660, font=("", 10, "bold")).grid(
            row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))
        vars_, boxes, row = {}, {}, 1
        for field in cs_record.KNOWN_FIELDS:
            label = cs_record.field_label(field)
            ttk.Label(body, text=label + ":").grid(row=row, column=0,
                                                   sticky="nw", pady=3)
            current = cs_record.current_value(item, field)
            var = tk.StringVar(master=body, value=current)
            vars_[field] = var
            if field in open_fields:
                if field == "description":
                    #  A description is a paragraph, not a field: one line
                    #  cut off at the first full stop is not the listing's.
                    text_box = tk.Text(body, height=5, width=58, wrap="word")
                    text_box.insert("1.0", current)
                    text_box.grid(row=row, column=1, sticky="ew", pady=3)
                    boxes[field] = text_box
                else:
                    boxes[field] = ttk.Entry(body, textvariable=var, width=58)
                    boxes[field].grid(row=row, column=1, sticky="ew", pady=3)
            else:
                locked = ttk.Entry(body, width=58)
                locked.insert(0, "no proof yet - this field is never sent")
                locked.configure(state="disabled")
                locked.grid(row=row, column=1, sticky="ew", pady=3)
                ttk.Button(body, text="Prove this field...",
                           command=lambda f=field: prove_from_form(f)
                           ).grid(row=row, column=2, padx=(6, 0), pady=3)
            row += 1
        #  A row can be missing a long field the record holds - the stock list
        #  carries a description only when the reader sends one. Saying so is
        #  the difference between "this listing has no description" and "what
        #  you type here replaces it", and the two are not the same edit.
        if boxes.get("description") and not vars_["description"].get().strip():
            ttk.Label(body, text="The description is not on the row this list "
                      "carries: what you type here replaces the whole "
                      "description on the record.", wraplength=660,
                      justify="left").grid(row=row, column=0, columnspan=3,
                                           sticky="w", pady=(6, 0))
            row += 1
        ttk.Label(body, text=cs_record.evidence_note(proofs), wraplength=660,
                  justify="left").grid(row=row, column=0, columnspan=3,
                                       sticky="w", pady=(8, 2))

        def prove_from_form(field):
            #  The proof is the only door into a field, so the locked row's
            #  button is that door: close the form, choose the field beside
            #  the proof button, and let the proof ask its own question.
            top.destroy()
            proof_var.set(cs_proof.field_label(field))
            prove_field()

        def collect():
            changes = {}
            for field in open_fields:
                if field == "description":
                    changes[field] = boxes[field].get("1.0", "end-1c")
                else:
                    changes[field] = vars_[field].get()
            return changes

        def submit():
            entry = cs_record.plan_update(item, collect(), proofs)
            if entry.get("why"):
                messagebox.showinfo("Not written", entry["why"], parent=top)
                return
            if entry.get("same"):
                messagebox.showinfo(
                    "Nothing to change",
                    "Every proven field is exactly as the record already "
                    "holds it, so nothing would be sent.", parent=top)
                return
            count = len(entry["fields"])
            question = ("%s\n\n%s\n\nThis writes %d field%s - only the ones "
                        "changed - to the listing's own record on "
                        "CanadianShopper, then reads them back.\n\nYour "
                        "website, its prices and its stock are not touched, "
                        "and no product id is involved: the record's own id is "
                        "the address.\n\nWrite it now?"
                        % (entry["card"] or "That listing",
                           "\n".join(cs_record.describe_lines(entry)),
                           count, "" if count == 1 else "s"))
            if not ask_yes("Write these fields?", question):
                say("The fields were not confirmed; nothing was written.",
                    "dim")
                return
            top.destroy()
            url = cs_record.url_for(entry["id"], CS_HOME)
            cookie = load_cookie_text() or ""
            changes = {change["field"]: change["value"]
                       for change in entry["fields"]}
            expected = {change["field"]: change["old"]
                        for change in entry["fields"]}
            labels = ", ".join(change["label"].lower()
                               for change in entry["fields"])
            say("Writing %s to %s on CanadianShopper..."
                % (labels, entry["card"] or "that listing"), "cmd")
            summary.configure(text="Writing %s..." % labels)

            def work():
                return cs_record.update(url, cookie, changes,
                                        expect_id=entry["id"], listing=item,
                                        proofs=proofs, expected=expected)

            def done(result, error):
                if error is not None:
                    say("The fields could not be written: %s. Nothing was "
                        "changed." % error, "err")
                    summary.configure(text="The fields could not be written: "
                                           "%s" % error)
                    return
                say(cs_record.sentence(result),
                    "ok" if result.get("written") else "err")
                if result.get("written"):
                    #  The row on screen becomes the listing as it now stands,
                    #  field by field, so what the panel shows is what the site
                    #  read back.
                    kept = {}
                    for change in result.get("fields") or []:
                        if change.get("verdict") != "written":
                            continue
                        field = change.get("field")
                        if field == "priceCad":
                            kept["price"] = cs_record.money(change.get("after"))
                        elif field in ("title", "description",
                                       "primaryImageUrl"):
                            kept[field] = change.get("after")
                        elif field == "inventory":
                            kept["inventory"] = change.get("after")
                    updated = cs_edit.apply_to_item(item, kept)
                    state["items"] = [
                        updated if (row is item or (
                            str(row.get("id")) == str(item.get("id")))) else row
                        for row in state["items"]]
                    run_search()
                summary.configure(text=cs_record.sentence(result))

            in_background(app, work, done)

        #  The listing's photos are rows of their own, not a field on the
        #  record, so they are not among the rows above - and a form that
        #  stopped at the main photo would say a listing with a gallery has one
        #  picture. They are read from the site, listed with the addresses they
        #  really have, and changed by the same two calls the panel's own
        #  buttons use.
        ttk.Separator(body, orient="horizontal").grid(
            row=row, column=0, columnspan=3, sticky="ew", pady=(10, 4))
        row += 1
        ttk.Label(body, text="Photos in the gallery", font=("", 10, "bold")
                  ).grid(row=row, column=0, columnspan=3, sticky="w")
        row += 1
        photo_state = {"rows": None, "why": ""}
        photo_list = tk.Listbox(body, height=4, exportselection=False)
        photo_list.grid(row=row, column=0, columnspan=3, sticky="ew", pady=3)
        row += 1
        photo_note = ttk.Label(body, text="Reading the gallery...",
                               wraplength=660, justify="left")
        photo_note.grid(row=row, column=0, columnspan=3, sticky="w")
        row += 1
        photo_row = ttk.Frame(body)
        photo_row.grid(row=row, column=0, columnspan=3, sticky="w",
                       pady=(4, 0))
        row += 1

        def show_photos():
            photo_list.delete(0, "end")
            held = photo_state["rows"]
            if held is None:
                photo_list.insert("end", "(the gallery could not be read)")
                photo_note.configure(text=photo_state["why"]
                                     or "The gallery could not be read.")
                return
            if not held:
                photo_list.insert("end", "No photos in the gallery.")
            for number, gallery_row in enumerate(held, 1):
                photo_list.insert("end", "%d. position %s - %s" % (
                    number, gallery_row.get("sortOrder"),
                    gallery_row.get("imageUrl")))
            photo_note.configure(text=(
                "%d photo%s in the gallery. Each is a row of its own "
                "(productImage) keyed by this listing's id, not a field on the "
                "record - which is why the main photo above is only one of "
                "them. Adding and removing write those rows and read the "
                "gallery back."
                % (len(held), "" if len(held) == 1 else "s")))

        def read_photos():
            photo_state["rows"] = None
            photo_state["why"] = ""
            photo_note.configure(text="Reading the gallery...")
            cookie = load_cookie_text() or ""
            about = cs_gallery.read_url(listing_id, CS_HOME)

            def got(answer, error):
                answer = answer or {}
                if error is not None:
                    photo_state["why"] = ("The gallery could not be read: %s"
                                          % error)
                elif answer.get("rows") is None:
                    photo_state["why"] = (answer.get("why")
                                          or "The gallery could not be read.")
                else:
                    photo_state["rows"] = list(answer.get("rows") or [])
                try:
                    show_photos()
                except Exception:
                    pass          # the form was closed while the read was out

            in_background(app, lambda: cs_gallery.read(about, cookie), got)

        def after_photo_change():
            """The list is what the site now holds, not what it held before."""
            try:
                if top.winfo_exists():
                    read_photos()
            except Exception:
                pass

        gallery_add_btn = ttk.Button(
            photo_row, text="Add a photo to the gallery...",
            command=lambda: add_gallery(after_photo_change))
        gallery_add_btn.pack(side="left")
        add_tooltip(gallery_add_btn,
                    "Put one photo into this listing's gallery: it is added "
                    "as a row of its own and the gallery is read back")
        gallery_remove_btn = ttk.Button(
            photo_row, text="Remove a photo from the gallery...",
            command=lambda: remove_gallery(after_photo_change))
        gallery_remove_btn.pack(side="left", padx=6)
        add_tooltip(gallery_remove_btn,
                    "Take one photo off this listing's gallery by its own "
                    "row, then read the gallery back to show it gone")
        #  The picture that is not anywhere yet. It is here as well as beside
        #  the panel's own gallery buttons because this is the window that
        #  lists the photos: a person looking at a wrong back is already in
        #  this form, and should not have to close it to fix it.
        picture_btn = ttk.Button(
            photo_row, text="Replace this listing's pictures...",
            command=lambda: replace_with_picture(after_photo_change))
        picture_btn.pack(side="left", padx=6)
        add_tooltip(picture_btn,
                    TOOLTIPS["Replace this listing's pictures..."])
        read_photos()

        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=10, pady=(4, 10))
        ttk.Button(buttons, text="Write the changed fields",
                   command=submit).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=top.destroy).pack(
            side="right", padx=8)
        top.protocol("WM_DELETE_WINDOW", top.destroy)
        attach_tooltips(top)
        app.wait_window(top)

    fields_btn = ttk.Button(filter_row, text="Edit the record's fields...",
                            command=edit_fields)
    fields_btn.pack(side="left", padx=(8, 0))
    add_tooltip(fields_btn, TOOLTIPS["Edit the record's fields..."])

    price_btn = ttk.Button(filter_row, text="Set the selected listing's price...",
                           command=set_the_price)
    price_btn.pack(side="left", padx=(8, 0))
    add_tooltip(price_btn, TOOLTIPS["Set the selected listing's price..."])

    diagnosis_btn = ttk.Button(filter_row, text="Save a read diagnosis...",
                               command=save_diagnosis)
    diagnosis_btn.pack(side="left", padx=(8, 0))
    add_tooltip(diagnosis_btn, TOOLTIPS["Save a read diagnosis..."])

    def proof_guard(title="Writing a proof"):
        """The checks every proof starts with: a plugin, a read, a listing.

        Every one of them is a sentence, not a refusal: a proof needs the
        plugin for the record's address, a listing to address, and that
        listing's own id - a name is not an address.
        """
        if not plugin_ready(title):
            return None
        if not state["items"]:
            messagebox.showinfo(
                "Nothing read yet",
                "Read CanadianShopper's listings first: a proof writes one "
                "field on one listing, so it needs a listing to address.",
                parent=box.winfo_toplevel())
            return None
        item = selected()
        if item is None:
            return None
        if not cs_edit.listing_id(item):
            messagebox.showinfo(
                "That listing has no id",
                "The list carries no id for that listing, so there is no "
                "record this app could address.\n\nNothing was written.",
                parent=box.winfo_toplevel())
            return None
        return item

    def batch_photos(item):
        """The staged photos for this batch, and where they were looked for."""
        batch_dir = canadianshopper_results_dir(app)
        extra = [app.settings.get("pipeline_dir", str(WORK)), BASE]
        card = str(item.get("name") or "")
        staged = cs_proof.absolute_photo(
            cs_proof.staged_photo(batch_dir, card, extra_folders=extra))
        #  The batch's staged rows, best title match first. The site's title
        #  and the CSV's are rarely the same words - a grade on one and not
        #  the other - so an exact match is the first candidate and the rest
        #  of the batch is beside it, each with the title it was staged under.
        ranked = []
        for row in cs_proof.staged_photos(batch_dir, extra_folders=extra):
            ranked.append((cs_edit.score(card, {"name": row["title"]}), row))
        ranked.sort(key=lambda pair: -pair[0])
        return {"dir": batch_dir, "extra": extra, "card": card,
                "staged": staged,
                "rows": [row for _value, row in ranked[:60]]}

    def look_at(item, listing_id):
        """One background read that answers what the photo questions need.

        The record is what says which photo the listing shows now (never a
        candidate - it is what a proof has to put back), which other photos
        the listing carries, and whether the field exists at all. The card's
        other photo is then looked up at the address the plugin names its
        pairs with, and only an address that answers with an image is used.
        """
        address = cs_edit.detail_url(listing_id, CS_HOME)
        cookie = load_cookie_text() or ""
        cache = batch_photos(item)

        def look():
            status, body = cs_proof.read_record(address, cookie)
            record = cs_proof.record_from(body) if status == 200 else None
            #  The gallery comes from its own collection, not from this
            #  record: productImage rows keyed by the listing's id. Reading it
            #  here means a photo already in the gallery is never offered as
            #  one to add, without a second round trip later.
            looked = cs_gallery.read(cs_gallery.read_url(listing_id, CS_HOME),
                                     cookie)
            current = cs_proof.primary_photo(item=item, record=record)
            alive = []
            for candidate_url in cs_proof.sibling_photos(current):
                ok, _kind = cs_proof.photo_alive(candidate_url)
                if ok:
                    alive.append(candidate_url)
                else:
                    say("  %s is not on the site, so it is not offered."
                        % candidate_url, "dim")
            return {"status": status, "record": record, "current": current,
                    "siblings": alive, "cache": cache, "address": address,
                    "cookie": cookie, "gallery": looked.get("rows"),
                    "gallery_why": looked.get("why") or ""}

        return look

    def photo_choices(answer, item, field=""):
        """Every photo a proof could write, best first, from one look."""
        cache = (answer or {}).get("cache") or {}
        candidates = cs_proof.photo_candidates(
            item=item, record=(answer or {}).get("record"),
            staged=cache.get("staged"), staged_rows=cache.get("rows"),
            siblings=(answer or {}).get("siblings"))
        if field == "images":
            #  A gallery proof adds one photo the gallery does not already
            #  hold: the rows it holds are exactly what it must not write
            #  again. A gallery that could not be read filters nothing out -
            #  the write itself reads the gallery first and answers "already
            #  there" rather than trusting a list nobody could see.
            held = (answer or {}).get("gallery")
            if held is not None:
                have = cs_gallery.photo_ids(held)
                candidates = [candidate for candidate in candidates
                              if cs_proof.photo_id(candidate["url"])
                              not in have]
        return candidates

    def save_proofs(results, item, one_file=True):
        """Write the proof file(s) and remember what each field settled."""
        results = list(results or [])
        saved = []
        if one_file:
            text = cs_proof.listing_report_text(results, listing=item,
                                               app_version=VERSION)
            path = cs_proof.proof_path(BASE)
            try:
                path.write_text(text, encoding="utf-8")
                saved.append(path)
            except OSError as exc:
                say("Could not save the proof: %s" % exc, "err")
        else:
            for result in results:
                text = cs_proof.report_text(result, listing=item,
                                            app_version=VERSION)
                path = cs_proof.proof_path(BASE)
                try:
                    path.write_text(text, encoding="utf-8")
                    saved.append(path)
                except OSError as exc:
                    say("Could not save the proof: %s" % exc, "err")
        for result in results:
            #  A skipped field is not a verdict: remembering it would replace
            #  an earlier proof that is still true.
            if result.get("verdict") == "skipped":
                continue
            cs_proof.remember(BASE, result, listing=item)
        if saved:
            say("Proof saved: %s (no cookie, token or password is in it)."
                % saved[0], "dim")
        return saved

    def prove_field():
        """Write one field, read it back, and put it back - the proof.

        A field is not proven by a route advertising a method, nor by a write
        the site accepts: only by a value the record shows afterwards, and the
        old value showing again after the restore. One listing, one field, and
        a value that says what it is for the seconds it is on the listing.
        """
        item = proof_guard()
        if item is None:
            return
        listing_id = cs_edit.listing_id(item)
        field = cs_proof.field_for(str(proof_var.get() or ""))
        if field not in cs_proof.FIELD_LABELS:
            messagebox.showinfo(
                "Which field?",
                "Choose the field to prove from the list beside the button. "
                "Nothing was written.", parent=box.winfo_toplevel())
            return
        label = cs_proof.field_label(field)

        def finish(staged_url):
            """Confirm, write, read back, put back - and say what happened."""
            named = str(item.get("name") or "that listing")
            if field in cs_proof.photo_fields() and staged_url:
                #  The picture, not only the field: a proof of a photo field
                #  puts a different image on a live listing, so the
                #  confirmation names exactly which one before anything is
                #  sent.
                named = "%s\n\nThe photo written: %s" % (named, staged_url)
            if not ask_yes(
                    "Write a proof to one listing?",
                    "%s\n\nThis writes one field - %s - on CanadianShopper, "
                    "reads the record back, and puts the old value back. It is "
                    "a real change to a live listing for the few seconds it "
                    "takes, and it is the only way to know whether the site "
                    "honours that field.\n\nThe record's own id is the "
                    "address. No product id is used, no other field is sent, "
                    "and your website is not touched.\n\nWrite the proof now?"
                    % (named, label)):
                say("The proof was not confirmed; nothing was written.", "dim")
                return
            address = cs_edit.detail_url(listing_id, CS_HOME)
            cookie = load_cookie_text() or ""
            say("Proving %s on %s: writing one field, reading it back, putting "
                "it back..." % (label.lower(), named), "cmd")
            summary.configure(text="Proving %s on %s..."
                              % (label.lower(), named))

            def work():
                return cs_proof.prove(field, address, cookie,
                                      staged_url=staged_url, listing=item)

            def done(result, error):
                if error is not None:
                    say("The proof could not run: %s. Nothing was written."
                        % error, "err")
                    summary.configure(text="The proof could not run: %s"
                                      % error)
                    return
                good = cs_proof.proven(result)
                say(cs_proof.sentence(result), "ok" if good else "err")
                fix = cs_proof.advice(result)
                if fix:
                    say("  What to do: %s" % fix, "err" if not good else "dim")
                if result.get("verdict") == "written" and \
                        result.get("restored"):
                    #  This is the sentence a write path may be built on, so
                    #  it says outright what was settled and that it was put
                    #  back.
                    say("%s is settled: the record kept the new value and the "
                        "old one came back. That is the evidence an edit needs."
                        % cs_proof.field_label(result.get("field")), "ok")
                elif result.get("verdict") == "written":
                    say("The old value was not read back after the restore. "
                        "Check that listing on CanadianShopper before anything "
                        "else.", "err")
                elif result.get("verdict") == "ignored":
                    say("The site answered but did not keep the value, so a "
                        "write path must not be built on a 200 for %s alone."
                        % cs_proof.field_label(result.get("field")), "dim")
                saved = save_proofs([result], item, one_file=False)
                summary.configure(text=cs_proof.sentence(result))
                if cs_proof.proven(result):
                    #  The sentence that matters next: this panel can now
                    #  write that field, and only because the record showed it
                    #  kept it.
                    say("%s can now be set from this panel: the proof is saved "
                        "beside the app, and every write made on it is read "
                        "back." % cs_proof.field_label(result.get("field")),
                        "ok")
                if saved and not open_path(saved[0]):
                    messagebox.showinfo(
                        "Proof written",
                        "Saved to:\n%s\n\nAttach it to the plugin report if "
                        "the field is not honoured." % saved[0],
                        parent=box.winfo_toplevel())

            in_background(app, work, done)

        if field not in cs_proof.photo_fields():
            finish("")
            return
        cache = batch_photos(item)
        if cache["staged"]:
            say("The staged photo for this card is %s." % cache["staged"],
                "dim")
        roots = cs_proof.staged_roots(cache["dir"], cache["extra"])
        if not cache["rows"]:
            say("No staged CSV was found. Searched: %s."
                % "; ".join(str(path) for path in roots), "warn")
        say("Reading the listing's own record to see which photos it carries "
            "and which one it shows now...", "dim")

        def with_look(answer, error):
            answer = answer or {}
            status = answer.get("status") or 0
            record = answer.get("record")
            if error is not None or record is None:
                say("The listing's own record could not be read (%s), so the "
                    "photos below come from the list and the batch only."
                    % ("HTTP %s" % status if status else "no answer"), "warn")
            candidates = photo_choices(answer, item, field)
            current_photo = answer.get("current") or \
                cs_proof.primary_photo(item=item)
            say("The listing shows this photo now: %s."
                % (current_photo or "(the record carries none)"), "dim")
            for candidate in candidates[:10]:
                say("  a photo the proof could write: %s (%s)"
                    % (candidate["url"], candidate["source"]), "dim")
            if len(candidates) > 10:
                say("  ... and %d more in the list."
                    % (len(candidates) - 10), "dim")
            staged_url = choose_proof_photo(candidates, current_photo)
            if staged_url is None:
                say("The photo question was closed, so nothing was written.",
                    "dim")
                return
            if not staged_url:
                say("The address box was left empty, so nothing was written.",
                    "dim")
                return
            finish(staged_url)

        in_background(app, look_at(item, listing_id), with_look)

    def prove_everything():
        """Prove every field on the selected listing in one job.

        The same proof the single-field button runs, done as one pass because
        a person asking "can this app write to this listing" should not have
        to answer it six times. It is still one confirmed click and never
        unattended: the confirmation lists the fields, and each is written and
        put back before the next is touched.

        A field an earlier proof already settled is not written again unless
        the person asks for it, because a proof is a real change to a live
        listing.
        """
        item = proof_guard("Proving the listing")
        if item is None:
            return
        listing_id = cs_edit.listing_id(item)
        everything = cs_proof.proof_fields()
        proofs = cs_proof.load_proofs(BASE)
        settled_here = [field for field in everything
                        if cs_proof.settled(field, proofs)]
        #  A record field this listing does not carry cannot be proved by
        #  pressing the button again: an earlier run read the record and found
        #  no such field, and that is remembered. It is left out here rather
        #  than offered, confirmed, and then written nowhere.
        #
        #  The gallery is exempt, and not because it is special-cased for its
        #  own sake: it is not a record field at all. It is productImage rows,
        #  which exist even when the record shows no gallery, so "the record
        #  has no such field" never means this listing cannot have one.
        absent_here = [field for field in everything
                       if field != "images" and field not in settled_here
                       and cs_proof.known_absent(field, proofs,
                                                 cs_edit.listing_id(item))]
        todo = [field for field in everything
                if field not in settled_here and field not in absent_here]
        if not todo and absent_here:
            words = cs_edit.field_words([cs_proof.field_label(field)
                                         for field in absent_here])
            rest = ("Every other field is settled."
                    if len(settled_here) == len(everything) - len(absent_here)
                    else "")
            say("Nothing was written: %s %s not a field this listing's record "
                "has, so there is nothing to prove there. %s"
                % (words, "are" if len(absent_here) > 1 else "is", rest),
                "dim")
            summary.configure(text="Nothing left to prove on this listing")
            return
        if not todo:
            if not ask_yes(
                    "Every field is already settled",
                    "Every field was proved writable and put back by an "
                    "earlier proof:\n\n  %s\n\nProve them all again anyway? "
                    "Each one is a real change to a live listing for the few "
                    "seconds it runs." % "\n  ".join(cs_proof.labels())):
                say("Nothing was written: every field is already settled.",
                    "dim")
                return
            settled_here, todo = [], list(everything)
        named = str(item.get("name") or "that listing")
        skipped_line = ""
        if settled_here:
            skipped_line = ("\n\nAlready settled, so not written again: %s."
                            % ", ".join(cs_proof.field_label(field)
                                        for field in settled_here))
        if not ask_yes(
                "Prove %d field%s on one listing?" % (len(todo),
                                                      "" if len(todo) == 1
                                                      else "s"),
                "%s\n\nThis writes these fields one at a time on "
                "CanadianShopper, reads each one back, and puts the old value "
                "back before the next:\n\n  %s\n\nA photo field is written "
                "with a photo of the same card the app can point at. The "
                "gallery is a collection of rows, not a field: its proof adds "
                "one row - a photo the gallery does not show yet, or, when "
                "every photo of this card is already there, a second row for "
                "one of them - reads it back, and takes that same row off "
                "again, so the listing keeps exactly the rows it has now. The "
                "record's own id is the address, no product id is used, and "
                "your website is not touched.%s\n\nProve them now?"
                % (named, "\n  ".join(cs_proof.field_label(field)
                                      for field in todo), skipped_line)):
            say("The proofs were not confirmed; nothing was written.", "dim")
            return
        #  What is being started, not what is promised: a field the record
        #  does not carry, or one with no photo of this card, is reported as
        #  that when the run gets to it - so the first line does not get to
        #  say every field will be written.
        say("Proving %d field%s on %s..." % (len(todo),
                                             "" if len(todo) == 1 else "s",
                                             named), "cmd")
        summary.configure(text="Proving %d fields on %s..."
                          % (len(todo), named))
        look = look_at(item, listing_id)

        def work():
            answer = look()
            cache = answer.get("cache") or {}
            #  A photo of *this card*, found rather than asked for - and never
            #  a well-scoring row from the batch that is a different card. A
            #  proof is written to a live listing: "O-Pee-Chee" in both titles
            #  is not the same card, and the wrong picture is worse than no
            #  photo proof at all.
            photos = cs_proof.auto_photos(
                item=item, record=answer.get("record"),
                staged=cache.get("staged"), staged_rows=cache.get("rows"),
                siblings=answer.get("siblings"), card=cache.get("card"),
                #  The gallery's own rows say what it already holds. Without
                #  them the only honest answer is "not read", never "empty".
                gallery_rows=answer.get("gallery"),
                #  A proof may put a second row for a photo the gallery already
                #  shows and take that row off again, which is the only way to
                #  prove a listing whose every photo of the card is already in
                #  its gallery.
                proof_copy=True)
            photo = photos["main"]
            gallery_photo = photos["gallery"] if "images" in todo else ""
            reasons = {"primaryImageUrl": photos["why_main"],
                       "images": photos["why_gallery"] or photos["why_main"]}
            record = answer.get("record")
            #  Every field is passed, and the settled ones are *skipped*: the
            #  report is about the whole listing, so a field an earlier proof
            #  settled is counted as done rather than left out.
            #
            #  "Gallery photos" comes through here with the rest, and
            #  cs_proof.prove routes it to the gallery's own proof: add a
            #  productImage row, read the gallery back, remove that row by its
            #  own id, read again. The record is never patched to hold a
            #  gallery - it has no such field, and a listing with no gallery
            #  field can still have a full gallery.
            results = cs_proof.prove_listing(
                answer["address"], answer["cookie"], listing=item,
                fields=everything, skip=settled_here, photo=photo,
                gallery_photo=gallery_photo, why=reasons, record=record,
                allow_copy=True)
            return {"results": results, "answer": answer, "photo": photo,
                    "gallery_photo": gallery_photo}

        def done(payload, error):
            if error is not None:
                say("The proofs could not run: %s. Nothing was written."
                    % error, "err")
                summary.configure(text="The proofs could not run: %s" % error)
                return
            payload = payload or {}
            results = payload.get("results") or []
            for result in results:
                #  A field an earlier proof settled is done, not broken: it
                #  reads as settled, in the colour a settled field has. A
                #  field this site's record simply does not have is neither -
                #  it is information, and it says so in the dim colour.
                good = cs_proof.settled_result(result)
                absent = cs_proof.not_here(result)
                say(cs_proof.sentence(result),
                    "ok" if good else "dim" if absent else "err")
                fix = cs_proof.advice(result)
                if fix and not good:
                    say("  What to do: %s" % fix, "dim" if absent else "err")
            #  Only say which photo was written when one really was: a field
            #  that was skipped never saw its photo, and naming it reads as a
            #  write that did not happen.
            settled_now = {result.get("field"): result for result in results}
            main_result = settled_now.get("primaryImageUrl") or {}
            gallery_result = settled_now.get("images") or {}
            if payload.get("photo") and \
                    main_result.get("verdict") != "skipped":
                say("The photo used for the main photo was %s."
                    % payload["photo"], "dim")
            if payload.get("gallery_photo") and \
                    gallery_result.get("verdict") != "skipped":
                say("The photo added to the gallery was %s."
                    % payload["gallery_photo"], "dim")
            saved = save_proofs(results, item)
            summary.configure(text=cs_proof.listing_sentence(results))
            say(cs_proof.listing_sentence(results),
                "err" if cs_proof.problem_results(results) else "ok")
            problems = cs_proof.problem_results(results)
            absent = cs_proof.unavailable_results(results)
            if problems:
                shown = []
                for result in problems[:8]:
                    shown.append("%s\n  %s\n  What to do: %s" % (
                        cs_proof.field_label(result.get("field")),
                        cs_proof.sentence(result),
                        cs_proof.advice(result) or "see the proof file."))
                if len(problems) > 8:
                    shown.append("... and %d more in the console."
                                 % (len(problems) - 8))
                messagebox.showwarning(
                    "Some fields are not settled",
                    "%s\n\n%s\n\n%s" % (
                        cs_proof.listing_sentence(results),
                        "\n\n".join(shown),
                        "The proof file is saved beside the app: attach it to "
                        "the plugin report if a field needs the plugin's "
                        "route.\n\nProof: %s" % saved[0] if saved else ""),
                    parent=box.winfo_toplevel())
            elif absent:
                #  Nothing to fix and nobody to fix it: the record has no such
                #  field, so the dialog says what that means and shows the
                #  keys, rather than warning about work that does not exist.
                messagebox.showinfo(
                    "A field this site's record does not have",
                    "%s\n\n%s\n\nThat is not something to fix on the site: "
                    "the listing's record simply has no such field, so a proof "
                    "has nothing to write and nothing to put back. If it "
                    "should exist, the keys above are what the plugin needs to "
                    "see.\n\nProof: %s"
                    % (cs_proof.listing_sentence(results),
                       cs_proof.sentence(absent[0]),
                       saved[0] if saved else "(not saved)"),
                    parent=box.winfo_toplevel())
            else:
                messagebox.showinfo(
                    "Every field is settled",
                    "All %d fields can be written at the record's own id: each "
                    "one was written, read back, and the old value came back."
                    "\n\nThat is the evidence an edit needs, and this panel "
                    "can now set them.\n\nProof: %s"
                    % (len(results), saved[0] if saved else "(not saved)"),
                    parent=box.winfo_toplevel())

        in_background(app, work, done)


    def add_gallery(on_done=None):
        """Put one photo into the listing's gallery - rows of their own.

        The gallery is ``productImage`` rows keyed by the listing's record id,
        not a field on that record. That is the plugin's own 1.0.40 answer, and
        it is why a record with thirty-nine keys and no gallery can still have
        one. So this posts one row, reads the gallery back to show the photo
        there, and keeps it - a gallery photo is what was asked for.

        The proof is the one that adds a row and removes *that* row again, by
        the id its own read-back gave; this never removes anything.
        """
        item = proof_guard("Adding a gallery photo")
        if item is None:
            return
        listing_id = cs_edit.listing_id(item)
        cookie = load_cookie_text() or ""
        say("Reading this listing's record and its gallery...", "dim")

        def found(answer, error):
            """Say what the gallery holds, let the person choose, then ask."""
            answer = answer or {}
            held = answer.get("gallery")
            if error is not None:
                say("The listing could not be read: %s. Nothing was written."
                    % error, "err")
                return
            if held is None:
                say("%s Nothing was added: a gallery nobody could read is not "
                    "a gallery that is empty."
                    % (answer.get("gallery_why")
                       or "The gallery could not be read."), "err")
                return
            say("The gallery holds %d photo%s."
                % (len(held), "" if len(held) == 1 else "s"), "dim")
            current = answer.get("current") or ""
            candidates = photo_choices(answer, item, "images")
            if not candidates:
                #  Nothing the app is sure is this card - so the address is
                #  asked for rather than a row from the batch being used on a
                #  guess. A gallery photo stays on the listing.
                say("Nothing staged for this card was found, so the photo's "
                    "address is asked for rather than a row from the batch "
                    "being used on a guess.", "dim")
            photo = choose_proof_photo(candidates, current)
            if photo is None:
                say("The photo question was closed, so nothing was written.",
                    "dim")
                return
            if not photo:
                say("The address box was left empty, so nothing was written.",
                    "dim")
                return
            if cs_gallery.holds(held, photo):
                say("That photo is already in the gallery, so nothing was "
                    "written: %s" % photo, "dim")
                return
            if not ask_yes(
                    "Add one photo to the gallery?",
                    "%s\n\nThe photo added: %s\n\nIt is written as a row of "
                    "its own in the listing's gallery, at position %d, and the "
                    "gallery is read back afterwards: if the site does not show "
                    "it, nothing changed and the answer says so.\n\nIt is "
                    "KEPT - a gallery photo is what you asked for, so nothing "
                    "is put back. The proof adds a row and removes that same "
                    "row again.\n\nNo product id is used, no other field is "
                    "sent, and your website is not touched.\n\nAdd it now?"
                    % (str(item.get("name") or "that listing"), photo,
                       cs_gallery.next_sort(held))):
                say("The photo was not added; nothing was written.", "dim")
                return
            say("Adding the photo to %s: %s..."
                % (str(item.get("name") or "the listing"), photo), "cmd")
            summary.configure(text="Adding a photo to the gallery...")

            def work():
                return cs_gallery.add(listing_id, cookie, photo, base=CS_HOME)

            def done(result, failure):
                if failure is not None:
                    say("The photo could not be added: %s. Nothing was "
                        "written." % failure, "err")
                    summary.configure(text="The photo could not be added: %s"
                                      % failure)
                    return
                verdict = (result or {}).get("verdict")
                say(cs_gallery.sentence(result),
                    "ok" if verdict in ("added", "same") else "err")
                advice = cs_gallery.advice(result)
                if advice:
                    say("  What to do: %s" % advice, "dim")
                summary.configure(text=cs_gallery.sentence(result))
                #  A window that lists the gallery is stale the moment a row
                #  is written, and a stale list is how the wrong row gets
                #  picked - so it is read again by whoever is showing one.
                if on_done is not None and verdict in ("added", "same"):
                    on_done()

            in_background(app, work, done)

        in_background(app, look_at(item, listing_id), found)

    def remove_gallery(on_done=None):
        """Take one photo off the listing's gallery, by its row's own id.

        The gallery is ``productImage`` rows, so a photo comes off by deleting
        the row that holds it - and the gallery is read back afterwards to show
        it gone. No proof is needed and none is written: the removal is its own
        evidence, because the read that follows it would show the row still
        there if it had not happened.

        Nothing else on the listing is touched, and the row removed is the row
        the person chose from the list of photos the gallery really holds.
        """
        item = proof_guard("Removing a gallery photo")
        if item is None:
            return
        listing_id = cs_edit.listing_id(item)
        cookie = load_cookie_text() or ""
        say("Reading this listing's gallery...", "dim")

        def found(answer, error):
            answer = answer or {}
            if error is not None:
                say("The listing could not be read: %s. Nothing was removed."
                    % error, "err")
                return
            held = answer.get("gallery")
            if held is None:
                say("%s Nothing was removed: a gallery nobody could read is "
                    "not a gallery with nothing in it."
                    % (answer.get("gallery_why")
                       or "The gallery could not be read."), "err")
                return
            if not held:
                say("The gallery holds no photos, so there is nothing to "
                    "remove.", "dim")
                return
            say("The gallery holds %d photo%s."
                % (len(held), "" if len(held) == 1 else "s"), "dim")
            #  Every photo the read brought is listed, numbered, with the row
            #  it lives in - a list that shows fewer rows than the read is how
            #  the wrong photo gets picked. The number (or the photo's own
            #  address) is answered, and the confirmation after it names the
            #  photo *and* its row, so nothing is removed on a guess.
            listing_lines = ["%d. position %s - %s"
                             % (number, row.get("sortOrder"),
                                row.get("imageUrl"))
                             for number, row in enumerate(held, 1)]
            answered = simpledialog.askstring(
                "Which photo comes off?",
                "The listing's gallery holds these photos:\n\n%s\n\nType "
                "the number of the one to take off, or paste its address. "
                "Nothing is removed until the next question names the photo "
                "and its row." % "\n".join(listing_lines),
                initialvalue="", parent=box.winfo_toplevel())
            if answered is None:
                say("The photo question was closed, so nothing was removed.",
                    "dim")
                return
            text = str(answered).strip()
            if not text:
                say("No photo was named, so nothing was removed.", "dim")
                return
            row = None
            if text.isdigit() and 1 <= int(text) <= len(held):
                row = held[int(text) - 1]
            else:
                wanted = cs_proof.photo_id(text)
                holders = [entry for entry in held
                           if cs_proof.photo_id(entry.get("imageUrl"))
                           == wanted]
                #  The last row is the one taken off when the same photo is in
                #  the gallery more than once: it is the most recent, which is
                #  what a photo added by mistake is.
                row = holders[-1] if holders else None
            if row is None:
                say("%s is not one of the photos in %d the gallery answered "
                    "with, so nothing was removed."
                    % (text[:120], len(held)), "err")
                return
            photo = row.get("imageUrl") or ""
            row_id = str(row.get("id") or "").strip()
            if not row_id:
                say("The gallery shows that photo and gives no row id for it, "
                    "so it cannot be removed from here. Take it off on the "
                    "listing itself.", "err")
                return
            named = str(item.get("name") or "that listing")
            if not ask_yes(
                    "Remove a photo from the gallery?",
                    "%s\n\nThe photo taken off: %s\n\nIts row: %s "
                    "(position %s).\n\nIt is removed by that row's own "
                    "address and the gallery is read back afterwards, so the "
                    "answer says whether it really went. Nothing else on the "
                    "listing is touched, no other field is sent, and this is "
                    "not a proof: the photo stays removed.\n\nRemove it now?"
                    % (named, photo, row_id, row.get("sortOrder"))):
                say("Nothing was removed.", "dim")
                return
            say("Removing the photo from %s: %s..." % (named, photo), "cmd")
            summary.configure(text="Removing a photo from the gallery...")

            def work():
                return cs_gallery.remove(listing_id, cookie, row_id,
                                         base=CS_HOME)

            def done(result, failure):
                if failure is not None:
                    say("The photo could not be removed: %s. Nothing was "
                        "removed." % failure, "err")
                    summary.configure(text="The photo could not be removed: %s"
                                      % failure)
                    return
                verdict = (result or {}).get("verdict")
                say(cs_gallery.sentence(result),
                    "ok" if verdict == "removed" else "err")
                advice = cs_gallery.advice(result)
                if advice:
                    say("  What to do: %s" % advice, "dim")
                summary.configure(text=cs_gallery.sentence(result))
                #  A window that lists the gallery is stale the moment a row
                #  is written, and a stale list is how the wrong row gets
                #  picked - so it is read again by whoever is showing one.
                if on_done is not None and verdict in ("removed",):
                    on_done()

            in_background(app, work, done)

        in_background(app, look_at(item, listing_id), found)

    def replace_with_picture(on_done=None):
        """Which pictures, where they are, and which one is which.

        A picture that is not on the site, in the batch or in a paste box at
        all had no way in: the seller squared it in another program, uploaded
        it in the vendor dashboard and pointed the listing at it by hand.

        The seller has usually *scanned* the replacements - a sheet of fronts
        and a sheet of backs, nine cards each - so this asks for the two files,
        cuts each into the same nine slots the batch tools use, and shows them
        as pictures: click the front, click the back, see both squared in one
        window with one button, and the plugin hosts them and puts them at
        position 1 and 2. The core never uploads to the site itself.

        A back is one half of a card's pair, so a back replaced on its own
        sends the front the listing shows now with it, unchanged - which is why
        the old back does not have to be removed first. Both at once is one
        pair and one run of the plugin.
        """
        item = proof_guard("Replacing this listing's pictures")
        if item is None:
            return
        title = str(item.get("name") or "").strip()
        listing_id = cs_edit.listing_id(item)
        if not title:
            say("That listing has no title, and the plugin finds the card it "
                "replaces by title. Nothing was written.", "err")
            return
        if not photo_replace_available():
            words = cs_picture.missing_plugin("front", plugin_version())
            messagebox.showinfo("The plugin cannot place a picture", words,
                                parent=box.winfo_toplevel())
            say(words, "err")
            return
        #  1.0.16 is the first plugin that replaces the listing's back row
        #  instead of adding a second back beside it, so the front is offered
        #  on its own until then - and the window says which it is.
        can_back = photo_back_replaceable()
        folder = (Path(app.settings.get("pipeline_dir") or WORK)
                  / "replacements")
        #  Where the two scans were last time. Replacing nine cards from one
        #  sitting means pointing at the same two sheets nine times, which is
        #  the confusion this whole window exists to remove.
        remembered = state.setdefault("pictures", {})
        CHOOSE_WORDS = {
            "front": "Choose the front sheet or picture...",
            "back": "Choose the back sheet or picture...",
        }

        def draw_picture(parent, path, keep):
            """The squared picture at a size a window can show."""
            photo = None
            try:
                photo = photo_thumbs.as_photo(
                    photo_thumbs.thumbnail(str(path), (280, 280)))
            except Exception:             # noqa: BLE001 - a picture is a bonus
                photo = None
            if photo is None:
                ttk.Label(parent, text="(this build cannot draw the picture)",
                          style="Dim.TLabel").pack(anchor="w")
                return
            #  A PhotoImage nothing references is collected and leaves an empty
            #  box where the picture should be.
            keep.append(photo)
            ttk.Label(parent, image=photo).pack(anchor="w")

        def choose_pictures(current, back_now):
            """Ask where the pictures are, then let them be clicked."""
            top = tk.Toplevel(app)
            top.title("Replace this listing's pictures")
            top.transient(app)
            width = min(1120, max(720, app.winfo_screenwidth() - 80))
            top.geometry("%dx%d" % (width, 620))
            top.grab_set()
            #  Nine slots in one row where there is room for them, three where
            #  there is not: a strip that runs off the window is nine cards the
            #  seller cannot choose from.
            columns = max(3, min(photo_pick.GRID_COLUMNS_MAX, (width - 90) // 106))

            #  Decoding nine tiles is quick, but it used to happen before the
            #  window existed - so a slow first decode showed nothing at all
            #  and the program looked hung. One cache per sitting also means
            #  the second card reuses these pictures instead of reading them.
            #  Its own cache, not the Photos panel's: these pictures are drawn
            #  smaller, and one cache is one size.
            thumbs = getattr(app, "_pick_thumbs", None)
            if thumbs is None:
                thumbs = photo_thumbs.Thumbnails((92, 122))
                app._pick_thumbs = thumbs
            keep = {}                     # PhotoImage objects Tk must not free
            picks = photo_pick.Picks(can_back=can_back)
            answer = {"slots": (), "paths": {}, "sources": {}}
            strips = {}

            body = ttk.Frame(top)
            body.pack(fill="both", expand=True, padx=12, pady=(10, 2))
            ttk.Label(body, text=title, font=("", 10, "bold"),
                      wraplength=width - 60, justify="left").pack(anchor="w")
            ttk.Label(body, text="On the listing now: front %s%s. The "
                      "replacement is chosen here by looking at it - nothing "
                      "is written until the squared pictures have been shown "
                      "in one window and confirmed."
                      % (cs_picture.filename(current)
                         or "(the record names no photo)",
                         " and back %s" % cs_picture.filename(back_now)
                         if back_now else ""),
                      style="Dim.TLabel", wraplength=width - 60,
                      justify="left").pack(anchor="w", pady=(2, 6))

            def section(side):
                """One strip: where its pictures are, and the pictures."""
                caption = ("The new front" if side == "front"
                           else "The new back")
                holder = ttk.LabelFrame(body, text=caption, padding=6)
                holder.pack(fill="x", pady=(0, 6))
                bar = ttk.Frame(holder)
                bar.pack(fill="x")
                choose_btn = ttk.Button(
                    bar, text=CHOOSE_WORDS[side],
                    command=lambda: choose_source(side))
                choose_btn.pack(side="left")
                add_tooltip(choose_btn, TOOLTIPS[CHOOSE_WORDS[side]])
                cut_btn = ttk.Button(bar, text="This is one picture",
                                     command=lambda: recut(side))
                cut_btn.pack(side="left", padx=(6, 0))
                cut_btn.configure(state="disabled")
                add_tooltip(cut_btn, TOOLTIPS["This is one picture"])
                words = ttk.Label(bar, text="", style="Dim.TLabel",
                                  wraplength=max(220, width - 560),
                                  justify="left")
                words.pack(side="left", padx=(8, 0))
                strip = ttk.Frame(holder)
                strip.pack(anchor="w", pady=(4, 0))
                strips[side] = {"holder": holder, "choose": choose_btn,
                                "cut": cut_btn, "words": words,
                                "strip": strip, "cells": {}}
                if side == "back" and not can_back:
                    holder.configure(
                        text="The new back (this plugin cannot replace one)")
                    choose_btn.configure(state="disabled")
                    cut_btn.configure(state="disabled")
                    words.configure(text=cs_picture.missing_plugin(
                        "back", plugin_version()))

            def load(side, source, as_sheet=None):
                """Show one source: its nine slots, or the one picture on it."""
                try:
                    found = photo_pick.pictures_in(
                        source, folder / "picked" / side, as_sheet=as_sheet)
                except photo_pick.PhotoPickError as exc:
                    hint.configure(text=str(exc))
                    say(str(exc), "err")
                    return
                picks.load(side, found["source"], found["kind"],
                           found["tiles"])
                strips[side]["words"].configure(text=found["words"])
                strips[side]["cut"].configure(
                    state="normal",
                    text=("This is one picture" if found["kind"] == "sheet"
                          else "This is a sheet of nine cards"))
                paint("front")
                paint("back")
                refresh()

            def recut(side):
                """The same file, read the other way: nine slots, or one card."""
                source = picks.source(side)
                if not source:
                    return
                load(side, source, as_sheet=picks.kind(side) != "sheet")

            def choose_source(side):
                """Where the replacement pictures are, asked once per side."""
                picked = filedialog.askopenfilename(
                    title="Where are the new %s pictures?" % side,
                    initialdir=app.settings.get("scan_dir", str(BASE)),
                    filetypes=[("Scans and pictures",
                                "*.jpg *.jpeg *.png *.webp *.bmp *.tif "
                                "*.tiff"),
                               ("All files", "*.*")])
                if not picked:
                    hint.configure(text="No file was chosen; the pictures "
                                        "already clicked are kept.")
                    return
                app.settings["scan_dir"] = str(Path(str(picked)).parent)
                load(side, str(picked))

            def paint(side):
                """The strip: every picture on it, drawn and clickable."""
                strip = strips[side]
                for child in strip["strip"].winfo_children():
                    child.destroy()
                strip["cells"].clear()
                if not picks.tiles(side):
                    ttk.Label(strip["strip"], text="Nothing chosen yet - press "
                              "\"%s\"." % CHOOSE_WORDS[side],
                              style="Dim.TLabel").pack(anchor="w")
                    return
                for line in photo_thumbs.rows(picks.tiles(side), columns):
                    row = ttk.Frame(strip["strip"])
                    row.pack(anchor="w", pady=2)
                    for tile in line:
                        key = str(tile.get("path"))
                        cell = tk.Frame(row, highlightthickness=1,
                                        highlightbackground="#d8dce2")
                        cell.pack(side="left", padx=4)
                        picture = keep.get(key)
                        if picture is None:
                            try:
                                picture = photo_thumbs.as_photo(
                                    thumbs.get(key))
                            except Exception:   # noqa: BLE001 - a bonus
                                picture = None
                            if picture is not None:
                                keep[key] = picture
                        if picture is not None:
                            picture_label = ttk.Label(cell, image=picture)
                        else:
                            #  No image support (or an unreadable tile): the
                            #  same choices as words, never an empty grid.
                            picture_label = ttk.Label(
                                cell, text=photo_thumbs.describe(tile),
                                wraplength=92, justify="left")
                        picture_label.pack(padx=2, pady=(2, 0))
                        note = ttk.Label(cell,
                                         text=photo_thumbs.caption(tile),
                                         style="Dim.TLabel", wraplength=92)
                        note.pack(padx=2, pady=(0, 2))
                        for widget in (cell, picture_label, note):
                            widget.bind(
                                "<Button-1>",
                                lambda _event, s=side, k=key:
                                clicked(s, k))
                        strip["cells"][key] = (cell, note)
                mark(side)

            def mark(side):
                """Show which picture on this strip is the chosen one."""
                strip = strips[side]
                chosen_key = picks.chosen(side)
                tiles = {str(tile.get("path")): tile
                         for tile in picks.tiles(side)}
                for key, (cell, note) in strip["cells"].items():
                    picked = key == chosen_key
                    cell.configure(
                        highlightbackground="#2f6fd0" if picked else "#d8dce2",
                        highlightthickness=3 if picked else 1)
                    words = photo_thumbs.caption(tiles.get(key) or {})
                    if picked:
                        badge = ("FRONT" if side == "front" else "BACK")
                        if picks.offered(side):
                            badge += " (offered)"
                        words = ("%s - %s" % (badge, words) if words
                                 else badge)
                    note.configure(text=words)

            def clicked(side, key):
                """One click on one picture: pick it, unpick it, or refuse it."""
                before = picks.chosen(side)
                picks.pick(side, key)
                if side == "back" and key == picks.front:
                    hint.configure(
                        text="That is the front picture. A card's two photos "
                             "cannot be the same file, so choose another "
                             "picture for the back.")
                elif picks.chosen(side) or before == key:
                    hint.configure(text="")
                paint(side)
                if side == "front":
                    paint("back")
                refresh()

            def refresh():
                """The two lines and the button that decide the whole thing."""
                chosen_line.configure(
                    text=picks.summary() or "No picture clicked yet.")
                replace_btn.configure(
                    text=picks.button_words(),
                    state="normal" if picks.ready() else "disabled")
                missing_line.configure(text=picks.missing())

            def use_them():
                if not picks.ready():
                    return
                answer["slots"] = picks.slots()
                answer["paths"] = picks.paths()
                answer["sources"] = {side: picks.source(side)
                                     for side in photo_pick.SIDES}
                top.destroy()

            def preload():
                """The same two sheets as last time - else ask where they are.

                Replacing nine cards from one sitting means the same two scans
                nine times, so they are offered without a question. The first
                card of a sitting is the other way round: the window asks,
                which is what "where are the replacement pictures" means.
                """
                loaded = False
                for side in photo_pick.SIDES:
                    if side == "back" and not can_back:
                        continue
                    source = str(remembered.get(side) or "")
                    if source and Path(source).is_file():
                        load(side, source)
                        loaded = True
                if not loaded:
                    choose_source("front")

            section("front")
            section("back")
            hint = ttk.Label(body, text="", style="Dim.TLabel",
                             wraplength=width - 60, justify="left")
            hint.pack(anchor="w", pady=(2, 0))
            missing_line = ttk.Label(body, text="", style="Dim.TLabel",
                                     wraplength=width - 60, justify="left")
            missing_line.pack(anchor="w")

            buttons = ttk.Frame(top)
            buttons.pack(fill="x", padx=12, pady=(2, 10))
            replace_btn = ttk.Button(buttons, text=picks.button_words(),
                                     style="Task.TButton", command=use_them,
                                     state="disabled")
            replace_btn.pack(side="right")
            add_tooltip(replace_btn,
                        "Square the clicked pictures and show them in one "
                        "window with one button - the front at position 1 of "
                        "the listing's photos, the back at 2, and nothing else "
                        "on the listing touched")
            ttk.Button(buttons, text="Cancel", command=top.destroy).pack(
                side="right", padx=8)
            chosen_line = ttk.Label(buttons, text="No picture clicked yet.",
                                    style="Dim.TLabel",
                                    wraplength=max(240, width - 300),
                                    justify="left")
            chosen_line.pack(side="left")

            paint("front")
            paint("back")
            refresh()
            attach_tooltips(top)
            top.protocol("WM_DELETE_WINDOW", top.destroy)
            #  The window paints before the sheets are read: two scans are a
            #  second of work on a slow laptop, and a window that shows nothing
            #  until it is done reads as a hung program.
            try:
                top.after(60, preload)
            except Exception:             # noqa: BLE001 - a window is a bonus
                pass
            app.wait_window(top)
            if not answer["slots"]:
                return None
            return answer

        def review(prepared):
            """The pictured window: the squared pictures, one button."""
            slots = prepared["slots"]
            both = len(slots) == len(cs_picture.SLOTS)
            top = tk.Toplevel(app)
            top.title("Use these pictures?" if both else "Use this picture?")
            top.transient(app)
            top.geometry("780x720")
            top.grab_set()
            body = ttk.Frame(top)
            body.pack(fill="both", expand=True, padx=12, pady=(12, 4))
            ttk.Label(body, text=title, font=("", 10, "bold"),
                      wraplength=730, justify="left").pack(anchor="w")
            keep = []
            gallery = ttk.Frame(body)
            gallery.pack(anchor="w", pady=(6, 2))
            for side in slots:
                squared = prepared["squared"][side]
                cell = ttk.Frame(gallery)
                cell.pack(side="left", padx=(0, 16))
                ttk.Label(cell, text="FRONT" if side == "front" else "BACK",
                          font=("", 9, "bold")).pack(anchor="w")
                draw_picture(cell, squared["path"], keep)
                if squared.get("padded"):
                    size = "%dx%d padded to %dx%d on white" % (
                        tuple(squared["before"]) + tuple(squared["after"]))
                else:
                    size = "already square at %dx%d, so nothing was added" % tuple(
                        squared["after"])
                ttk.Label(cell, text="%s - %s"
                          % (Path(str(squared["path"])).name, size),
                          style="Dim.TLabel", wraplength=310,
                          justify="left").pack(anchor="w")
            for line in cs_picture.review_lines(
                    title,
                    cs_picture.BOTH if both else slots[0],
                    prepared["rows"], prepared["current"]):
                ttk.Label(body, text=line, wraplength=730, justify="left"
                          ).pack(anchor="w", pady=(5, 0))
            answer = {"use": False}

            def use_it():
                answer["use"] = True
                top.destroy()

            buttons = ttk.Frame(top)
            buttons.pack(fill="x", padx=12, pady=(4, 12))
            ttk.Button(buttons, text="Cancel", command=top.destroy).pack(
                side="right")
            use_btn = ttk.Button(
                buttons, text="Use these pictures" if both else
                "Use this picture", command=use_it)
            use_btn.pack(side="right", padx=8)
            add_tooltip(use_btn,
                        "Squaring was already done; this hands the files to "
                        "the plugin, which hosts them on CanadianShopper and "
                        "puts them at position 1 (front) and 2 (back)")
            top.protocol("WM_DELETE_WINDOW", top.destroy)
            attach_tooltips(top)
            app.wait_window(top)
            if answer["use"]:
                write(prepared)
            else:
                say("The pictures were not confirmed, so nothing was written.",
                    "dim")

        def write(prepared):
            """Squared and confirmed: pair the files, then let the plugin place them."""
            slots = tuple(prepared["slots"])
            summary.configure(text="Preparing the pictures for the plugin...")

            def work():
                #  A back on its own is paired with the front this listing
                #  shows now, and fetching that is a network call - so it is
                #  off the window thread like every other slow call.
                front_copy = None
                if "back" in slots and "front" not in slots:
                    cookie = load_cookie_text() or ""
                    front_copy = cs_picture.download(
                        prepared["current"], prepared["folder"],
                        prepared["pair"],
                        fetch=lambda url: cs_products.fetch_bytes(
                            url, cookie=cookie))
                return cs_picture.prepare_pair(
                    prepared["folder"], prepared["pair"],
                    front_picture=(prepared["squared"]["front"]["path"]
                                   if "front" in slots else None),
                    back_picture=(prepared["squared"]["back"]["path"]
                                  if "back" in slots else None),
                    current_front=front_copy)

            def ready(written, failure):
                if failure is not None:
                    say(cs_picture.words_or_nothing(failure), "err")
                    summary.configure(text="The pictures could not be "
                                           "prepared.")
                    return
                say("Handing %s to the plugin, which hosts them on "
                    "CanadianShopper and puts the front at position 1%s..."
                    % (cs_picture.slots_words(slots),
                       " and the back at 2" if "back" in slots else ""),
                    "cmd")
                summary.configure(text="Replacing %s..."
                                  % cs_picture.slots_words(slots))

                def after(rc):
                    #  The run has read and written the gallery, so what the
                    #  read before it proved is spent.
                    app._photo_read = None
                    words = cs_picture.done_words(
                        rc, cs_picture.BOTH if len(slots) == 2 else slots[0],
                        title)
                    say(words, "ok" if rc == 0 else "err")
                    summary.configure(text=words)
                    #  A gallery list on screen is stale the moment a photo is
                    #  replaced, and a stale list is how the wrong row is
                    #  picked.
                    if on_done is not None and rc == 0:
                        on_done()

                app.run_tool(
                    TOOL_ACTION(CS_PHOTO_REPLACE) or "cs-image-sync.py",
                    cs_picture.args(title, written["front"],
                                    written.get("back"), CS_COOKIE_FILE),
                    "Replace this listing's pictures",
                    cwd=app.settings.get("pipeline_dir", str(WORK)),
                    on_done=after)

            in_background(app, work, ready)

        def found(answer, error):
            """What the listing shows now, then the pictures that replace it."""
            answer = answer or {}
            if error is not None:
                say("The listing could not be read: %s. Nothing was written."
                    % error, "err")
                return
            current = str(answer.get("current") or "")
            rows = answer.get("gallery")
            #  What this read proved is kept for the run, so that if the plugin
            #  asks which photo is the old back and the read found none, the
            #  app answers instead of asking a question with no right answer in
            #  it (see _known_old_back). A gallery nobody could read keeps None:
            #  "unknown" and "empty" must never be the same answer.
            app._photo_read = {"title": title, "current": current,
                               "rows": rows}
            if rows is None:
                #  The gallery could not be read: the front is still knowable
                #  from the record and the plugin reads the gallery itself, so
                #  the pictures can still be replaced - but the window must not
                #  claim to know what the back is.
                say("%s The plugin reads the gallery itself, so a picture can "
                    "still be replaced." % (answer.get("gallery_why")
                                            or "The gallery could not be "
                                            "read."), "dim")
                rows = ()
            back_now = cs_picture.back_url(rows, current)
            picked = choose_pictures(current, back_now)
            if picked is None:
                say("No picture was chosen, so nothing was written.", "dim")
                return
            slots = tuple(picked["slots"])
            pair = cs_picture.pair_name(current, title)
            if not pair:
                say("This listing has no front photo and no title to name one "
                    "from, so the plugin could not be told which card the "
                    "pictures belong to. Nothing was written.", "err")
                return
            #  The pair's format is decided by the front the listing shows now,
            #  so two pictures from two different scans still come out as one
            #  pair with one extension.
            say("Squaring %s..." % cs_picture.slots_words(slots), "dim")
            summary.configure(text="Squaring %s..."
                              % cs_picture.slots_words(slots))

            def work():
                #  Squaring reads and re-encodes files, which is slow enough on
                #  a big scan to freeze the window, so it is off the window
                #  thread like every other slow call.
                squared = {}
                for side in slots:
                    squared[side] = cs_picture.square_file(
                        picked["paths"][side], folder, pair, side,
                        like=current)
                return {"squared": squared, "folder": folder, "pair": pair,
                        "slots": slots, "current": current, "rows": rows,
                        "sources": picked["sources"]}

            def squared(prepared, failure):
                if failure is not None:
                    say(cs_picture.words_or_nothing(failure), "err")
                    summary.configure(text="The pictures could not be "
                                           "squared.")
                    return
                #  The next card in the same sitting is usually on the same
                #  two sheets, so they are offered again rather than asked for.
                for side, source in (prepared.get("sources") or {}).items():
                    if source:
                        remembered[side] = source
                review(prepared)

            in_background(app, work, squared)

        in_background(app, look_at(item, listing_id), found)

    proof_row = ttk.Frame(box)
    proof_row.pack(anchor="w", pady=(4, 0))
    ttk.Label(proof_row, text="Prove a field can be written:").pack(side="left")
    proof_var = tk.StringVar(master=proof_row,
                             value=cs_proof.field_label("priceCad"))
    proof_box = ttk.Combobox(proof_row, textvariable=proof_var,
                             state="readonly", width=14,
                             values=cs_proof.labels())
    proof_box.pack(side="left", padx=(6, 0))
    prove_btn = ttk.Button(proof_row, text="Write the proof",
                           command=prove_field)
    prove_btn.pack(side="left", padx=(6, 0))
    add_tooltip(prove_btn, TOOLTIPS["Write the proof"])
    #  The same proof, done as one job: a person asking "can this app write
    #  to this listing" should not have to answer it six times.
    prove_all_btn = ttk.Button(proof_row, text="Prove every field...",
                               style="Task.TButton",
                               command=prove_everything)
    prove_all_btn.pack(side="left", padx=(8, 0))
    add_tooltip(prove_all_btn, TOOLTIPS["Prove every field..."])
    #  The gallery as an ordinary edit: the proof adds a row and takes that
    #  same row off again, which is not what a person asking for a second
    #  photo wants - so this is the one button that *keeps* what it writes.
    gallery_btn = ttk.Button(proof_row, text="Add a photo to the gallery...",
                             command=add_gallery)
    gallery_btn.pack(side="left", padx=(8, 0))
    add_tooltip(gallery_btn, TOOLTIPS["Add a photo to the gallery..."])
    #  Taking one off again, by the row's own id: a photo added by mistake has
    #  to be removable, and a gallery nobody can edit is the defect this whole
    #  line of work started from.
    remove_gallery_btn = ttk.Button(proof_row,
                                    text="Remove a photo from the gallery...",
                                    command=remove_gallery)
    remove_gallery_btn.pack(side="left", padx=(8, 0))
    add_tooltip(remove_gallery_btn,
                TOOLTIPS["Remove a photo from the gallery..."])
    #  The third way to change a listing's photos, and the one the other two
    #  could not do: a picture that is not on the site, in the batch or in a
    #  paste box at all. It is squared here and hosted by the plugin, so the
    #  seller never has to square a file by hand and upload it in a dashboard.
    picture_btn = ttk.Button(proof_row,
                             text="Replace this listing's pictures...",
                             command=replace_with_picture)
    picture_btn.pack(side="left", padx=(8, 0))
    add_tooltip(picture_btn,
                TOOLTIPS["Replace this listing's pictures..."])

    list_frame = ttk.Frame(box)
    #  Multi-select: every state change works on every row clicked, and a plain
    #  click still replaces the selection the way it always did.
    listing = tk.Listbox(list_frame, height=9, exportselection=False,
                         selectmode="extended")
    scroll = ttk.Scrollbar(list_frame, orient="vertical",
                           command=listing.yview)
    listing.configure(yscrollcommand=scroll.set)
    listing.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")

    actions = ttk.Frame(box)
    first_row = ttk.Frame(actions)
    first_row.pack(anchor="w")
    edit_btn = ttk.Button(first_row, text="Edit the selected listing...",
                          style="Task.TButton", command=edit_selected)
    edit_btn.pack(side="left")
    add_tooltip(edit_btn,
                "Change the selected listing's title, price or stock on "
                "CanadianShopper; only the fields you change are sent, and "
                "your website is not touched")
    on_sale_btn = ttk.Button(first_row, text="Put on sale",
                             command=lambda: set_state("active"))
    on_sale_btn.pack(side="left", padx=6)
    add_tooltip(on_sale_btn, TOOLTIPS["Put on sale"])
    archive_btn = ttk.Button(first_row, text="Archive",
                             command=lambda: set_state("archived"))
    archive_btn.pack(side="left")
    add_tooltip(archive_btn, TOOLTIPS["Archive"])
    #  Deleting is not a state and not a field: the record itself goes. It is
    #  the one action here that cannot be undone from this app, so it asks for
    #  the word DELETE beside the listings it would delete.
    delete_btn = ttk.Button(first_row, text="Delete the selected listing...",
                            command=delete_selected)
    delete_btn.pack(side="left", padx=6)
    add_tooltip(delete_btn, TOOLTIPS["Delete the selected listing..."])
    second_row = ttk.Frame(actions)
    second_row.pack(anchor="w", pady=(3, 0))
    open_btn = ttk.Button(second_row,
                          text="Open the selected listing on CanadianShopper",
                          command=open_listing)
    open_btn.pack(side="left")
    add_tooltip(open_btn,
                "Open the selected listing's own page on CanadianShopper, for "
                "the details this panel does not edit - its description and "
                "photos; nothing is changed")

    summary = ttk.Label(box, text="Nothing read yet.", style="Dim.TLabel",
                        wraplength=680, justify="left")
    summary.pack(anchor="w", pady=(3, 0))

    panel_note(parent, (
        "Search the whole CanadianShopper catalogue by card name - the words "
        "you remember, not the exact title - or leave the box empty and pick a "
        "state to work through the archived listings one by one. Every row is "
        "numbered and reads card, state, stock, price and SKU. Click one row "
        "and Edit the selected listing... opens all of its details at once - "
        "title, price, quantity in stock and state - filled with what they are "
        "now, so a card can be repriced and archived in the same visit. Ctrl-"
        "click (or Shift-click) several rows and the two state buttons - Put "
        "on sale and Archive - move every one of them in a single confirmed "
        "run: every listing is named before anything is sent, and one that "
        "cannot be sent stops the change rather than half-doing it. The "
        "confirmation names every field that changes, only the changed fields "
        "are sent, and nothing on your website is touched. A listing that "
        "should not exist on the shop at all is deleted with Delete the "
        "selected listing... - the record itself, not a field: it is read "
        "first, deleted, and read again, the word DELETE is typed beside the "
        "listings it will delete, and a site that only bins a listing says so "
        "rather than being reported as a deletion. Editing a listing "
        "needs plugin %s or newer; reading needs the stock reader (1.0.25+ "
        "reports the archived ones too)." % CS_LISTING_UPDATE_VERSION))

    #  The last read is already on disk, so opening the panel is not an empty
    #  box: a search works before anything is read again.
    if (BASE / "cs-stock.json").is_file():
        cached = stock_compare.read_stock_file(BASE / "cs-stock.json")
        if cached:
            #  Which read wrote this list, if anything beside it still says.
            #  A record that describes a different read - the count or the
            #  write time disagrees - is not used to judge this one: the
            #  comparison used to write the list without a record, so a stale
            #  one can sit beside it and would otherwise be read as an edit
            #  read that came back without ids.
            meta = read_meta()
            known = stock_compare.record_matches(
                BASE / "cs-stock.json", meta, len(cached))
            state["skipped"] = (bool(meta.get("skipped_lookups")) if known
                                else None)
            read_by = str(meta.get("plugin") or "") if known else ""
            installed = plugin_version()
            note = ("%d listings from the last read. Press \"Read "
                    "CanadianShopper's listings\" to refresh them."
                    % len(cached))
            if state["skipped"]:
                #  The comparison's own read: it was asked to skip the product
                #  lookups, so nothing on this list can be archived or edited
                #  from here until this panel reads it. Saying that on the line
                #  is the difference between "press Read" and a label that has
                #  to be explained by a defect report.
                note = ("%d listings from the comparison's last read, which "
                        "skips the product lookups - so no row here has a "
                        "product id and Archive, Put on sale and Edit will "
                        "read the listings first. Press \"Read "
                        "CanadianShopper's listings\" for a list an edit can "
                        "use." % len(cached))
                say("The list on screen is the comparison's read: it was "
                    "asked to skip the per-listing product lookups, so no row "
                    "carries a product id. That is the flag working, not the "
                    "plugin failing - and nothing here is a defect to report. "
                    "Reading the listings from this panel fills them in.",
                    "dim")
            elif read_by and installed and read_by != installed:
                #  A list read by an older plugin is not wrong, it is old -
                #  and an older one may not know each listing's product id,
                #  which is what an edit needs.
                note = ("%d listings from the last read, read by plugin %s; "
                        "%s is installed. Press \"Read CanadianShopper's "
                        "listings\" so the list is the current one."
                        % (len(cached), read_by, installed))
            elif state["skipped"] is None:
                #  No record - or one that describes another read. A list with
                #  no product id on any row is still not a reader to report:
                #  the comparison's own read has none by design, and it used to
                #  leave no record behind. The read from this panel settles it.
                note = ("%d listings from a read that is not recorded beside "
                        "them, so which read wrote them cannot be told. Press "
                        "\"Read CanadianShopper's listings\" for a list an "
                        "edit can use." % len(cached))
                if cs_edit.nothing_editable(cached):
                    say("No record beside this list says which read wrote it, "
                        "and no row carries a product id - so nothing here is "
                        "a report about the plugin either: the comparison's "
                        "own read is written without ids on purpose. Reading "
                        "the listings from this panel settles it.", "dim")
            load(cached, note)


def build_plugins(parent, app):
    panel_header(parent, app, "plugins")
    box = ttk.Frame(parent)
    box.pack(fill="both", expand=True)
    panel_note(parent, (
        "Plugins are optional code packages. Install only ZIPs from a "
        "source you trust; a plugin can access files and accounts available "
        "to this Windows user. The app checks metadata but does not sandbox "
        "plugin code."))

    listing = ttk.Frame(box)
    listing.pack(fill="both", expand=True, pady=(2, 8))

    def refresh():
        for child in listing.winfo_children():
            child.destroy()
        plugins = PLUGIN_MANAGER.list_plugins()
        if not plugins:
            ttk.Label(listing, text="No plugins installed.",
                      style="Dim.TLabel").pack(anchor="w", pady=4)
            return
        for plugin in plugins:
            card = ttk.LabelFrame(listing, text=plugin["name"], padding=8)
            card.pack(fill="x", pady=4)
            status = ("Enabled" if plugin["enabled"] else "Disabled")
            if not plugin["compatible"]:
                status = "Needs attention"
            details = "%s  |  version %s  |  %s" % (
                plugin["id"], plugin.get("version") or "?", status)
            ttk.Label(card, text=details, style="Dim.TLabel").pack(anchor="w")
            if plugin.get("description"):
                ttk.Label(card, text=plugin["description"], wraplength=760,
                          justify="left").pack(anchor="w", pady=(3, 2))
            if not plugin["compatible"]:
                ttk.Label(card, text=plugin.get("error", "Invalid plugin"),
                          foreground="#a00000", wraplength=760,
                          justify="left").pack(anchor="w", pady=2)
            else:
                caps = ", ".join(plugin.get("capabilities", [])) or "No actions declared"
                ttk.Label(card, text="Actions: " + caps,
                          style="Dim.TLabel").pack(anchor="w", pady=(2, 4))
            buttons = ttk.Frame(card)
            buttons.pack(anchor="w")
            if plugin["compatible"]:
                next_enabled = not plugin["enabled"]
                ttk.Button(
                    buttons,
                    text="Enable" if next_enabled else "Disable",
                    command=lambda pid=plugin["id"], value=next_enabled:
                        change_enabled(pid, value)).pack(side="left")
            ttk.Button(
                buttons, text="Remove...",
                command=lambda pid=plugin["id"]: remove_plugin(pid)
                ).pack(side="left", padx=6)

    def install_zip():
        path = filedialog.askopenfilename(
            title="Choose a trusted Alex Collect plugin ZIP",
            filetypes=[("Plugin ZIP", "*.zip"), ("All files", "*.*")])
        if not path:
            return
        if not messagebox.askyesno(
                "Install plugin code?",
                "Only install a plugin from a source you trust. Plugin code "
                "runs with your account's permissions and is not sandboxed.\n\n"
                "Install this package?", parent=parent.winfo_toplevel()):
            return
        try:
            plugin = PLUGIN_MANAGER.install_zip(path)
        except Exception as exc:
            messagebox.showerror("Plugin not installed", str(exc),
                                 parent=parent.winfo_toplevel())
            return
        if plugin["id"] == CS_PLUGIN_ID:
            # Prevent the legacy v2.20 app-root copy from taking precedence
            # after the managed plugin has been installed.
            try:
                (BASE / "addon-canadianshopper.txt").unlink()
            except FileNotFoundError:
                pass
        refresh()
        messagebox.showinfo(
            "Plugin installed",
            "%s %s is installed. Restart Alex Collect to activate its "
            "actions." % (plugin["name"], plugin["version"]),
            parent=parent.winfo_toplevel())

    def change_enabled(plugin_id, enabled):
        try:
            plugin = PLUGIN_MANAGER.set_enabled(plugin_id, enabled)
        except PluginError as exc:
            messagebox.showerror("Could not update plugin", str(exc),
                                 parent=parent.winfo_toplevel())
            refresh()
            return
        refresh()
        messagebox.showinfo(
            "Plugin status saved",
            "%s will be %s after you restart Alex Collect." %
            (plugin["name"], "enabled" if enabled else "disabled"),
            parent=parent.winfo_toplevel())

    def remove_plugin(plugin_id):
        plugin = next((item for item in PLUGIN_MANAGER.list_plugins()
                       if item["id"] == plugin_id), None)
        if plugin is None:
            messagebox.showerror("Could not remove plugin",
                                 "Plugin is no longer installed.",
                                 parent=parent.winfo_toplevel())
            refresh()
            return
        version = plugin.get("version") or "(invalid package)"
        if not messagebox.askyesno(
                "Remove plugin?",
                "Remove %s %s? This deletes its installed code, but not "
                "separate app data or settings." %
                (plugin["name"], version),
                parent=parent.winfo_toplevel()):
            return
        try:
            PLUGIN_MANAGER.remove(plugin_id)
        except (PluginError, OSError) as exc:
            messagebox.showerror("Could not remove plugin", str(exc),
                                 parent=parent.winfo_toplevel())
            return
        refresh()
        messagebox.showinfo(
            "Plugin removed", "Restart Alex Collect to update its available actions.",
            parent=parent.winfo_toplevel())

    controls = ttk.Frame(box)
    controls.pack(anchor="w", pady=(4, 0))
    ttk.Button(controls, text="Install from ZIP...", style="Task.TButton",
               command=install_zip).pack(side="left")
    ttk.Button(controls, text="Open plugins folder",
               command=lambda: open_path(PLUGIN_MANAGER.root)).pack(
                   side="left", padx=8)
    ttk.Button(controls, text="Refresh list", command=refresh).pack(side="left")
    ttk.Label(box, text="Plugins are stored in your per-user Alex Collect data folder.",
              style="Dim.TLabel").pack(anchor="w", pady=(6, 0))
    refresh()


def build_checklist(parent, app):
    panel_header(parent, app, "checklist")
    box = ttk.Frame(parent)
    box.pack(fill="x")
    row = ttk.Frame(box)
    row.pack(anchor="w", pady=4)
    ttk.Button(row, text="Open the checklist viewer (tick things off)",
               style="Task.TButton",
               command=lambda: ChecklistViewer(app)).pack(side="left")
    row2 = ttk.Frame(box)
    row2.pack(anchor="w", pady=(4, 0))
    ttk.Button(row2, text="What is outstanding? (--status)",
               command=lambda: app.run_tool(
                   "sold-everywhere.py", ["--status", "--checklist",
                                          str(CHECKLIST)],
                   "What is still outstanding",
                   cwd=app.settings.get("pipeline_dir", str(WORK)))
               ).pack(side="left")
    ttk.Button(row2, text="Open the CSV file",
               command=lambda: open_path(CHECKLIST)).pack(side="left", padx=8)


def build_zerostock(parent, app):
    panel_header(parent, app, "zerostock")
    box = ttk.Frame(parent)
    box.pack(fill="x")

    def go(apply):
        args = ["--zero-stock"] + (["--apply", "--gui-dialogs"] if apply
                                    else [])
        app.run_tool("sold-cards.py", args,
                     "Archive listings at 0 - " + ("APPLY" if apply else
                                                   "preview"),
                     cwd=app.settings.get("pipeline_dir", str(WORK)))

    row = ttk.Frame(box)
    row.pack(anchor="w", pady=4)
    ttk.Button(row, text="Preview: what sits at 0?", command=lambda: go(False)
               ).pack(side="left")
    ttk.Button(row, text="Archive them", command=lambda: go(True)).pack(
        side="left", padx=8)
    ttk.Button(box, text="Put one back on sale (--reactivate is in "
               "SoldCards.bat)", command=lambda: messagebox.showinfo(
                   "Reactivate",
                   "Reactivating needs a stock number per card, so it lives "
                   "in SoldCards.bat (menu 5) for now:\n\n"
                   "SoldCards.bat -> 5 -> the card -> the quantity.")
               ).pack(anchor="w")


def build_square(parent, app):
    panel_header(parent, app, "square")
    box = ttk.Frame(parent)
    box.pack(fill="x")

    def go(paths):
        app.run_tool("make-square.py", paths, "Square up photos",
                     cwd=app.settings.get("pipeline_dir", str(WORK)))

    row = ttk.Frame(box)
    row.pack(anchor="w", pady=4)

    def files():
        fs = filedialog.askopenfilenames(
            title="Choose photo(s) to square up",
            initialdir=app.settings.get("scan_dir", str(BASE)),
            filetypes=[("Images", "*.jpg *.jpeg *.png *.tif *.tiff "
                              "*.bmp *.webp"),
                       ("All files", "*.*")])
        if fs:
            go(list(fs))

    def folder():
        d = filedialog.askdirectory(
            title="Choose a folder of photos",
            initialdir=app.settings.get("scan_dir", str(BASE)))
        if d:
            go([d])

    ttk.Button(row, text="Pick photo(s)...", command=files).pack(side="left")
    ttk.Button(row, text="Pick a folder...", command=folder).pack(
        side="left", padx=8)


def build_ordertext(parent, app):
    """Paste a customer's list of cards and turn it into a WooCommerce order.

    A customer texts a list; this matches each line to a real product and
    writes a draft order. Nothing is charged and no email is sent - the order
    lands in the dashboard as pending, for review, exactly like one typed by
    hand. Without API keys the order list opens and the pasted text is copied
    to the clipboard so it can be pasted into the dashboard.
    """
    panel_header(parent, app, "ordertext")
    box = ttk.Frame(parent)
    box.pack(fill="both", expand=True)

    text = tk.Text(box, height=11, wrap="word", font=("Consolas", 9))
    text.pack(fill="both", expand=True, pady=(2, 4))

    row = ttk.Frame(box)
    row.pack(fill="x")
    notes = getattr(parent, "_notes_frame", None) or box
    panel_note(parent, "Paste the list - one card per line. Numbering, "
               "bullets and a trailing price are ignored.")
    status = ttk.Label(notes, text="", style="Dim.TLabel", wraplength=760,
                       justify="left")
    status.pack(anchor="w", pady=(3, 0))

    def say(message, tag=None):
        """The status line, and the console when the message is worth keeping.

        The tag was added with the order sheet: which record a sheet was
        printed from, and whether a card arrived without its picture, is the
        sort of thing someone looks up afterwards rather than reads once.
        """
        try:
            status.configure(text=message)
        except Exception:
            pass
        if tag:
            try:
                app.console_line("Order: %s" % message, tag)
            except Exception:
                pass

    discount = tk.StringVar(value="")
    ttk.Label(row, text="Discount %:").pack(side="left")
    ttk.Entry(row, textvariable=discount, width=5).pack(side="left",
                                                       padx=(3, 14))
    ttk.Label(row, text="optional - one discount line on the order",
              style="Dim.TLabel").pack(side="left")

    # -- the pieces --------------------------------------------------------
    def discount_percent():
        """The discount as 0-100, or None when what was typed is unusable.

        None means "ask again": quietly charging full price because a box could
        not be read would be the worst possible outcome on a real order.
        """
        raw = str(discount.get() or "").strip().replace("%", "").strip()
        if not raw:
            return 0.0
        try:
            value = float(raw)
        except ValueError:
            return None
        if not 0 <= value <= 100:
            return None
        return value

    def confirm_order(question):
        """Ask before writing. A long list gets a scrollable window.

        A message box cannot hold 30 card names, and the whole point of the
        confirmation is that the user can read what is about to be created.
        """
        if len(question) < 1200 and question.count("\n") < 20:
            return messagebox.askyesno("Create the order?", question,
                                       parent=app)
        top = tk.Toplevel(app)
        top.title("Create the order?")
        top.transient(app)
        top.geometry("780x540")
        top.grab_set()
        body = ttk.Frame(top)
        body.pack(fill="both", expand=True, padx=8, pady=(8, 3))
        view = tk.Text(body, wrap="word", height=22, state="normal")
        scroll = ttk.Scrollbar(body, orient="vertical", command=view.yview)
        view.configure(yscrollcommand=scroll.set)
        view.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        view.insert("1.0", question)
        view.configure(state="disabled")
        result = {"ok": False}
        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=8, pady=6)
        ttk.Button(buttons, text="Create the order",
                   command=lambda: (result.update(ok=True), top.destroy())
                   ).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=top.destroy).pack(
            side="right", padx=8)
        top.protocol("WM_DELETE_WINDOW", top.destroy)
        attach_tooltips(top)
        app.wait_window(top)
        return result["ok"]

    def open_orders(site=""):
        url = woo_orders.orders_admin_url(
            site or read_woo_credentials()[0] or
            app.settings.get("woo_site_url", ""))
        if url:
            app.open_webpages([url])
        return url

    def copy_to_clipboard(lines):
        """Leave the list on the clipboard for pasting into the dashboard."""
        return to_clipboard(app, "\n".join(lines))

    def search_products(term, site, key, secret):
        """One product search, trimmed to what an order needs."""
        try:
            code, data = woo_get(site, "/wp-json/wc/v3/products",
                                 {"search": term, "per_page": 30}, key, secret)
        except Exception:
            return []
        if code != 200 or not isinstance(data, list):
            return []
        return [{"id": product.get("id"),
                 "name": (product.get("name") or "").strip(),
                 "price": product.get("price") or "",
                 "sku": (product.get("sku") or "").strip(),
                 "stock_status": product.get("stock_status") or ""}
                for product in data
                if isinstance(product, dict) and product.get("id")]

    def candidates_for(name, site, key, secret):
        """Every product worth showing for one pasted line."""
        found, seen = [], set()
        for term in woo_orders.search_terms(name):
            for product in search_products(term, site, key, secret):
                if product["id"] not in seen:
                    seen.add(product["id"])
                    found.append(product)
            if woo_orders.auto_pick(name, found):
                break
        return found

    def describe(product):
        """One list-row label: name, price, stock, match strength."""
        price = woo_orders.price_of(product)
        bits = [product.get("name") or "(untitled)"]
        if price is not None:
            bits.append("$%.2f" % price)
        if product.get("stock_status") == "outofstock":
            bits.append("OUT OF STOCK")
        return "   ".join(bits)

    def pick_card(name, candidates, site, key, secret):
        """Ask which product a line means. Product, "skip", or False to stop."""
        top = tk.Toplevel(app)
        top.title("Which card is this?")
        top.transient(app)
        top.geometry("760x360")
        top.grab_set()
        ttk.Label(top, text="Not sure which card this means:\n%s" % name,
                  wraplength=720, justify="left").pack(anchor="w", padx=8,
                                                       pady=(8, 4))
        ttk.Label(top, text="Pick the right one, or search again with other "
                            "words.", style="Dim.TLabel").pack(anchor="w",
                                                               padx=8)
        term = tk.StringVar(value=(woo_orders.search_terms(name) or [name])[0])
        search_row = ttk.Frame(top)
        search_row.pack(fill="x", padx=8, pady=4)
        entry = ttk.Entry(search_row, textvariable=term)
        entry.pack(side="left", fill="x", expand=True)
        listing = tk.Listbox(top, height=9, exportselection=False)
        listing.pack(fill="both", expand=True, padx=8)
        chosen = {"product": None, "stop": False, "shown": []}

        def show(products):
            chosen["shown"] = list(products)
            listing.delete(0, "end")
            for product in products:
                listing.insert("end", describe(product))
            if products:
                listing.selection_set(0)

        def do_search():
            show(search_products(term.get().strip(), site, key, secret))

        def use(*_event):
            picked = listing.curselection()
            if picked and chosen["shown"]:
                chosen["product"] = chosen["shown"][picked[0]]
            top.destroy()

        def skip():
            chosen["product"] = "skip"
            top.destroy()

        def stop():
            chosen["product"] = False
            top.destroy()

        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=8, pady=6)
        ttk.Button(buttons, text="Use this card", command=use).pack(
            side="right")
        ttk.Button(buttons, text="Skip this one", command=skip).pack(
            side="right", padx=8)
        ttk.Button(buttons, text="Cancel all", command=stop).pack(side="left")
        ttk.Button(buttons, text="Search", command=do_search).pack(side="left",
                                                                 padx=8)
        listing.bind("<Double-Button-1>", use)
        entry.bind("<Return>", lambda *_: do_search())
        show(candidates)
        attach_tooltips(top)
        app.wait_window(top)
        return chosen["product"]

    def ask_target(site, key, secret):
        """("new"|"existing", order_id) - or (None, None) when cancelled."""
        choice = messagebox.askyesnocancel(
            "New order or an existing one?",
            "Yes  - start a NEW order for these cards\n"
            "No   - add them to an order that already exists\n"
            "Cancel - stop here", parent=app)
        if choice is None:
            return None, None
        if choice:
            return "new", None
        answer = simpledialog.askstring(
            "Which order?", "Order number (the # shown in the order list):",
            parent=app)
        if answer is None:
            return None, None
        try:
            order_id = int(str(answer).strip().lstrip("#"))
        except ValueError:
            messagebox.showwarning("Not an order number",
                                   "%r is not an order number." % answer,
                                   parent=app)
            return None, None
        try:
            order = woo_orders.read_order(site, key, secret, order_id)
        except woo_orders.OrderError as exc:
            messagebox.showwarning("Could not open that order", exc.message,
                                   parent=app)
            return None, None
        return "existing", order

    def confirm_text(plan, skipped, target, order, percent):
        """What is about to happen, in the words the user can check."""
        estimate = woo_orders.estimate_total(plan, percent)
        lines = ["%d lines read: %d matched, %d skipped." %
                 (len(plan) + len(skipped), len(plan), len(skipped)), ""]
        if target == "existing":
            lines.append("Added to order #%s, which already holds %d card(s)."
                         % (order.get("number") or order.get("id"),
                            len(order.get("line_items") or [])))
        else:
            lines.append("A new order will hold:")
        lines.append("")
        merged = woo_orders.merge_duplicates(plan)
        for item in merged[:22]:
            price = woo_orders.price_of(item.get("product") or {})
            lines.append("  %-2d  %s%s" % (
                item["quantity"], (item.get("product") or {}).get(
                    "name", "(untitled)"),
                "" if price is None else "   $%.2f" % price))
        if len(merged) > 22:
            lines.append("  ... and %d more" % (len(merged) - 22))
        lines.append("")
        if estimate["priced"]:
            lines.append("Subtotal  $%.2f" % estimate["subtotal"])
            if estimate["discount"]:
                lines.append("Discount %g%%  -$%.2f" % (percent,
                                                       estimate["discount"]))
            lines.append("Total     $%.2f" % estimate["total"])
        if estimate["unpriced"]:
            lines.append("(%d card(s) have no price on the website)"
                         % estimate["unpriced"])
        if skipped:
            lines.append("")
            lines.append("Not on the website (left out):")
            for name in skipped[:10]:
                lines.append("  %s" % name)
            if len(skipped) > 10:
                lines.append("  ... and %d more" % (len(skipped) - 10))
        lines.append("")
        lines.append("Nothing is charged and no email is sent. Continue?")
        return "\n".join(lines)

    def finish(target, order, site, key, secret, percent, names):
        """Look the lines up, ask about the unclear ones, then write."""
        say("Looking up %d cards..." % len(names))
        pairs = []

        def work():
            for index, name in enumerate(names, 1):
                try:
                    found = candidates_for(name, site, key, secret)
                except Exception:
                    #  A lookup that fails is not a match; the picker below
                    #  still lets the line be searched by hand.
                    found = []
                pairs.append((name, found))
                app.after(0, lambda i=index, n=name: say(
                    "Looked up %d of %d: %s" % (i, len(names), n[:50])))
            app.after(0, lambda: assemble(pairs))

        def assemble(pairs):
            plan, skipped = [], []
            for name, candidates in pairs:
                product = woo_orders.auto_pick(name, candidates)
                if product is None:
                    picked = pick_card(name, candidates, site, key, secret)
                    if picked is False:
                        say("Cancelled - nothing was sent.")
                        return
                    if picked == "skip" or picked is None:
                        skipped.append(name)
                        continue
                    product = picked
                plan.append({"product_id": product["id"], "quantity": 1,
                             "line": name, "product": product})
            say("")
            if not plan:
                messagebox.showinfo(
                    "Nothing matched",
                    "None of those lines matched a card on the website, so "
                    "no order was created.", parent=app)
                return
            #  Two lines asking for the same card become one row of quantity 2,
            #  so the order reads the way a person would write it.
            plan = woo_orders.merge_duplicates(plan)
            question = confirm_text(plan, skipped, target, order, percent)
            if not confirm_order(question):
                say("Cancelled - nothing was sent.")
                return
            say("Writing the order...")
            try:
                if target == "existing":
                    result = woo_orders.add_to_order(
                        site, key, secret, order["id"], plan,
                        discount_percent=percent)
                else:
                    result = woo_orders.create_order(
                        site, key, secret, plan, discount_percent=percent)
            except woo_orders.OrderError as exc:
                messagebox.showerror("The order was not written", exc.message,
                                     parent=app)
                app.console_line("Order: %s" % exc.message, "err")
                say("The order was not written.")
                return
            number = result.get("number") or result.get("id")
            app.console_line("Order #%s written on the website (%d cards%s)."
                             % (number, len(result.get("line_items") or []),
                                ", %d skipped" % len(skipped) if skipped
                                else ""), "ok")
            say("Order #%s is ready - opening it now. The Print an order "
                "panel prints its sheet." % number)
            url = woo_orders.order_edit_url(site, result.get("id"))
            if url:
                app.open_webpages([url])

        threading.Thread(target=work, daemon=True).start()

    def start():
        names = woo_orders.parse_card_list(text.get("1.0", "end"))
        if not names:
            messagebox.showinfo(
                "Paste a list first",
                "Paste the customer's list into the box, one card per line.",
                parent=app)
            return
        site, key, secret = read_woo_credentials()
        if not (site and key and secret):
            copied = copy_to_clipboard(names)
            open_orders(app.settings.get("woo_site_url", ""))
            messagebox.showinfo(
                "Order list opened",
                "%d card names read.\n\nNo website API keys are saved, so the "
                "order list is open instead%s." % (
                    len(names), " and the list is on your clipboard - paste it "
                    "into the order's card search" if copied else ""),
                parent=app)
            return
        percent = discount_percent()
        if percent is None:
            messagebox.showwarning(
                "Discount not understood",
                "Type a number between 0 and 100 in the discount box, or "
                "leave it empty to charge full price.", parent=app)
            return
        target, order = ask_target(site, key, secret)
        if target is None:
            say("Cancelled - nothing was sent.")
            return
        finish(target, order, site, key, secret, percent, names)

    ttk.Button(row, text="Build the order", command=start).pack(side="right")
    ttk.Button(row, text="Open the order list",
               command=lambda: open_orders()).pack(side="right", padx=8)


def quote_folder(app):
    """Where quotes are saved: the chosen folder, or ``app/quotes``."""
    chosen = str(app.settings.get("quotes_dir") or "").strip()
    if chosen:
        return Path(chosen)
    return quote_model.folder_for(BASE)


def order_folder(app):
    """Where an order's sheet is saved: ``orders`` beside the quotes."""
    return Path(str(quote_folder(app))) / "orders"


def quote_look(app):
    """The look the quote panel saved, for a sheet printed without a quote."""
    return {"company": app.settings.get("quote_company", "") or "",
            "contact": app.settings.get("quote_contact", "") or "",
            "color": app.settings.get("quote_color", "") or DEFAULT_QUOTE_COLOR,
            "logo": app.settings.get("quote_logo", "") or ""}


def write_order_sheet(app, parent, quote=None, order=None, say=None,
                      open_it=True):
    """Draw an order as a PDF - the quote's paper, with a picture per card.

    The order's own facts win when there is one; a quote fills in the rest, so
    the same call prints the sheet for an order that was just written, an order
    read back by its number, or a quote whose order the website will not hand
    over. The pictures are downloaded first (cached in the documents folder, so
    a reprint reads no shop at all), which is the slow part, so it runs off the
    window thread and reports back on it.
    """
    sheet = order_pdf.document(quote=quote, order=order, look=quote_look(app),
                               currency=app.settings.get("currency_prefix",
                                                         "") or "")
    if not sheet.get("items"):
        messagebox.showinfo("Nothing to print",
                            "There are no cards on it yet, so there is no "
                            "order sheet to write.", parent=parent)
        return None
    folder = Path(str(order_folder(app)))
    stamp = "".join(character for character in
                    str(sheet.get("number") or "order")
                    if character.isalnum() or character in "-_") or "order"
    target = folder / ("order-%s.pdf" % stamp)
    wanted = len(order_pdf.picture_urls(sheet))
    if say:
        say("Reading the shop's pictures for %d card%s..."
            % (len(sheet["items"]),
               "" if len(sheet["items"]) == 1 else "s")
            if wanted else "Drawing the order sheet...")

    def note(done_count, total):
        """Say how far the pictures have got, from the thread that fetched.

        Posted back to the window thread, which is the only thread allowed to
        touch Tk - the same route :func:`in_background` uses for its answer.
        """
        if not say:
            return
        try:
            app.after(0, lambda: say("Fetching the cards' pictures (%d of "
                                     "%d)..." % (done_count, total)))
        except Exception:
            pass

    def work():
        folder.mkdir(parents=True, exist_ok=True)
        return order_pdf.render_with_pictures(sheet, target, folder,
                                              progress=note)

    def done(info, error):
        if error is not None:
            message = getattr(error, "message", None) or str(error)
            if say:
                say("The order sheet was not written: %s" % message, "err")
            messagebox.showerror("The order sheet was not written", message,
                                 parent=parent)
            return
        missing = info.get("missing") or 0
        text = "Order sheet written: %s (%d page%s, %d picture%s%s)" % (
            info["path"], info["pages"], "" if info["pages"] == 1 else "s",
            info["pictures"], "" if info["pictures"] == 1 else "s",
            ", %d without a photo" % missing if missing else "")
        if say:
            say(text, "warn" if missing else "ok")
        if open_it:
            open_path(info["path"])

    in_background(app, work, done)
    return target


class OrderEditPanel:
    """One loaded order, one confirmed change, then one reviewed message."""

    def __init__(self, parent, app):
        self.parent, self.app = parent, app
        self.order = self.change = self.email = None
        self.busy = self.sent = False
        self.site = ""
        self.term = tk.StringVar(parent, value="")
        self.kind = tk.StringVar(parent, value=order_edit.PICKUP)
        self.rate = tk.StringVar(parent, value="")
        self.service = tk.StringVar(parent, value="Shipping")
        self.discount = tk.StringVar(parent, value="")
        self.unit = tk.StringVar(parent, value="Amount")
        self.destination = {k: tk.StringVar(parent, value="")
                            for k in order_edit.ADDRESS_FIELDS}

        panel_header(parent, app, "orderedit")
        lookup = ttk.LabelFrame(parent, text="1. Find the order", padding=6)
        lookup.pack(fill="x", pady=(0, 6))
        row = ttk.Frame(lookup)
        row.pack(fill="x")
        ttk.Label(row, text="Order number or ID:").pack(side="left")
        self.entry = ttk.Entry(row, textvariable=self.term, width=16)
        self.entry.pack(side="left", padx=(4, 6))
        self.entry.bind("<Return>", self.load)
        self.load_button = ttk.Button(row, text="Load order", command=self.load)
        self.load_button.pack(side="left")
        ttk.Button(row, text="Open the order list", command=self.open_list).pack(side="right")
        self.dashboard = ttk.Button(row, text="Open in WooCommerce",
                                    command=self.open_order, state="disabled")
        self.dashboard.pack(side="right", padx=6)
        self.summary = ttk.Label(lookup, text="", justify="left", wraplength=660)
        self.summary.pack(anchor="w", pady=(4, 0))
        self.status = ttk.Label(lookup, style="Dim.TLabel", wraplength=660,
                                text="Load an order to switch pickup to shipping, "
                                "change a rate or discount a product.")
        self.status.pack(anchor="w")

        # Only the current step is open. A successful save takes the write
        # button away: emailing or copying a link never repeats the edit.
        self.editor = ttk.LabelFrame(parent, text="2. Choose a change", padding=6)
        choices = ttk.Frame(self.editor)
        choices.pack(fill="x")
        for kind in (order_edit.PICKUP, order_edit.RATE, order_edit.DISCOUNT):
            ttk.Radiobutton(choices, text=kind, value=kind, variable=self.kind,
                            command=self.choose).pack(side="left", padx=(0, 14))
        fields = ttk.Frame(self.editor)
        fields.pack(fill="x", pady=6)
        self.delivery = ttk.Frame(fields)
        row = ttk.Frame(self.delivery)
        row.pack(fill="x")
        ttk.Label(row, text="New rate before tax:").pack(side="left")
        ttk.Entry(row, textvariable=self.rate, width=10).pack(side="left", padx=(4, 12))
        self.service_row = ttk.Frame(row)
        ttk.Label(self.service_row, text="Service:").pack(side="left")
        ttk.Entry(self.service_row, textvariable=self.service, width=22).pack(
            side="left", padx=4)
        ttk.Label(self.delivery, text="Enter the whole new rate, not the difference. "
                  "Use 0 for free shipping.", style="Dim.TLabel").pack(anchor="w")
        row = ttk.Frame(self.delivery)
        row.pack(fill="x", pady=(6, 2))
        ttk.Label(row, text="Check the delivery address with the customer:").pack(side="left")
        ttk.Button(row, text="Use billing address", command=lambda:
                   self.fill_address(self.order["billing"] if self.order.get("billing") else {})
                   ).pack(side="right")
        grid = ttk.Frame(self.delivery)
        grid.pack(fill="x")
        labels = ("First name", "Last name", "Company", "Street", "Unit", "City",
                  "Province/state", "Postal code", "Country (CA, US...)")
        for i, (key, title) in enumerate(zip(order_edit.ADDRESS_FIELDS, labels)):
            r, c = divmod(i, 3)
            ttk.Label(grid, text=title + ":").grid(row=r, column=c * 2, sticky="w")
            grid.columnconfigure(c * 2 + 1, weight=1)
            ttk.Entry(grid, textvariable=self.destination[key], width=12).grid(
                row=r, column=c * 2 + 1, sticky="ew", padx=(4, 10), pady=2)

        self.products = ttk.Frame(fields)
        ttk.Label(self.products, text="Choose the product line. The discount applies "
                  "once to its current total before tax.").pack(anchor="w")
        row = ttk.Frame(self.products)
        row.pack(fill="x", pady=4)
        self.cards = tk.Listbox(row, height=5, exportselection=False)
        scroll = ttk.Scrollbar(row, orient="vertical", command=self.cards.yview)
        self.cards.configure(yscrollcommand=scroll.set)
        self.cards.pack(side="left", fill="x", expand=True)
        scroll.pack(side="right", fill="y")
        row = ttk.Frame(self.products)
        row.pack(fill="x")
        ttk.Label(row, text="Take off:").pack(side="left")
        ttk.Entry(row, textvariable=self.discount, width=10).pack(side="left", padx=4)
        ttk.Combobox(row, textvariable=self.unit, values=("Amount", "Percent"),
                     state="readonly", width=10).pack(side="left")
        row = ttk.Frame(self.editor)
        row.pack(fill="x", pady=(4, 0))
        ttk.Button(row, text="Preview changes...", command=self.review).pack(side="left")
        ttk.Button(row, text="Email current order", command=self.current).pack(
            side="left", padx=8)
        panel_note(parent, "No charge, refund or email is sent when you save. "
                   "Use only one email option and keep customer links private.")
        self.refund = ttk.Button(parent, text="Check refund", command=self.check_refund)

        self.message = ttk.LabelFrame(parent, text="3. Review the customer email", padding=6)
        row = ttk.Frame(self.message)
        row.pack(fill="both", expand=True)
        self.text = tk.Text(row, height=13, width=50, wrap="word", state="disabled")
        scroll = ttk.Scrollbar(row, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        row = ttk.Frame(self.message)
        row.pack(fill="x", pady=(6, 0))
        self.send_button = ttk.Button(row, text="Send via WooCommerce...", command=self.send)
        self.send_button.pack(side="left")
        ttk.Button(row, text="Open email draft", command=self.open_draft).pack(
            side="left", padx=6)
        ttk.Button(row, text="Copy email", command=self.copy).pack(side="left")
        ttk.Button(row, text="Copy customer link", command=lambda: self.copy(True)).pack(
            side="left", padx=6)
        ttk.Label(self.message, style="Dim.TLabel", wraplength=660,
                  text="WooCommerce sends the body as a customer note with its own "
                  "subject. Use Open email draft to edit the message in your mail app.").pack(
                      anchor="w", pady=(4, 0))
        attach_tooltips(parent)

    def open_list(self):
        site = read_woo_credentials()[0] or self.app.settings.get("woo_site_url")
        url = woo_orders.orders_admin_url(site)
        if url:
            self.app.open_webpages([url])
        else:
            messagebox.showinfo("No store address", "Set the WooCommerce site "
                                "URL in User settings first.", parent=self.app)

    def open_order(self):
        if self.order:
            self.app.open_webpages([woo_orders.order_edit_url(self.site, self.order["id"])])

    def credentials(self):
        login = read_woo_credentials()
        if not all(login):
            if messagebox.askyesno("WooCommerce keys needed", "Editing orders needs "
                    "the HTTPS store address and Read/Write keys. Open woo-keys.txt?",
                    parent=self.app):
                open_woo_keys_file(self.app, self.app.settings.get("woo_site_url", ""))
            return None
        if self.order and (login[0] != self.site or self.term.get().strip() != self.loaded_term):
            messagebox.showwarning("Load the order again", "The store or order "
                                   "number changed. Press Load order first.", parent=self.app)
            return None
        return login

    def run(self, progress, work, success, failure):
        """Keep the shop off the Tk thread, and never queue two writes."""
        if self.busy:
            return
        self.busy = True
        self.entry.configure(state="disabled")
        self.load_button.configure(state="disabled")
        self.status.configure(text=progress)

        def done(result, error):
            self.busy = False
            if not self.parent.winfo_exists():
                self.app.console_line("Order operation finished after leaving "
                                      "the panel. Check WooCommerce before retrying.", "warn")
                return
            self.entry.configure(state="normal")
            self.load_button.configure(state="normal")
            if error is not None:
                # Don't put customer data, private links or REST errors into the log.
                message = getattr(error, "message", "") or "The shop returned an unexpected answer."
                self.status.configure(text=failure)
                messagebox.showerror("Check the order", message + "\n\n" + failure,
                                     parent=self.app)
                return
            success(result)

        in_background(self.app, work, done)

    def load(self, event=None):
        if self.busy:
            return
        self.editor.pack_forget()
        self.message.pack_forget()
        self.refund.pack_forget()
        self.dashboard.configure(state="disabled")
        self.order = self.change = self.email = None
        self.summary.configure(text="")
        self.status.configure(text="Enter an order number and press Load order.")
        term = self.term.get().strip()
        if not term:
            return
        login = self.credentials()
        if not login:
            return
        self.site, self.loaded_term = login[0], term
        self.run("Reading the order...", lambda: order_edit.load(*login, term),
                 self.loaded, "Order not loaded. Check the number and try again.")

    def loaded(self, order):
        self.order = order
        self.dashboard.configure(state="normal")
        self.summary.configure(text=order_edit.describe(order))
        self.status.configure(text="Check the customer and order number before continuing.")
        self.kind.set(order_edit.PICKUP if order_edit.is_pickup(order) else order_edit.RATE)
        self.rate.set("")
        self.service.set("Shipping")
        self.fill_address(order.get("shipping"))
        self.discount.set("")
        self.unit.set("Amount")
        self.cards.delete(0, "end")
        for i, line in enumerate(order.get("line_items") or [], 1):
            self.cards.insert("end", "%d.  %s %s  |  x%s  |  %s" % (
                i, order["currency"], line.get("total", "?"),
                line.get("quantity", 1), line.get("name") or "(unnamed)"))
        if len(order.get("line_items") or []) == 1:
            self.cards.selection_set(0)
        self.editor.pack(fill="x")
        self.choose()

    def fill_address(self, fields):
        for key, text in order_edit.address(fields).items():
            self.destination[key].set(text)

    def choose(self):
        self.products.pack_forget()
        self.delivery.pack_forget()
        self.service_row.pack_forget()
        if self.kind.get() == order_edit.DISCOUNT:
            self.products.pack(fill="x")
        else:
            self.delivery.pack(fill="x")
            if self.kind.get() == order_edit.PICKUP:
                self.service_row.pack(side="left")

    def review(self):
        if self.busy or not self.order or self.change or self.email:
            return
        login = self.credentials()
        if not login:
            return
        picked = self.cards.curselection()
        rows = self.order.get("line_items") or []
        line = rows[picked[0]] if picked and picked[0] < len(rows) else {}
        value = self.discount if self.kind.get() == order_edit.DISCOUNT else self.rate
        try:
            change = order_edit.plan(
                self.order, self.kind.get(), value.get(), service=self.service.get(),
                shipping={k: var.get() for k, var in self.destination.items()},
                line_id=line.get("id"), percent=self.unit.get() == "Percent")
        except woo_orders.OrderError as exc:
            messagebox.showwarning("Check the change", exc.message, parent=self.app)
            return
        refund = change.mode == "refund"
        if not confirm_long_text(self.parent, self.app, "Review order #%s" %
                order_edit.number(self.order), change.preview(self.site),
                "Open in WooCommerce" if refund else "Save changes"):
            self.status.configure(text="Cancelled. Nothing changed or emailed.")
            return
        self.editor.pack_forget()
        self.change = change
        if refund:
            self.open_order()
            self.refund.pack(anchor="w")
            self.status.configure(text="Issue the refund in WooCommerce, then "
                                  "press Check refund to prepare the email.\n" + change.description)
            return
        self.run("Checking and saving the order...", lambda: order_edit.save(*login, change),
                 self.prepare, "No email sent. Check WooCommerce before retrying "
                 "in case a change already went through.")

    def check_refund(self):
        if self.busy or not self.change or self.email:
            return
        login = self.credentials()
        if login:
            self.run("Looking for the refund...",
                     lambda: order_edit.check_refund(*login, self.change),
                     self.prepare, "No email sent. Check the refund in WooCommerce.")

    def current(self):
        if self.busy or not self.order or self.change or self.email:
            return
        login = self.credentials()
        if login:
            self.run("Checking the current order...",
                     lambda: order_edit.refresh(*login, self.order), self.prepare,
                     "Load the order again. Nothing was changed or emailed.")

    def prepare(self, saved):
        self.editor.pack_forget()
        self.refund.pack_forget()
        self.order = saved
        self.summary.configure(text=order_edit.describe(saved))
        store = self.app.settings.get("store_name") or self.app.settings.get("quote_company")
        note = "Order #%s" % order_edit.number(saved)
        if self.change and self.change.mode == "balance":
            note = "Shipping order #%s for paid order #%s" % (
                order_edit.number(saved), order_edit.number(self.change.order))
        if self.change:
            self.app.console_line("%s confirmed on the website." % note, "ok")
        try:
            self.email = order_edit.compose(self.site, saved, store, self.change)
        except woo_orders.OrderError as exc:
            self.status.configure(text="%s confirmed. No email prepared." % note)
            messagebox.showwarning("Check the customer link", note + "\n" + exc.message,
                                   parent=self.app)
            return
        self.status.configure(text="%s. Check the final total and message. No email sent." % note)
        self.sent = False
        self.send_button.configure(state="normal")
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.insert("1.0", self.email.as_text())
        self.text.configure(state="disabled")
        self.message.pack(fill="both", expand=True)

    def copy(self, link=False):
        if not self.email or self.busy:
            return
        text = (self.email.payment_url or self.email.view_url) if link else self.email.as_text()
        ok = to_clipboard(self.app, text)
        self.status.configure(text=("Private link copied." if link else "Email copied.")
                              if ok else "Could not copy. Select the message above instead.")

    def open_draft(self):
        if not self.email or self.busy:
            return
        try:
            opened = webbrowser.open(self.email.mailto())
        except Exception:
            opened = False
        self.status.configure(text="Review and send in your mail app. If no draft "
                              "opens, use Copy email." if opened else
                              "No email app opened. Use Copy email instead.")

    def send(self):
        if not self.email or self.busy or self.sent:
            return
        login = self.credentials()
        if not login:
            return
        question = ("Ask WooCommerce to email this message to %s now?\n\n"
                    "The body above will be saved as a customer-visible note "
                    "on order #%s. WooCommerce uses its own subject. Check that "
                    "Customer note emails are enabled in your store first."
                    % (self.email.recipient, order_edit.number(self.order)))
        if not messagebox.askyesno("Send via WooCommerce?", question, parent=self.app):
            return
        self.sent = True   # An unconfirmed response may still have sent the note.
        self.send_button.configure(state="disabled")

        def accepted(_result):
            self.status.configure(text="WooCommerce accepted the customer note. "
                                  "Delivery depends on your store's mail settings.")
        self.run("Checking the order and requesting the email...",
                 lambda: order_edit.notify(*login, self.email), accepted,
                 "Email not confirmed. Check the order notes before resending.")


def build_orderedit(parent, app):
    return OrderEditPanel(parent, app)


def build_ordersheet(parent, app):
    """Find an order - by number, customer, or card - and print its sheet.

    The sheet itself is :func:`write_order_sheet`: the quote's paper, with a
    picture of every card and the order's own number, state and paid date.
    What this panel adds is finding it, because an order is remembered by one
    of three things and only the person looking knows which: the number on the
    dashboard, the customer who asked, or a card that was in it.

    One box takes all three. The website answers the search when the keys are
    there - by its own order search for a number or a customer, and by looking
    up the card and then asking which orders hold it. The quotes saved in the
    quotes folder are read either way: a quote carries the customer's name and
    every card's name, and prints from its own record when the shop cannot be
    asked at all.

    Nothing here changes an order, a price or a stock count.
    """
    panel_header(parent, app, "ordersheet")
    notes = getattr(parent, "_notes_frame", parent)
    state = {"rows": [], "busy": False}

    status = ttk.Label(notes, text="", style="Dim.TLabel", wraplength=760,
                       justify="left")
    status.pack(anchor="w", pady=(3, 0))

    def say(message, tag=None):
        try:
            status.configure(text=message)
        except Exception:
            pass
        if tag:
            try:
                app.console_line("Order sheet: %s" % message, tag)
            except Exception:
                pass

    def open_orders():
        """The dashboard's own order list, for when the search finds nothing."""
        site = (read_woo_credentials()[0] or
                app.settings.get("woo_site_url", ""))
        url = woo_orders.orders_admin_url(site)
        if not url:
            messagebox.showinfo(
                "No store address yet",
                "Set the store address on User settings first - the order "
                "list lives on it.", parent=app)
            return
        app.open_webpages([url])

    #  -- 1. the search ---------------------------------------------------
    find = ttk.LabelFrame(parent, text="1. Find the order", padding=6)
    find.pack(fill="x", pady=(0, 6))
    row = ttk.Frame(find)
    row.pack(fill="x")
    ttk.Label(row, text="Search:").pack(side="left")
    term_var = tk.StringVar(master=parent)
    entry = ttk.Entry(row, textvariable=term_var, width=38)
    entry.pack(side="left", padx=(4, 6))
    find_button = ttk.Button(row, text="Find the orders",
                             command=lambda: search())
    find_button.pack(side="left")
    ttk.Button(row, text="Open the order list",
               command=open_orders).pack(side="right")
    ttk.Label(find, text="One box for all three: the number on the dashboard "
                         "(1042 or #1042), the customer's name, or a card's "
                         "name. Nothing is changed by looking.",
              style="Dim.TLabel", wraplength=760, justify="left").pack(
                  anchor="w", pady=(4, 0))

    #  -- 2. what it found ------------------------------------------------
    found = ttk.LabelFrame(parent, text="2. The orders it found", padding=6)
    found.pack(fill="both", expand=True, pady=(0, 6))
    list_row = ttk.Frame(found)
    list_row.pack(fill="both", expand=True)
    found_list = tk.Listbox(list_row, height=7, activestyle="none",
                            exportselection=False)
    scroll = ttk.Scrollbar(list_row, orient="vertical",
                           command=found_list.yview)
    found_list.configure(yscrollcommand=scroll.set)
    found_list.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    result_label = ttk.Label(found, text="", style="Dim.TLabel",
                             wraplength=760, justify="left")
    result_label.pack(anchor="w", pady=(4, 0))

    print_row = ttk.Frame(found)
    print_row.pack(fill="x", pady=(6, 0))
    ttk.Button(print_row, text="Save the order as a PDF...",
               command=lambda: print_chosen()).pack(side="left")
    ttk.Label(print_row, text="the order clicked in the list above - every "
                              "card pictured",
              style="Dim.TLabel").pack(side="left", padx=(6, 0))

    panel_note(parent, "The sheet is the quote's own paper: your logo and "
               "colour, the order's number, its state, the day it was paid, "
               "and a picture of every card. It is saved beside the quotes, "
               "in the orders folder, and opened when it is done. The cards' "
               "pictures are downloaded once and kept, so printing the same "
               "order again reads nothing at all.")

    # ------------------------------------------------------------- drawing
    def line_for(kind, number, when, who, cards, state_text, why):
        """One chooser line, the same shape for a quote and an order."""
        notes_text = ", ".join(why)
        if len(notes_text) > 44:
            notes_text = notes_text[:41] + "..."
        return "%-13s %-10s %-20s %2d cards  %-16s  (%s)" % (
            str(number or "-")[:13], str(when or "-")[:10],
            (who or "(no name)")[:20], cards,
            str(state_text or "-")[:16], notes_text)

    def show(local, site_rows, note=""):
        """Put what was found in the list; the reason is part of the row."""
        state["rows"] = []
        found_list.delete(0, "end")
        for found_row in site_rows:
            state["rows"].append({"source": "site",
                                  "order": found_row["order"]})
            found_list.insert("end", line_for(
                "site", "#%s" % found_row["number"], found_row["date"],
                found_row["customer"], found_row["count"],
                found_row["status"], found_row["found_by"]))
        for saved in local:
            state["rows"].append({"source": "quote", "path": saved["path"],
                                  "number": saved["number"]})
            found_list.insert("end", line_for(
                "quote", saved["number"], saved["issued"],
                saved["customer"], len(saved["cards"]),
                "%s quote" % (saved["status"] or "saved"), saved["why"]))
        count = len(state["rows"])
        if not count:
            text = ("Nothing matched \"%s\". Check the number, or type fewer "
                    "words." % term_var.get().strip())
        elif count == 1:
            text = ("One match - it is already selected: press \"Save the "
                    "order as a PDF...\" to print it.")
            found_list.selection_set(0)
        else:
            text = ("%d matches - click the one to print, then press \"Save "
                    "the order as a PDF...\"." % count)
        if note:
            text += " " + note
        result_label.configure(text=text)
        say(text, "warn" if note else None)

    # ------------------------------------------------------------ printing
    def print_chosen():
        """Print the order clicked in the list - from the shop or the quote."""
        picked = found_list.curselection()
        if not picked or not state["rows"]:
            messagebox.showinfo(
                "Which order?",
                "Search first, then click the order in the list above.",
                parent=app)
            return
        chosen = state["rows"][picked[0]]
        if chosen["source"] == "quote":
            try:
                saved = quote_model.load(chosen["path"])
            except quote_model.QuoteError as exc:
                messagebox.showerror("That quote could not be read",
                                     exc.message, parent=app)
                return
            number = str(saved.get("order_number") or "").strip()
            say("Printing %s from the quote's own record%s - its cards, "
                "prices and pictures." % (
                    saved.get("number"),
                    " of order #%s" % number if number else ""), "warn")
            write_order_sheet(app, app, quote=saved, say=say)
            return
        order = chosen["order"]
        say("Printing order #%s..." % (order.get("number") or order.get("id")))
        write_order_sheet(app, app, order=order, say=say)

    # -------------------------------------------------------------- search
    def search(event=None):
        """Look in the quotes folder, and at the website when keys are saved."""
        if state["busy"]:
            return "break"
        term = term_var.get().strip()
        if not term:
            messagebox.showinfo(
                "Search first",
                "Type an order number, a customer's name, or a card's name.",
                parent=app)
            return "break"
        state["busy"] = True
        try:
            find_button.configure(state="disabled")
        except Exception:
            pass
        try:
            local = quote_model.find_saved(quote_folder(app), term)
        except quote_model.QuoteError as exc:
            local = []
            say(exc.message, "err")
        site, key, secret = read_woo_credentials()
        site = site or app.settings.get("woo_site_url", "")
        if not (site and key and secret):
            #  The quotes folder alone is a real answer, not a failure: every
            #  quote holds the customer's name and its cards' names.
            show(local, [], "The website was not searched: no WooCommerce "
                            "keys are saved, so only the quotes folder was "
                            "read.")
            state["busy"] = False
            try:
                find_button.configure(state="normal")
            except Exception:
                pass
            return "break"
        say("Searching the website for %r..." % term)
        app.console_line("Order sheet: searching the website for %r." % term,
                         "dim")

        def work():
            return woo_orders.search_orders(site, key, secret, term)

        def done(rows, error):
            state["busy"] = False
            try:
                find_button.configure(state="normal")
            except Exception:
                pass
            if error is not None:
                message = getattr(error, "message", None) or str(error)
                show(local, [], "The website could not be searched (%s), so "
                                "only the quotes folder is listed." % message)
                app.console_line("Order sheet: %s" % message, "err")
                return
            show(local, rows or [])

        in_background(app, work, done)
        return "break"

    entry.bind("<Return>", search)
    found_list.bind("<Double-Button-1>", lambda event: print_chosen())
    attach_tooltips(parent)


def confirm_long_text(parent, app, title, text, ok_text="Continue"):
    """Ask yes/no over text that may not fit in a message box.

    A quote being turned into an order is checked line by line, and a batch of
    forty cards is past what a Windows message box will show - the same
    problem the order panel had, solved the same way.
    """
    if len(text) < 1200 and text.count("\n") < 20:
        return messagebox.askyesno(title, text, parent=app)
    top = tk.Toplevel(app)
    top.title(title)
    top.transient(app)
    top.geometry("780x560")
    top.grab_set()
    body = ttk.Frame(top)
    body.pack(fill="both", expand=True, padx=8, pady=(8, 3))
    view = tk.Text(body, wrap="word", height=24, state="normal")
    scroll = ttk.Scrollbar(body, orient="vertical", command=view.yview)
    view.configure(yscrollcommand=scroll.set)
    view.pack(side="left", fill="both", expand=True)
    scroll.pack(side="right", fill="y")
    view.insert("1.0", text)
    view.configure(state="disabled")
    result = {"ok": False}
    buttons = ttk.Frame(top)
    buttons.pack(fill="x", padx=8, pady=6)
    ttk.Button(buttons, text=ok_text,
               command=lambda: (result.update(ok=True), top.destroy())
               ).pack(side="right")
    ttk.Button(buttons, text="Cancel", command=top.destroy).pack(side="right",
                                                                padx=8)
    top.protocol("WM_DELETE_WINDOW", top.destroy)
    attach_tooltips(top)
    app.wait_window(top)
    return result["ok"]


def build_quote(parent, app):
    """Price a batch of cards for a customer, print it, and order it later.

    The same cards the order builder matches, but the result is a *document*:
    it is saved, it carries a customer and a discount, it prints as a PDF with
    the shop's own logo and colour, and it can sit for a fortnight before the
    customer says yes. Turning it into an order is one button at the end - and
    the total the website comes to is read back, because a quote sent last week
    is not a promise the shop has to keep at today's price silently.

    Without keys, everything except reading the stock and creating the order
    still works: cards can be typed in by hand, the quote saves and prints, and
    the printed total is what gets pasted into the dashboard.
    """
    panel_header(parent, app, "quote")
    notes = getattr(parent, "_notes_frame", parent)
    state = {"quote": quote_model.new_quote(
        currency=app.settings.get("currency_prefix", "C$") or "",
        company=app.settings.get("quote_company", "") or "",
        today=datetime.now().date()),
        "results": [], "path": None, "saved": ""}

    def say(message, tag=None):
        try:
            status.configure(text=message)
        except Exception:
            pass
        if tag:
            try:
                app.console_line("Quote: %s" % message, tag)
            except Exception:
                pass

    status = ttk.Label(notes, text="", style="Dim.TLabel", wraplength=780,
                       justify="left")
    status.pack(anchor="w", pady=(3, 0))

    # ---------------------------------------------------------- the settings
    def look_value(key, fallback=""):
        return str((state["quote"].get("look") or {}).get(key) or fallback)

    company_var = tk.StringVar(value=look_value("company"))
    colour_var = tk.StringVar(value=look_value("color", DEFAULT_QUOTE_COLOR))
    logo_var = tk.StringVar(value=look_value("logo"))
    name_var = tk.StringVar(value="")
    email_var = tk.StringVar(value="")
    phone_var = tk.StringVar(value="")
    discount_kind = tk.StringVar(value="")
    discount_value = tk.StringVar(value="")
    shipping_value = tk.StringVar(value="")
    search_var = tk.StringVar(value="")
    saved_var = tk.StringVar(value="")
    #  The order the matches are shown in, remembered between quotes: someone
    #  who sorts by price once is not made to sort by price every time.
    state["sort"] = quote_model.sort_key_for(
        quote_model.sort_label_for(app.settings.get("quote_sort")))
    sort_var = tk.StringVar(value=quote_model.sort_label_for(state["sort"]))

    def read_box(widget):
        try:
            return widget.get("1.0", "end").strip()
        except Exception:
            return ""

    def write_box(widget, text):
        try:
            widget.delete("1.0", "end")
            widget.insert("1.0", str(text or ""))
        except Exception:
            pass

    # ------------------------------------------------------------- sections
    head = ttk.Frame(parent)
    head.pack(fill="x", pady=(2, 4))
    #  The quote's own identity, not the panel's name again: the panel already
    #  has its title (on the section border in the tabs view, above this row in
    #  the task menu), and a second "Quote" heading under it said nothing.
    number_label = ttk.Label(head, text="", style="H2.TLabel")
    number_label.pack(side="left")

    saved_row = ttk.Frame(parent)
    saved_row.pack(fill="x", pady=(0, 6))
    ttk.Label(saved_row, text="Saved quotes:").pack(side="left")
    saved_box = ttk.Combobox(saved_row, textvariable=saved_var, width=26,
                             state="readonly")
    saved_box.pack(side="left", padx=(4, 8))
    open_saved_button = ttk.Button(saved_row, text="Open this quote",
                                   command=lambda: open_saved())
    open_saved_button.pack(side="left")
    new_button = ttk.Button(saved_row, text="Start a new quote",
                            command=lambda: start_new())
    new_button.pack(side="left", padx=(8, 0))

    #  -- 1. the cards from the shop ---------------------------------------
    pick = ttk.LabelFrame(parent, text="1. Cards from your stock", padding=6)
    pick.pack(fill="x", pady=(0, 6))
    search_row = ttk.Frame(pick)
    search_row.pack(fill="x")
    ttk.Label(search_row, text="Search the shop:").pack(side="left")
    search_entry = ttk.Entry(search_row, textvariable=search_var, width=34)
    search_entry.pack(side="left", padx=(4, 6))
    search_button = ttk.Button(search_row, text="Search the stock",
                               command=lambda: do_search())
    search_button.pack(side="left")
    search_entry.bind("<Return>", lambda *_: do_search())
    add_all_button = ttk.Button(search_row, text="Add all the matches",
                                command=lambda: add_results(all_of=True))
    add_all_button.pack(side="left", padx=(8, 0))
    add_one_button = ttk.Button(search_row, text="Add the selected card",
                                command=lambda: add_results(all_of=False))
    add_one_button.pack(side="left", padx=(6, 0))
    manual_button = ttk.Button(search_row, text="Type a card in by hand",
                               command=lambda: add_manual())
    manual_button.pack(side="left", padx=(6, 0))
    result_label = ttk.Label(pick, text="Search for a player, a year or a "
                                        "set - then add every match at once. "
                                        "Only cards in stock are listed.",
                             style="Dim.TLabel", wraplength=760, justify="left")
    result_label.pack(anchor="w", pady=(4, 0))
    sort_row = ttk.Frame(pick)
    sort_row.pack(fill="x", pady=(4, 0))
    ttk.Label(sort_row, text="Sort the matches:").pack(side="left")
    sort_box = ttk.Combobox(sort_row, textvariable=sort_var, width=20,
                            state="readonly",
                            values=[label for _key, label
                                    in quote_model.SORTS])
    sort_box.pack(side="left", padx=(4, 6))
    sort_box.bind("<<ComboboxSelected>>", lambda *_: choose_sort())
    results_list = tk.Listbox(pick, height=6, exportselection=False,
                              font=("Consolas", 9))
    results_list.pack(fill="x", pady=(2, 0))

    #  -- 2. the quote itself ----------------------------------------------
    cards = ttk.LabelFrame(parent, text="2. The cards on the quote", padding=6)
    cards.pack(fill="x", pady=(0, 6))
    card_buttons = ttk.Frame(cards)
    card_buttons.pack(fill="x")
    for text, command in (("Remove the selected row", lambda: edit_row("remove")),
                          ("Change the quantity...", lambda: edit_row("qty")),
                          ("Change a price...", lambda: edit_row("price")),
                          ("Re-price from the website...",
                           lambda: reprice())):
        ttk.Button(card_buttons, text=text, command=command).pack(
            side="left", padx=(0, 6))
    rows_list = tk.Listbox(cards, height=8, exportselection=False,
                           font=("Consolas", 9))
    rows_list.pack(fill="x", pady=(4, 0))
    totals_label = ttk.Label(cards, text="", style="Dim.TLabel",
                             wraplength=760, justify="left")
    totals_label.pack(anchor="w", pady=(4, 0))

    #  -- 3. the customer ---------------------------------------------------
    who = ttk.LabelFrame(parent, text="3. The customer, the discount, the "
                                      "shipping and the notes", padding=6)
    who.pack(fill="x", pady=(0, 6))
    who_form = ttk.Frame(who)
    who_form.pack(fill="x")
    for column, (label, var, width) in enumerate((
            ("Name:", name_var, 26), ("Email:", email_var, 26),
            ("Phone:", phone_var, 18))):
        ttk.Label(who_form, text=label).grid(row=0, column=column * 2,
                                             sticky="w")
        ttk.Entry(who_form, textvariable=var, width=width).grid(
            row=0, column=column * 2 + 1, sticky="w", padx=(3, 12))
    ttk.Label(who, text="Address (the way it would go on an envelope):"
              ).pack(anchor="w", pady=(6, 0))
    address_box = tk.Text(who, height=4, wrap="word", font=("Consolas", 9))
    address_box.pack(fill="x")
    discount_row = ttk.Frame(who)
    discount_row.pack(fill="x", pady=(6, 0))
    ttk.Label(discount_row, text="Discount:").pack(side="left")
    discount_box = ttk.Combobox(discount_row, textvariable=discount_kind,
                                width=8, state="readonly",
                                values=["", "Percent", "Amount"])
    discount_box.pack(side="left", padx=(4, 6))
    ttk.Entry(discount_row, textvariable=discount_value, width=8).pack(
        side="left")
    ttk.Label(discount_row, text="empty for none - a percentage of the "
                                 "subtotal, or a flat amount off",
              style="Dim.TLabel").pack(side="left", padx=(6, 0))
    shipping_row = ttk.Frame(who)
    shipping_row.pack(fill="x", pady=(6, 0))
    ttk.Label(shipping_row, text="Shipping:").pack(side="left")
    ttk.Entry(shipping_row, textvariable=shipping_value, width=8).pack(
        side="left", padx=(4, 6))
    ttk.Label(shipping_row, text="empty for none - a number is charged after "
                                 "the discount; Free or any words print as "
                                 "typed and add nothing",
              style="Dim.TLabel").pack(side="left", padx=(6, 0))
    ttk.Label(who, text="Notes printed under the total:").pack(anchor="w",
                                                               pady=(6, 0))
    notes_box = tk.Text(who, height=3, wrap="word", font=("Consolas", 9))
    notes_box.pack(fill="x")

    #  -- 4. the look ------------------------------------------------------
    look = ttk.LabelFrame(parent, text="4. The logo and the colour", padding=6)
    look.pack(fill="x", pady=(0, 6))
    look_row = ttk.Frame(look)
    look_row.pack(fill="x")
    ttk.Label(look_row, text="Business name:").pack(side="left")
    ttk.Entry(look_row, textvariable=company_var, width=24).pack(
        side="left", padx=(4, 12))
    ttk.Label(look_row, text="Colour:").pack(side="left")
    ttk.Entry(look_row, textvariable=colour_var, width=10).pack(
        side="left", padx=(4, 4))
    colour_button = ttk.Button(look_row, text="Pick a colour...",
                               command=lambda: pick_colour())
    colour_button.pack(side="left", padx=(0, 12))
    swatch = tk.Label(look_row, text="   ", background=DEFAULT_QUOTE_COLOR,
                      relief="solid", borderwidth=1)
    swatch.pack(side="left")
    logo_row = ttk.Frame(look)
    logo_row.pack(fill="x", pady=(6, 0))
    ttk.Label(logo_row, text="Logo file:").pack(side="left")
    ttk.Entry(logo_row, textvariable=logo_var, width=44).pack(
        side="left", padx=(4, 4))
    ttk.Button(logo_row, text="Browse...", command=lambda: choose_logo()).pack(
        side="left")
    ttk.Button(logo_row, text="No logo", command=lambda: logo_var.set("")).pack(
        side="left", padx=(6, 0))
    ttk.Label(look, text="Contact lines printed beside the logo (address, "
                         "phone, website - one per line). The band on the "
                         "printed page grows to hold every line typed here:",
              style="Dim.TLabel").pack(anchor="w", pady=(6, 0))
    #  Four rows, not two: the address alone is two lines on most shops, and
    #  a box showing half of what is printed is how a website gets dropped.
    contact_box = tk.Text(look, height=4, wrap="word", font=("Consolas", 9))
    contact_box.pack(fill="x")

    #  -- 5. save, print, order -------------------------------------------
    finish = ttk.LabelFrame(parent, text="5. Save it, print it, or order it",
                            padding=6)
    finish.pack(fill="x", pady=(0, 6))
    #  Two rows on purpose: five long buttons on one line is wider than the
    #  window at 800x600, and a button that has been clipped is a button
    #  nobody presses. The documents come first, the two that change the shop
    #  second, with the one that only looks at a folder after them.
    finish_row = ttk.Frame(finish)
    finish_row.pack(fill="x")
    for text, command in (("Save the quote", lambda: save_quote()),
                          ("Print the PDF...", lambda: print_pdf()),
                          ("Copy it as text", lambda: copy_text())):
        ttk.Button(finish_row, text=text, command=command).pack(
            side="left", padx=(0, 6))
    order_row = ttk.Frame(finish)
    order_row.pack(fill="x", pady=(6, 0))
    for text, command in (("Turn into an order...",
                           lambda: turn_into_order()),
                          ("Open the quotes folder",
                           lambda: open_path(quote_model.ensure_folder(
                               quote_folder(app))))):
        ttk.Button(order_row, text=text, command=command).pack(
            side="left", padx=(0, 6))
    folder_label = ttk.Label(finish, text="", style="Dim.TLabel",
                             wraplength=760, justify="left")
    folder_label.pack(anchor="w", pady=(6, 0))

    # --------------------------------------------------------------- fields
    def collect():
        """Whatever is on screen, into the quote that is about to be saved."""
        current = state["quote"]
        customer = current.setdefault("customer", {})
        customer["name"] = name_var.get().strip()
        customer["email"] = email_var.get().strip()
        customer["phone"] = phone_var.get().strip()
        customer["address"] = read_box(address_box)
        current["notes"] = read_box(notes_box)
        kind = str(discount_kind.get() or "").strip().lower()
        current["discount"] = {
            "kind": {"percent": "percent", "amount": "amount"}.get(kind, ""),
            "value": 0.0}
        text = str(discount_value.get() or "").strip().replace("%", "").strip()
        if current["discount"]["kind"] and text:
            try:
                current["discount"]["value"] = max(0.0, float(text))
            except ValueError:
                current["discount"]["value"] = 0.0
        #  Shipping is what the seller typed for this parcel, not the batch's
        #  flat rate - and it is kept as typed, because "Free" is an answer a
        #  number cannot give.
        current["shipping"] = " ".join(
            str(shipping_value.get() or "").split())
        current.setdefault("look", {})
        current["look"].update({"company": company_var.get().strip(),
                                "contact": read_box(contact_box),
                                "color": colour_var.get().strip(),
                                "logo": logo_var.get().strip()})
        return current

    def populate(current):
        """The quote that was just loaded, onto the screen."""
        state["quote"] = current
        customer = current.get("customer") or {}
        name_var.set(customer.get("name", ""))
        email_var.set(customer.get("email", ""))
        phone_var.set(customer.get("phone", ""))
        write_box(address_box, customer.get("address", ""))
        write_box(notes_box, current.get("notes", ""))
        discount = current.get("discount") or {}
        kind = str(discount.get("kind") or "")
        discount_kind.set({"percent": "Percent", "amount": "Amount"}.get(
            kind, ""))
        value = discount.get("value") or 0
        discount_value.set("" if not value else ("%g" % value))
        charged = current.get("shipping")
        if isinstance(charged, (int, float)) and not isinstance(charged, bool):
            charged = ("%.2f" % charged) if charged else ""
        shipping_value.set(str(charged or ""))
        company_var.set(look_value("company"))
        write_box(contact_box, look_value("contact"))
        colour_var.set(look_value("color", DEFAULT_QUOTE_COLOR))
        logo_var.set(look_value("logo"))
        paint_swatch()
        refresh()

    # --------------------------------------------------------------- screen
    def paint_swatch():
        try:
            red, green, blue = quote_pdf.parse_colour(colour_var.get())
            swatch.configure(background="#%02X%02X%02X" % (red, green, blue))
        except Exception:
            pass

    def refresh():
        current = state["quote"]
        rows_list.delete(0, "end")
        currency = current.get("currency") or ""
        for index, item in enumerate(quote_model.items_of(current), 1):
            price = quote_model.item_price(item)
            total = quote_model.line_total(item)
            rows_list.insert("end", "%2d  %-46s  x%-2d %10s %10s" % (
                index, item["name"][:46], quote_model.item_quantity(item),
                quote_model.money(price, currency) if price is not None
                else "no price",
                quote_model.money(total, currency) if total is not None
                else "-"))
        sums = quote_model.totals(current)
        bits = ["%d card%s on the quote" % (sums["lines"],
                                            "" if sums["lines"] == 1 else "s")]
        if sums["units"] != sums["lines"]:
            bits.append("%d item%s in all" % (sums["units"],
                                              "" if sums["units"] == 1 else "s"))
        bits.append("subtotal %s" % quote_model.money(sums["subtotal"],
                                                      currency))
        if sums["discount"]:
            bits.append("%s -%s" % (sums["discount_label"],
                                    quote_model.money(sums["discount"],
                                                      currency)))
        if sums["shipping_text"]:
            bits.append("shipping %s" % sums["shipping_text"])
        bits.append("TOTAL %s" % quote_model.money(sums["total"], currency))
        if sums["unpriced"]:
            bits.append("%d with no price yet" % sums["unpriced"])
        totals_label.configure(text="   |   ".join(bits))
        number = current.get("number") or ""
        words = quote_model.STATUS_WORDS.get(current.get("status", ""),
                                             "Draft")
        text = ("%s  -  %s" % (number, words) if number
                else "New quote - not saved yet")
        if current.get("order_number"):
            text += "  (order #%s)" % current["order_number"]
        number_label.configure(text=text)
        folder_label.configure(text="Quotes are saved in %s" % quote_folder(app))
        saved_numbers = [row["number"] for row in
                         quote_model.list_quotes(quote_folder(app))[:40]]
        try:
            saved_box.configure(values=saved_numbers)
        except Exception:
            pass
        if number in saved_numbers and not saved_var.get():
            saved_var.set(number)

    # ---------------------------------------------------------------- cards
    def do_search():
        term = str(search_var.get() or "").strip()
        if not term:
            messagebox.showinfo("What should I look for?",
                                "Type part of a card's name - a player, a "
                                "year, \"Batman\" - and press Search again.",
                                parent=app)
            return
        site, key, secret = read_woo_credentials()
        site = site or app.settings.get("woo_site_url", "")
        if not (site and key and secret):
            messagebox.showinfo(
                "The stock cannot be read yet",
                "Searching your stock needs the WooCommerce keys in "
                "woo-keys.txt (lines 1-3).\n\n"
                "A quote can still be built: press \"Type a card in by "
                "hand\", or add the keys and come back - the search will "
                "then offer every match at once.",
                parent=app)
            return
        say("Searching the shop for %r..." % term)
        result_label.configure(text="Searching...")
        state["results"] = []

        def work():
            try:
                found = quote_model.search(woo_get, site, key, secret, term)
            except quote_model.QuoteError as exc:
                #  Tk runs this later, after Python has already deleted the
                #  caught name - reading exc.message inside the lambda would
                #  be a NameError on the one path that has to explain itself.
                message = exc.message
                app.after(0, lambda: failed(message))
                return
            app.after(0, lambda: show_results(found))

        threading.Thread(target=work, daemon=True).start()

    def failed(message):
        result_label.configure(text=message)
        say(message, "err")

    def draw_results():
        """The matches, in the order the chooser names them."""
        results_list.delete(0, "end")
        currency = state["quote"].get("currency") or ""
        for product in state["results"]:
            price = quote_model.parse_money(product.get("price"))
            results_list.insert("end", "%-52s %10s" % (
                product["name"][:52],
                quote_model.money(price, currency) if price is not None
                else "no price"))

    def sort_results():
        """Re-order the matches already on screen - this reads nothing."""
        if not state["results"]:
            return
        picked = results_list.curselection()
        chosen = state["results"][picked[0]] if picked else None
        state["results"] = quote_model.sort_products(state["results"],
                                                     state["sort"])
        draw_results()
        if chosen is not None:
            for index, product in enumerate(state["results"]):
                if product.get("id") == chosen.get("id"):
                    results_list.selection_set(index)
                    break

    def choose_sort():
        state["sort"] = quote_model.sort_key_for(sort_var.get())
        sort_results()

    def show_results(found):
        """What the shop answered, in stock only, in the chosen order.

        The count that was left out is part of the answer: a card that is on
        the website but cannot be bought is why a search comes back short, and
        saying so stops the panel looking like it lost it.
        """
        term = search_var.get().strip()
        matches = list(found or [])
        state["results"] = quote_model.sort_products(
            quote_model.in_stock(matches), state["sort"])
        draw_results()
        hidden = len(matches) - len(state["results"])
        if not state["results"]:
            if hidden:
                text = ("Nothing in stock matched %r - %d card%s match on "
                        "the website but %s out of stock."
                        % (term, hidden, "" if hidden == 1 else "s",
                           "is" if hidden == 1 else "are"))
            else:
                text = "No card on the website matched %r." % term
            result_label.configure(text=text)
            say(text)
            return
        text = ("%d card%s in stock matched - \"Add all the matches\" puts "
                "one of each on the quote."
                % (len(state["results"]),
                   "" if len(state["results"]) == 1 else "s"))
        if hidden:
            text += (" %d more %s out of stock, so %s left out."
                     % (hidden, "is" if hidden == 1 else "are",
                        "it was" if hidden == 1 else "they were"))
        result_label.configure(text=text)
        say(text)

    def add_results(all_of):
        if all_of:
            chosen = list(state["results"])
        else:
            picked = results_list.curselection()
            if not picked or not state["results"]:
                messagebox.showinfo("Which card?",
                                    "Search first, then click a card in the "
                                    "list above.", parent=app)
                return
            chosen = [state["results"][picked[0]]]
        if not chosen:
            return
        added, already = add_products(chosen)
        say("%d card%s added%s." % (
            added, "" if added == 1 else "s",
            ", %d already on the quote" % already if already else ""))

    def add_products(products):
        """One of each, skipping anything already on the quote."""
        added, already = quote_model.add_items(
            state["quote"], products, quantity=1, skip_existing=True)
        refresh()
        return added, already

    def add_manual():
        name = simpledialog.askstring(
            "Add a card by hand",
            "The card as it should read on the quote:", parent=app) or ""
        name = " ".join(name.split())
        if not name:
            return
        price = simpledialog.askstring(
            "Add a card by hand", "Its price (leave empty for no price yet):",
            parent=app)
        if price is None:
            return
        quote_model.add_item(state["quote"],
                             {"name": name, "price": price or ""})
        refresh()
        say("%s added to the quote." % name)

    def edit_row(what):
        picked = rows_list.curselection()
        items = quote_model.items_of(state["quote"])
        if not picked or not items:
            messagebox.showinfo("Which row?",
                                "Click a row in the list above first.",
                                parent=app)
            return
        index = picked[0]
        item = items[index]
        if what == "remove":
            if not messagebox.askyesno(
                    "Take it off the quote?",
                    "%s\n\nIt is only taken off this quote; nothing on the "
                    "website changes." % item["name"], parent=app):
                return
            quote_model.remove_item(state["quote"], index)
            refresh()
            return
        if what == "qty":
            answer = simpledialog.askstring(
                "Quantity", "How many of %s?" % item["name"], parent=app,
                initialvalue=str(quote_model.item_quantity(item)))
            if answer is None:
                return
            try:
                quantity = int(str(answer).strip() or "1")
            except ValueError:
                messagebox.showwarning("Not a quantity",
                                       "%r is not a whole number." % answer,
                                       parent=app)
                return
            quote_model.set_quantity(state["quote"], index, quantity)
            refresh()
            return
        answer = simpledialog.askstring(
            "Price", "What price should %s carry on this quote?\n\n"
            "Leave it empty for \"no price yet\"." % item["name"],
            parent=app,
            initialvalue=str(item.get("price") or ""))
        if answer is None:
            return
        if str(answer).strip() and quote_model.parse_money(answer) is None:
            messagebox.showwarning("Not a price",
                                   "%r is not a price." % answer, parent=app)
            return
        quote_model.set_price(state["quote"], index, answer)
        refresh()

    def reprice():
        """Ask the website what these cards cost today, and say the difference.

        A quote is a promise to a customer, so nothing here changes until the
        person has seen every price that moved.
        """
        current = state["quote"]
        items = [item for item in quote_model.items_of(current)
                 if item.get("product_id")]
        if not items:
            messagebox.showinfo(
                "Nothing to re-price",
                "None of the cards on this quote came from the website, so "
                "there is no price to read.", parent=app)
            return
        site, key, secret = read_woo_credentials()
        site = site or app.settings.get("woo_site_url", "")
        if not (site and key and secret):
            messagebox.showinfo(
                "The stock cannot be read yet",
                "Reading today's prices needs the WooCommerce keys in "
                "woo-keys.txt.", parent=app)
            return
        ids = sorted({int(item["product_id"]) for item in items})
        say("Reading today's prices from the website...")

        def work():
            products = []
            for start in range(0, len(ids), 100):
                chunk = ids[start:start + 100]
                try:
                    code, data = woo_get(site, "/wp-json/wc/v3/products",
                                         {"include": ",".join(str(i) for i in
                                                              chunk),
                                          "per_page": 100}, key, secret)
                except Exception:
                    code, data = 0, []
                if code == 200 and isinstance(data, list):
                    products.extend(row for row in data
                                    if isinstance(row, dict) and row.get("id"))
            app.after(0, lambda: compare_prices(products))

        threading.Thread(target=work, daemon=True).start()

    def compare_prices(products):
        current = state["quote"]
        changed, missing = quote_model.refresh_prices(current, products)
        if not changed and not missing:
            say("Every price on the quote is what the website says today.")
            messagebox.showinfo(
                "Prices are unchanged",
                "Every card on this quote still costs what the website says.",
                parent=app)
            return
        lines = []
        if changed:
            lines.append("These prices have changed since the quote was "
                         "written:")
            for row in changed:
                lines.append("  %s   %s -> %s" % (
                    row["name"][:52],
                    quote_model.money(row["old"], current.get("currency")),
                    quote_model.money(row["new"], current.get("currency"))))
            lines.append("")
        if missing:
            lines.append("%d card%s no longer on the website:"
                         % (len(missing), "" if len(missing) == 1 else "s"))
            lines += ["  %s" % item["name"][:60] for item in missing]
            lines.append("")
        lines.append("Take the website's price for the cards that changed?")
        if not messagebox.askyesno("Prices have moved", "\n".join(lines),
                                   parent=app):
            say("Prices left as they were - the quote still says what the "
                "customer was told.")
            return
        quote_model.apply_prices(current, products)
        refresh()
        say("%d price%s taken from the website." % (
            len(changed), "" if len(changed) == 1 else "s"))

    # -------------------------------------------------------- saving/printing
    def save_quote(quiet=False):
        current = collect()
        if not quote_model.items_of(current) and not quiet:
            if not messagebox.askyesno(
                    "No cards on it yet",
                    "This quote has no cards on it. Save it anyway?",
                    parent=app):
                return None
        try:
            path = quote_model.save(current, quote_folder(app))
        except quote_model.QuoteError as exc:
            messagebox.showerror("The quote was not saved", exc.message,
                                 parent=app)
            return None
        state["path"] = path
        state["saved"] = path.name
        remember_defaults(current)
        refresh()
        if not quiet:
            say("Saved %s." % path.name, "ok")
        return path

    def remember_defaults(current):
        """Keep the look, and where quotes go, for the next quote."""
        look = current.get("look") or {}
        changed = {}
        for key, value in (("quote_company", look.get("company", "")),
                           ("quote_contact", look.get("contact", "")),
                           ("quote_color", look.get("color", "")),
                           ("quote_logo", look.get("logo", "")),
                           ("quote_sort", state["sort"])):
            if str(app.settings.get(key, "")) != str(value):
                app.settings[key] = value
                changed[key] = value
        if changed:
            save = getattr(app, "_save_user_settings_callback", None)
            try:
                if callable(save):
                    save()
                else:
                    save_settings(app.settings)
            except Exception:
                pass

    def print_pdf():
        current = collect()
        if not quote_model.items_of(current):
            messagebox.showinfo("No cards on it yet",
                                "Add the cards first, then print the PDF.",
                                parent=app)
            return
        path = save_quote(quiet=True)
        if path is None:
            return
        folder = quote_model.ensure_folder(quote_folder(app))
        target = folder / ("%s.pdf" % (current.get("number") or "quote"))
        #  Every card prints with its front picture, so the photographs have
        #  to be downloaded first - the one slow part of printing a quote.
        urls = doc_images.picture_urls(quote_model.items_of(current))
        if urls:
            say("Fetching the cards' pictures (%d)... this is the slow part."
                % len(urls))
        else:
            say("Drawing the PDF...")

        def count_picture(done_count, total):
            """Where the pictures have got to, posted back to the window."""
            try:
                app.after(0, lambda: say("Fetching the cards' pictures "
                                         "(%d of %d)..." % (done_count,
                                                            total)))
            except Exception:
                pass

        def work():
            images = (doc_images.fetch_images(urls, folder,
                                              progress=count_picture)
                      if urls else {})
            return quote_pdf.render(current, target, images=images)

        def done(info, error):
            if error is not None:
                message = getattr(error, "message", None) or str(error)
                hint = getattr(error, "hint", "") or ""
                messagebox.showerror("The PDF was not written",
                                     ("%s %s" % (message, hint)).strip(),
                                     parent=app)
                say("The PDF was not written: %s" % message, "err")
                return
            missing_logo = bool((current.get("look") or {}).get("logo")) and \
                not info["logo"]
            missing_pictures = info.get("missing") or 0
            notes = []
            if missing_logo:
                notes.append("the logo file could not be read, so it printed "
                             "without it")
            if missing_pictures:
                notes.append("%d card%s without a picture" % (
                    missing_pictures,
                    "" if missing_pictures == 1 else "s"))
            say("PDF written: %s (%d page%s)%s." % (
                info["path"], info["pages"],
                "" if info["pages"] == 1 else "s",
                " - " + "; ".join(notes) if notes else ""),
                "warn" if notes else "ok")
            if missing_logo:
                messagebox.showwarning(
                    "The logo could not be used",
                    "The quote was printed without the logo: the file in "
                    "\"Logo file\" could not be read as an image.\n\n%s"
                    % info["path"], parent=app)
            open_path(info["path"])

        in_background(app, work, done)

    # ------------------------------------------------------------- ordering
    def turn_into_order():
        current = collect()
        if not quote_model.items_of(current):
            messagebox.showinfo("No cards on it yet",
                                "Add the cards first, then turn the quote "
                                "into an order.", parent=app)
            return
        site, key, secret = read_woo_credentials()
        site = site or app.settings.get("woo_site_url", "")
        if not (site and key and secret):
            open_woo_keys_file(app, app.settings.get("woo_site_url", ""))
            copied = copy_quote_text(current)
            messagebox.showinfo(
                "Turning a quote into an order needs the keys",
                "The quote itself is finished and can be printed and sent: "
                "press \"Print the PDF...\".\n\n"
                "Creating the order on the website needs the WooCommerce keys "
                "in woo-keys.txt (lines 1-3), which are about to open.%s"
                % ("\n\nIn the meantime the quote is on your clipboard, so it "
                   "can be pasted into an order by hand." if copied else ""),
                parent=app)
            return
        if current.get("status") == "ordered":
            if not messagebox.askyesno(
                    "It is already an order",
                    "This quote says it became order #%s.\n\nCreate another "
                    "order from it?" % current.get("order_number"),
                    parent=app):
                return
            current["status"] = "draft"
            current["order_id"] = 0
            current["order_number"] = ""
        unlinked = [item for item in quote_model.items_of(current)
                    if not int(item.get("product_id") or 0)]
        if unlinked:
            say("Matching the hand-typed cards to the shop...")
            matched, unmatched = link_rows(current, site, key, secret)
            if unmatched:
                messagebox.showwarning(
                    "Some cards are not from the shop",
                    "These rows were typed in by hand and could not be "
                    "matched to a product, so an order cannot point at "
                    "them:\n\n%s\n\nRemove them, or search the stock and add "
                    "the real card instead."
                    % "\n".join("  %s" % item["name"] for item in unmatched),
                    parent=app)
                refresh()
                return
            say("%d hand-typed card%s matched to the shop."
                % (matched, "" if matched == 1 else "s"))
        preview = ["This creates a PENDING order on %s." % site, "",
                   quote_model.as_text(current), "",
                   "Nothing is charged and no email is sent. The order shows "
                   "up in the dashboard with these cards at the website's "
                   "own prices - which is checked after it is written, and "
                   "any difference from the quote above is reported.", "",
                   "Create the order?"]
        if not confirm_long_text(parent, app, "Turn the quote into an order?",
                                 "\n".join(preview), "Create the order"):
            say("Cancelled - nothing was sent.")
            return
        save_quote(quiet=True)
        say("Creating the order...")

        def work():
            try:
                result = quote_model.create_order(current, site, key, secret,
                                                  api=woo_orders.api_request)
            except quote_model.QuoteError as exc:
                problem = exc            # the caught name dies with the block
                app.after(0, lambda: order_failed(problem))
                return
            app.after(0, lambda: order_done(current, result))

        threading.Thread(target=work, daemon=True).start()

    def link_rows(current, site, key, secret):
        """Give a hand-typed row the product id an order needs, or give up.

        Only a confident match is taken, and only when it is the one product
        the search found: guessing here puts the wrong card on an invoice.
        """
        matched, unmatched = 0, []
        for item in quote_model.items_of(current):
            if int(item.get("product_id") or 0):
                continue
            found = []
            for term in woo_orders.search_terms(item["name"]):
                try:
                    found += quote_model.search(woo_get, site, key, secret,
                                                term)
                except quote_model.QuoteError:
                    found = []
                    break
                if woo_orders.auto_pick(item["name"], found):
                    break
            product = woo_orders.auto_pick(item["name"], found)
            if product is None:
                unmatched.append(item)
                continue
            item["product_id"] = int(product["id"])
            item["sku"] = product.get("sku") or item.get("sku") or ""
            matched += 1
        #  A card typed in by hand can turn out to be a card already on the
        #  quote; folding the two rows together is what keeps the order from
        #  holding the same product twice.
        quote_model.merge_same_products(current)
        return matched, unmatched

    def copy_text():
        current = collect()
        if not quote_model.items_of(current):
            messagebox.showinfo("No cards on it yet",
                                "There is nothing to copy until the cards are "
                                "on the quote.", parent=app)
            return
        copied = copy_quote_text(current)
        say("The quote is on the clipboard as text - ready to paste into an "
            "email." if copied else "The clipboard could not be used.",
            "ok" if copied else "err")

    def copy_quote_text(current):
        return to_clipboard(app, quote_model.as_text(current))

    def order_failed(exc):
        messagebox.showerror("The order was not written",
                             "%s %s" % (exc.message, exc.hint), parent=app)
        say("The order was not written.", "err")

    def order_done(current, result):
        quote_model.mark_ordered(current, result, quote_folder(app))
        remember_defaults(current)
        number = result["number"]
        say("Quote %s is order #%s on the website." % (current.get("number"),
                                                       number), "ok")
        if result.get("note"):
            say(result["note"], "warn")
            messagebox.showwarning(
                "The order came to a different total",
                result["note"] + "\n\nThe order exists and is right; the "
                "quote is the number the customer is holding, so it is worth "
                "a word with them.", parent=app)
        refresh()
        url = woo_orders.order_edit_url(
            app.settings.get("woo_site_url", "") or "", result.get("id"))
        if url:
            app.open_webpages([url])

    # --------------------------------------------------------------- quotes
    def open_saved():
        chosen = str(saved_var.get() or "").strip()
        folder = quote_folder(app)
        candidates = [folder / ("%s.json" % chosen)] if chosen else []
        path = next((p for p in candidates if p.is_file()), None)
        if path is None:
            messagebox.showinfo(
                "Pick a quote",
                "Choose one of the saved quotes in the list first.",
                parent=app)
            return
        try:
            current = quote_model.load(path)
        except quote_model.QuoteError as exc:
            messagebox.showerror("That quote could not be opened",
                                 "%s %s" % (exc.message, exc.hint),
                                 parent=app)
            return
        state["path"] = path
        populate(current)
        say("Opened %s." % path.name)

    def start_new():
        current = state["quote"]
        if quote_model.items_of(current) and not messagebox.askyesno(
                "Start a new quote?",
                "This quote has %d card(s) on it. Anything not saved is lost."
                % len(quote_model.items_of(current)), parent=app):
            return
        blank = quote_model.new_quote(
            currency=app.settings.get("currency_prefix", "C$") or "",
            company=app.settings.get("quote_company", "") or "",
            today=datetime.now().date())
        blank["look"]["color"] = (app.settings.get("quote_color")
                                  or DEFAULT_QUOTE_COLOR)
        blank["look"]["logo"] = app.settings.get("quote_logo", "") or ""
        blank["look"]["contact"] = app.settings.get("quote_contact", "") or ""
        state["path"] = None
        saved_var.set("")
        populate(blank)
        say("A new quote - %s." % (blank.get("number") or "unnumbered yet"))

    # ------------------------------------------------------------- the look
    def pick_colour():
        chosen = colorchooser.askcolor(
            color=quote_pdf.parse_colour(colour_var.get()), parent=app,
            title="The quote's colour")
        if not chosen or not chosen[1]:
            return
        colour_var.set(str(chosen[1]).upper())
        paint_swatch()

    def choose_logo():
        path = filedialog.askopenfilename(
            title="The logo for the quote",
            filetypes=[("Images", "*.png *.jpg *.jpeg *.gif *.bmp *.webp"),
                       ("All files", "*.*")], parent=app)
        if not path:
            return
        try:
            from PIL import Image as _PILImage
            with _PILImage.open(path) as opened:
                opened.verify()
        except Exception:
            messagebox.showwarning(
                "That file is not an image",
                "%s could not be opened as a picture, so the quote would "
                "print without it." % Path(path).name, parent=app)
            return
        logo_var.set(str(path))
        say("Logo: %s" % Path(path).name)

    try:
        colour_var.trace_add("write", lambda *_: paint_swatch())
    except Exception:
        pass

    # -------------------------------------------------------------- starting
    folder = quote_folder(app)
    refresh()
    folder_label.configure(text="Quotes are saved in %s" % folder)
    say("A new quote. Search the stock and add the cards, or open a saved "
        "quote above.")
    start_new()
    attach_tooltips(parent)


def build_newphotos(parent, app):
    """Replace one card's photos, then put every marketplace page on screen.

    The old version wrote reminder rows into the checklist; it now does the
    job instead of describing it: find the product, open the folder holding
    the replacements, offer the 9-card split, and open the WordPress edit page
    plus the other marketplaces. With the CanadianShopper plugin installed the
    staged photos can be re-wired too.
    """
    panel_header(parent, app, "newphotos")
    box = ttk.Frame(parent)
    box.pack(fill="x")
    #  What the panel *says* lives underneath the work: the sheets summary and
    #  the running status are read after the card is found, not before.
    notes = getattr(parent, "_notes_frame", None) or box

    keys_file = BASE / "woo-keys.txt"
    term = tk.StringVar(master=box)
    #  The stock search's own box: what is typed there is a card to find, not
    #  a card that has already been found, so the two never share a variable.
    stock_term = tk.StringVar(master=box)
    sheets_text = {"label": None}     # set once the strip is built below
    hint = ttk.Label(notes, text="", style="Dim.TLabel", wraplength=760,
                     justify="left")

    def status(text):
        hint.configure(text=text)

    # -- an order's cards, nine at a time ----------------------------------
    #  A sheet holds nine cards, so the replacements are done in nines. The
    #  sitting is kept on the app, like the photo pool: the tabs view rebuilds
    #  this panel every time its tab is opened, and looking at another tab
    #  must not throw away which nine are on the table.
    sitting = getattr(app, "photo_sitting", None)
    if not isinstance(sitting, dict):
        sitting = {"order": None, "batch": [], "waiting": [], "products": {}}
        app.photo_sitting = sitting
    queue_state = {"data": photo_queue.load_state(BASE /
                                                  photo_queue.STATE_NAME)}
    queue_widgets = {}

    def queue_number():
        return str((sitting.get("order") or {}).get("number") or "")

    def queue_done():
        """The cards of this order already photographed, as remembered."""
        number = queue_number()
        return (photo_queue.done_for(queue_state["data"], number)
                if number else [])

    def queue_remember(rows):
        """Remember that these cards have been photographed."""
        number = queue_number()
        rows = [row for row in (rows or []) if isinstance(row, dict)]
        if not number or not rows:
            return
        photo_queue.remember(queue_state["data"], number,
                             [row.get("id") for row in rows])
        try:
            photo_queue.save_state(BASE / photo_queue.STATE_NAME,
                                   queue_state["data"])
        except photo_queue.QueueError as exc:
            app.console_line(exc, "err")

    def sitting_products(rows=None):
        """The website's own records for the cards in this sitting."""
        rows = sitting.get("batch") if rows is None else rows
        return [sitting["products"].get(row.get("id")) for row in rows or []]

    def queue_next_sitting():
        sitting["batch"], sitting["waiting"] = photo_queue.next_batch(
            sitting.get("order") or {}, queue_done())

    def queue_sentence():
        return photo_queue.headline(sitting.get("order"),
                                    sitting.get("batch") or [],
                                    sitting.get("waiting") or [],
                                    len(queue_done()))

    def refresh_queue():
        """Draw the nine on the table and the sentence under them."""
        batch = list(sitting.get("batch") or [])
        listing_widget = queue_widgets.get("list")
        if listing_widget is not None:
            listing_widget.delete(0, "end")
            for line in photo_queue.describe_batch(batch):
                listing_widget.insert("end", line)
        text_widget = queue_widgets.get("text")
        if text_widget is not None:
            text_widget.configure(text=queue_sentence())

    def build_queue():
        """Read an order and queue its cards that can still be bought."""
        #  A variable that has never been typed in reads as nothing at all.
        number = str(order_term.get() or "").strip()
        if not number:
            messagebox.showinfo(
                "Which order?",
                "Type the order's number - the one on the dashboard - and "
                "press Build again.", parent=app)
            return
        site, key, secret = read_woo_credentials(keys_file)
        if not (site and key and secret):
            if ask_for_keys():
                return
            return
        status("Reading order %s and its cards' stock from your website..."
               % number)

        def work():
            order = woo_orders.find_order(site, key, secret, number)
            products = {}
            for line in order.get("line_items") or []:
                if not isinstance(line, dict):
                    continue
                try:
                    product_id = int(line.get("product_id") or
                                     line.get("variation_id") or 0)
                except (TypeError, ValueError):
                    continue
                if not product_id or product_id in products:
                    continue
                code, data = woo_get(site,
                                     "/wp-json/wc/v3/products/%d" % product_id,
                                     {}, key, secret)
                products[product_id] = (data if code == 200 and
                                        isinstance(data, dict) else {})
            return order, products

        def arrived(result, error):
            if error is not None:
                messagebox.showwarning(
                    "The order could not be read",
                    "%s\n\nCheck the number in the dashboard, and that the "
                    "keys in woo-keys.txt are this shop's." % error,
                    parent=app)
                status("The order could not be read: %s" % error)
                return
            order, products = result
            built = photo_queue.from_order(order, products)
            sitting.update({"order": built, "products": products})
            queue_next_sitting()
            order_term.set(built["number"] or number)
            refresh_queue()
            app.console_line(
                "Order %s%s: %d card%s need a photograph here, %d in this "
                "sitting." % (
                    built["number"] or number,
                    (" for %s" % built["customer"]) if built["customer"] else "",
                    len(built["rows"]),
                    "" if len(built["rows"]) == 1 else "s",
                    len(sitting["batch"])), "ok")
            for entry in built["skipped"]:
                #  Named rather than dropped: a card that quietly leaves the
                #  queue is a card nobody photographs.
                app.console_line("Not in the queue: %s - %s." %
                                 (entry["name"], entry["why"]), "dim")
            status(queue_sentence())

        in_background(app, work, arrived)

    def move_sitting(delta):
        listing_widget = queue_widgets.get("list")
        picked = listing_widget.curselection() if listing_widget else ()
        if not picked:
            messagebox.showinfo(
                "Pick a card first",
                "Select the card in the nine that you want to move.",
                parent=app)
            return
        rows = list(sitting.get("batch") or [])
        landed = photo_queue.move(rows, picked[0], delta)
        sitting["batch"] = rows
        refresh_queue()
        if listing_widget is not None and rows:
            listing_widget.selection_set(min(landed, len(rows) - 1))

    def mark_sitting():
        batch = list(sitting.get("batch") or [])
        if not batch:
            messagebox.showinfo(
                "Nothing to mark",
                "Build the queue from an order first - there are no cards in "
                "this sitting.", parent=app)
            return
        queue_remember(batch)
        queue_next_sitting()
        refresh_queue()
        status(queue_sentence())
        app.console_line("%d card%s marked as photographed for order %s." % (
            len(batch), "" if len(batch) == 1 else "s", queue_number()), "ok")

    def start_again():
        number = queue_number()
        if not number:
            messagebox.showinfo(
                "No order yet",
                "Build the queue from an order first.", parent=app)
            return
        if not messagebox.askyesno(
                "Forget what has been photographed?",
                "Order %s keeps a note of which cards already have new "
                "photos.\n\nForgetting it offers every card again, from the "
                "first. Nothing on the website is changed." % number,
                parent=app):
            return
        photo_queue.forget(queue_state["data"], number)
        try:
            photo_queue.save_state(BASE / photo_queue.STATE_NAME,
                                   queue_state["data"])
        except photo_queue.QueueError as exc:
            app.console_line(exc, "err")
        queue_next_sitting()
        refresh_queue()
        status(queue_sentence())

    # -- finding the product ------------------------------------------------
    def ask_for_keys():
        """Offer the API-key setup; True when the user wants it right now."""
        enter = messagebox.askyesno(
            "Save your website API keys?",
            "Alex Collect can look the card up on your website and open its "
            "product edit page directly.\n\n"
            "That uses the WooCommerce keys in woo-keys.txt - the same pair "
            "the rest of the app uses, read-only being enough for the lookup. "
            "It is a one-time setup, and every later photo replacement becomes "
            "one click instead of a search.\n\n"
            "Enter the keys now?", parent=app)
        if not enter:
            return False
        open_woo_keys_file(app, app.settings.get("woo_site_url", ""))
        status("Fill in woo-keys.txt, save it, then press Find again.")
        return True

    def choose_product(rows, query):
        """Pick one of several matching products; None means cancelled."""
        top = tk.Toplevel(app)
        top.title("Which product?")
        top.transient(app)
        top.geometry("640x360")
        top.grab_set()
        ttk.Label(top, text="Several products match %r. Pick the one whose "
                  "photos need replacing:" % query, wraplength=600,
                  justify="left").pack(anchor="w", padx=8, pady=(8, 4))
        listing = tk.Listbox(top, height=13, exportselection=False)
        for row in rows:
            text = row["name"] or "(untitled)"
            if row["sku"]:
                text += "   [%s]" % row["sku"]
            listing.insert("end", text)
        listing.pack(fill="both", expand=True, padx=8)
        listing.selection_set(0)
        chosen = {"row": None}

        def accept(*_event):
            picked = listing.curselection()
            if picked:
                chosen["row"] = rows[picked[0]]
            top.destroy()

        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=8, pady=6)
        ttk.Button(buttons, text="Use this product",
                   command=accept).pack(side="right")
        ttk.Button(buttons, text="Cancel",
                   command=top.destroy).pack(side="right", padx=8)
        listing.bind("<Double-Button-1>", accept)
        attach_tooltips(top)
        app.wait_window(top)
        return chosen["row"]

    def find_product(query):
        """Product dict, None when no lookup was possible, False if cancelled."""
        site, key, secret = read_woo_credentials(keys_file)
        status("Looking for %r on %s ..." % (query, site))
        try:
            code, data = woo_get(site, "/wp-json/wc/v3/products",
                                 {"search": query, "per_page": 20}, key, secret)
        except Exception as exc:
            messagebox.showwarning(
                "Lookup failed",
                "Could not search your website:\n%s\n\nThe product list will "
                "open instead - pick the card there." % exc, parent=app)
            return None
        if code != 200 or not isinstance(data, list):
            messagebox.showwarning(
                "Lookup failed",
                "Your website answered HTTP %s.\n\nThe product list will open "
                "instead - pick the card there." % code, parent=app)
            return None
        # Keep the images: the replacement is named after the card's current
        # website image, so dropping them here would silently fall back to the
        # scan's own filename.
        rows = [{"id": p.get("id"), "name": (p.get("name") or "").strip(),
                 "sku": (p.get("sku") or "").strip(),
                 "images": p.get("images") or []}
                for p in data if isinstance(p, dict) and p.get("id")]
        if not rows:
            messagebox.showinfo(
                "No product found",
                "Nothing on your website matches %r.\n\nThe filtered product "
                "list will open so you can look by hand." % query, parent=app)
            return None
        if len(rows) == 1:
            return rows[0]
        return choose_product(rows, query) or False

    # -- the photo work -----------------------------------------------------
    def wire_args():
        """The wire arguments the whole-batch path uses."""
        return ["--mode", "wire", "--cookie-file", str(CS_COOKIE_FILE),
                "--ready-dir", str(canadianshopper_ready_dir(app)),
                "--cache", str(canadianshopper_cache_path(app))]

    def replace_args(title, front, back=None):
        """The CSV-free per-card arguments (plugin 1.0.15 and newer)."""
        args = ["--mode", "replace", "--title", str(title),
                "--front", str(front), "--cookie-file", str(CS_COOKIE_FILE)]
        if back:
            args += ["--back", str(back)]
        return args

    def replace_dir():
        """Where the chosen replacements are written for this batch."""
        folder = Path(app.settings.get("pipeline_dir") or WORK) / "replacements"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    #  The sheets stay loaded for the whole sitting, so the second card does
    #  not mean splitting the scan again - and the images already used are not
    #  offered for the next one.
    pool = getattr(app, "photo_pool", None)
    if pool is None:
        #  Kept on the app, not on the panel: the tab is rebuilt when it is
        #  opened again, and re-splitting the sheets each time would throw away
        #  which images had already been used.
        pool = photo_pool.PhotoPool()
        app.photo_pool = pool

    def sheet_files():
        return [("Images", "*.jpg *.jpeg *.png *.tif *.tiff *.bmp *.webp"),
                ("All files", "*.*")]

    def add_sheets():
        """Load one or more replacement sheets; False when nothing was added."""
        chosen = filedialog.askopenfilenames(
            title="Which replacement sheets? (front first, then back)",
            initialdir=app.settings.get("scan_dir", str(BASE)),
            filetypes=sheet_files())
        if not chosen:
            return False
        chosen = list(chosen) if not isinstance(chosen, str) else [chosen]
        #  The replacements folder keeps every card image this app has ever
        #  cut out of a scan. Before another pile is added to it, the older
        #  ones are offered a home - the tiles this sitting still holds are
        #  never part of that, because they are about to be used.
        if not app.prepare_image_folder(
                replace_dir(), keep=[tile["path"] for tile in pool.tiles()],
                what="this sitting"):
            return False
        pool.tiles_dir = replace_dir()
        failed, added = [], 0
        #  Splitting a high-resolution scan takes seconds, and this used to run
        #  with nothing on screen at all - no dialog, no bar, no change - which
        #  is indistinguishable from a hung program. The window names the sheet
        #  being worked on and the bar moves once per sheet.
        total = len(chosen)
        status("Reading %d scan%s - a big one takes a few seconds..." % (
            total, "" if total == 1 else "s"))
        try:
            app.update_idletasks()
        except Exception:
            pass
        progress = ProgressWindow(
            app, "Reading your scans",
            "Splitting %s into card images. A high-resolution scan takes a "
            "few seconds; nothing is saved until it is done."
            % Path(chosen[0]).name, total=total)
        try:
            for index, path in enumerate(chosen, start=1):
                progress.step("Splitting %s (%d of %d)..." %
                              (Path(path).name, index, total),
                              done=index - 1, total=total)
                try:
                    pool.add_sheet(path, index=len(pool.sheets))
                except photo_pool.PhotoPoolError as exc:
                    failed.append("%s: %s" % (Path(path).name, exc))
                    continue
                added += 1
                progress.step(done=index, total=total)
        finally:
            progress.close()
        refresh_sheets()
        if failed:
            messagebox.showwarning(
                "Some sheets were not added", "\n".join(failed), parent=app)
        if added:
            #  The next thing to do, at the moment it becomes possible: this
            #  is where a sitting used to stall with the scans loaded and no
            #  idea which of the buttons came next.
            status("%d sheet%s loaded - %d image%s to use. Now type the "
                   "card's name or SKU in Step 3 and press Find the card..."
                   % (added, "" if added == 1 else "s", len(pool.unused()),
                      "" if len(pool.unused()) == 1 else "s"))
        return bool(added)

    def refresh_sheets():
        """Say what is loaded, and how much of it is still unused."""
        label = sheets_text["label"]
        if label is None:
            return
        refresh_strip()
        if not pool.sheets:
            label.configure(text="No replacement sheets loaded yet - Add "
                            "sheets starts here, and they stay loaded for the "
                            "next card too.")
            return
        used, total = pool.progress()
        label.configure(text="  |  ".join(pool.summary()) +
                        "     (%d of %d images used)" % (used, total))

    def clear_sheets():
        pool.clear()
        #  The pictures belong to the sheets that just went away, so they go
        #  too rather than being kept for names that will never come back.
        if getattr(app, "_tile_thumbs", None) is not None:
            app._tile_thumbs.clear()
        refresh_sheets()
        status("Sheets cleared.")

    def ensure_images():
        """Make sure a free image is there to pick; say so when none is left.

        Sheets stay loaded for the whole sitting, and each card takes a front
        and a back off them, so a long sitting does eventually use the lot.
        Pressing Find then used to do nothing whatsoever - the button looked
        broken rather than finished - so the dead end is spoken instead.
        """
        if pool.unused():
            return True
        add_sheets()
        if pool.unused():
            return True
        if pool.sheets:
            _used, total = pool.progress()
            status("Every image on the loaded sheets has been used. Add "
                   "another sheet, or press Clear and load these again.")
            messagebox.showinfo(
                "That is the whole sheet",
                "All %d images on the loaded sheets already have a card.\n\n"
                "Add another scan to carry on, or press Clear and load the "
                "sheet again." % total, parent=app)
        return False

    def plan_the_photos(product, wants_back, old_pair_ids=()):
        """What comes off the product, what stays, and what is left alone.

        Nothing is uploaded or written here: this is the answer the review
        window shows before anything happens, and the same answer the plain
        questions used to work out for themselves.

        Returns ``None`` when the question about a gallery row that does not
        say whether it is the old back was closed, which means "change
        nothing".
        """
        rows = woo_media.existing_images(product)
        remove_ids = list(old_pair_ids)
        if wants_back:
            #  A gallery that predates the -front/-back naming has no readable
            #  back, and pair_ids() would quietly treat the first row as the
            #  only one to replace - leaving the old back beside the new one.
            #  Ask instead of assuming.
            try:
                unread = photo_replace.unread_back_rows(rows)
            except Exception:                 # noqa: BLE001 - never fatal
                unread = []
            #  The row already being replaced as the front is not a candidate
            #  for the back, so it is not offered again.
            unread = [row for row in unread
                      if row["id"] not in set(remove_ids)]
            if unread:
                #  The question is answered by looking, so each candidate
                #  carries its own address: the gallery rows themselves are
                #  names only, and a name cannot be looked at.
                addresses = {str(image.get("id")): str(image.get("src") or "")
                             for image in (product.get("images") or [])
                             if isinstance(image, dict)}
                unread = [dict(row, src=addresses.get(
                    str(row.get("id")), "")) for row in unread]
                choice = choose_old_back(unread, product.get("name") or "")
                if choice.get("cancel"):
                    return None
                remove_ids += [i for i in (choice.get("remove") or [])
                               if i not in remove_ids]
        staying = [row for row in rows if row["id"] not in set(remove_ids)]
        leaving = [row for row in rows if row["id"] in set(remove_ids)]
        return {"rows": rows, "remove_ids": remove_ids, "staying": staying,
                "leaving": leaving}

    def offer_wordpress_password():
        """Offer the two extra lines that let the app upload by itself.

        Once per session: a repeated nag is worse than a manual upload, and
        the offer is still here next time the app starts. It is asked before
        the review window as well as inside the upload, because a window that
        says "the website cannot be done" with no way to fix it in front of
        you is a worse answer than the one-time question.
        """
        site, key, secret = read_woo_credentials()
        _wp_site, username, app_password = read_wordpress_credentials()
        if not (key and secret) or (username and app_password):
            return False
        if getattr(app, "_wp_upload_asked", False):
            return False
        app._wp_upload_asked = True
        if messagebox.askyesno(
                "Upload replacements straight from here?",
                "Alex Collect can upload the new photos and set them on the "
                "product by itself.\n\nThat needs two more lines in "
                "woo-keys.txt: your WordPress username and an Application "
                "Password (Users > Profile > Application Passwords).\n\nAdd "
                "them now? The file is private and only this account can read "
                "it.", parent=app):
            open_woo_keys_file(app, site)
            return True
        return False

    def upload_to_site(app, product, front_path, back_path=None,
                       old_pair_ids=(), plan=None, decided=None):
        """Upload the pair and make it the product's photos on the website.

        Returns True when the website was updated. Nothing is sent when the
        site, the keys, or the user's consent are missing.

        ``plan`` is what :func:`plan_the_photos` worked out. ``decided`` is
        the review window's answer - it has already shown the old photos and
        the new ones side by side and been pressed once, so the questions
        below are not asked a second time. Without either, this does exactly
        what it always did: asks, then acts.
        """
        site, key, secret = read_woo_credentials()
        wp_site, username, app_password = read_wordpress_credentials()
        photos = " and ".join(Path(x).name for x in
                              (front_path, back_path) if x is not None)
        if not (key and secret):
            return False
        if not (username and app_password):
            offer_wordpress_password()
            return False
        base = woo_media.site_root(wp_site or site)
        if not base:
            return False
        if not woo_media.is_https(base):
            messagebox.showwarning(
                "HTTPS needed",
                "WordPress only accepts an Application Password over HTTPS, "
                "and the saved address is %s.\n\nThe photos are saved; "
                "upload them from the media library instead." % base,
                parent=app)
            return False

        #  The old pair comes off the product before the new one goes on, so a
        #  listing never carries two backs. Removing a photo from a product is
        #  not deleting it: the file stays in the media library.
        if plan is None:
            plan = plan_the_photos(product, back_path is not None,
                                   old_pair_ids)
            if plan is None:
                return False
        staying, leaving = plan["staying"], plan["leaving"]
        if decided is not None:
            #  The review window already showed what leaves and what stays,
            #  with pictures of both sides, and was pressed once.
            keep_ids = (None if decided.get("keep_old")
                        else [row["id"] for row in staying])
            replace_old = bool(leaving) and not decided.get("keep_old")
        else:
            words = ["Upload %s and make them the photos for:" % photos, "",
                     product.get("name") or "(untitled product)"]
            if leaving:
                words += ["", "Taken off this product (the image files stay "
                          "in your media library):"]
                words += ["  - %s" % (row["name"] or row["id"])
                          for row in leaving]
            if staying:
                words += ["", "Left alone:"]
                words += ["  - %s" % (row["name"] or row["id"])
                          for row in staying]
            words += ["", "Yes - take those off and put the new photos on",
                      "No - add the new photos and leave every existing one",
                      "Cancel - do not upload"]
            #  Yes means "replace the old pair", which is the opposite of
            #  keeping it - an easy inversion, so the name says what the
            #  answer means.
            replace_old = messagebox.askyesnocancel(
                "Put these photos on the website?", "\n".join(words),
                parent=app)
            if replace_old is None:
                return False
            keep_ids = [row["id"] for row in staying] if replace_old else None
        status("Uploading %s..." % photos)
        try:
            result = woo_media.replace_product_photos(
                base, key, secret, username, app_password, product,
                front_path, back_path, keep_ids=keep_ids)
        except woo_media.MediaError as exc:
            (messagebox.showwarning if exc.partial else messagebox.showerror)(
                "The photos were not put on the product", exc.message,
                parent=app)
            app.console_line("Photo upload: %s" % exc.message, "err")
            status("The photos are saved, but the website was not updated.")
            return False
        front = result["front"]
        app.console_line("Uploaded %s to the website (media ID %s)." %
                         (Path(front_path).name, front["id"]), "ok")
        if result.get("back"):
            app.console_line("Uploaded %s to the website (media ID %s)." %
                             (Path(back_path).name, result["back"]["id"]), "ok")
        if replace_old and leaving:
            app.console_line(
                "Removed %s from the product gallery; the image files are "
                "still in your media library." %
                " and ".join(row["name"] or str(row["id"]) for row in leaving),
                "dim")
        status("The website now shows %s." % photos)
        #  The product shows the new pair either way. What the media library
        #  calls the files is a separate fact, and the one that made a
        #  finished upload look unattached - so it is said, not assumed.
        attached = result.get("attached") or {}
        loose = attached.get("failed") or []
        if loose:
            app.console_line(
                "The new photos are on the product, but the media library "
                "still marks them unattached: %s"
                % (loose[0].get("why") or "the website did not say why."),
                "warn")
        elif attached.get("attached"):
            app.console_line(
                "The media library shows the new photos attached to this "
                "product.", "dim")
        for attachment in (front, result.get("back")):
            if attachment and attachment.get("source_url"):
                app.console_line(attachment["source_url"], "dim")
        return True

    def single_product(product):
        """True when one real product was picked, not a search fallback."""
        return bool(isinstance(product, dict) and product.get("id") and
                    str(product.get("name") or "").strip())

    def choose_tile(candidates, question, more_scan=None, preselect=None):
        """Let the user pick one image by looking at it; None means no choice.

        The tiles are named Scan01_4.webp and so on, which says nothing about
        what is on them, so they are shown as pictures captioned with the slot
        and sheet they came from. When Tk cannot draw the pictures (no image
        support, or a test stub) the same choices fall back to a plain list.

        ``more_scan`` is offered as a button when the wanted image is not on
        this sheet - the back of a card is often scanned with the front, but
        not always, and refusing to look elsewhere would be arbitrary.
        ``preselect`` is the tile proposed before the user decides: normally
        the back in the same slot as the chosen front.
        """
        if not candidates and more_scan is None:
            return None
        if len(candidates) == 1 and more_scan is None and preselect is None:
            return candidates[0]

        tiles_by_path = {str(t.get("path")): t for t in candidates}
        #  Decoding nine tiles is quick, but it used to happen before the
        #  window existed - so a slow first decode showed nothing at all and
        #  the program looked hung. One cache per sitting also means the
        #  second card reuses these pictures instead of reading them again.
        thumbs = getattr(app, "_tile_thumbs", None)
        if thumbs is None:
            thumbs = photo_thumbs.Thumbnails()
            app._tile_thumbs = thumbs
        keep = {}                     # PhotoImage objects Tk must not free
        pictures = {}
        sheet_order = list(dict.fromkeys(str(t.get("sheet_path") or
                                             t.get("sheet") or "")
                                         for t in candidates))
        mixed_sheets = len([x for x in sheet_order if x]) > 1
        mixed_sides = len({t.get("side") or "" for t in candidates}) > 1

        def short_caption(tile):
            """Slot and side, and the sheet only when the grid mixes them."""
            sheet = ""
            if mixed_sheets:
                key = str(tile.get("sheet_path") or tile.get("sheet") or "")
                if key in sheet_order:
                    sheet = "S%d" % (sheet_order.index(key) + 1)
            return photo_thumbs.caption(tile, sheet=sheet, side=mixed_sides)

        #  One picture, made before the window exists, decides whether this
        #  run can show pictures at all: Tk without image support falls back
        #  to the same choices as a plain list. It is also the slowest single
        #  decode, and it is cached, so the grid does not repeat it.
        if candidates:
            first_key = str(candidates[0].get("path"))
            first = photo_thumbs.as_photo(thumbs.get(first_key))
            if first is not None:
                keep[first_key] = first
                pictures[first_key] = first

        top = tk.Toplevel(app)
        top.title("Which image?")
        top.transient(app)
        top.grab_set()
        chosen = {"tile": None}
        shown = {"tiles": list(candidates)}

        def by_picture():
            """Actions on top, the grid in the middle, the words underneath.

            The buttons used to sit below a grid that could be taller than the
            window, so at 800x600 they were simply off-screen; the grid now
            scrolls instead, and every button is reachable without scrolling.
            """
            width = min(900, max(560, app.winfo_screenwidth() - 60))
            height = min(640, max(430, app.winfo_screenheight() - 90))
            top.geometry("%dx%d" % (width, height))
            bar = ttk.Frame(top)
            bar.pack(fill="x", padx=10, pady=(10, 4))
            accept_button = ttk.Button(bar, text="Use this image",
                                       command=lambda: accept())
            accept_button.pack(side="right")
            ttk.Button(bar, text="Cancel", command=top.destroy).pack(
                side="right", padx=8)
            if more_scan is not None:
                ttk.Button(bar, text="Another scan...",
                           command=lambda: another()).pack(side="right",
                                                          padx=8)
            chosen_line = ttk.Label(bar, text="", style="Dim.TLabel")
            chosen_line.pack(side="left")

            holder = ScrollFrame(top)
            holder.pack(fill="both", expand=True, padx=10, pady=(0, 4))
            cells = {}
            state = {"key": None}

            def accept(*_event):
                tile = tiles_by_path.get(state["key"] or "")
                if tile is not None:
                    chosen["tile"] = tile
                top.destroy()

            def choose(key):
                state["key"] = key
                for other, cell in cells.items():
                    picked = other == key
                    cell.configure(
                        highlightbackground="#2f6fd0" if picked else "#d8dce2",
                        highlightthickness=3 if picked else 1)
                tile = tiles_by_path.get(key or "")
                chosen_line.configure(text=short_caption(tile) if tile else "")

            def draw(tiles):
                for child in holder.inner.winfo_children():
                    child.destroy()
                cells.clear()
                shown["tiles"] = list(tiles)
                for row in photo_thumbs.rows(tiles):
                    line = ttk.Frame(holder.inner)
                    line.pack(anchor="w", pady=4)
                    for tile in row:
                        key = str(tile.get("path"))
                        cell = tk.Frame(line, highlightthickness=1,
                                        highlightbackground="#d8dce2")
                        cell.pack(side="left", padx=6)
                        label = ttk.Label(cell)
                        if key in pictures:
                            label.configure(image=pictures[key])
                        label.pack(padx=2, pady=(2, 0))
                        caption = short_caption(tile)
                        if preselect is not None and \
                                str(preselect.get("path")) == key:
                            caption += "  \u00b7 proposed"
                        ttk.Label(cell, text=caption, style="Dim.TLabel",
                                  wraplength=photo_thumbs.THUMB_SIZE[0]
                                  ).pack(padx=2, pady=(0, 2))
                        for widget in (cell, label):
                            widget.bind("<Button-1>",
                                        lambda _e, k=key: choose(k))
                            widget.bind("<Double-Button-1>",
                                        lambda _e, k=key: (choose(k), accept()))
                        cells[key] = cell
                if shown["tiles"]:
                    wanted = None
                    if preselect is not None and \
                            str(preselect.get("path")) in cells:
                        wanted = str(preselect.get("path"))
                    choose(wanted or str(shown["tiles"][0].get("path")))

            def load_pictures(tiles):
                """Fill in the pictures after the window is on screen."""
                for index, tile in enumerate(tiles, start=1):
                    key = str(tile.get("path"))
                    if key in pictures:
                        continue
                    photo = photo_thumbs.as_photo(thumbs.get(key))
                    if photo is not None:
                        keep[key] = photo
                        pictures[key] = photo
                        if index % 3 == 0:
                            #  Paint the ones already done rather than
                            #  showing an empty grid until the last tile.
                            try:
                                top.update_idletasks()
                            except Exception:
                                pass

            draw(candidates)
            #  The window is up and answering before the first picture is
            #  decoded, so even a slow scan shows "opening" instead of nothing.
            try:
                top.update_idletasks()
            except Exception:
                pass
            load_pictures(shown["tiles"])
            draw(shown["tiles"])

            def another():
                tiles = more_scan()
                if not tiles:
                    return
                for tile in tiles:
                    tiles_by_path[str(tile.get("path"))] = tile
                draw(tiles)
                load_pictures(tiles)
                draw(tiles)

            ttk.Label(top, text=question, wraplength=max(500, width - 40),
                      justify="left").pack(anchor="w", padx=10)
            ttk.Label(top, text="These are the card images on your sheets - "
                      "pick the one that belongs to this card. The grid "
                      "scrolls; double-click a picture to use it straight "
                      "away.", style="Dim.TLabel",
                      wraplength=max(500, width - 40),
                      justify="left").pack(anchor="w", padx=10, pady=(0, 8))
            accept_button.configure(command=accept)
            top.bind("<Return>", accept)
            attach_tooltips(top)
            app.wait_window(top)
            return chosen["tile"]

        def by_list():
            """The fallback: the same choices as names, without pictures."""
            top.geometry("460x320")
            ttk.Label(top, text=question, wraplength=430,
                      justify="left").pack(anchor="w", padx=8, pady=(8, 4))
            listing = tk.Listbox(top, height=11, exportselection=False)
            listing.pack(fill="both", expand=True, padx=8)

            def fill(tiles):
                shown["tiles"] = list(tiles)
                listing.delete(0, "end")
                keys = []
                for tile in tiles:
                    keys.append(str(tile.get("path")))
                    line = photo_thumbs.describe(tile)
                    if preselect is not None and keys[-1] == \
                            str(preselect.get("path")):
                        line += "   - proposed"
                    listing.insert("end", line)
                if not tiles:
                    return
                #  The proposed image is the one already selected, so pressing
                #  Use this image accepts the pairing without hunting for it.
                wanted = 0
                if preselect is not None and \
                        str(preselect.get("path")) in keys:
                    wanted = keys.index(str(preselect.get("path")))
                listing.selection_set(wanted)

            fill(candidates)

            def accept(*_event):
                picked = listing.curselection()
                if picked and shown["tiles"]:
                    chosen["tile"] = shown["tiles"][picked[0]]
                top.destroy()

            def another():
                tiles = more_scan()
                if tiles:
                    fill(tiles)

            row = ttk.Frame(top)
            row.pack(fill="x", padx=8, pady=6)
            ttk.Button(row, text="Use this image",
                       command=accept).pack(side="right")
            ttk.Button(row, text="Cancel",
                       command=top.destroy).pack(side="right", padx=8)
            if more_scan is not None:
                ttk.Button(row, text="Another scan...",
                           command=another).pack(side="left")
            listing.bind("<Double-Button-1>", accept)
            attach_tooltips(top)
            app.wait_window(top)
            return chosen["tile"]

        return by_picture() if pictures else by_list()

    def choose_old_back(rows, product_name):
        """Ask which gallery photo is the old back, when the name does not say.

        A product gallery that predates the ``-front``/``-back`` convention
        cannot be read by filename. Choosing the first row as the front and
        ignoring the rest leaves the old back sitting beside the new one,
        which is how a listing ends up with two backs - so the user is asked.

        Asked by looking: ``IMG_2231.jpg`` says nothing about which side of a
        card it is, so the photos themselves are shown and clicked. A row whose
        picture cannot be fetched is still a cell carrying its name, so the
        choice is never missing.

        Returns ``{"remove": [ids]}``, or ``{"cancel": True}``.
        """
        rows = [row for row in rows or () if isinstance(row, dict)]
        answer = {"cancel": True, "remove": []}
        chosen = {"index": None}
        top = tk.Toplevel(app)
        top.title("Which photo is the old back?")
        top.transient(app)
        top.geometry("760x640")
        top.grab_set()
        ttk.Label(top, text=product_name or "This product",
                  font=("TkDefaultFont", 10, "bold"),
                  wraplength=720, justify="left").pack(
                      anchor="w", padx=10, pady=(10, 2))
        ttk.Label(top, text="None of these photos says whether it is the front "
                  "or the back, so Alex Collect will not guess. Click the photo "
                  "that is the old BACK: it is taken off this product before "
                  "the new one goes on. The image file is not deleted - it "
                  "stays in your media library.",
                  wraplength=720, justify="left").pack(
                      anchor="w", padx=10, pady=(0, 6))
        buttons = ttk.Frame(top)
        buttons.pack(side="bottom", fill="x", padx=10, pady=8)
        hint = ttk.Label(top, text="Click the photo that is the old back.",
                         style="Dim.TLabel", wraplength=720, justify="left")
        hint.pack(side="bottom", anchor="w", padx=10)
        body = ttk.Frame(top)
        body.pack(fill="both", expand=True, padx=10, pady=2)

        def name_of(row):
            return str(row.get("name") or "(no filename)")

        items = [{"caption": name_of(row), "note": "position %d" % (index + 1)}
                 for index, row in enumerate(rows)]
        keep = []
        cells = {}

        def note_for(index, picked):
            """The line under a photo: its name, and whether it is the back."""
            parts = ["OLD BACK" if picked else "",
                     "position %d" % (index + 1), name_of(rows[index])]
            return " \u00b7 ".join(part for part in parts if part)

        def mark():
            """Show on every cell which photo is the chosen one."""
            for index, (cell, _label, note) in cells.items():
                picked = index == chosen["index"]
                cell.configure(
                    highlightthickness=3 if picked else 1,
                    highlightbackground="#2f6fd0" if picked else "#d8dce2")
                note.configure(text=note_for(index, picked))

        def clicked(index):
            chosen["index"] = index
            mark()
            hint.configure(text="The old back is %s. It comes off this "
                           "product when the photos are put on."
                           % name_of(rows[index]))

        cells.update(picture_cells(body, items, 4, clicked, size=(132, 176)))
        mark()

        def load():
            """Every row's picture, downloaded so it can be looked at."""
            folder = (Path(app.settings.get("pipeline_dir") or WORK)
                      / "replacements" / "old-photos")
            drawn = {}
            for index, row in enumerate(rows):
                url = str(row.get("src") or "").strip()
                if not url:
                    continue
                try:
                    drawn[index] = cs_picture.row_picture(
                        url, folder, row.get("name") or "",
                        fetch=lambda address: cs_products.fetch_bytes(address))
                except Exception:   # noqa: BLE001 - a name is still a choice
                    continue
            return drawn

        def painted(pictures, error):        # noqa: ARG001 - the error is words
            """Put each photo in its cell; a failed one keeps its name."""
            try:
                for index, path in sorted((pictures or {}).items()):
                    if index in cells:
                        show_in_cell(cells, index, path, keep,
                                     size=(132, 176))
                mark()
            except Exception:      # noqa: BLE001 - the window closed meanwhile
                return

        def take_row(*_event):
            if chosen["index"] is None:
                hint.configure(text="Click the photo that is the old back "
                               "first - nothing has been chosen yet.")
                return
            answer["cancel"] = False
            answer["remove"] = [rows[chosen["index"]]["id"]]
            top.destroy()

        def keep_all(*_event):
            answer["cancel"] = False
            answer["remove"] = []
            top.destroy()

        def cancel(*_event):
            answer["cancel"] = True
            top.destroy()

        ttk.Button(buttons, text="Remove this photo from the product",
                   command=take_row).pack(side="left")
        ttk.Button(buttons, text="Keep every existing photo",
                   command=keep_all).pack(side="left", padx=8)
        ttk.Button(buttons, text="Cancel this card", command=cancel).pack(
            side="right")
        top.protocol("WM_DELETE_WINDOW", cancel)
        attach_tooltips(top)
        in_background(app, load, painted)
        app.wait_window(top)
        return answer

    # -- what each place can be told to do -----------------------------------
    def offerable():
        """What every place can do for this card, and what it says when not.

        The review window and the sentence on the panel are both built from
        this, so the two can never disagree about what pressing the button
        does. It reads the keys and the plugin version and nothing else.
        """
        _site, key, secret = read_woo_credentials(keys_file)
        _wp, username, password = read_wordpress_credentials(keys_file)
        website = {"possible": bool(key and secret and username and password)}
        if not (key and secret):
            website["why"] = ("no website keys are saved yet, so the pictures "
                              "are saved here and uploaded by hand")
        elif not (username and password):
            website["why"] = ("the WordPress username and Application "
                              "Password are not saved yet, so the pictures "
                              "are saved but not uploaded")
        cs = {"possible": False, "back": False}
        if not getattr(app, "cs_addon", True):
            cs["why"] = "the CanadianShopper plugin is not installed"
        elif not photo_replace_available():
            cs["why"] = ("CanadianShopper plugin %s or newer is needed for "
                         "one card's photos; this copy is %s"
                         % (CS_PHOTO_REPLACE_VERSION,
                            plugin_version() or "unknown"))
        else:
            cs["possible"] = True
            cs["back"] = photo_back_replaceable()
        facebook = {"possible": False,
                    "why": ("Facebook has no upload here. Its selling page "
                            "opens with the pictures beside it, and you add "
                            "them there by hand")}
        return {"website": website, "cs": cs, "facebook": facebook}

    def thumbs_cache():
        """The sitting's small pictures, decoded once and kept."""
        cache = getattr(app, "_tile_thumbs", None)
        if cache is None:
            cache = photo_thumbs.Thumbnails()
            app._tile_thumbs = cache
        return cache

    def picture(parent, path, keep, caption=""):
        """One file as a picture with its caption under it.

        ``keep`` holds the Tk image objects: one that nothing references is
        garbage collected and leaves an empty box where a photo should be.
        """
        cell = ttk.Frame(parent)
        cell.pack(side="left", padx=6, pady=2)
        photo = None
        try:
            photo = photo_thumbs.as_photo(thumbs_cache().get(str(path)))
        except Exception:                 # noqa: BLE001 - a picture is a bonus
            photo = None
        if photo is not None:
            keep.append(photo)
            ttk.Label(cell, image=photo).pack()
        else:
            ttk.Label(cell, text="(no picture)", style="Dim.TLabel").pack()
        ttk.Label(cell, text=caption or Path(str(path)).name,
                  style="Dim.TLabel", wraplength=150, justify="left").pack()
        return cell

    def pictures_work(*paths):
        """Whether this screen can draw a picture of at least one file.

        Tk without image support - and a test harness - answers no, and the
        panel then uses the plain questions it always used. A build that
        cannot draw a picture must still be able to replace photos.
        """
        for path in paths:
            if path is None:
                continue
            try:
                if photo_thumbs.as_photo(
                        thumbs_cache().get(str(path))) is not None:
                    return True
            except Exception:             # noqa: BLE001 - treat as no picture
                return False
        return False

    def review_window(product, front_path, back_path, plan, can):
        """The old photos beside the new ones, and one button that does both.

        This is the window the whole panel was missing: the two pickers say
        *which* pictures, and then four questions used to ask one at a time
        whether to upload, what to take off, and whether the shop should be
        told as well. Here the answer to all of it is one picture of what is
        there now, one picture of what would replace it, the three places
        named with what each will do, and a single button.

        Returns ``None`` when no picture can be drawn, which sends the caller
        down the path that asks the plain questions instead.
        """
        if not pictures_work(front_path, back_path):
            return None
        top = tk.Toplevel(app)
        app.photo_review_window = top      # kept so a test can drive it
        top.title("Replace these photos?")
        top.transient(app)
        width = min(980, max(620, app.winfo_screenwidth() - 60))
        height = min(720, max(480, app.winfo_screenheight() - 90))
        top.geometry("%dx%d" % (width, height))
        top.grab_set()
        keep = []
        answer = {"go": False, "website": False, "cs": False,
                  "keep_old": False}

        ttk.Label(top, text=product.get("name") or "(untitled product)",
                  font=("TkDefaultFont", 11, "bold"),
                  wraplength=width - 60, justify="left").pack(
                      anchor="w", padx=12, pady=(10, 0))
        if product.get("sku"):
            ttk.Label(top, text="SKU %s" % product["sku"],
                      style="Dim.TLabel").pack(anchor="w", padx=12)

        body = ScrollFrame(top)
        body.pack(fill="both", expand=True, padx=8, pady=(6, 0))
        sides = ttk.Frame(body.inner)
        sides.pack(fill="x", pady=(0, 6))
        now = ttk.LabelFrame(sides, text="On your website now", padding=(6, 4))
        now.pack(side="left", fill="both", expand=True)
        going = ttk.LabelFrame(sides, text="Going on", padding=(6, 4))
        going.pack(side="left", fill="both", expand=True, padx=(8, 0))
        picture(going, front_path, keep, caption="Front - the new main photo")
        if back_path is not None:
            picture(going, back_path, keep,
                    caption="Back - goes behind the front")

        def show_now():
            """The product's own photos, fetched behind the window."""
            urls = [str(image.get("src") or "")
                    for image in (product.get("images") or [])
                    if isinstance(image, dict)]
            urls = [url for url in urls if url][:4]
            if not urls:
                ttk.Label(now, text="No photos on the product yet",
                          style="Dim.TLabel").pack(anchor="w")
                return
            row = ttk.Frame(now)
            row.pack(anchor="w")
            labels = {}
            for url in urls:
                cell = ttk.Frame(row)
                cell.pack(side="left", padx=6, pady=2)
                label = ttk.Label(cell, text="loading...", style="Dim.TLabel")
                label.pack()
                ttk.Label(cell, text=url.rstrip("/").rsplit("/", 1)[-1],
                          style="Dim.TLabel", wraplength=150,
                          justify="left").pack()
                labels[url] = label

            def work():
                return doc_images.fetch_images(urls, replace_dir() / "shown")

            def arrived(found, error):
                for url, label in labels.items():
                    path = (found or {}).get(url)
                    photo = None
                    if path is not None:
                        try:
                            photo = photo_thumbs.as_photo(
                                thumbs_cache().get(str(path)))
                        except Exception:     # noqa: BLE001 - one photo
                            photo = None
                    try:
                        if photo is None:
                            label.configure(text="(no picture)")
                        else:
                            keep.append(photo)
                            label.configure(image=photo, text="")
                    except Exception:         # noqa: BLE001 - window closed
                        pass

            in_background(app, work, arrived)

        show_now()

        plan_box = ttk.LabelFrame(
            body.inner, text="What pressing the button will do",
            padding=(6, 4))
        plan_box.pack(fill="x", pady=(0, 4))
        website_var = tk.BooleanVar(master=top,
                                    value=can["website"]["possible"])
        cs_var = tk.BooleanVar(master=top, value=can["cs"]["possible"])
        keep_var = tk.BooleanVar(master=top, value=False)

        def tick(text, var, enabled, why=""):
            row = ttk.Frame(plan_box)
            row.pack(fill="x", anchor="w")
            box = ttk.Checkbutton(row, text=text, variable=var)
            if not enabled:
                box.configure(state="disabled")
            box.pack(side="left")
            if why and not enabled:
                ttk.Label(row, text="  (%s)" % why.rstrip("."),
                          style="Dim.TLabel").pack(side="left")

        main = "replace the main photo"
        if back_path is not None:
            main += " and put the back behind it"
        tick("Your website - %s" % main, website_var,
             can["website"]["possible"], can["website"].get("why", ""))
        cs_text = "CanadianShopper - replace this listing's photos"
        if back_path is not None and not can["cs"]["back"] and \
                can["cs"]["possible"]:
            cs_text = ("CanadianShopper - replace the front only: this plugin "
                       "would add the back beside the old one")
        tick(cs_text, cs_var, can["cs"]["possible"], can["cs"].get("why", ""))
        ttk.Label(plan_box, text="Facebook - %s." %
                  can["facebook"]["why"], style="Dim.TLabel",
                  wraplength=width - 80, justify="left").pack(anchor="w",
                                                              pady=(4, 0))
        if plan["leaving"]:
            ttk.Label(plan_box, text=(
                "Taken off this product (%d): %s. The image files stay in "
                "your media library." % (
                    len(plan["leaving"]),
                    ", ".join(row["name"] or str(row["id"])
                              for row in plan["leaving"]))),
                style="Dim.TLabel", wraplength=width - 80,
                justify="left").pack(anchor="w", pady=(4, 0))
            ttk.Checkbutton(plan_box, variable=keep_var,
                            text="Keep those photos on the product as well, "
                                 "with the new pair in front of them"
                            ).pack(anchor="w", pady=(2, 0))
        if plan["staying"]:
            ttk.Label(plan_box, text="Left alone: %s" % ", ".join(
                row["name"] or str(row["id"]) for row in plan["staying"]),
                style="Dim.TLabel", wraplength=width - 80,
                justify="left").pack(anchor="w", pady=(2, 0))

        def leave():
            answer["go"] = True
            answer["website"] = bool(website_var.get())
            answer["cs"] = bool(cs_var.get())
            answer["keep_old"] = bool(keep_var.get())
            top.destroy()

        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=12, pady=10)
        writes = can["website"]["possible"] or can["cs"]["possible"]
        ttk.Button(buttons, text="Replace the photos" if writes
                   else "Save the pictures", command=leave).pack(side="right")
        ttk.Button(buttons, text="Cancel", command=top.destroy).pack(
            side="right", padx=8)
        ttk.Label(buttons, text="Nothing is sent until this button is "
                  "pressed.", style="Dim.TLabel").pack(side="left")
        top.protocol("WM_DELETE_WINDOW", top.destroy)
        attach_tooltips(top)
        app.wait_window(top)
        return answer

    def results_window(product, front_path, back_path, done, how):
        """What is where now, with the pictures that were just sent.

        After the work the question is not "what will happen" but "did it,
        and can I see it", so it is answered with the same two pictures and
        one line per place. Skipped when no picture can be drawn, where the
        console has already said the same thing in words.
        """
        if not pictures_work(front_path, back_path):
            return
        top = tk.Toplevel(app)
        app.photo_result_window = top
        top.title("The photos are done")
        top.transient(app)
        width = min(760, max(560, app.winfo_screenwidth() - 60))
        top.geometry("%dx%d" % (width, 520))
        top.grab_set()
        keep = []
        ttk.Label(top, text="Done: %s" % (product.get("name") or "this card"),
                  font=("TkDefaultFont", 11, "bold"),
                  wraplength=width - 60, justify="left").pack(
                      anchor="w", padx=12, pady=(10, 4))
        row = ttk.Frame(top)
        row.pack(anchor="w", padx=12)
        picture(row, front_path, keep, caption="Front - the new main photo")
        if back_path is not None:
            picture(row, back_path, keep, caption="Back")
        can = how["can"]
        lines = []
        if done.get("website"):
            lines.append("Your website: replaced - the front is the main "
                         "photo and the back follows it.")
        elif how.get("wanted") and can["website"]["possible"]:
            lines.append("Your website: the photos were not put on it - the "
                         "console says why, and the files are in "
                         "replacements/.")
        else:
            lines.append("Your website: not uploaded by the app (%s); the "
                         "pictures are in replacements/."
                         % can["website"].get("why", "nothing was asked for"))
        if done.get("cs"):
            lines.append("CanadianShopper: sent to the plugin, which reports "
                         "in the console when the listing is done.")
        elif how.get("wanted_cs"):
            lines.append("CanadianShopper: the plugin did not take it - the "
                         "console says why.")
        else:
            lines.append("CanadianShopper: not sent (%s)."
                         % can["cs"].get("why", "it was not ticked"))
        lines.append("Facebook: open its selling page and add the two "
                     "pictures by hand.")
        for line in lines:
            ttk.Label(top, text=line, wraplength=width - 40, justify="left"
                      ).pack(anchor="w", padx=12, pady=1)
        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=12, pady=8)
        ttk.Button(buttons, text="Close", command=top.destroy).pack(
            side="right")
        ttk.Button(buttons, text="Open the folder with the pictures",
                   command=lambda: open_path(Path(front_path).parent)).pack(
                       side="left")
        top.protocol("WM_DELETE_WINDOW", top.destroy)
        attach_tooltips(top)
        app.wait_window(top)

    def wire_card(product, front, back=None):
        """Replace the one card's photos on CanadianShopper, no CSV involved."""

        def after(rc):
            if not rc and back is not None:
                #  The plugin refuses to guess when it cannot identify the
                #  listing's back photo, which leaves the listing untouched.
                #  Saying so beats leaving the user to read the whole log.
                app.console_line(
                    "If that failed because the back photo could not be "
                    "identified, nothing was changed on CanadianShopper. "
                    "Run this card again and choose no back image to replace "
                    "only the front.", "dim")

        script = TOOL_ACTION(CS_PHOTO_REPLACE)
        app.run_tool(script, replace_args(product.get("name"), front, back),
                     "Replace this card's photos",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=after)
        return True

    def wire_batch(after=None):
        """Re-wire whatever is staged: the whole batch, not one card."""
        app.run_tool(TOOL_ACTION(CS_PHOTO_WIRE) or "cs-image-sync.py",
                     wire_args(), "Wire the replacement photos",
                     cwd=app.settings.get("pipeline_dir", str(WORK)),
                     on_done=after)

    def replace(query, product):
        """Sheet -> tiles -> one chosen image -> named copy -> every page."""
        urls = []
        if isinstance(product, dict) and product.get("id"):
            edit = product_edit_url(product["id"], app.settings)
            if edit:
                urls.append(edit)
            status("Editing %s (product ID %s)." %
                   (product["name"] or query, product["id"]))
        else:
            search = product_search_url(query, app.settings)
            if search:
                urls.append(search)
            status("Product list filtered to %r." % query)
        urls += marketplace_seller_urls(app.settings)

        try:
            import photo_replace
        except ImportError as exc:
            messagebox.showerror("Photo helper missing",
                                 "photo_replace.py could not be loaded:\n%s"
                                 % exc, parent=app)
            return

        def ask_for_sheet(title):
            """Add another sheet to the pool and offer its images."""
            chosen_path = filedialog.askopenfilename(
                title=title, initialdir=app.settings.get("scan_dir", str(BASE)),
                filetypes=sheet_files())
            if not chosen_path:
                return None
            #  Same rule as the photos panel: the sitting is about to cut
            #  another sheet into the replacements folder, so the images from
            #  earlier sittings are offered a home first.
            if not app.prepare_image_folder(
                    replace_dir(), keep=[tile["path"] for tile in pool.tiles()],
                    what="this sitting"):
                return None
            try:
                pool.tiles_dir = replace_dir()
                sheet = pool.add_sheet(chosen_path, index=len(pool.sheets))
            except photo_pool.PhotoPoolError as exc:
                messagebox.showerror("Could not split the scan", "%s" % exc,
                                     parent=app)
                return None
            refresh_sheets()
            return [tile for tile in pool.unused()
                    if tile["sheet_path"] == sheet["path"]]

        #  Sheets first: this is where the sitting starts, and a sitting can
        #  run out - either way the user is told rather than left pressing a
        #  button that does nothing.
        if not ensure_images():
            if urls:
                app.open_webpages(urls)
            return

        label = (product.get("name") if isinstance(product, dict) else query)
        status("%d images left on %d sheet%s." % (
            len(pool.unused()), len(pool.sheets),
            "" if len(pool.sheets) == 1 else "s"))
        front = choose_tile(pool.front_candidates(),
                            "Which image is the FRONT of %s?" % label)
        if front is None:
            if urls:
                app.open_webpages(urls)
            return

        #  Both sheets were filled in the same order, so slot 4 of the back
        #  sheet is almost always the back of slot 4 of the front sheet. That
        #  is proposed, not assumed: when it is the only back left it is used
        #  without a question, and otherwise the picker opens on it.
        proposed = pool.same_slot(front)
        backs = pool.back_candidates(front)
        if proposed is not None and len(backs) == 1:
            back = proposed
            status("Using slot %d of %s as the back." % (
                back["position"], back["sheet"]))
        else:
            back = choose_tile(
                backs, "Which image is the BACK of %s?" % label,
                more_scan=lambda: ask_for_sheet("Which scan holds the BACK?"),
                preselect=proposed)
        if back is None:
            if not messagebox.askyesno(
                    "No back image",
                    "Only a front was chosen, so the back photo will be left "
                    "as it is.\n\nContinue with the front only?", parent=app):
                if urls:
                    app.open_webpages(urls)
                return

        #  No image-store question here: this copies a tile that was cut out
        #  of a sheet the sitting already loaded, and that sheet could not be
        #  loaded without the question first (add_sheets / ask_for_sheet).
        #  Asking again per card would be the same question eleven times.
        try:
            current = photo_replace.woo_image_name(product)
            written = photo_replace.save_pair(
                replace_dir(), current, front["path"],
                back["path"] if back else None)
        except Exception as exc:
            messagebox.showerror("Could not save the replacement",
                                 "%s" % exc, parent=app)
            return
        saved = written["front"]
        saved_back = written.get("back")
        old_pair_ids = photo_replace.pair_ids(
            woo_media.existing_images(product)) if isinstance(product, dict) \
            else []
        status("Saved %s%s" % (saved.name,
                               " and %s" % saved_back.name if saved_back
                               else ""))
        #  The images are spoken for now, so the next card is not offered them
        #  again - this is what makes a whole sheet one sitting.
        pool.take(front, label)
        if back is not None:
            pool.take(back, label)
        refresh_sheets()

        #  One window from here: the product's own photos beside the two that
        #  were just chosen, the three places named with what each will do, and
        #  one button that does the lot - the website first, then the shop.
        #  Where no picture can be drawn at all (no image support in this Tk)
        #  it returns None and the questions below run instead, exactly as
        #  they always did, so a build without pictures still replaces photos.
        decided, plan = None, None
        if single_product(product):
            #  Before the window, so a site that cannot be written to yet can
            #  be fixed with the file in front of you rather than read about.
            offer_wordpress_password()
            can = offerable()
            plan = plan_the_photos(product, saved_back is not None,
                                   old_pair_ids)
            if plan is None:
                #  The question about a gallery whose rows do not say which
                #  one is the old back was closed: change nothing.
                status("Cancelled: nothing was sent.")
                return
            decided = review_window(product, saved, saved_back, plan, can)
        if decided is not None:
            if not decided["go"]:
                status("Cancelled. The pictures are saved in %s and nothing "
                       "was sent." % saved.parent)
                app.console_line(
                    "Cancelled: the new pictures are in %s, and nothing on "
                    "the website or the shop was changed." % saved.parent,
                    "dim")
                return
            sent = {"website": False, "cs": False}
            if decided["website"]:
                #  The uploader has the last word: an http site, a missing
                #  password or a refusal all come back False, and the window
                #  at the end says what was written rather than what was
                #  asked for.
                sent["website"] = bool(upload_to_site(
                    app, product, saved, saved_back, old_pair_ids,
                    plan=plan, decided=decided))
            if decided["cs"] and can["cs"]["possible"]:
                #  1.0.15 can replace the front but only APPENDS a back, which
                #  would leave the old back photo on the listing - the review
                #  window has already said so, and the back is held back here.
                send_back = saved_back if can["cs"].get("back") else None
                wire_card(product, saved, send_back)
                sent["cs"] = True
            results_window(product, saved, saved_back, sent,
                           {"wanted": decided["website"],
                            "wanted_cs": decided["cs"], "can": can})
            if urls:
                app.open_webpages(urls)
                if open_path(saved.parent):
                    app.console_line("Opened %s for the saved images." %
                                     saved.parent, "dim")
            return

        # The website photo comes first: the shop is what customers buy from,
        # and the marketplace copies are wired from the same card afterwards.
        if single_product(product):
            upload_to_site(app, product, saved, saved_back, old_pair_ids)

        #  The plugin replaces one listing by its title, which only exists when
        #  a single product was chosen. The search-page fallback has no title,
        #  so offering it there would fail on a missing name.
        if (getattr(app, "cs_addon", True) and single_product(product) and
                photo_replace_available()):
            #  1.0.15 can replace the front but only APPENDS a back, which
            #  would leave the old back photo on the listing - so the back is
            #  held back rather than sent to a plugin that cannot honour it.
            send_back = saved_back if photo_back_replaceable() else None
            if saved_back is not None and send_back is None:
                messagebox.showwarning(
                    "The back was not sent",
                    "CanadianShopper plugin %s replaces a listing's back "
                    "photo; this copy is %s and would only add the new back "
                    "beside the old one.\n\nOnly the front will be sent now. "
                    "Update the plugin to replace both."
                    % (CS_PHOTO_BACK_VERSION, plugin_version() or "unknown"),
                    parent=app)
            if messagebox.askyesno(
                    "Replace the CanadianShopper photos?",
                    "Upload %s to CanadianShopper and set %s on this one "
                    "listing?\n\nExactly one listing must match the title, "
                    "or nothing is written. If the listing's back photo "
                    "cannot be identified, the plugin stops without changing "
                    "anything." % (" and ".join(
                        p.name for p in (saved, send_back) if p is not None),
                        "them" if send_back else "it"), parent=app):
                wire_card(product, saved, send_back)
        elif getattr(app, "cs_addon", True) and single_product(product):
            messagebox.showwarning(
                "Update the CanadianShopper plugin",
                "Replacing one card's photos needs CanadianShopper plugin "
                "%s or newer; this copy is %s. The image was saved for you, "
                "but nothing was sent to CanadianShopper."
                % (CS_PHOTO_REPLACE_VERSION, plugin_version() or "unknown"),
                parent=app)

        if urls:
            app.open_webpages(urls)
            #  The pages are where the same files get uploaded by hand, so the
            #  folder holding them is opened too - after the browser, so it is
            #  the window on top and the files can be dragged straight from it.
            if open_path(saved.parent):
                app.console_line("Opened %s for the saved images." %
                                 saved.parent, "dim")

    # -- the assignment window: cards first, two ways -----------------------
    def apply_ready(rows):
        """Save, upload and wire every row that is ready. Returns the count."""
        done = 0
        applied = []
        for row in photo_assign.ready(rows):
            product, tile = row["product"], row["tile"]
            label = product.get("name") or ""
            partner = pool.same_slot(tile)
            if partner is not None and partner["used_by"]:
                partner = None
            #  The sheet these tiles came from was cleared with the image
            #  store before it was cut; see the comment above.
            try:
                current = photo_replace.woo_image_name(product)
                written = photo_replace.save_pair(
                    replace_dir(), current, tile["path"],
                    partner["path"] if partner else None)
            except Exception as exc:
                app.console_line("Could not save %s: %s" % (label, exc), "err")
                continue
            saved = written["front"]
            saved_back = written.get("back")
            old_pair_ids = photo_replace.pair_ids(
                woo_media.existing_images(product))
            upload_to_site(app, product, saved, saved_back, old_pair_ids)
            if getattr(app, "cs_addon", True) and single_product(product) and \
                    photo_replace_available():
                send_back = saved_back if photo_back_replaceable() else None
                wire_card(product, saved, send_back)
            pool.take(tile, label)
            if partner is not None:
                pool.take(partner, label)
            row["status"] = photo_assign.EMPTY
            row["product"] = None
            applied.append(product)
            done += 1
            app.console_line("Assigned %s." % (saved.name,), "ok")
        if applied:
            #  A card that has just been given new photographs is done for
            #  this order, so the next sitting starts after it instead of
            #  offering it again.
            queue_remember(applied)
            queue_next_sitting()
            refresh_queue()
        refresh_sheets()
        return done

    def open_assign_window():
        """Line the loaded images up with cards, then apply them in a batch.

        The sitting from an order's queue is already in the list when there is
        one - the nine cards, in the order they will be scanned - and a list
        pasted in the order the sheet holds them fills it the same way. A line
        that matches nothing keeps its words, so one card can be looked up
        again without pasting the whole list.
        """
        if not ensure_images():
            return
        rows = []
        sitting_cards = list(sitting.get("batch") or [])
        if sitting_cards and all(sitting["products"].get(row.get("id"))
                                 for row in sitting_cards):
            rows.extend(photo_assign.rows_from_products(
                pool, sitting_products(sitting_cards),
                [row.get("name") for row in sitting_cards]))
        top = tk.Toplevel(app)
        app.photo_assign_window = top      # kept so a test can drive it
        top.title("Assign the images to cards")
        top.transient(app)
        #  Never bigger than the screen it opens on: this window used to be
        #  860 wide, which does not fit an 800x600 display at all.
        width = min(880, max(560, app.winfo_screenwidth() - 60))
        height = min(600, max(420, app.winfo_screenheight() - 90))
        top.geometry("%dx%d" % (width, height))
        text = tk.Text(top, height=7, wrap="word")
        listing = tk.Listbox(top, height=10, exportselection=False)
        said = ttk.Label(top, text="", style="Dim.TLabel")

        def render():
            listing.delete(0, "end")
            for index, row in enumerate(rows):
                caption = photo_thumbs.caption(row["tile"])
                if row["product"]:
                    what = row["product"].get("name") or ""
                else:
                    what = "- %s" % row["status"]
                listing.insert("end", "%d. %s   %s" % (index + 1, caption, what))
            said.configure(text=photo_assign.headline(rows) if rows else
                           "Paste the list above, then press Read these.")

        def do_search(term):
            site, key, secret = read_woo_credentials(keys_file)
            if not (site and key and secret):
                return []
            try:
                code, data = woo_get(site, "/wp-json/wc/v3/products",
                                     {"search": term, "per_page": 20}, key,
                                     secret)
            except Exception:
                return []
            if code != 200 or not isinstance(data, list):
                return []
            return [{"id": p.get("id"), "name": (p.get("name") or "").strip(),
                     "sku": (p.get("sku") or "").strip(),
                     "images": p.get("images") or []}
                    for p in data if isinstance(p, dict) and p.get("id")]

        def read_list():
            """Match the pasted cards to the images, one per line, in order."""
            del rows[:]
            pasted = text.get("1.0", "end")
            names = woo_orders.parse_card_list(pasted)
            if not names:
                messagebox.showinfo("Paste the cards first",
                                    "Paste the cards in the order they were "
                                    "scanned, one per line.", parent=top)
                return
            products = []
            for name in names:
                found = do_search(name)
                products.append(woo_orders.auto_pick(name, found) if found
                                else None)
            rows.extend(photo_assign.rows_from_products(pool, products, names))
            render()
            status(photo_assign.headline(rows))

        def choose_for_row():
            picked = listing.curselection()
            if not picked or not rows:
                messagebox.showinfo("Choose a row",
                                    "Select a row first.", parent=top)
                return
            row = rows[picked[0]]
            term = row["title"] or ""
            product = find_product(term) if term else None
            if isinstance(product, dict) and product.get("id"):
                photo_assign.replace_title(rows, picked[0], product)
                render()

        def apply_all():
            ready_rows = photo_assign.ready(rows)
            if not ready_rows:
                messagebox.showinfo(
                    "Nothing is ready",
                    "No row has a card matched to it yet. Read the list, or "
                    "choose a card for a row.", parent=top)
                return
            if not messagebox.askyesno(
                    "Replace these photos?",
                    "%d card%s will be replaced, one at a time.\n\nA card "
                    "that fails stops itself and the rest carry on."
                    % (len(ready_rows), "" if len(ready_rows) == 1 else "s"),
                    parent=top):
                return
            done = apply_ready(rows)
            render()
            status("%d of %d replaced." % (done, len(ready_rows)))

        ttk.Label(top, text="The cards, in the order the scan holds them",
                  font=("TkDefaultFont", 10, "bold")).pack(anchor="w", padx=10,
                                                          pady=(10, 2))
        ttk.Label(top, text="The nine cards from the order's queue are "
                  "already in the list below. To use a different list, paste "
                  "one card per line, in the same order as the images, and "
                  "press Read these.",
                  style="Dim.TLabel", wraplength=width - 40,
                  justify="left").pack(anchor="w", padx=10)
        text.pack(fill="x", padx=10, pady=(4, 0))
        buttons = ttk.Frame(top)
        buttons.pack(fill="x", padx=10, pady=6)
        ttk.Button(buttons, text="Read these", command=read_list).pack(
            side="left")
        ttk.Button(buttons, text="Choose a card for this row",
                   command=choose_for_row).pack(side="left", padx=8)
        ttk.Button(buttons, text="Apply the ready ones",
                   command=apply_all).pack(side="right")
        ttk.Button(buttons, text="Close", command=top.destroy).pack(
            side="right", padx=8)
        listing.pack(fill="both", expand=True, padx=10, pady=(0, 4))
        said.pack(anchor="w", padx=10, pady=(0, 8))
        attach_tooltips(top)
        render()

    def start():
        query = term.get().strip()
        if not query:
            messagebox.showinfo(
                "Which card?",
                "Type the card's name (or SKU) first, then press Find.",
                parent=app)
            return
        if not has_woo_credentials(keys_file):
            if ask_for_keys():
                return
            product = None
        else:
            product = find_product(query)
            if product is False:
                return
        replace(query, product)

    # -- any card in stock, by a name that is half remembered -----------------
    #  An order's nine are not the only cards that need new photographs: one
    #  picked up at a show, or a listing whose scan came out wrong, is found by
    #  what the seller remembers of it - and remembering it with the letters in
    #  the wrong order found nothing at all, because the website's own search
    #  only answers a title spelled the way the title is spelled. So the
    #  in-stock catalogue is read once and searched here: a misspelling still
    #  finds the card, every word typed has to land on it, and the search costs
    #  nothing after the first one of a sitting.
    find_cache = getattr(app, "photo_find_cache", None)
    if not isinstance(find_cache, dict):
        #  Kept on the app, like the pool and the sitting: the tab is rebuilt
        #  when it is opened again, and re-reading a few thousand cards each
        #  time would make the second search of a sitting the slowest one.
        find_cache = {"site": "", "catalogue": [], "rows": [], "busy": False,
                      "query": "", "said": ""}
        app.photo_find_cache = find_cache
    find_widgets = {}

    def say_found(text):
        find_cache["said"] = str(text or "")
        label = find_widgets.get("text")
        if label is not None:
            label.configure(text=find_cache["said"])

    def draw_found():
        """Draw the cards found so far, from what the sitting remembers."""
        listing_widget = find_widgets.get("list")
        if listing_widget is not None:
            listing_widget.delete(0, "end")
            for row in find_cache.get("rows") or []:
                listing_widget.insert("end", photo_find.describe(row))
        label = find_widgets.get("text")
        if label is not None:
            label.configure(text=find_cache.get("said") or "")

    def found_rows(said=None):
        """Show the results, and say what the list is when it is empty."""
        rows = list(find_cache.get("rows") or [])
        draw_found()
        query = find_cache.get("query") or ""
        say_found(said or photo_find.summary(
            rows, query, len(find_cache.get("catalogue") or [])))
        #  What pressing Replace will do next, said before it is pressed.
        if rows:
            status("%d card%s can be replaced from this list. Pick one, then "
                   "press Replace this card's photos."
                   % (len(rows), "" if len(rows) == 1 else "s"))
        else:
            status("Nothing in stock answers that search; the sheets are "
                   "still loaded, so another card is one search away.")

    def search_stock(again=False):
        """Find in-stock cards from a half-remembered name or SKU."""
        query = str(stock_term.get() or "").strip()
        if not photo_find.words(query):
            messagebox.showinfo(
                "Which card?",
                "Type part of the card's name, its SKU or its card number. A "
                "misspelling is fine - that is what this search is for.",
                parent=app)
            return
        site, key, secret = read_woo_credentials(keys_file)
        if not (site and key and secret):
            if ask_for_keys():
                return
            return
        cached = list(find_cache.get("catalogue") or [])
        if cached and find_cache.get("site") == site and not again:
            find_cache["query"] = query
            find_cache["rows"] = photo_find.search(cached, query)
            found_rows()
            return

        if find_cache.get("busy"):
            #  Two presses of Search must not mean two reads of the shop.
            status("Still reading the in-stock catalogue; the list arrives "
                   "when it is read.")
            return
        find_cache.update({"query": query, "rows": [], "busy": True})
        say_found("Reading every in-stock card on %s - the first search of a "
                  "sitting takes a minute or two." % site)
        status("Reading the in-stock catalogue from %s ..." % site)

        def arrived(catalogue, error):
            find_cache["busy"] = False
            if error is not None:
                find_cache["rows"] = []
                say_found("The stock could not be read: %s" % error)
                messagebox.showwarning(
                    "The stock could not be read",
                    "%s\n\nOnly cards the shop says are in stock are offered, "
                    "so nothing is guessed at. Check the keys in woo-keys.txt "
                    "and search again." % error, parent=app)
                return
            find_cache.update({"site": site, "catalogue": catalogue,
                               "rows": photo_find.search(catalogue, query)})
            found_rows()
            app.console_line(
                "%d in-stock card%s read from %s; %d answer %r." % (
                    len(catalogue), "" if len(catalogue) == 1 else "s", site,
                    len(find_cache["rows"]), query), "dim")

        in_background(
            app, lambda: photo_find.read_catalogue(woo_get, site, key, secret),
            arrived)

    def replace_found():
        """Replace the picked card's front and back, the usual way."""
        rows = list(find_cache.get("rows") or [])
        listing_widget = find_widgets.get("list")
        picked = listing_widget.curselection() if listing_widget else ()
        if not rows or not picked:
            messagebox.showinfo(
                "Pick a card first",
                "Search the stock, then select the card whose photos need "
                "replacing.", parent=app)
            return
        chosen = rows[min(int(picked[0]), len(rows) - 1)]
        query = chosen.get("name") or find_cache.get("query") or ""
        #  The name goes into Step 3's box as well: the card being worked on
        #  is then written where the panel already says it is, whether it came
        #  from an order or from this search.
        term.set(query)
        app.console_line(
            "Replacing the photos of %s%s." % (
                query, (" [%s]" % chosen["sku"]) if chosen.get("sku") else ""),
            "ok")
        #  The same path the name box takes, so the front and the back are
        #  chosen, saved as one pair, uploaded and wired exactly once.
        replace(query, chosen["product"])

    #  Three steps, numbered, in the order the work happens. The panel used to
    #  read as one pile of controls - an order queue, a sheets row, a name box
    #  - with nothing saying which came first or what to do after the scans
    #  were loaded, which is exactly where a sitting stalled. A step that is
    #  still ahead of you says so in one line under its own heading.
    ttk.Label(box, text="Step 1 of 3 - the cards",
              font=("TkDefaultFont", 10, "bold")).pack(anchor="w")
    ttk.Label(box, text="An order's nine, or any card in stock found by a "
              "name you only half remember. Either way the pictures come "
              "next.", style="Dim.TLabel", wraplength=780,
              justify="left").pack(anchor="w")

    #  Which cards are being photographed: an order's queue, nine at a time.
    #  This is the first question of a sitting - the cards come before the
    #  scans - so it sits above the sheets.
    queued = ttk.LabelFrame(box, text="An order's cards, nine at a time",
                            padding=(6, 3))
    queued.pack(fill="x", pady=(2, 6))
    order_row = ttk.Frame(queued)
    order_row.pack(fill="x")
    ttk.Label(order_row, text="Order number:").pack(side="left")
    order_term = tk.StringVar(master=queued)
    order_entry = ttk.Entry(order_row, textvariable=order_term, width=12)
    order_entry.pack(side="left", padx=6)
    order_entry.bind("<Return>", lambda _event: build_queue())
    queue_widgets["build"] = ttk.Button(
        order_row, text="Build the queue from this order...",
        command=build_queue)
    queue_widgets["build"].pack(side="left")
    queue_widgets["again"] = ttk.Button(
        order_row, text="Start this order again", command=start_again)
    queue_widgets["again"].pack(side="right", padx=(6, 0))
    queue_widgets["mark"] = ttk.Button(
        order_row, text="Mark these photographed", command=mark_sitting)
    queue_widgets["mark"].pack(side="right")

    queue_widgets["list"] = tk.Listbox(queued, height=photo_queue.SHEET,
                                       exportselection=False, activestyle="none")
    queue_widgets["list"].pack(fill="x", pady=(4, 2))
    move_row = ttk.Frame(queued)
    move_row.pack(fill="x")
    queue_widgets["up"] = ttk.Button(move_row, text="Move up",
                                     command=lambda: move_sitting(-1))
    queue_widgets["up"].pack(side="left")
    queue_widgets["down"] = ttk.Button(move_row, text="Move down",
                                       command=lambda: move_sitting(1))
    queue_widgets["down"].pack(side="left", padx=6)
    queue_widgets["text"] = ttk.Label(move_row, text="", style="Dim.TLabel",
                                      wraplength=520, justify="left")
    queue_widgets["text"].pack(side="left", padx=(10, 0))

    #  The other way into a card: anything the shop holds in stock, found by a
    #  name that is only half remembered. It sits under the order's nine
    #  because both answer the same question - which card is on the table - and
    #  the sheets in Step 2 serve either of them.
    stock = ttk.LabelFrame(box, text="Any card in stock", padding=(6, 3))
    stock.pack(fill="x", pady=(0, 6))
    stock_row = ttk.Frame(stock)
    stock_row.pack(fill="x")
    ttk.Label(stock_row, text="Card name, SKU or number:").pack(side="left")
    stock_entry = ttk.Entry(stock_row, textvariable=stock_term, width=34)
    stock_entry.pack(side="left", padx=6)
    stock_entry.bind("<Return>", lambda _event: search_stock())
    find_widgets["search"] = ttk.Button(
        stock_row, text="Search the stock...", command=search_stock)
    find_widgets["search"].pack(side="left")
    find_widgets["again"] = ttk.Button(
        stock_row, text="Read the stock again",
        command=lambda: search_stock(again=True))
    find_widgets["again"].pack(side="left", padx=6)

    find_widgets["list"] = tk.Listbox(stock, height=8, exportselection=False,
                                      activestyle="none")
    find_widgets["list"].pack(fill="x", pady=(4, 2))
    find_widgets["list"].bind(
        "<Double-Button-1>", lambda _event: replace_found())
    stock_actions = ttk.Frame(stock)
    stock_actions.pack(fill="x")
    find_widgets["replace"] = ttk.Button(
        stock_actions, text="Replace this card's photos...",
        command=replace_found)
    find_widgets["replace"].pack(side="left")
    find_widgets["text"] = ttk.Label(stock_actions, text="", style="Dim.TLabel",
                                     wraplength=560, justify="left")
    find_widgets["text"].pack(side="left", padx=(10, 0))

    #  Sheets next: this is where the images come from, the way the pipeline
    #  starts from the scans rather than from a card name.
    ttk.Label(box, text="Step 2 of 3 - the photographs",
              font=("TkDefaultFont", 10, "bold")).pack(anchor="w", pady=(8, 0))
    ttk.Label(box, text="Add the scan sheets. Each one holds nine cards and "
              "they stay loaded for the whole sitting, so the next card does "
              "not need them again.", style="Dim.TLabel", wraplength=780,
              justify="left").pack(anchor="w")
    sheets_row = ttk.Frame(box)
    sheets_row.pack(anchor="w", pady=(4, 0))
    ttk.Button(sheets_row, text="Add sheets...",
               command=add_sheets).pack(side="left")
    ttk.Button(sheets_row, text="Clear",
               command=clear_sheets).pack(side="left", padx=6)
    ttk.Button(sheets_row, text="Assign photos to cards...",
               command=open_assign_window).pack(side="left", padx=(10, 0))

    #  The pictures themselves, not just a count. "18 images used 2 of 18"
    #  says nothing about whether the right sheet was loaded; the nine cards
    #  on it do. Built only where a picture can be drawn at all - a Tk
    #  without image support keeps the count and nothing else changes.
    tile_strip = ttk.Frame(box)
    tile_strip.pack(fill="x", pady=(4, 0))

    def refresh_strip():
        """Show the images still unused, so the sheet is visible, not counted."""
        for child in list(tile_strip.winfo_children()):
            try:
                child.destroy()
            except Exception:              # noqa: BLE001 - already gone
                pass
        keep = getattr(app, "_tile_strip_photos", None)
        if keep is None:
            keep = []
            app._tile_strip_photos = keep
        keep[:] = []
        tiles = list(pool.unused())
        if not tiles:
            return
        if not pictures_work(*[tile.get("path") for tile in tiles[:1]]):
            return
        ttk.Label(tile_strip, text="On your sheets, still to use:",
                  style="Dim.TLabel").pack(anchor="w")
        grid = ttk.Frame(tile_strip)
        grid.pack(anchor="w")
        for row_tiles in photo_thumbs.rows(tiles):
            line = ttk.Frame(grid)
            line.pack(anchor="w")
            for tile in row_tiles:
                picture(line, tile.get("path"), keep,
                        caption=photo_thumbs.caption(tile))
        if len(tiles) > 27:
            ttk.Label(tile_strip, text="... and %d more." % (len(tiles) - 27),
                      style="Dim.TLabel").pack(anchor="w")

    ttk.Label(box, text="Step 3 of 3 - replace these photos",
              font=("TkDefaultFont", 10, "bold")).pack(anchor="w", pady=(8, 0))
    row = ttk.Frame(box)
    row.pack(anchor="w", pady=(2, 4))
    ttk.Label(row, text="Card name or SKU:").pack(side="left")
    entry = ttk.Entry(row, textvariable=term, width=42)
    entry.pack(side="left", padx=6)
    entry.bind("<Return>", lambda _event: start())
    ttk.Button(row, text="Find the card...", command=start).pack(side="left")
    ttk.Button(row, text="Open the scanner folder",
               command=lambda: (None if open_path(app.settings.get(
                   "scan_dir", DEFAULT_SCAN_DIR)) else
                   messagebox.showwarning(
                       "Not found",
                       "The scan folder does not exist:\n%s\nSet it in the "
                       "Connection panel." %
                       app.settings.get("scan_dir", DEFAULT_SCAN_DIR)))
               ).pack(side="left", padx=8)
    #  What pressing Find will actually do, said before it is pressed and
    #  built from the same answer the review window uses - so the sentence and
    #  the window can never disagree. "When credentials are entered" the work
    #  is one pass over both sites; the answer says which of them it will be.
    will_do = ttk.Label(box, text="", style="Dim.TLabel", wraplength=780,
                        justify="left")
    will_do.pack(anchor="w", pady=(2, 0))

    def describe_what_follows():
        can = offerable()
        parts = []
        if can["website"]["possible"]:
            parts.append("Find uploads the new front and back to your website "
                         "and sets them on the product")
        else:
            parts.append("Find opens the product list and the pictures are "
                         "saved in replacements/ (%s)"
                         % can["website"]["why"])
        if can["cs"]["possible"]:
            parts.append("CanadianShopper then replaces this listing's photos "
                         "in the same pass")
        else:
            parts.append("CanadianShopper is left alone (%s)"
                         % can["cs"]["why"])
        parts.append("Facebook is always by hand: its page opens with the "
                     "pictures beside it")
        will_do.configure(text=". ".join(parts).replace("..", ".") + ".")

    sheets_text["label"] = ttk.Label(notes, text="", style="Dim.TLabel",
                                     wraplength=780, justify="left")
    sheets_text["label"].pack(anchor="w", pady=(2, 0))
    hint.pack(anchor="w", pady=(2, 0))
    describe_what_follows()
    refresh_queue()
    draw_found()
    refresh_sheets()


def build_logs(parent, app):
    panel_header(parent, app, "logs")
    box = ttk.Frame(parent)
    box.pack(fill="x")

    panel_note(parent, (
        "Move older root-level marketplace outputs into their folders. "
        "Preview first; this organizer never deletes or overwrites files."))
    organizer = BASE / "pipeline" / "organize_pipeline_outputs.py"

    def run_organizer(apply=False):
        pipeline_dir = Path(app.settings.get("pipeline_dir") or str(WORK))
        if not organizer.is_file():
            messagebox.showerror("Organizer missing",
                                 "Could not find %s" % organizer)
            return
        if apply and not messagebox.askyesno(
                "Move legacy result files?",
                "Move recognized CanadianShopper, eBay, WooCommerce, and "
                "Facebook result files from the pipeline root into their "
                "folders?\n\nNo files will be deleted or overwritten.",
                parent=app):
            return
        args = ["--pipeline-dir", str(pipeline_dir)]
        if apply:
            args.append("--apply")
        app.run_tool(str(organizer), args,
                     "Organize pipeline result files", cwd=str(pipeline_dir))

    row = ttk.Frame(box)
    row.pack(fill="x", pady=(0, 5))
    preview_button = ttk.Button(
        row, text="Preview old pipeline files",
        command=lambda: run_organizer(False))
    preview_button.pack(side="left")
    add_tooltip(preview_button, "List recognized files and their destination folders without moving anything")
    move_button = ttk.Button(
        row, text="Move old files into folders",
        command=lambda: run_organizer(True))
    move_button.pack(side="left", padx=4)
    add_tooltip(move_button, "Move recognized files after a confirmation; existing content is never overwritten")

    rows = [
        ("Open the pipeline output-file audit", BASE / "pipeline" / "OUTPUT-FILES.md"),
        ("Open the tools folder", BASE),
        ("Open the batch folder", app.settings.get("pipeline_dir", WORK)),
        ("Open the Facebook feed folder (the delta xlsx lives here)",
         BASE / "pipeline" / "facebook_merchant_products"),
        ("Open the GUI log (gui-log.txt)", LOG_FILE),
        ("Open the stock report (sold-cards-report.csv)",
         BASE / "sold-cards-report.csv"),
        ("Open the checklist (sold-cards-checklist.csv)", CHECKLIST),
        ("Open the image-sync report",
         first_existing(BASE / "reports" / "image-sync-latest.csv",
                        BASE / "image-sync-report.csv",
                        WORK / "image-sync-report.csv") or LOG_FILE),
    ]
    for text, path in rows:
        def go(p=path):
            if not open_path(p):
                messagebox.showinfo("Not there yet",
                                    "%s\ndoes not exist yet - it appears "
                                    "after the first run that creates it."
                                    % p)
        ttk.Button(box, text=text, command=go).pack(anchor="w", pady=2)


DOCS["plugins"] = """\
Install optional plugin ZIPs you trust, review their declared actions,
and enable or remove them. Plugins run with your Windows account permissions;
the app checks their metadata but does not sandbox plugin code. Plugin
packages are stored separately from the core program and are not downloaded
automatically."""


PANEL_BUILDERS = {
    "cookie": build_cookie,
    "ebayfill": build_ebayfill,
    "pipeline": build_pipeline,
    "combine": build_combine,
    "stage": build_stage,
    "importpanel": build_importpanel,
    "wire": build_wire,
    "rerun": build_rerun,
    "sold": build_sold,
    "checklist": build_checklist,
    "woostock": build_woostock,
    "stock": build_stock,
    "editfb": lambda parent, app: build_stock(parent, app, "facebook"),
    "editeb": lambda parent, app: build_stock(parent, app, "ebay"),
    "csedit": build_csledit,
    "zerostock": build_zerostock,
    "orderedit": build_orderedit,
    "ordersheet": build_ordersheet,
    "square": build_square,
    "newphotos": build_newphotos,
    "ordertext": build_ordertext,
    "quote": build_quote,
    "markets": build_markets,
    "logs": build_logs,
    "plugins": build_plugins,
}


# --------------------------------------------------------------- dialogs
class PipelineDialog(tk.Toplevel):
    """The card-pipeline runner. Mirrors the working .bat exactly:
      1. the FRONT scan (required) and the BACK scan (optional) -
         drag-and-drop on the .bat becomes two Browse rows here;
      2. the saved AI page opens; the right command for the sheet (mixed
         grades -> grade in the titles; one grade -> no grade) is copied;
      3. the user uploads scans and pastes the command manually, then copies
         the AI answer; the clipboard monitor asks how to continue;
      4. `card_pipeline.py split --front ... [--back ...]` then optionally
         `card_pipeline.py listing --input _card_input.txt --facebook`.
         "Split the scans only" runs the split ALONE (no answer needed) and
         keeps the dialog open for the remaining steps.
    """

    def __init__(self, app, script, on_run, front="", back=""):
        super().__init__(app)
        self.app = app
        self.script = Path(script)
        self.on_run = on_run          # args, on_done -> start the runner
        # the last scans are remembered (gui-settings.json) so a manual
        # run never starts from an empty form
        if not front:
            front = app.settings.get("last_front_scan", "")
            if front and not Path(front).is_file():
                front = ""
        if not back:
            back = app.settings.get("last_back_scan", "")
            if back and not Path(back).is_file():
                back = ""
        self.title("Run the card pipeline")
        self.geometry("760x640")
        self.minsize(620, 500)
        box = ttk.Frame(self, padding=(8, 6))
        box.pack(fill="both", expand=True)

        # the action row is packed FIRST, from the bottom, so it can never
        # be pushed out of view by the answer box above it
        row2 = ttk.Frame(box)
        row2.pack(side="bottom", fill="x", pady=(4, 0))
        self.bind("<Return>", lambda e: self.run())
        ttk.Button(row2, text="Split the scans and build the CSV",
                   style="Task.TButton", command=self.run).pack(side="left")
        ttk.Button(row2, text="Split the scans only",
                   command=self.run_split_only).pack(side="left",
                                                     padx=(8, 0))
        ttk.Button(row2, text="Not now", command=self.destroy).pack(
            side="right")

        ttk.Label(box, text="1) Choose scans for this batch", style="H2.TLabel"
                  ).pack(anchor="w")
        ttk.Label(box, text=(
            "Choose the FRONT scan (required) and the BACK scan if you have one. "
            "Your choices are remembered for next time."),
            wraplength=740, justify="left").pack(anchor="w")
        self.front_var = tk.StringVar(master=self, value=front)
        self.back_var = tk.StringVar(master=self, value=back)
        for label, var in (("FRONT scan:", self.front_var),
                           ("BACK scan (optional):", self.back_var)):
            row = ttk.Frame(box)
            row.pack(fill="x", pady=1)
            ttk.Label(row, text=label, width=22).pack(side="left")

            def browse(v=var):
                f = filedialog.askopenfilename(
                    parent=self,
                    title="Choose the scan",
                    initialdir=self.app.settings.get("scan_dir", "")
                    or str(BASE),
                    filetypes=[("Images", "*.jpg *.jpeg *.png *.tif *.tiff "
                                      "*.bmp *.webp"), ("All", "*.*")])
                if f:
                    v.set(f)
                    self.app.set_setting("scan_dir", str(Path(f).parent))
                self.scan_note()
                # A native file chooser may leave the owner behind the main
                # window on Windows. Restore the pipeline dialog after it closes.
                try:
                    if self.winfo_exists():
                        self.deiconify()
                        self.lift()
                        self.focus_force()
                except tk.TclError:
                    pass
            ttk.Entry(row, textvariable=var).pack(side="left", fill="x",
                                                  expand=True, padx=4)
            browse_button = ttk.Button(row, text="Browse...", command=browse)
            browse_button.pack(side="left")
            add_tooltip(browse_button, "Choose an image file")
        self.scan_label = ttk.Label(box, text="", foreground="#1b5e20")
        self.scan_label.pack(fill="x", pady=(2, 0))
        self.scan_note()

        # typing/pasting a path counts too
        for var in (self.front_var, self.back_var):
            var.trace_add("write", lambda *a: self.scan_note())

        ttk.Separator(box).pack(fill="x", pady=5)
        ttk.Label(box, text="2) The AI command for today's sheet",
                  style="H2.TLabel").pack(anchor="w")
        ttk.Label(box, text=(
            "Choose the matching prompt below; it is copied. Upload the scans "
            "to the saved AI page and paste the prompt there."),
            wraplength=700, justify="left").pack(anchor="w")
        ttk.Label(box, text=(
            "Add your own copy-to-clipboard buttons in User Settings. "
            "Commands used to build listings should request the same "
            "structured card output."), style="Dim.TLabel",
            wraplength=700, justify="left").pack(anchor="w", pady=(2, 0))
        row = ttk.Frame(box)
        row.pack(fill="x", pady=4)
        for index, (kind, title, tip) in enumerate(
                ai_prompt_buttons(self.app.settings)):
            button = ttk.Button(
                row, text=title, style="Task.TButton",
                command=lambda k=kind: self.pick(k))
            button.grid(row=index // 2, column=index % 2, sticky="ew",
                        padx=(0, 6), pady=2)
            row.columnconfigure(index % 2, weight=1)
            add_tooltip(button, tip)
        self.ai_url_status = ttk.Label(
            box, text="The saved AI page opens automatically; copy its full reply when done.",
            style="Dim.TLabel", wraplength=700, justify="left")
        self.ai_url_status.pack(fill="x", pady=(2, 0))
        self.status = ttk.Label(box, text="", foreground="#1b5e20",
                                wraplength=740, justify="left")
        self.status.pack(fill="x")
        attach_tooltips(self)

        ttk.Separator(box).pack(fill="x", pady=5)
        ttk.Label(box, text="3) The AI's answer", style="H2.TLabel").pack(
            anchor="w")
        ttk.Label(box, text=(
            "Copy the complete AI response. Alex Collect detects it and asks "
            "whether to build listings or split only."),
            wraplength=700, justify="left").pack(anchor="w")
        self._our_clip = ""           # the prompt WE put on the clipboard
        self._last_clipboard_text = None
        self._captured_answer = ""
        self._answer_choice_active = False
        self.clip_label = ttk.Label(box, text="", wraplength=740,
                                    justify="left")
        self.clip_label.pack(fill="x", pady=(3, 0))
        self.refresh_clip(initial=True)
        self._clip_job = self.after(400, self._clip_tick)
        # Give the dialog a chance to finish building before showing a URL prompt.
        self.after_idle(self._open_saved_ai_page_or_ask)

    def refresh_clip(self, initial=False):
        """Show what the clipboard holds RIGHT NOW - this is exactly what
        the button will use."""
        try:
            text = self.app.clipboard_get()
        except Exception:
            text = ""
        previous = self._last_clipboard_text
        self._last_clipboard_text = text
        kind, verdict = classify_clipboard(text, self.app.settings)
        if not initial and previous is not None and text.strip() != previous.strip():
            if kind == "answer":
                self._captured_answer = text.strip()
                if not self._answer_choice_active:
                    self._answer_choice_active = True
                    self.after_idle(
                        lambda answer=self._captured_answer:
                        self._ask_after_ai_answer(answer))
            else:
                self._captured_answer = ""
        shown = " ".join(text[:72].split())
        if self._our_clip and text.strip() == self._our_clip.strip():
            self.clip_label.config(
                text="Clipboard right now: the PROMPT you copied - paste "
                     "it into the AI chat with the sheet images. When the "
                     "AI replies, copy the reply and this line follows it.",
                foreground="#b26a00")
            return
        if not text.strip():
            self.clip_label.config(
                text="Clipboard right now: (empty or not text)  -  copy "
                     "the AI's reply and this line updates itself.",
                foreground="#555555")
            return
        if kind == "prompt":
            self.clip_label.config(
                text='Clipboard right now: the PROMPT ("%s...")  -  %s. '
                     "Copy the AI's REPLY instead."
                     % (shown, verdict), foreground="#b26a00")
        elif kind == "answer":
            self.clip_label.config(
                text='Clipboard right now: "%s..."  -  %s (%s characters) '
                     "-  ready." % (shown, verdict,
                                    "{:,}".format(len(text))),
                foreground="#1b5e20")
        elif kind == "short":
            self.clip_label.config(
                text='Clipboard right now: "%s"  -  %s.'
                     % (shown, verdict), foreground="#b26a00")
        else:
            self.clip_label.config(
                text='Clipboard right now: "%s..."  -  %s (%s characters); '
                     "if that is not the AI's reply, copy it now."
                     % (shown, verdict, "{:,}".format(len(text))),
                foreground="#555555")

    def _open_saved_ai_page_or_ask(self):
        """Open the saved AI page, or ask once for its URL and remember it."""
        if not self.winfo_exists():
            return
        self.open_ai_page()

    def open_ai_page(self):
        url = normalize_web_url(self.app.settings.get("ai_agent_url", ""))
        if not url:
            entered = simpledialog.askstring(
                "AI agent page",
                "Enter the URL of the AI chat page you use. Set it later in "
                "User settings if you need to change it.", parent=self)
            if entered is None:
                return
            url = normalize_web_url(entered)
        if not url:
            messagebox.showwarning(
                "Invalid AI page URL",
                "Enter a web URL such as https://chatgpt.com.", parent=self)
            return
        self.app.set_setting("ai_agent_url", url)
        try:
            opened = self.app.open_webpages([url])
        except Exception as exc:
            opened = False
            log("could not open AI page %s: %s" % (url, exc))
        self.ai_url_status.config(
            text=("Opened the saved AI page. Upload scans and paste the "
                  "chosen prompt manually." if opened else
                  "AI page URL saved, but the browser did not confirm opening: "
                  "%s" % url),
            foreground="#1b5e20" if opened else "#b26a00")

    def _ask_after_ai_answer(self, answer):
        """After the user copies a recognizable AI reply, ask which path to run."""
        try:
            if not self.winfo_exists():
                return
            choice = messagebox.askyesnocancel(
                "AI answer copied",
                "The clipboard now contains what looks like the AI's full "
                "answer (%s characters).\n\n"
                "Yes: split the scans and build the CSV.\n"
                "No: split the scans only and keep this dialog open.\n"
                "Cancel: do nothing for now." % "{:,}".format(len(answer)),
                parent=self)
            if choice is True:
                self.run(answer_override=answer)
            elif choice is False:
                self.run_split_only()
        finally:
            self._answer_choice_active = False

    def _clip_tick(self):
        if not self.winfo_exists():
            return
        self.refresh_clip()
        self._clip_job = self.after(800, self._clip_tick)

    def destroy(self):
        try:
            self.after_cancel(self._clip_job)
        except Exception:
            pass
        super().destroy()

    def scan_note(self):
        f = self.front_var.get().strip()
        b = self.back_var.get().strip()
        parts = []
        if f and Path(f).is_file():
            parts.append("FRONT scan ready: %s" % Path(f).name)
        elif f:
            parts.append("FRONT path set, but the file was not found")
        if b and Path(b).is_file():
            parts.append("BACK scan ready: %s" % Path(b).name)
        elif b:
            parts.append("BACK path set, but the file was not found")
        if not parts:
            self.scan_label.config(
                text="Choose the FRONT scan (Browse) - or drop the scans on "
                     "the Alex Collect desktop icon and they land here "
                     "already filled in.", foreground="#555555")
        else:
            self.scan_label.config(
                text="  |  ".join(parts) +
                     "  -  press \"Split the scans and build the CSV\" "
                     "when ready.", foreground="#1b5e20")

    def pick(self, kind):
        text = load_prompt(kind, self.app.settings)
        try:
            current = self.app.clipboard_get()
        except Exception:
            current = ""
        if current.strip() and current.strip() != text.strip() and \
                classify_clipboard(current, self.app.settings)[0] == "answer" and \
                not messagebox.askyesno(
                    "Replace the answer on the clipboard?",
                    "The clipboard holds the AI's answer (%s characters)."
                    "\n\nCopying the prompt now replaces it - you would "
                    "have to copy the answer again.\n\nCopy the prompt "
                    "anyway?" % "{:,}".format(len(current.strip())),
                    parent=self):
            return
        ok = to_clipboard(self.app, text)
        self._our_clip = text if ok else ""
        self.status.config(
            text=("Copied the prompt to your clipboard - paste it into "
                  "your AI chat with the FRONT and BACK sheet images. "
                  "When the AI replies, copy the reply: the line under "
                  "step 3 follows it, and the button uses it." if ok else
                  "Could not reach the clipboard - open %s in User Settings "
                  "and copy the text by hand." % PROMPT_FILES.get(
                      kind, "Custom AI commands")))
        self.refresh_clip()

    def _scan_args(self):
        """(["split", ...], (front, back)) when the scans check out, or
        (None, None) with a warning shown."""
        front = self.front_var.get().strip().strip('"')
        back = self.back_var.get().strip().strip('"')
        if not front or not Path(front).is_file():
            messagebox.showwarning(
                "FRONT scan missing",
                "Pick the FRONT 9-card sheet scan first (Browse, row 1).",
                parent=self)
            return None, None
        if back and not Path(back).is_file():
            messagebox.showwarning(
                "BACK scan not found",
                "The BACK scan path does not point at a file. Clear it or "
                "browse again.", parent=self)
            return None, None
        args = ["split", "--front", front] + (["--back", back] if back
                                              else [])
        return args, (front, back)

    def remember_scans(self, front, back):
        """The scans and their folder are remembered for next time."""
        try:
            self.app.set_setting("scan_dir", str(Path(front).parent))
            self.app.set_setting("last_front_scan", front)
            if back:
                self.app.set_setting("last_back_scan", back)
        except Exception:
            pass

    def run_split_only(self):
        """Split WITHOUT the AI answer: tiles only. The dialog stays open
        for the AI steps (2 and 3) afterwards."""
        args, scans = self._scan_args()
        if args is None:
            return
        if not self.app.prepare_image_folder(self.script.parent / "output",
                                             what="this split"):
            return
        self.remember_scans(*scans)

        def split_done(rc):
            if rc == 0:
                tiles = self.script.parent / "output"
                self.app.console_line(
                    "The split finished: the tile images are in %s."
                    % tiles, "ok")
                self.app.console_line(
                    "Next: copy one of the AI prompts (step 2 in the "
                    "dialog), paste it into your AI chat with the sheet "
                    "images, copy the FULL reply, then press \"Split the "
                    "scans and build the CSV\". Re-splitting the same "
                    "scans is fine.")
                self.status.config(
                    text="Tiles are ready - now step 2 (copy a prompt) "
                         "and step 3 (copy the AI's reply), then press "
                         "\"Split the scans and build the CSV\".")
            else:
                self.app.console_line(
                    "Split failed - read the error above.", "err")

        started = self.on_run(args, split_done, "Card pipeline: split")
        if started is False:
            self.app.console_line(
                "The split did not start - read the message above.", "err")

    def run(self, answer_override=None):
        args, scans = self._scan_args()
        if args is None:
            return
        front, back = scans
        if answer_override is not None:
            answer = answer_override.strip()
        else:
            try:
                answer = self.app.clipboard_get().strip()
            except Exception:
                answer = ""
        kind, verdict = classify_clipboard(answer, self.app.settings)
        if kind in ("short", "empty"):
            messagebox.showwarning(
                "No listing text yet",
                "The clipboard does not hold the AI's full answer\n(%s).\n\n"
                "Copy the COMPLETE reply from your AI chat (all nine "
                "cards), then press the button again.\n\nJust want the "
                "tile images right now? Press \"Split the scans only\" "
                "instead." % verdict,
                parent=self)
            return
        if kind == "prompt":
            messagebox.showwarning(
                "That is the question, not the answer",
                "The clipboard still holds the PROMPT (paste it into the "
                "AI chat with the sheet images).\n\nWhen the AI replies, "
                "copy the REPLY (all nine cards), then press the button "
                "again.\n\nJust want the tile images right now? Press "
                "\"Split the scans only\" instead.", parent=self)
            return
        if kind == "other" and not messagebox.askyesno(
                "Use this clipboard text?",
                "The clipboard holds %s (%s characters) and it does not "
                "look like the AI's reply.\n\nUse it anyway?"
                % (verdict, "{:,}".format(len(answer))),
                parent=self):
            return
        #  Ask about the products before the run starts: the answer decides
        #  the flags the pipeline gets, so the console never has to wonder.
        product_choice = ask_create_products(self.app)
        if product_choice is None:
            self.app.console_line(
                "Nothing was started: the batch was cancelled before the "
                "products question. No files were changed.", "dim")
            return
        product_flags = {
            "draft": ["--create-products", "--draft-products", "--confirmed"],
            "publish": ["--create-products", "--publish-products",
                        "--confirmed"],
            "none": ["--no-create-products", "--confirmed"],
        }[product_choice]
        self._product_choice = product_choice

        #  This batch is about to write its own images into output/, so the
        #  last batch's are offered a way out first - before anything is
        #  written, and only with an answer that says yes.
        if not self.app.prepare_image_folder(self.script.parent / "output"):
            return
        input_file = self.script.parent / "_card_input.txt"
        try:
            input_file.write_text(answer + "\n", encoding="utf-8-sig")
        except Exception as e:
            messagebox.showerror("Could not write %s" % input_file.name, e,
                                 parent=self)
            return
        log("wrote %s (%d chars of AI answer)" % (input_file, len(answer)))
        args = ["split", "--front", front] + (["--back", back] if back
                                              else [])

        def phase2(rc):
            if rc == 0:

                def listing_done(rc2):
                    if rc2 == 0:
                        self.app.console_line(
                            "listing finished. The Woo + CanadianShopper "
                            "CSVs are in the pipeline folder (%s)."
                            % self.script.parent)
                        if getattr(self, "_product_choice", "none") == "none":
                            self.app.console_line(
                                "No products were created: the CSV is ready "
                                "for WP All Import. Re-run the pipeline and "
                                "choose \"Create them as drafts\" to create "
                                "them straight on the website instead.")
                        else:
                            self.app.console_line(
                                "Products: read the \"PRODUCTS ON YOUR "
                                "WEBSITE\" block above - it lists what was "
                                "created, what already existed, what failed "
                                "and why, and where the photos landed. The "
                                "same lines are saved beside the CSV as "
                                "woo-create-result.json. Anything left as a "
                                "draft is unpublished on purpose: publish it "
                                "from the website when the price and photos "
                                "look right.", "ok")
                        self.app.console_line(
                            "No Facebook delta xlsx? That step only runs "
                            "after the cards are PUBLISHED on your website: "
                            "answer 'y' at its question, and if the cards "
                            "went live afterwards, use the Facebook feed "
                            "updater button on the pipeline panel - the "
                            "xlsx lands in app\\pipeline\\"
                            "facebook_merchant_products. After export, Alex "
                            "Collect opens the workbook, output folder, and "
                            "configured Facebook page for review.", "ok")
                    else:
                        self.app.console_line(
                            "The listing step finished with a problem - read "
                            "the \"NOT EVERY STEP FINISHED\" block above. "
                            "Everything it did write is on disk and is kept. "
                            "Each step named there can simply be run again "
                            "(Re-run a marketplace, or its own button on the "
                            "pipeline panel) without doing anything twice.",
                            "err")

                self.on_run(["listing", "--input", str(input_file),
                             "--facebook"] + product_flags,
                            listing_done,
                            "Card pipeline: listing")
            else:
                self.app.console_line(
                    "Split failed - the listing step was not started. Read "
                    "the error above.", "err")
        self.remember_scans(front, back)
        started = self.on_run(args, phase2, "Card pipeline: split")
        if started is False:
            self.app.console_line(
                "The split did not start - the dialog stays open. Read "
                "the message above.", "err")
            return
        self.destroy()


class Editor(tk.Toplevel):
    """A small typing window whose content is saved to a tool's list file."""

    def __init__(self, self_toplevel, title, hint, initial, save_to, on_saved,
                 save_label="Save and use this list", save_hint=""):
        super().__init__(self_toplevel.winfo_toplevel())
        self.title(title)
        self.transient(self_toplevel.winfo_toplevel())
        self.geometry("700x480")
        ttk.Label(self, text=hint, wraplength=660, justify="left").pack(
            fill="x", padx=12, pady=(12, 5))
        if save_hint:
            ttk.Label(self, text=save_hint, wraplength=660, justify="left",
                      style="Dim.TLabel").pack(anchor="w", padx=12,
                                                pady=(0, 6))
        # Keep the actions above the expanding editor so resizing the
        # window can never push Save / Cancel below the visible area.
        row = ttk.Frame(self)
        row.pack(fill="x", padx=10, pady=(0, 6))
        txt = tk.Text(self, wrap="word", font=("Consolas", 10))
        txt.pack(fill="both", expand=True, padx=12, pady=(0, 8))
        if initial:
            txt.insert("1.0", initial)

        def save():
            text = txt.get("1.0", "end").strip()
            if not text:
                messagebox.showinfo("Empty", "Type at least one line first.",
                                    parent=self)
                return
            p = Path(save_to)
            if p.exists() and not messagebox.askyesno(
                    "Replace the previous list?",
                    "%s already exists.\nReplace it with what you just "
                    "typed?" % p.name, parent=self):
                return
            p.write_text(text + "\n", encoding="utf-8")
            log("wrote %s (%d lines)" % (p, text.count("\n") + 1))
            self.destroy()
            on_saved(p)

        save_button = ttk.Button(
            row, text=save_label, style="Task.TButton", command=save)
        save_button.pack(side="right")
        ttk.Button(row, text="Cancel", command=self.destroy).pack(
            side="right", padx=8)

        def save_shortcut(event=None):
            save()
            return "break"

        txt.bind("<Control-Return>", save_shortcut)
        txt.bind("<Control-KP_Enter>", save_shortcut)
        self.after(100, txt.focus_set)


class ChecklistViewer(tk.Toplevel):
    """The tick-off list with real tick boxes."""

    def __init__(self, app):
        super().__init__(app)
        self.app = app
        self.title("Checklist - outstanding items")
        self.geometry("860x540")
        self.vars = {}          # row num -> BooleanVar
        self.rows = []
        head = ttk.Frame(self, padding=5)
        head.pack(fill="x")
        ttk.Label(head, text="Tick completed rows; unticked rows remain reminders.",
                  wraplength=820, justify="left").pack(anchor="w")
        self.canvas = tk.Canvas(self, highlightthickness=0)
        ysb = ttk.Scrollbar(self, orient="vertical",
                            command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas, padding=(4, 2))
        self.inner.bind("<Configure>",
                        lambda e: self.canvas.configure(
                            scrollregion=self.canvas.bbox("all")))
        self.canvas.create_window((0, 0), window=self.inner, anchor="nw",
                                  tags="inner")
        self.canvas.configure(yscrollcommand=ysb.set)
        self.canvas.pack(fill="both", expand=True, side="top", padx=4)
        ysb.pack(fill="y", side="right")
        try:   # Windows wheel; Linux uses Button-4/5 below
            self.canvas.bind_all("<Mousewheel>",
                                 lambda e: self.canvas.yview_scroll(
                                     -1 * (e.delta // 120 or 1), "units"))
        except tk.TclError:
            pass
        self.canvas.bind_all("<Button-4>",
                             lambda e: self.canvas.yview_scroll(-1, "units"))
        self.canvas.bind_all("<Button-5>",
                             lambda e: self.canvas.yview_scroll(1, "units"))
        row = ttk.Frame(self, padding=5)
        row.pack(fill="x", side="bottom")
        ttk.Button(row, text="Tick the selected ones",
                   command=self.tick_selected).pack(side="left")
        ttk.Button(row, text="Tick EVERYTHING",
                   command=self.tick_all).pack(side="left", padx=8)
        ttk.Button(row, text="Open the selected row's link",
                   command=self.open_link).pack(side="left")
        ttk.Button(row, text="Open the CSV", command=lambda: open_path(
            CHECKLIST)).pack(side="left", padx=8)
        ttk.Button(row, text="Refresh", command=self.reload).pack(
            side="right")
        self.reload()

    def reload(self):
        for w in self.inner.winfo_children():
            w.destroy()
        self.vars.clear()
        self.rows = []
        if not CHECKLIST.exists():
            ttk.Label(self.inner, text="No checklist yet - it appears after "
                      "the first sale is marked (A card sold).",
                      style="Dim.TLabel").pack(anchor="w")
            return
        import csv as _csv
        try:
            with open(CHECKLIST, newline="", encoding="utf-8-sig") as f:
                rd = _csv.reader(f)
                header = next(rd, None)
                data = [r for r in rd if r and any(c.strip() for c in r)]
        except Exception as e:
            ttk.Label(self.inner, text="Could not read the checklist: %s"
                      % e).pack(anchor="w")
            return
        col = {name.strip().lower(): i for i, name in enumerate(header or [])}
        i_num, i_done = col.get("num", 0), col.get("done", 1)
        i_card, i_chan = col.get("card", 2), col.get("channel", 3)
        i_what, i_link = col.get("what to do", 4), col.get("link", 5)
        for r in data:
            get = lambda i: r[i].strip() if i < len(r) and len(r) > i else ""
            num, done = get(i_num), get(i_done).lower()
            card, chan = get(i_card), get(i_chan)
            what, link = get(i_what), get(i_link)
            self.rows.append({"num": num, "link": link})
            line = ttk.Frame(self.inner)
            line.pack(fill="x", pady=1)
            if done in ("x", "done", "yes", "true", "1"):
                ttk.Label(line, text="[done] ", foreground="#3a8a3a",
                          font=("TkDefaultFont", 10, "bold")).pack(side="left")
                ttk.Label(line, text="%s. (%s) %s - %s" % (num, chan, card,
                                                           what),
                          style="Dim.TLabel", wraplength=700).pack(
                              side="left", anchor="w")
            else:
                var = tk.BooleanVar(master=line, value=False)
                self.vars[num] = var
                ttk.Checkbutton(line, variable=var).pack(side="left")
                ttk.Label(line, text="%s. (%s) %s - %s" % (num, chan, card,
                                                           what),
                          wraplength=700).pack(side="left", anchor="w")
            if link:
                ttk.Label(line, text="  link", foreground="#2255aa",
                          cursor="hand2").pack(side="right")
                def openit(ev, u=link):
                    self.app.open_webpages([u])
                lbls = [w for w in line.winfo_children()
                        if isinstance(w, ttk.Label)][-1]
                lbls.bind("<Button-1>", openit)

    def _selected_nums(self):
        return [n for n, v in self.vars.items() if v.get()]

    def tick_selected(self):
        nums = sorted(self._selected_nums(),
                      key=lambda n: int(n) if n.isdigit() else 0)
        if not nums:
            messagebox.showinfo("Nothing ticked",
                                "Tick at least one row first.")
            return
        self._run_done(",".join(nums))

    def tick_all(self):
        if not self.vars:
            messagebox.showinfo("Nothing to tick",
                                "Everything is already done - nice.")
            return
        if messagebox.askyesno(
                "Tick everything",
                "Mark ALL %d outstanding rows as done?" % len(self.vars)):
            self._run_done("all")

    def _run_done(self, spec):
        self.app.run_tool(
            "sold-everywhere.py",
            ["--done", spec, "--checklist", str(CHECKLIST)],
            "Tick off checklist rows",
            cwd=self.app.settings.get("pipeline_dir", str(WORK)),
            on_done=lambda rc: self.after(200, self.reload))

    def open_link(self):
        nums = set(self._selected_nums())
        for r in self.rows:
            if r["num"] in nums and r["link"]:
                self.app.open_webpages([r["link"]])
                return
        messagebox.showinfo("No link",
                            "Tick a row that has a link (eBay rows link to "
                            "your active listings, Facebook rows to your "
                            "selling page).")


# ------------------------------------------------------------ task menu
class TasksFrame(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.pack(fill="both", expand=True)
        self.app = app
        self.menu = ttk.Frame(self)
        self.menu.pack(fill="both", expand=True)
        for group, ids in groups_for(self.app.cs_addon):
            section = ttk.LabelFrame(self.menu, text=group,
                                     style="TaskGroup.TLabelframe")
            section.pack(fill="x", pady=(5, 1))
            for index, pid in enumerate(ids):
                row, column = divmod(index, 2)
                button = ttk.Button(
                    section, text=MENU_LABELS[pid], style="TaskMenu.TButton",
                    command=lambda p=pid: self.show_panel(p))
                button.grid(row=row, column=column, sticky="w",
                            padx=(0, 8 if column == 0 else 0), pady=3)
                add_tooltip(button, BLURBS[pid])
        attach_tooltips(self.menu)

    def show_panel(self, pid):
        self.app.clear_action_bar()
        self.menu.destroy()
        wrap = ttk.Frame(self)
        wrap.pack(fill="both", expand=True)
        ttk.Button(wrap, text="<- All tasks",
                   command=lambda: self.app.show_mode("menu")).pack(
                       anchor="w", pady=(2, 6))
        PANEL_BUILDERS[pid](wrap, self.app)
        attach_tooltips(wrap)


# --------------------------------------------------------------- tabs
class TabsFrame(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.pack(fill="both", expand=True)
        nb = ttk.Notebook(self)
        nb.pack(fill="both", expand=True)
        for group, ids in groups_for(app.cs_addon):
            #  A group with nothing in it makes no tab.
            if not ids:
                continue
            tab = ttk.Frame(nb, padding=(6, 5))
            nb.add(tab, text=group)
            extra = TAB_EXTRA.get(group, []) if app.cs_addon else []
            for pid in list(ids) + list(extra):
                panel_section(tab, app, pid, expand=False)


# --------------------------------------------------------------- wizard
WIZARD_PAGES = ["welcome", "cookie", "pipeline", "sold", "done"]


class WizardFrame(ttk.Frame):
    def __init__(self, parent, app):
        super().__init__(parent)
        self.pack(fill="both", expand=True)
        self.app = app
        self.page = 0
        self.content = ttk.Frame(self)
        self.content.pack(fill="both", expand=True)
        nav = ttk.Frame(self, padding=(0, 8))
        nav.pack(fill="x", side="bottom")
        ttk.Button(nav, text="<- Back", command=self.back).pack(side="left")
        ttk.Button(nav, text="Next step ->", command=self.next_page).pack(
            side="left", padx=8)
        ttk.Button(nav, text="Skip the wizard (task menu)",
                   command=self.skip_wizard).pack(side="right")
        self.dots = ttk.Label(nav, text="")
        self.dots.pack(side="right", padx=12)
        self.render()

    def render(self):
        self.app.clear_action_bar()
        self.content._wizard_page = True
        for w in self.content.winfo_children():
            w.destroy()
        pid = WIZARD_PAGES[self.page]
        self.dots.config(text="step %d of %d" % (self.page + 1,
                                                 len(WIZARD_PAGES)))
        if pid == "done":
            ttk.Label(self.content, text="You are set.", style="H1.TLabel"
                      ).pack(anchor="w", pady=(6, 6))
            sale_summary = (
                "  a sale:     A card sold -> CanadianShopper can be fixed "
                "after preview; other listings go on the checklist and stay "
                "there until ticked\n" if self.app.cs_addon else
                "  a sale:     choose the source -> other listings go on the "
                "checklist; CanadianShopper stock stays manual\n")
            ttk.Label(self.content, text=(
                "That is the whole loop:\n\n"
                "  new cards:  prepare files -> review -> import and publish\n" +
                sale_summary +
                "  new photos: find the card -> open the folder -> update "
                "every page\n\n"
                "Pick how the window should open from now on:"),
                wraplength=880, justify="left").pack(anchor="w")
            var = tk.StringVar(master=self.content,
                               value=self.app.settings.get("startup_mode",
                                                           "menu"))
            row = ttk.Frame(self.content)
            row.pack(anchor="w", pady=8)
            for txt, val in (("the wizard", "wizard"),
                             ("the task menu (recommended)", "menu"),
                             ("the tabs", "tabs")):
                ttk.Radiobutton(row, text=txt, value=val, variable=var).pack(
                    side="left", padx=(0, 12))

            def finish():
                self.app.set_setting("startup_mode", var.get())
                self.app.set_setting("seen_wizard", True)
                self.app.show_mode("menu")
            ttk.Button(self.content, text="Finish", style="Task.TButton",
                       command=finish).pack(anchor="w")
            attach_tooltips(self.content)
            return
        if pid == "welcome":
            ttk.Label(self.content, text="Welcome", style="H1.TLabel").pack(
                anchor="w", pady=(6, 6))
            ttk.Label(self.content, text=DOCS["welcome"], wraplength=880,
                      justify="left").pack(anchor="w")
            row = ttk.Frame(self.content)
            row.pack(anchor="w", pady=10)
            ttk.Button(row, text="Open canadianshopper.ca",
                       command=lambda: self.app.open_webpages([CS_HOME])).pack(
                           side="left")
            ttk.Button(row, text="Your eBay listings",
                       command=lambda: self.app.open_webpages([
                           self.app.settings.get("ebay_selling_url", "")])).pack(
                               side="left", padx=8)
            ttk.Button(row, text="Your Facebook listings",
                       command=lambda: self.app.open_webpages([
                           self.app.settings.get("facebook_selling_url", "")])).pack(
                               side="left")
            return
        if pid == "cookie":
            ttk.Label(self.content,
                      text="Step 1 - set your folders" if
                      not self.app.cs_addon else
                      "Step 1 - connect the tools",
                      style="H1.TLabel").pack(anchor="w", pady=(6, 6))
            PANEL_BUILDERS["cookie"](self.content, self.app)
            return
        if pid == "pipeline":
            ttk.Label(self.content,
                      text="Step 2 - the loop for new cards",
                      style="H1.TLabel").pack(anchor="w", pady=(6, 6))
            if self.app.cs_addon:
                steps = ("For each new batch:\n\n"
                         "  1. Choose the front scan and optional back scan; "
                         "send them with the matching prompt to your AI chat.\n"
                         "  2. Copy the complete card descriptions back. "
                         "Alex Collect prepares images and import files.\n"
                         "  3. Combine batches if needed.\n"
                         "  4. Stage photos, then import and publish on your "
                         "website.\n"
                         "  5. Wire the back photos after the import.\n\n"
                         "Nothing is published automatically; review the "
                         "files and previews before continuing.")
            else:
                steps = ("For each new batch:\n\n"
                         "  1. Choose the front scan and optional back scan; "
                         "send them with the matching prompt to your AI chat.\n"
                         "  2. Copy the complete card descriptions back. "
                         "Alex Collect prepares images and import files.\n"
                         "  3. Combine batches if needed.\n"
                         "  4. Review the files, then import and publish on "
                         "your website.\n\n"
                         "CanadianShopper remains a manual import. Photo "
                         "staging and back-photo wiring are manual without "
                         "the optional plugin. Nothing is published "
                         "automatically.")
            ttk.Label(self.content, text=steps,
                      wraplength=880, justify="left").pack(anchor="w")
            PANEL_BUILDERS["pipeline"](self.content, self.app)
            return
        if pid == "sold":
            ttk.Label(self.content,
                      text="Step 3 - when a card sells",
                      style="H1.TLabel").pack(anchor="w", pady=(6, 6))
            sale_intro = (
                "Choose the sale source; the checklist covers the other listings. "
                "Enter the quantity sold or mark the last copy. A separate "
                "CanadianShopper option lets you preview and approve a stock "
                "update; it is independent of the source choice." if self.app.cs_addon else
                "Choose the sale source; the checklist covers the other listings. "
                "Enter the quantity sold or mark the last copy. CanadianShopper "
                "stock updates are manual without the plugin.")
            ttk.Label(self.content, text=sale_intro, wraplength=880,
                      justify="left").pack(anchor="w")
            PANEL_BUILDERS["sold"](self.content, self.app)
            return

    def next_page(self):
        if WIZARD_PAGES[self.page] == "cookie":
            save = getattr(self.app, "_save_user_settings_callback", None)
            if save and not save():
                return
        if self.page < len(WIZARD_PAGES) - 1:
            self.page += 1
            self.render()

    def skip_wizard(self):
        if WIZARD_PAGES[self.page] == "cookie":
            save = getattr(self.app, "_save_user_settings_callback", None)
            if save and not save():
                return
        self.app.show_mode("menu")

    def back(self):
        if self.page > 0:
            self.page -= 1
            self.render()


# ----------------------------------------------------------------- main
def _dpi_aware():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass


def screenshot_mode(outdir):
    """Render the main screens to PNGs (used for design review)."""
    outdir = Path(outdir)
    outdir.mkdir(parents=True, exist_ok=True)
    app = App()

    def shot(name):
        app.update_idletasks()
        app.update()
        time.sleep(0.35)
        app.update()
        path = outdir / (name + ".png")
        disp = os.environ.get("DISPLAY")
        if shutil.which("import") and disp:
            subprocess.run(["import", "-display", disp, "-window", "root",
                            "-silent", str(path)], check=False)
        else:
            try:
                from PIL import ImageGrab
                ImageGrab.grab().save(path)
            except Exception as e:
                print("screenshot failed:", e)
        print("shot", path)

    def show_panel(pid):
        app.show_mode("menu")
        app._mode_frame.inner.winfo_children()[0].show_panel(pid)

    def wizard_at(page):
        def go():
            app.show_mode("wizard")
            w = app._mode_frame.inner.winfo_children()[0]
            w.page = page
            w.render()
        return go
    steps = [
        ("1-wizard", wizard_at(0)),
        ("2-wizard-connect", wizard_at(1)),
        ("3-wizard-sold", wizard_at(3)),
        ("4-tasks", lambda: app.show_mode("menu")),
        ("5-panel-sold", lambda: show_panel("sold")),
        ("6-panel-wire", lambda: show_panel("wire")),
        ("7-checklist", lambda: (show_panel("sold"),
                                 ChecklistViewer(app))),
        ("8-tabs", lambda: ([w.destroy() for w in app.winfo_children()
                             if isinstance(w, tk.Toplevel)],
                            app.show_mode("tabs"))),
    ]
    for name, fn in steps:
        fn()
        shot(name)
    app.destroy()


def main():
    _dpi_aware()
    argv = sys.argv[1:]
    if "--screenshot" in argv:
        i = argv.index("--screenshot")
        screenshot_mode(argv[i + 1] if len(argv) > i + 1 else
                        "gui-screenshots")
        return
    scans = [a for a in argv if not a.startswith("-")]
    app = App(scans=scans)
    app.mainloop()


if __name__ == "__main__":
    main()
