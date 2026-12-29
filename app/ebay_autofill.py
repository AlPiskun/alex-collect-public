#!/usr/bin/env python3
"""Type a card set into eBay's own Edit variations form - and never publish.

The card set handoff (``ebay_card_set``) already has every number the eBay
variations editor asks for: one card choice per card, and each card's SKU,
CAD price, quantity and photos. Entering them by hand is hundreds of
keystrokes, so this module does the typing.

How the typing reaches eBay
---------------------------
There is no eBay API here and nothing is submitted: the program drives a
browser window of its own (Chrome, Edge or Brave, found with
``browser_utils``) over the Chrome DevTools protocol - a WebSocket spoken to
``127.0.0.1`` only, implemented here with the standard library so the app
gains no dependency. The window starts with its own profile folder under the
app folder, so it stays signed in between runs and never disturbs the
seller's normal browser.

Inside the page, a small script (``SCRIPT``) finds controls by what they say
rather than by class names, because eBay's markup is not ours to depend on.
Every click goes through one rule: the control's own words must match the
allow list and must not match the block list. ``List``, ``Publish``,
``Submit``, ``Review``, ``Schedule`` and friends are on the block list, so
the one thing this module will never do is publish a listing - the last
click, Apply inside the Edit variations dialog, only puts the variations
into the listing form for a person to check.

Because the page is eBay's, a step can fail: a control can be renamed, a
dialog can change shape. Every run says exactly what it entered, what it
could not, and what is left for a person - and on a failure it saves a
snapshot of the controls it could see, which is what the next fix is written
from. Nothing here ever raises into the caller: a run always comes back as a
report.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import socket
import struct
import subprocess
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import card_words
from browser_utils import browser_executable
from process_utils import no_window_kwargs
from user_settings import normalize_web_url

#: The variation attribute the card choices go into - the one the
#: template already carries. The run deletes that attribute's own values
#: first (clearOptions), so the grid ends up with one row per new card
#: instead of the old values multiplied into them. The attribute itself
#: is never removed.
ATTRIBUTE = "Cards"

#: How many of a card's photos are attached to its variation - front and
#: back, the same two the Quick List and the handoff treat as the card.
PHOTO_LIMIT = 2

#: Where the port of a browser this program started last time is remembered,
#: so the second run reuses the window instead of opening another one.
STATE_FILE = "ebay-autofill-state.json"

#: The last run's report, kept beside the app: what was typed, what was not.
REPORT_FILE = "ebay-autofill-report.json"

#: The last run's trace, beside the app: every browser call, in order. The
#: report says what was typed; this says what the page answered on the way,
#: which is what a run that changed nothing is diagnosed from.
LOG_FILE = "ebay-autofill.log"

#: The profile folder of the driven browser. Separate from the seller's own
#: profile so the two never fight over a lock, and so the eBay sign-in
#: survives between runs.
PROFILE_NAME = "ebay-browser-profile"

#: Where photos are downloaded before they are attached to the form.
PHOTO_DIR = "ebay-autofill-photos"

LAUNCH_TIMEOUT = 25
READY_TRIES = 40
READY_INTERVAL = 1.5
OPEN_TRIES = 40
OPEN_INTERVAL = 1.5

#: The manual list is shown in a dialog: past this many entries it is
#: summarised, because 750 lines of "price not found" helps nobody.
MANUAL_LIMIT = 40

#: The words a control must carry before this program will click it. Every
#: pattern is searched (not anchored to the whole string only where the
#: pattern says so), case-insensitively, by Python and by the page script
#: alike - ``click_allowed`` is the Python mirror of the script's rule, and
#: the tests keep the two agreeing.
ALLOW_CLICK = (
    r"^(edit|add|manage|change|update|set up|open)( your)?( or edit)? variations?$",
    r"^variations?$",
    r"^add\b",
    r"^continue$",
    r"^apply$",
    r"^done$",
    r"^next$",
    r"^save and close$",
    r"^save\b",
    r"^confirm$",
    r"^create\b",
    r"^edit\b",
)

#: And the words that stop any click, checked first: a control that says
#: one of these is never pressed, whatever else it also says. Publishing is
#: the seller's own last step, always.
FORBIDDEN_CLICK = (
    r"publish",
    r"^list\b",
    r"\blist it\b",
    r"submit",
    r"schedule",
    r"relist",
    r"^end\b",
    r"delete",
    r"remove",
    r"cancel",
    r"review",
    r"activate",
    r"put .*on sale",
)


class CDPError(Exception):
    """A browser-protocol problem, phrased for the person running the fill."""


def squash(value):
    """One line of text, whatever whitespace the page gave it."""
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def _brief(value, limit=700):
    """One line for the trace: whatever it was, collapsed and cut to size."""
    text = squash(value)
    if len(text) <= limit:
        return text
    return "%s… (%d more characters)" % (text[:limit], len(text) - limit)


class Tracer:
    """The run's trace, appended to ``ebay-autofill.log`` beside the app.

    The report answers "what was typed"; this answers "what did the page
    actually say" - every call, every answer, every progress line - which
    is the file a run that changed nothing is diagnosed from. A log that
    cannot be written must never stop a fill, so every write swallows its
    own failure and stops trying once the file is gone.
    """

    def __init__(self, base, head=""):
        self.path = None
        try:
            target = Path(base) / LOG_FILE
            with target.open("a", encoding="utf-8") as handle:
                handle.write("\n=== fill %s ===\n%s\n"
                             % (time.strftime("%Y-%m-%d %H:%M:%S"), squash(head)))
            self.path = target
        except OSError:
            self.path = None

    def write(self, text):
        """One timestamped line; never raises, never blocks the run."""
        if self.path is None:
            return
        try:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write("%s %s\n"
                             % (time.strftime("%H:%M:%S"), _brief(text, 2000)))
        except OSError:
            self.path = None


def click_allowed(text):
    """The page script's click rule, in Python, so the tests can hold it.

    Block list first: a control that says "List" is refused even when the
    rest of its words would have allowed it.
    """
    text = squash(text)
    if not text:
        return False
    if any(re.search(pattern, text, re.I) for pattern in FORBIDDEN_CLICK):
        return False
    return any(re.search(pattern, text, re.I) for pattern in ALLOW_CLICK)


def check_rows(rows):
    """The same rules the handoff validates, without importing it.

    A fill starts from rows a person has already checked in the builder;
    this is the backstop for a caller that has not.
    """
    rows = list(rows or [])
    if not 2 <= len(rows) <= 250:
        raise ValueError("Choose between 2 and 250 cards.")
    labels, skus = set(), set()
    for row in rows:
        label = squash(row.get("label"))
        if not label or label.casefold() in labels:
            raise ValueError("Every variation needs a unique, non-empty card choice.")
        if len(label) > card_words.VARIATION_LIMIT:
            #  eBay does not refuse a longer value: its variations editor cuts
            #  it at fifty characters, mid-word, and two cards cut at the same
            #  place become one value. Typing one is typing a value the seller
            #  cannot get back, so the run stops before it starts.
            raise ValueError(
                "A card choice can be at most %d characters - eBay cuts a "
                "longer one, and two cut alike are one value. \"%s\" is %d."
                % (card_words.VARIATION_LIMIT, label, len(label)))
        labels.add(label.casefold())
        sku = squash(row.get("sku"))[:card_words.SKU_LIMIT]
        if sku and sku.casefold() in skus:
            #  eBay's own answer to this is "Duplicate custom variation label."
            #  and a refused listing: each variation needs a label of its own,
            #  and a website that lists two copies of one card - or whose SKU
            #  leaves the grade out - hands two cards the same one. The builder
            #  gives every card its own before a run starts; this is the
            #  backstop for a caller that has not.
            raise ValueError(
                "Two cards would be given the same eBay custom label (SKU) "
                "\"%s\" - eBay answers \"Duplicate custom variation label.\" and "
                "refuses the whole set. Each variation needs one of its own."
                % sku)
        if sku:
            skus.add(sku.casefold())
        price, quantity = squash(row.get("price")), squash(row.get("quantity"))
        if not price or not quantity:
            raise ValueError("Each card needs a price and a quantity before the form is filled.")


def photo_plan(rows, limit=PHOTO_LIMIT):
    """``(row index, photo URL)`` for every photo the fill will try to attach."""
    wanted = []
    for index, row in enumerate(rows or []):
        images = row.get("images") if isinstance(row.get("images"), list) else []
        urls = [url for url in images
                if isinstance(url, str) and url.lower().startswith(("http://", "https://"))]
        for url in urls[:max(0, int(limit))]:
            wanted.append((index, url))
    return wanted


def plan(rows, attribute=ATTRIBUTE, photos=True, title=""):
    """The work ``fill`` will do, as steps a person can read before starting."""
    rows = list(rows or [])
    many = "s" if len(rows) != 1 else ""
    steps = [
        {"name": "open", "detail": "open the template in a browser window Alex Collect can type into"},
    ]
    if squash(title):
        steps.append({"name": "details",
                      "detail": "set the listing title to %r, fill the item "
                                "specifics this run shares, and update the "
                                "description's count, year, brand and sport"
                                % squash(title)[:60]})
    steps += [
        {"name": "variations", "detail": "open Edit variations"},
        {"name": "attribute", "detail": "create the attribute %r (or use it "
                                        "if the listing already has it)" % attribute},
        {"name": "cleanup", "detail": "delete the values the template already has "
                                      "in %r, so only the new cards remain" % attribute},
        {"name": "values", "detail": "enter %d card choice%s (one value each)" % (len(rows), many)},
        {"name": "grid", "detail": "open the variation combinations"},
        {"name": "fields", "detail": "fill SKU, price and quantity on each of %d rows (%d fields)"
         % (len(rows), len(rows) * 3)},
    ]
    wanted = photo_plan(rows) if photos else []
    if wanted:
        cards = len({index for index, _url in wanted})
        steps.append({"name": "photos", "detail": "attach up to %d photos to each of %d cards (%d files)"
                      % (PHOTO_LIMIT, cards, len(wanted))})
    steps.append({"name": "apply", "detail": "press Apply inside the Edit variations dialog"})
    return steps


def _common(values):
    """The value most of ``values`` carry, "" when they share none."""
    seen = {}
    for value in values:
        value = squash(value)
        if value:
            seen[value] = seen.get(value, 0) + 1
    if not seen:
        return ""
    return max(sorted(seen), key=lambda key: seen[key])


def set_facts(rows, settings=None):
    """What the whole run shares, for the listing-level entries (3.90).

    Year, Set and Brand come from the cards' own facts - every card in
    one set carries them. Sport is the fact when the cards have one; a
    label that NAMES a sport is believed, and a label that names none
    is never guessed: the wordless default would be hockey, which is
    wrong for a baseball set.
    """
    rows = list(rows or [])
    settings = settings or {}

    def common(key):
        return _common([(row.get("facts") or {}).get(key) for row in rows])

    year, set_name, brand = common("Year"), common("Set"), common("Brand")
    sport = common("Sport")
    if not sport:
        for row in rows:
            label = squash(row.get("label"))
            if card_words.names_sport(label):
                category, sub = card_words.detect_sport_category(label)
                if category == "Sports Card" and sub.endswith(" Card"):
                    sport = sub[:-5]
                    break
    autographed = squash(str(settings.get("ebay_default_autographed") or ""))
    specifics = []
    if sport:
        specifics.append(("Sport", sport))
    if year:
        specifics.append(("Season", year))
        specifics.append(("Year", year))
    if set_name:
        specifics.append(("Set", set_name))
    if brand:
        specifics.append(("Manufacturer", brand))
        specifics.append(("Brand", brand))
    if autographed:
        specifics.append(("Autographed", autographed))
    return {"count": len(rows), "year": year, "brand": brand, "sport": sport,
            "set": set_name, "specifics": specifics}


def describe(rows, attribute=ATTRIBUTE, photos=True, title=""):
    """The confirmation the builder shows: what will be typed, and what never."""
    lines = ["Alex Collect will type this into the eBay page in a window it controls:"]
    lines += ["  - %s" % step["detail"]
              for step in plan(rows, attribute, photos, title)]
    lines += ["",
              "The window is its own (its own profile folder, so the eBay sign-in "
              "made there is kept between runs) - sign in to eBay there the first time.",
              "It never presses List, Publish or Submit - you check the listing "
              "and publish it yourself."]
    return "\n".join(lines)


def summary(report):
    """The one-paragraph verdict of a run, for the dialog at the end."""
    counts = (report or {}).get("counts", {})
    lines = []
    if report.get("error"):
        lines.append("Stopped: %s" % report["error"])
    else:
        lines.append("Entered %d card choice%s (%d already there), filled %d of "
                     "%d fields, attached %d photo%s."
                     % (counts.get("values", 0), "s" if counts.get("values", 0) != 1 else "",
                        counts.get("values_skipped", 0),
                        counts.get("fields", 0), counts.get("fields_wanted", 0),
                        counts.get("photos", 0),
                        "s" if counts.get("photos", 0) != 1 else ""))
        if any(step.get("name") == "attribute" and
               step.get("detail") == "already an attribute"
               for step in report.get("steps") or []):
            lines.append("The listing already had that variation attribute - "
                         "its old values were cleared and the new cards went in.")
        if counts.get("title") or counts.get("specifics"):
            bits = []
            if counts.get("title"):
                bits.append("the listing title")
            if counts.get("specifics"):
                bits.append("%d item specific%s" % (counts["specifics"],
                                                   "s" if counts["specifics"] != 1 else ""))
            if counts.get("description"):
                bits.append("the description")
            lines.append("Set %s." % ", ".join(bits))
    manual = list(report.get("manual") or [])
    omitted = int(report.get("manual_omitted") or 0)
    if manual:
        lines.append("")
        lines.append("Left for you:")
        lines += ["  - %s" % item for item in manual[:MANUAL_LIMIT]]
        if omitted:
            lines.append("  - ... and %d more, in %s" % (omitted, REPORT_FILE))
    lines.append("")
    lines.append("Nothing was published.")
    if not report.get("ok") and report.get("log"):
        lines.append("")
        lines.append("Full trace: %s" % report["log"])
    return "\n".join(lines)


def template_url(settings):
    """The configured template page, or empty when the setting is blank."""
    return normalize_web_url(str((settings or {}).get("ebay_variations_template_url") or ""))


def profile_dir(base):
    """The driven browser's own profile, under the app folder."""
    return Path(base) / PROFILE_NAME


def launch_args(executable, profile, port, url):
    """The command that starts a controllable browser on ``port``.

    Its own profile folder: the seller's normal browser keeps running
    untouched, and the eBay sign-in made in this window is still there next
    time.
    """
    return [executable,
            "--remote-debugging-port=%d" % int(port),
            "--user-data-dir=%s" % profile,
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-default-apps",
            "--new-window",
            str(url or "about:blank")]


def resolve_executable(settings, explicit=None):
    """The Chrome-family browser to drive, or a ``CDPError`` that says why not.

    Firefox has no DevTools protocol to speak, so it is named rather than
    silently swapped: the seller chooses the browser in User Settings.
    """
    if explicit:
        return explicit
    wanted = str((settings or {}).get("browser_name") or "").strip()
    if wanted.lower() == "firefox":
        raise CDPError("Firefox cannot be typed into by this step. Choose Chrome, "
                       "Edge or Brave in User Settings (browser) and run it again.")
    if wanted in ("chrome", "edge", "brave"):
        found = browser_executable(wanted)
        if found:
            return found
    for key in ("edge", "chrome", "brave"):
        found = browser_executable(key)
        if found:
            return found
    raise CDPError("No Chrome, Edge or Brave was found to open the eBay form with. "
                   "Install one of them (or choose it in User Settings) and run it again.")


def browser_label(executable):
    """What the driven browser is called in progress lines and reports."""
    name = os.path.basename(str(executable or "")).lower()
    if "msedge" in name or name == "edge":
        return "Microsoft Edge"
    if "brave" in name:
        return "Brave"
    if "chrome" in name:
        return "Google Chrome"
    return os.path.basename(str(executable or "")) or "the browser"


def free_port():
    """A port nothing is listening on, asked of the OS rather than guessed."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def probe_devtools(port, timeout=1.0):
    """The DevTools banner on ``port``, or ``None`` when nothing answers."""
    if not port:
        return None
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/json/version" % int(port), timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def page_targets(port, timeout=3.0):
    """Every target the browser on ``port`` will let us drive."""
    try:
        with urllib.request.urlopen(
                "http://127.0.0.1:%d/json/list" % int(port), timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", "replace"))
        return [t for t in data if isinstance(t, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def new_tab(port, url, timeout=5.0):
    """Open ``url`` as a new tab and return its target.

    Chrome answers PUT for this since version 88; older builds want GET, so
    both are tried before the failure is called one.
    """
    address = "http://127.0.0.1:%d/json/new?%s" % (int(port), urllib.parse.quote(str(url), safe=""))
    for method in ("PUT", "GET"):
        try:
            request = urllib.request.Request(address, method=method)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                target = json.loads(response.read().decode("utf-8", "replace"))
            if isinstance(target, dict) and target.get("webSocketDebuggerUrl"):
                return target
        except Exception:
            continue
    raise CDPError("The browser would not open a new tab for the template page.")


def _template_key(url):
    """The template page's identity: its itemId, when the URL names one."""
    match = re.search(r"[?&]itemId=(\d+)", str(url or ""))
    return ("itemId", match.group(1)) if match else None


def ensure_tab(port, url):
    """The tab the fill runs in: the template's own page, or a new one.

    A tab already on the template - opened by hand, or left by an earlier
    run on the same listing - is used as it stands. Every other page is
    left alone: a leftover draft from a failed run is not a page to type
    into (run 12:52 clicked into a dialog that would never load), and
    navigating a seller's own half-filled draft away from itself would
    lose work. Each Fill mints a fresh draft anyway, so anything that is
    not the template gets a new tab on it.
    """
    pages = [t for t in page_targets(port) if t.get("type") == "page"
             and t.get("webSocketDebuggerUrl")]
    want = _template_key(url)
    if want:
        for target in pages:
            if _template_key(str(target.get("url") or "")) == want:
                return target
    else:
        for target in pages:
            address = str(target.get("url") or "")
            if address and address == url and "ebay." in address:
                return target
    if not url:
        raise CDPError("No template page to open: set the Variations template URL "
                       "in User Settings (eBay card set handoff).")
    return new_tab(port, url)


def find_follow_target(port, current=None, seen=()):
    """The page a click opened in a new tab, or ``None``.

    eBay opens the variations editor as its own page. A run that stays on
    the listing form is typing at a door nobody is behind, so the tab our
    own click spawned (``openerId``) is the one to follow; failing that, a
    listing-shaped tab that was not there when the run started. Tabs that
    already existed are never taken - they are the seller's own pages.
    """
    mine = str((current or {}).get("id") or "")
    known = {str(item) for item in (seen or ())}
    if mine:
        known.add(mine)
    pages = [t for t in page_targets(port)
             if t.get("type") == "page" and t.get("webSocketDebuggerUrl")
             and str(t.get("id") or "") and str(t.get("id")) not in known]
    for target in pages:                       # first: the tab our click spawned
        if mine and str(target.get("openerId") or "") == mine:
            return target
    for target in pages:                       # then: a listing page that is new here
        url = str(target.get("url") or "")
        if "ebay." in url and any(word in url for word in
                                  ("lstng", "listing", "template", "sell", "variation")):
            return target
    return None


def _walk_frames(node, out=None):
    """Every ``(frame id, url)`` in a ``Page.getFrameTree`` subtree, in order."""
    if out is None:
        out = []
    frame = (node or {}).get("frame") or {}
    if frame.get("id"):
        out.append((str(frame["id"]), str(frame.get("url") or "")))
    for child in (node or {}).get("childFrames") or []:
        _walk_frames(child, out)
    return out


def _frame_urls(frame_tree):
    """The urls in a frame tree, for the line that says what was there."""
    return [url for _fid, url in _walk_frames((frame_tree or {}).get("frameTree") or {})
            if url]


def editor_frame(frame_tree):
    """The frame the variations editor is served in, from a ``Page.getFrameTree``.

    The editor is not in the top document, and not always same-origin -
    eBay serves it from ``bulkedit.ebay.ca`` inside the dialog - so the
    frame is chosen by what it is bound to: the same draft as the page we
    are on, or an editor-shaped URL. Blank frames are never it, and the
    sign-in shims and photo uploaders are not it either - when nothing
    matches by name, the one frame left standing is the editor.
    """
    frames = _walk_frames((frame_tree or {}).get("frameTree") or {})
    if len(frames) < 2:
        return None
    root_url = frames[0][1]
    hint = re.search(r"draftId=\d+", root_url or "")
    hint = hint.group(0) if hint else ""
    others = [(fid, url) for fid, url in frames[1:]
              if url and url not in ("about:blank", "about:srcdoc")]
    for fid, url in others:              # bound to the same draft: ours
        if hint and hint in url:
            return {"frameId": fid, "url": url}
    for fid, url in others:              # editor-shaped, whatever the draft
        if any(word in url for word in ("bulkedit", "msku", "variation")):
            return {"frameId": fid, "url": url}
    usable = [(fid, url) for fid, url in others
              if not any(shim in url for shim in
                         ("devicebind", "signin", "picupload"))]
    if len(usable) == 1:
        return {"frameId": usable[0][0], "url": usable[0][1]}
    return None


def follow_page(session):
    """Attach to the page a click opened in a new tab; ``None`` when there is none.

    The returned session answers every later call, so the fill continues
    in the page where the editor actually is. A session with no port (a
    test double, a window whose port we never learned) has nowhere to
    follow to, and says so by returning ``None``.
    """
    port = getattr(session, "port", None)
    if not port:
        return None
    target = find_follow_target(port, getattr(session, "target", None),
                                getattr(session, "seen_targets", ()))
    if not target:
        return None
    try:
        conn = Connection(WebSocket.connect(target["webSocketDebuggerUrl"]))
    except (OSError, CDPError):
        return None
    for method in ("Page.enable", "Runtime.enable", "DOM.enable"):
        try:
            conn.call(method, timeout=10.0)
        except CDPError:
            pass
    moved = Session(conn, browser=getattr(session, "browser", ""), target=target)
    moved.port = port
    moved.seen_targets = set(getattr(session, "seen_targets", ())) | {
        str(target.get("id") or "")}
    return moved


class WebSocket:
    """A minimal RFC 6455 client - enough for a DevTools socket on localhost.

    Written by hand because the app's dependency list is short on purpose:
    this needs a handshake, text frames, fragmentation and pongs, and
    nothing else.
    """

    def __init__(self, sock, host="127.0.0.1", port=0):
        self.sock = sock
        self.host = host
        self.port = port
        self.buffer = bytearray()

    @classmethod
    def connect(cls, url, timeout=10.0):
        """Open ``ws://host:port/path`` and finish the HTTP upgrade."""
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "ws":
            raise CDPError("The browser gave an address this program cannot open: %s" % url)
        host, port = parsed.hostname or "127.0.0.1", parsed.port or 80
        path = parsed.path + (("?" + parsed.query) if parsed.query else "")
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        try:
            sock = socket.create_connection((host, port), timeout=timeout)
            sock.sendall((
                "GET %s HTTP/1.1\r\n"
                "Host: %s:%d\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                "Sec-WebSocket-Key: %s\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "\r\n" % (path, host, port, key)).encode("ascii"))
            head = bytearray()
            while b"\r\n\r\n" not in head:
                chunk = sock.recv(4096)
                if not chunk:
                    raise CDPError("The browser closed the connection during the handshake.")
                head.extend(chunk)
                if len(head) > 65536:
                    raise CDPError("The browser answered the connection with nonsense.")
        except OSError as exc:
            raise CDPError("Could not reach the browser's control socket: %s" % exc)
        raw, rest = bytes(head).split(b"\r\n\r\n", 1)
        lines = raw.decode("latin-1", "replace").split("\r\n")
        if " 101" not in lines[0]:
            raise CDPError("The browser refused the control socket: %s" % lines[0][:120])
        expected = base64.b64encode(hashlib.sha1(
            (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()).decode()
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
        if "sec-websocket-accept" in headers and headers["sec-websocket-accept"] != expected:
            raise CDPError("The browser's control socket did not identify itself correctly.")
        socket_obj = cls(sock, host, port)
        socket_obj.buffer.extend(rest)
        return socket_obj

    def _read(self, size):
        while len(self.buffer) < size:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CDPError("The browser closed the connection.")
            self.buffer.extend(chunk)
        data = bytes(self.buffer[:size])
        del self.buffer[:size]
        return data

    def _frame(self):
        first, second = self._read(2)
        fin, opcode = bool(first & 0x80), first & 0x0F
        masked, size = bool(second & 0x80), second & 0x7F
        if size == 126:
            size = struct.unpack("!H", self._read(2))[0]
        elif size == 127:
            size = struct.unpack("!Q", self._read(8))[0]
        mask = self._read(4) if masked else b""
        payload = self._read(size)
        if mask:
            payload = bytes(byte ^ mask[index % 4]
                            for index, byte in enumerate(payload))
        return fin, opcode, payload

    def _send(self, payload, opcode=0x1):
        if isinstance(payload, str):
            payload = payload.encode("utf-8")
        header = bytearray([0x80 | opcode])
        size = len(payload)
        if size < 126:
            header.append(0x80 | size)
        elif size < 65536:
            header.append(0x80 | 126)
            header += struct.pack("!H", size)
        else:
            header.append(0x80 | 127)
            header += struct.pack("!Q", size)
        mask = os.urandom(4)
        header += mask
        header += bytes(byte ^ mask[index % 4]
                        for index, byte in enumerate(payload))
        try:
            self.sock.sendall(bytes(header))
        except OSError as exc:
            raise CDPError("Could not send to the browser: %s" % exc)

    def send_text(self, text):
        self._send(text, 0x1)

    def recv_text(self, timeout=None):
        """The next whole text message: fragments joined, pongs answered."""
        if timeout is not None:
            self.sock.settimeout(timeout)
        parts = []
        while True:
            fin, opcode, payload = self._frame()
            if opcode == 0x8:
                raise CDPError("The browser closed the connection.")
            if opcode == 0x9:                      # ping: answer, keep waiting
                self._send(payload, 0xA)
                continue
            if opcode == 0xA:                      # pong
                continue
            if opcode in (0x1, 0x2):
                parts = [payload]
            elif opcode == 0x0:
                parts.append(payload)
            else:
                continue
            if fin:
                return b"".join(parts).decode("utf-8", "replace")

    def close(self):
        try:
            self._send(b"", 0x8)
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass


class Connection:
    """One DevTools target: requests with ids, events kept as they arrive."""

    def __init__(self, ws):
        self.ws = ws
        self.next_id = 0
        self.events = []

    def call(self, method, params=None, timeout=30.0):
        self.next_id += 1
        message_id = self.next_id
        self.ws.send_text(json.dumps({"id": message_id, "method": method,
                                      "params": params or {}}))
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise CDPError("The browser did not answer %s in time." % method)
            try:
                message = json.loads(self.ws.recv_text(left))
            except (ValueError, UnicodeDecodeError):
                continue
            except TimeoutError:
                #  The socket ran out its own time; the deadline above is
                #  what decides whether the wait is over, not this read.
                continue
            if not isinstance(message, dict):
                continue
            if message.get("id") == message_id:
                if message.get("error"):
                    raise CDPError("%s: %s" % (method, message["error"].get("message", "refused")))
                return message.get("result") or {}
            if "method" in message:
                self.events.append(message)

    def wait_event(self, name, timeout=6.0):
        """The first event called ``name``, waiting for it if it has not come."""
        deadline = time.monotonic() + timeout
        while True:
            for index, message in enumerate(self.events):
                if message.get("method") == name:
                    return self.events.pop(index).get("params") or {}
            left = deadline - time.monotonic()
            if left <= 0:
                return None
            try:
                message = json.loads(self.ws.recv_text(left))
            except (ValueError, UnicodeDecodeError):
                continue
            except (CDPError, OSError):
                return None
            if isinstance(message, dict) and "method" in message:
                if message.get("method") == name:
                    return message.get("params") or {}
                self.events.append(message)

    def evaluate(self, expression, timeout=30.0, context_id=None):
        """Run ``expression`` in the page and bring its value back.

        ``context_id`` asks for a specific execution context - the frame
        the editor is served in, when that is not the top document.
        """
        params = {"expression": expression, "returnByValue": True,
                  "awaitPromise": True, "userGesture": True}
        if context_id is not None:
            params["contextId"] = int(context_id)
        result = self.call("Runtime.evaluate", params, timeout=timeout)
        details = result.get("exceptionDetails")
        if details:
            text = ((details.get("exception") or {}).get("description")
                    or details.get("text") or "the page refused the script")
            raise CDPError("On the eBay page: %s" % squash(text)[:300])
        return (result.get("result") or {}).get("value")

    def evaluate_node(self, expression, timeout=30.0, context_id=None):
        """Run ``expression`` and bring back the page's own reference to it.

        A selector string can only be resolved against the top document;
        CDP's file APIs take this reference instead, and it points at the
        element wherever the script found it - embedded frame and all.
        """
        params = {"expression": expression, "returnByValue": False,
                  "awaitPromise": True, "userGesture": True}
        if context_id is not None:
            params["contextId"] = int(context_id)
        result = self.call("Runtime.evaluate", params, timeout=timeout)
        details = result.get("exceptionDetails")
        if details:
            text = ((details.get("exception") or {}).get("description")
                    or details.get("text") or "the page refused the script")
            raise CDPError("On the eBay page: %s" % squash(text)[:300])
        object_id = (result.get("result") or {}).get("objectId")
        if not object_id:
            raise CDPError("the page did not hand back a reference to that element")
        return object_id


class Session:
    """One page of the driven browser, spoken to through ``__ac``."""

    def __init__(self, conn, browser="", target=None):
        self.conn = conn
        self.browser = browser
        self.target = target or {}
        #: The execution context of the editor's frame, once entered; every
        #: later call is answered there instead of in the top document.
        self.editor_context = None
        #: Why the last attempt to enter that frame did not stick - the
        #: line the log needs when a run stops at "not found".
        self.enter_problem = ""
        #: The photo uploader frame's world (report-34), once entered.
        self.pic_context = None

    def js(self, expression, timeout=40.0, context=None):
        if context is not None:
            return self.conn.evaluate(expression, timeout=timeout,
                                      context_id=int(context))
        if self.editor_context is not None:
            try:
                return self.conn.evaluate(expression, timeout=timeout,
                                          context_id=self.editor_context)
            except CDPError:
                #  The frame navigated and took the context with it: the
                #  next call starts from the top document again, and the
                #  next attempt at enter_editor picks the frame up afresh.
                self.editor_context = None
        return self.conn.evaluate(expression, timeout=timeout)

    def ac(self, name, *args, timeout=45.0, context=None):
        """Call one function of the page script with JSON-encoded arguments."""
        call = "__ac.%s(%s)" % (name, ", ".join(json.dumps(arg) for arg in args))
        return self.js(call, timeout=timeout, context=context)

    def press_top_save(self, timeout=6.0):
        """Press the listing form's bare Save - the click the seller
        quotes the refusal from (report-22). Never a compound word:
        "Save and publish" / "Save and exit" are not ours to press.
        Returns the button's words, or "" when there is none."""
        expression = (
            "(function () { try {"
            " var pool = document.querySelectorAll("
            "  'button, [role=\"button\"], a, input[type=\"button\"], input[type=\"submit\"]');"
            " for (var i = 0; i < pool.length; i++) {"
            "   var el = pool[i];"
            "   if (el.disabled) continue;"
            "   var label = String(el.textContent ||"
            "     el.getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ');"
            "   if (!/^save( draft)?$/i.test(label)) continue;"
            "   el.click();"
            "   return label;"
            " }"
            " return '';"
            " } catch (error) { return ''; } })()")
        try:
            return squash(self.conn.evaluate(expression, timeout=timeout) or "")
        except CDPError:
            return ""

    def page_state_top(self, timeout=6.0):
        """What the listing form outside the editor's frame says: the
        refusal sentence if it is up, the Save buttons it offers, and
        a snippet of its variation wording - the state the seller's own
        click runs into (report-25: nothing caught in-frame, so the
        answer, if any, lives out here)."""
        expression = (
            "(function () { try {"
            " var out = {refusal: '', saves: [], variation: ''};"
            " if (!document.body) return out;"
            " var text = document.body.textContent || '';"
            " var m = text.match(/variations are not available[^]{0,8}because[^]{0,200}/i);"
            " if (m) out.refusal = String(m[0]).slice(0, 220);"
            " var pool = document.querySelectorAll("
            "  'button, [role=\"button\"], a, input[type=\"button\"], input[type=\"submit\"]');"
            " for (var i = 0; i < pool.length && out.saves.length < 8; i++) {"
            "   var label = String(pool[i].textContent ||"
            "     pool[i].getAttribute('aria-label') || '').trim().replace(/\\s+/g, ' ');"
            "   if (/^save(\\s+draft)?$/i.test(label)) out.saves.push(label.slice(0, 40));"
            " }"
            " var v = text.match(/[^]{0,60}variation[^]{0,140}/i);"
            " if (v) out.variation = String(v[0]).replace(/\\s+/g, ' ').slice(0, 180);"
            " return out;"
            " } catch (error) {"
            "  return {refusal: '', saves: [], variation: ''};"
            " } })()")
        try:
            state = self.conn.evaluate(expression, timeout=timeout)
            return state if isinstance(state, dict) else {}
        except CDPError:
            return {}

    def page_refusal_top(self, timeout=6.0):
        """eBay's refusal sentence on the TOP document.

        The editor is served in an embedded frame (bulkedit.ebay.ca);
        the listing form outside it draws its own toast, which the
        frame's script cannot read across the origin - CDP can, through
        the target's default context (the main frame's). Returns ""
        when the page says nothing usable.
        """
        expression = (
            "(function () { try {"
            " if (!document.body) return '';"
            " var m = (document.body.textContent || '').match("
            "/variations are not available[^]{0,8}because[^]{0,200}/i);"
            " return m ? String(m[0]).slice(0, 220) : '';"
            " } catch (error) { return ''; } })()")
        try:
            return squash(self.conn.evaluate(expression, timeout=timeout) or "")
        except CDPError:
            return ""

    def ensure_script(self):
        """Put the page script on the page and configure it.

        A tab that is still loading - or one that navigates between two of
        our calls - gets a brand-new JavaScript context, and the script goes
        with the old one. The probe is what notices, so the script is put
        back before anything else is asked of it; running it twice is
        harmless, it only redefines ``window.__ac``.
        """
        try:
            present = self.js("typeof __ac === 'object' && __ac !== null", timeout=15.0)
        except CDPError:
            present = False
        if not present:
            self.js(SCRIPT, timeout=25.0)
        options = {"allow": list(ALLOW_CLICK), "forbid": list(FORBIDDEN_CLICK)}
        if self.editor_context is not None:
            #  Running inside the editor's frame: the page it is on IS the
            #  editor, and every search should treat it as the scope.
            options["inFrame"] = True
        return self.ac("init", options)

    def enter_editor(self):
        """Move every later call into the frame the editor is served in.

        The dialog's form arrives from another origin (bulkedit.ebay.ca),
        so page script in the top document sees the shell and none of the
        fields - ``contentDocument`` is null across origins. CDP has no
        such limit: the frame gets its own execution context, the script
        is installed in it, and from then on every call is answered there.

        Every refusal records itself in ``enter_problem``: a frame entry
        that fails silently is a run that can only say "not found", with
        nothing in the log to fix it from.
        """
        self.enter_problem = ""
        if self.editor_context is not None:
            try:
                self.conn.evaluate("true", timeout=5.0,
                                   context_id=self.editor_context)
                return True
            except CDPError:
                self.editor_context = None   # the frame navigated; start over
        try:
            tree = self.conn.call("Page.getFrameTree", timeout=10.0)
        except Exception as exc:
            self.enter_problem = "frame tree unavailable: %s" % squash(exc)
            return False
        picked = editor_frame(tree)
        if not picked:
            urls = _frame_urls(tree)
            self.enter_problem = "no editor frame in the tree (%s)" % (
                ", ".join(urls) if urls else "the page has no frames")
            return False
        try:
            world = self.conn.call("Page.createIsolatedWorld",
                                   {"frameId": picked["frameId"],
                                    "worldName": "alexcollect"},
                                   timeout=10.0)
            context = (world or {}).get("executionContextId")
        except Exception as exc:
            self.enter_problem = "the frame refused a world of its own: %s" % squash(exc)
            return False
        if context is None:
            self.enter_problem = "the frame refused a world of its own"
            return False
        self.editor_context = int(context)
        try:
            self.js(SCRIPT, timeout=25.0)
            self.ac("init", {"allow": list(ALLOW_CLICK),
                             "forbid": list(FORBIDDEN_CLICK),
                             "inFrame": True})
            #  The editor's fields arrive a beat after the frame does:
            #  give them a couple of seconds before calling it not ready.
            #  Only then step out - a frame without fields must not take
            #  over the calls, or the top document never gets to click
            #  the button that opens it.
            for _attempt in range(6):
                if self.ac("inVariations", timeout=10.0):
                    return True
                time.sleep(0.4)
            self.enter_problem = ("the frame is there (%s) but its editor "
                                  "showed no fields" % picked.get("url", ""))
        except CDPError as exc:
            self.enter_problem = "the frame refused the script: %s" % squash(exc)
        self.editor_context = None
        return False

    def enter_form(self):
        """A world in the listing form's frame, before the dialog exists.

        The title, the item specifics and the description live in the
        editor's frame (bulkedit.ebay.ca) while the page outside still
        shows only its shell (3.90). Same frame the dialog uses, entered
        earlier - the probe is the form's own fields, not the dialog's,
        because nothing has opened Edit variations yet. A frame that
        never shows fields is left exactly as it was found.
        """
        self.enter_problem = ""
        if self.editor_context is not None:
            try:
                self.conn.evaluate("true", timeout=5.0,
                                   context_id=self.editor_context)
                return True
            except CDPError:
                self.editor_context = None
        try:
            tree = self.conn.call("Page.getFrameTree", timeout=10.0)
        except Exception:
            return False
        picked = editor_frame(tree)
        if not picked:
            return False
        try:
            world = self.conn.call("Page.createIsolatedWorld",
                                   {"frameId": picked["frameId"],
                                    "worldName": "alexcollect"},
                                   timeout=10.0)
            context = (world or {}).get("executionContextId")
        except Exception:
            return False
        if context is None:
            return False
        self.editor_context = int(context)
        try:
            self.js(SCRIPT, timeout=25.0)
            self.ac("init", {"allow": list(ALLOW_CLICK),
                             "forbid": list(FORBIDDEN_CLICK),
                             "inFrame": True})
            #  The form's own fields: the title box and friends arrive
            #  a beat after the frame does.
            probe = ("!!document.body && document.body.querySelectorAll("
                     "'input, textarea').length > 0")
            for _attempt in range(6):
                if self.js(probe, timeout=10.0):
                    return True
                time.sleep(0.5)
        except CDPError:
            pass
        self.editor_context = None
        return False

    def pic_frame(self, frame_tree=None):
        """The photo uploader frame the variation section builds (report-34).

        The dropzone, "upload from computer" and "upload from the web"
        live inside ``lstng/picupload`` - a frame of its own, same site
        as the page, reachable through CDP like the editor's.
        """
        tree = frame_tree or self.conn.call("Page.getFrameTree", timeout=10.0)
        frames = _walk_frames((tree or {}).get("frameTree") or {})
        picked = None
        for fid, url in frames[1:]:
            if "picupload" not in url or "photos-default" in url:
                continue
            if "variations" in url:
                return {"frameId": fid, "url": url}
            if picked is None:
                picked = {"frameId": fid, "url": url}
        return picked

    def enter_picupload(self):
        """Put the page script in the uploader frame, and say so."""
        if self.pic_context is not None:
            try:
                self.conn.evaluate("true", timeout=5.0,
                                   context_id=self.pic_context)
                return True
            except CDPError:
                self.pic_context = None
        try:
            picked = self.pic_frame()
        except Exception:
            picked = None
        if not picked:
            return False
        try:
            world = self.conn.call("Page.createIsolatedWorld",
                                   {"frameId": picked["frameId"],
                                    "worldName": "alexcollectpic"},
                                   timeout=10.0)
            context = (world or {}).get("executionContextId")
        except Exception:
            return False
        if context is None:
            return False
        self.pic_context = int(context)
        try:
            self.js(SCRIPT, timeout=25.0, context=self.pic_context)
            self.ac("init", {"allow": list(ALLOW_CLICK),
                             "forbid": list(FORBIDDEN_CLICK),
                             "inFrame": True, "picMode": True},
                    context=self.pic_context)
            return True
        except CDPError:
            self.pic_context = None
            return False

    def insert_text(self, text):
        """Hand the browser text to type wherever the page has focus.

        Page script can only build events of its own; this is text going
        in through the browser's input pipeline, which is what an editor
        that ignores synthetic events is waiting for.
        """
        self.conn.call("Input.insertText", {"text": str(text)}, timeout=10.0)

    def press_enter(self):
        """One Enter press, made by the browser itself: keydown, keyup."""
        self.conn.call("Input.dispatchKeyEvent",
                       {"type": "keyDown", "key": "Enter", "code": "Enter",
                        "windowsVirtualKeyCode": 13,
                        "nativeVirtualKeyCode": 13,
                        "text": "\r", "unmodifiedText": "\r"},
                       timeout=10.0)
        self.conn.call("Input.dispatchKeyEvent",
                       {"type": "keyUp", "key": "Enter", "code": "Enter",
                        "windowsVirtualKeyCode": 13,
                        "nativeVirtualKeyCode": 13},
                       timeout=10.0)

    def node_id(self, selector, timeout=15.0, context=None):
        """A reference CDP's file APIs accept, for a marked element.

        ``None`` when the script cannot see the element any more - the
        caller falls back to answering the page's own file chooser.
        """
        try:
            return self.conn.evaluate_node(
                "__ac.node(%s)" % json.dumps(selector),
                timeout=timeout,
                context_id=(self.editor_context
                            if context is None else int(context)))
        except CDPError:
            return None

    def set_files(self, files, selector=None, backend_node=None, object_id=None):
        """Hand downloaded photos to a file input in the page."""
        params = {"files": [str(path) for path in files]}
        if object_id:
            params["objectId"] = object_id
        elif selector:
            params["selector"] = selector
        elif backend_node is not None:
            params["backendNodeId"] = int(backend_node)
        else:
            raise CDPError("No file input to attach the photos to.")
        self.conn.call("DOM.setFileInputFiles", params, timeout=60.0)

    def chooser(self, enabled):
        """Watch for the page opening a file chooser, so we can answer it.

        Returns False when the target refuses the interception - the
        one thing that would make every chooser wait time out while
        the click itself was fine (report-31).
        """
        try:
            self.conn.call("Page.setInterceptFileChooserDialog",
                           {"enabled": bool(enabled)}, timeout=10.0)
            return True
        except CDPError:
            return False
        except Exception:
            return False

    def click_at(self, x, y):
        """A trusted mouse click at viewport coordinates."""
        x, y = float(x), float(y)
        for params in ({"type": "mouseMoved", "x": x, "y": y},
                       {"type": "mousePressed", "x": x, "y": y,
                        "button": "left", "clickCount": 1},
                       {"type": "mouseReleased", "x": x, "y": y,
                        "button": "left", "clickCount": 1}):
            self.conn.call("Input.dispatchMouseEvent", params, timeout=10.0)

    _KEYS = {"ArrowUp": 38, "ArrowDown": 40, "Enter": 13}

    def press_key(self, key):
        """A trusted key press - the browser fires the event itself."""
        vk = self._KEYS.get(key, 0)
        base = {"key": key, "code": key,
                "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk}
        self.conn.call("Input.dispatchKeyEvent",
                       dict(base, type="rawKeyDown"), timeout=10.0)
        self.conn.call("Input.dispatchKeyEvent",
                       dict(base, type="keyUp"), timeout=10.0)

    def click_trusted(self, selector, context=None, timeout=15.0):
        """A real mouse at the element's MAIN-frame viewport position.

        The script runs in an embedded frame, so its own coordinates
        are frame-relative while CDP's Input speaks the top viewport
        (report-35: the row's own click did not select it - a real
        mouse at the right point is the next thing to try).
        getContentQuads answers in main-frame coordinates.
        """
        try:
            obj = self.conn.evaluate_node(
                "__ac.node(%s)" % json.dumps(selector), timeout=timeout,
                context_id=(self.editor_context
                            if context is None else int(context)))
        except Exception:
            return False
        if not obj:
            return False
        try:
            self.conn.call("DOM.scrollIntoViewIfNeeded", {"objectId": obj},
                           timeout=10.0)
            quads = self.conn.call("DOM.getContentQuads", {"objectId": obj},
                                   timeout=10.0)
            quad = ((quads or {}).get("quads") or [None])[0]
            if not quad or len(quad) < 8:
                return False
            xs = [quad[i] for i in range(0, 8, 2)]
            ys = [quad[i] for i in range(1, 8, 2)]
            self.click_at(sum(xs) / 4.0, sum(ys) / 4.0)
            return True
        except Exception:
            return False

    def wait_chooser(self, timeout=6.0):
        """The file chooser's target node, or ``None`` when none opened."""
        params = self.conn.wait_event("Page.fileChooserOpened", timeout=timeout)
        if not params:
            return None
        if params.get("backendNodeId") is not None:
            return params["backendNodeId"]
        elements = params.get("elements") or []
        if elements and isinstance(elements[0], dict):
            if elements[0].get("backendNodeId") is not None:
                return elements[0]["backendNodeId"]
            if elements[0].get("nodeId") is not None:
                return elements[0]["nodeId"]
        return None

    def snapshot(self):
        """What the page script can see, for the report of a failed run."""
        try:
            return self.ac("snapshot", timeout=15.0)
        except Exception:
            return None


def open_session(base, settings=None, url="", progress=None, executable=None):
    """A browser window this program can type into, and a page to type into.

    A window left running from last time is reused (its port is in
    ``STATE_FILE``); otherwise a fresh one starts with the app's own profile.
    """
    say = progress or (lambda _message: None)
    exe = resolve_executable(settings, executable)
    label = browser_label(exe)
    port = None
    state_path = Path(base) / STATE_FILE
    try:
        saved = json.loads(state_path.read_text(encoding="utf-8"))
        port = int(saved.get("port") or 0) or None
    except Exception:
        port = None
    if port and not probe_devtools(port):
        port = None
    if port:
        say("Reusing the %s window from last time." % label)
    else:
        port = free_port()
        profile = profile_dir(base)
        try:
            profile.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise CDPError("Could not prepare the browser folder: %s" % exc)
        say("Starting %s with a window Alex Collect can type into…" % label)
        try:
            subprocess.Popen(launch_args(exe, profile, port, url), **no_window_kwargs())
        except OSError as exc:
            raise CDPError("Could not start %s: %s" % (label, exc))
        deadline = time.monotonic() + LAUNCH_TIMEOUT
        while time.monotonic() < deadline:
            if probe_devtools(port):
                break
            time.sleep(0.4)
        else:
            raise CDPError(
                "%s did not open a controllable window. Close the Alex Collect "
                "eBay browser window from an earlier run (if one is still "
                "open) and try again." % label)
        try:
            state_path.write_text(json.dumps({"port": port}), encoding="utf-8")
        except OSError:
            pass
    target = ensure_tab(port, url)
    try:
        conn = Connection(WebSocket.connect(target["webSocketDebuggerUrl"]))
    except OSError as exc:
        raise CDPError("Could not attach to %s: %s" % (label, exc))
    for method in ("Page.enable", "Runtime.enable", "DOM.enable"):
        conn.call(method, timeout=15.0)
    session = Session(conn, browser=label, target=target)
    session.port = port
    session.seen_targets = {str(t.get("id") or "") for t in page_targets(port)
                            if t.get("id")}
    return session


def _download(url, timeout=30):
    request = urllib.request.Request(url, headers={"User-Agent": "Alex Collect"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.headers.get("Content-Type", ""), response.read()


def _prepare(kind, data):
    """The bytes to attach and their extension; raises when it cannot be one.

    eBay's upload takes JPEG, PNG and GIF as they are. Anything else - webp
    from the shop's image pipeline, most often - is converted with Pillow,
    because handing the form a file it will reject is not finishing the job.
    """
    kind = str(kind or "").split(";")[0].strip().lower()
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg", data
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png", data
    if data[:3] == b"GIF":
        return ".gif", data
    if kind in ("image/jpeg", "image/jpg") and data[:3] == b"\xff\xd8\xff":
        return ".jpg", data
    if kind == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png", data
    if kind == "image/gif" and data[:3] == b"GIF":
        return ".gif", data
    from io import BytesIO
    try:
        from PIL import Image
    except ImportError:
        raise ValueError("this photo (%s) needs Pillow to be prepared" % (kind or "unknown"))
    image = Image.open(BytesIO(data))
    if image.mode not in ("RGB", "L"):
        image = image.convert("RGB")
    out = BytesIO()
    image.save(out, format="JPEG")
    return ".jpg", out.getvalue()


def fetch_photos(wanted, folder, progress=None, get=None):
    """Download the photos to attach: ``({row index: [paths]}, [problems])``.

    Each file is kept under the row it belongs to, so attaching is one
    ``setFileInputFiles`` call per card rather than a file picker per photo.
    """
    folder = Path(folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return {}, ["could not make the photo folder: %s" % exc]
    fetch = get or _download
    files, problems = {}, []
    for number, (index, url) in enumerate(wanted, 1):
        if progress:
            progress("Downloading photo %d of %d" % (number, len(wanted)))
        try:
            kind, data = fetch(url)
            extension, data = _prepare(kind, data)
            name = "row%03d-%d%s" % (index + 1, len(files.get(index, [])) + 1, extension)
            path = folder / name
            path.write_bytes(data)
            files.setdefault(index, []).append(path)
        except Exception as exc:
            problems.append("%s (%s)" % (url, squash(exc)))
    return files, problems


#: The page script. It defines ``window.__ac`` (and, for the tests, exports
#: itself to node) and touches nothing until a function is called. Controls
#: are found by their words; every click goes through ``safeClick``; values
#: are typed with the native setter so React notices the change.
SCRIPT = r"""
(function (root) {
  "use strict";
  var cfg = { allow: [], forbid: [] };
  var allow = [], forbid = [];
  var state = { scope: null, marks: 0 };

  function build(pattern) { try { return new RegExp(pattern, "i"); } catch (e) { return null; } }
  function compile() {
    allow = (cfg.allow || []).map(build).filter(Boolean);
    forbid = (cfg.forbid || []).map(build).filter(Boolean);
  }
  function squash(value) { return String(value == null ? "" : value).replace(/\s+/g, " ").trim(); }
  function sleep(ms) { return new Promise(function (resolve) { setTimeout(resolve, ms); }); }

  function nameOf(el) {
    if (!el) return "";
    var parts = [];
    if (el.getAttribute) {
      parts.push(el.getAttribute("aria-label"), el.getAttribute("title"),
                el.getAttribute("placeholder"), el.getAttribute("alt"));
    }
    parts.push(el.textContent, el.value);
    for (var i = 0; i < parts.length; i++) {
      var text = squash(parts[i]);
      if (text) return text;
    }
    return "";
  }
  function textOf(el) { return squash(el && el.textContent); }

  function visible(el) {
    if (!el) return false;
    if (el.nodeType === 1 && el.hidden) return false;
    if (el.ownerDocument) {
      //  The element's own window: an element inside an embedded frame is
      //  styled by that frame's document, not by the page's.
      var view = el.ownerDocument.defaultView;
      if (view && view.getComputedStyle) {
        var style = null;
        try { style = view.getComputedStyle(el); } catch (e) { style = null; }
        if (style && (style.display === "none" || style.visibility === "hidden")) return false;
      }
    }
    return true;
  }
  function enabled(el) {
    if (!el || el.disabled || !visible(el)) return false;
    var node = el;
    while (node && node.nodeType === 1) {
      if (node.hidden) return false;
      node = node.parentElement;
    }
    return true;
  }

  function allowed(text) {
    text = squash(text);
    if (!text) return false;
    var i;
    for (i = 0; i < forbid.length; i++) if (forbid[i].test(text)) return false;
    for (i = 0; i < allow.length; i++) if (allow[i].test(text)) return true;
    return false;
  }

  function fire(el, type, init) {
    if (!el || typeof el.dispatchEvent !== "function") return false;
    var Ctor = (type === "keydown" || type === "keyup") ?
      (root.KeyboardEvent || root.Event) : root.Event;
    if (typeof Ctor !== "function") return false;
    try { el.dispatchEvent(new Ctor(type, init || { bubbles: true })); return true; }
    catch (e) { return false; }
  }
  function click(el) {
    if (!el) return { ok: false, reason: "no element to click" };
    if (typeof el.click !== "function") return { ok: false, reason: "element cannot be clicked" };
    try { el.click(); } catch (e) { return { ok: false, reason: String(e) }; }
    return { ok: true, clicked: squash(nameOf(el)).slice(0, 80) };
  }
  function safeClick(el) {
    if (!enabled(el)) return { ok: false, reason: "not available" };
    var name = nameOf(el);
    if (!allowed(name)) return { ok: false, reason: "refused: " + squash(name).slice(0, 60) };
    return click(el);
  }

  function setNativeValue(el, value) {
    if (!el) return false;
    var text = String(value == null ? "" : value);
    var proto = null;
    try { proto = el.constructor && el.constructor.prototype; } catch (e) { proto = null; }
    var descriptor = proto ? Object.getOwnPropertyDescriptor(proto, "value") : null;
    try {
      if (descriptor && descriptor.set) descriptor.set.call(el, text);
      else el.value = text;
    } catch (e) { try { el.value = text; } catch (e2) { return false; } }
    fire(el, "input");
    fire(el, "change");
    return true;
  }
  function pressEnter(el) {
    if (!el || typeof el.dispatchEvent !== "function") return false;
    var Ctor = root.KeyboardEvent;
    if (typeof Ctor !== "function") return fire(el, "keydown", { key: "Enter", bubbles: true });
    ["keydown", "keyup"].forEach(function (type) {
      var event;
      try {
        event = new Ctor(type, { key: "Enter", code: "Enter", bubbles: true, cancelable: true });
      } catch (e) { return; }
      try {
        Object.defineProperty(event, "keyCode", { get: function () { return 13; } });
        Object.defineProperty(event, "which", { get: function () { return 13; } });
      } catch (e) { /* the browser keeps its own */ }
      try { el.dispatchEvent(event); } catch (e) { /* nothing to do */ }
    });
    return true;
  }
  function blur(el) {
    if (el && typeof el.blur === "function") { try { el.blur(); } catch (e) { /* no-op */ } }
    fire(el, "blur");
  }

  function attached(el) {
    //  ``isConnected`` follows the element into whatever document holds it;
    //    ``document.contains`` says no for anything in an embedded frame.
    if (!el) return false;
    if (typeof el.isConnected === "boolean") return el.isConnected;
    try { return !!(el.ownerDocument && el.ownerDocument.contains(el)); }
    catch (e) { return false; }
  }
  function scopeEl() {
    if (state.scope && attached(state.scope)) return state.scope;
    return document;
  }
  function searchRoots(where) {
    //  Everything the search has to look inside: the document asked for,
    //  every same-origin frame embedded in it, and every open shadow root
    //  along the way. eBay's variations editor lives in an embedded frame
    //  - a search that stops at the top document sees the dialog's shell
    //    and none of its fields, and reads that as an empty dialog.
    var roots = [where || document];
    function grow(root, depth) {
      if (!root || depth > 4) return;
      var frames = [];
      try { frames = Array.prototype.slice.call(root.querySelectorAll("iframe, frame")); }
      catch (e) { return; }
      for (var i = 0; i < frames.length; i++) {
        var doc = null;
        try { doc = frames[i].contentDocument; } catch (e) { doc = null; }  // cross-origin
        if (doc && roots.indexOf(doc) === -1) { roots.push(doc); grow(doc, depth + 1); }
      }
      var nodes = [];
      try { nodes = Array.prototype.slice.call(root.querySelectorAll("*")); }
      catch (e) { nodes = []; }
      for (var j = 0; j < nodes.length; j++) {
        var shadow = nodes[j].shadowRoot;
        if (shadow && roots.indexOf(shadow) === -1) { roots.push(shadow); grow(shadow, depth + 1); }
      }
    }
    grow(roots[0], 0);
    return roots;
  }
  function all(selector, where) {
    var roots, out = [], i, j;
    try { roots = searchRoots(where); } catch (e) { return []; }
    for (i = 0; i < roots.length; i++) {
      try {
        var found = roots[i].querySelectorAll(selector);
        for (j = 0; j < found.length; j++) out.push(found[j]);
      } catch (e) { /* one unfriendly root must not lose the rest */ }
    }
    return out;
  }
  function fieldMeta(el) {
    if (!el) return "";
    var bits = [];
    if (el.getAttribute) {
      bits.push(el.getAttribute("placeholder"), el.getAttribute("aria-label"),
                el.getAttribute("name"), el.getAttribute("id"), el.getAttribute("title"));
    }
    if (el.id) {
      var safe = String(el.id).replace(/"/g, "");
      var label = null;
      try { label = document.querySelector('label[for="' + safe + '"]'); } catch (e) { label = null; }
      if (label) bits.push(label.textContent);
    }
    return squash(bits.join(" ")).slice(0, 200);
  }
  function textInputs(where) {
    return all("input, textarea", where).filter(function (el) {
      var type = squash(el.type || "").toLowerCase();
      if (["checkbox", "radio", "hidden", "file", "submit", "button"].indexOf(type) !== -1) return false;
      return enabled(el);
    });
  }

  var FIELD_PATTERNS = {
    sku: [/\bsku\b/i, /custom label/i],
    price: [/\bprice\b/i],
    quantity: [/\bqty\b/i, /\bquantity\b/i]
  };
  function fieldMatches(text, field) {
    text = squash(text);
    if (!text) return false;
    var patterns = FIELD_PATTERNS[field] || [];
    for (var i = 0; i < patterns.length; i++) if (patterns[i].test(text)) return true;
    return false;
  }
  function headers() {
    //  ``enabled`` rather than ``visible``: a column header inside a grid
    //  that is still hidden counts as not-there, and jsdom (like a browser
    //  that has not laid the table out) does not always say so through
    //  computed style alone.
    return all('th, [role="columnheader"]').filter(enabled);
  }
  function cellFor(row, field) {
    var hs = headers(), index = -1, i;
    for (i = 0; i < hs.length; i++) {
      if (fieldMatches(nameOf(hs[i]) || textOf(hs[i]), field)) { index = i; break; }
    }
    var cells = all("td, [role='cell'], [role='gridcell']", row);
    if (cells.length && index >= 0) {
      if (cells.length === hs.length) return cells[index];
      if (cells.length === hs.length + 1 && index + 1 < cells.length) return cells[index + 1];
    }
    for (i = 0; i < cells.length; i++) {
      var aria = cells[i].getAttribute && (cells[i].getAttribute("aria-label")
        || cells[i].getAttribute("data-label") || cells[i].getAttribute("title"));
      if (aria && fieldMatches(aria, field)) return cells[i];
    }
    if (cells.length && index >= 0 && index < cells.length) return cells[index];
    return null;
  }
  function rowScope(node) {
    var el = node, best = null;
    for (var i = 0; i < 7 && el; i++, el = el.parentElement) {
      if (!el.parentElement) break;
      if (el.tagName === "TR" ||
          (el.getAttribute && (el.getAttribute("role") === "row" ||
                               el.getAttribute("role") === "listitem"))) return el;
      var inputs = el.querySelectorAll ?
        el.querySelectorAll("input, textarea, button, [role='button']").length : 0;
      if (inputs >= 1 && inputs <= 14) best = el;
      if (inputs > 14) break;
    }
    return best;
  }
  function isCombinationsRow(row) {
    //  A combinations row carries cells (or several controls - price,
    //  quantity, sku, delete). The value chip in the panel is a row
    //  only to itself: its lone delete button must never make it the
    //  row the grid's fields are filled in (report-15's chips sit in
    //  the same list as the words the grid rows carry) - and neither
    //  is the values *list*, which since report-23 carries one
    //  "Remove <value> option" control per chip and nothing else to
    //  fill in.
    if (all("td, [role='cell'], [role='gridcell']", row).length) return true;
    var controls = all("input, textarea, button, [role='button']", row);
    if (controls.length < 2) return false;
    for (var c = 0; c < controls.length; c++) {
      var label = squash(controls[c].getAttribute &&
                         controls[c].getAttribute("aria-label"));
      if (!OPTION_REMOVE.test(label)) return true;
    }
    return false;
  }
  function sameValueText(text, wanted) {
    //  The value's own words, or the start of them: where the page
    //  shows a long value it cuts the name short (report-15/16 - every
    //  chip and every row label stopped at about fifty characters).
    text = squash(text);
    if (text === wanted) return true;
    var cut = text.replace(/(\u2026|\.{3})+$/, "");
    return cut.length >= 24 && wanted.length > cut.length &&
           wanted.indexOf(cut) === 0;
  }
  function rowFor(wanted) {
    wanted = squash(wanted);
    if (!wanted) return null;
    var exact = all("td, th, span, div, p, li, label, option").filter(function (el) {
      return enabled(el) && sameValueText(textOf(el), wanted);
    });
    var i, scope, loose = null;
    for (i = 0; i < exact.length; i++) {
      scope = rowScope(exact[i]);
      if (!scope) continue;
      if (isCombinationsRow(scope)) return scope;
      if (!loose) loose = scope;
    }
    var rows = all("tr, [role='row'], li").filter(function (el) {
      return (textOf(el).indexOf(wanted) !== -1 ||
              sameValueText(textOf(el), wanted)) && el.querySelector &&
        el.querySelector("input, textarea, button, [role='button']");
    });
    for (i = 0; i < rows.length; i++) {
      if (isCombinationsRow(rows[i])) return rows[i];
    }
    //  A values chip is not a row however many controls it grew: its
    //  own "Remove <value> option" button (the live list's, and the
    //  fixture's since report-23) is the one control it carries, and
    //  the row the grid's fields are filled in is never it.
    for (i = 0; i < rows.length; i++) {
      var controls = all("input, textarea, button, [role='button']", rows[i]);
      var onlyDeletes = controls.length > 0;
      for (var c = 0; c < controls.length && onlyDeletes; c++) {
        var ctrl = squash(controls[c].getAttribute &&
                          controls[c].getAttribute("aria-label"));
        if (!OPTION_REMOVE.test(ctrl)) onlyDeletes = false;
      }
      if (!onlyDeletes) return rows[i];
    }
    return loose || (exact.length ? rowScope(exact[0]) : null);
  }

  function containerOf(el) {
    var node = el;
    for (var i = 0; i < 8 && node; i++, node = node.parentElement) {
      if (!node.getAttribute) continue;
      var role = node.getAttribute("role");
      if (role === "dialog" || role === "alertdialog") return node;
      var hint = (node.id || "") + " " + (typeof node.className === "string" ? node.className : "");
      if (/modal|dialog|popover|drawer|overlay/i.test(hint)) return node;
    }
    return null;
  }
  function currentDialog() {
    var dialogs = all('[role="dialog"], [role="alertdialog"], .modal, [class*="modal"]')
      .filter(visible);
    //  A backdrop, a tip or a bare wrapper matches the selector above too.
    //  The editor is the dialog that has fields in it and says what it is
    //  for: treating anything else as the editor is how a run ends up
    //  reading the listing form while believing the dialog is open.
    for (var i = dialogs.length - 1; i >= 0; i--) {
      var dlg = dialogs[i];
      if (!textInputs(dlg).length) continue;
      //  The wording, or an embedded frame: the editor's own words live in
      //  the frame's document, which ``textContent`` here never reaches.
      if (/variation|attribute|value|option|choice|bulk|apply|add/i
          .test(squash(dlg.textContent || "")) ||
          all("iframe, frame", dlg).length) return dlg;
    }
    return null;
  }
  //  The Edit variations dialog opens *after* the click that asked for it, so
  //  the scope is looked for again whenever a step needs it - by then the
  //  dialog is there, and everything after it is searched inside that one
  //  window instead of the whole page.
  function ensureScope() {
    //  A scope is only kept while it has fields to type into: the shell of
    //  a dialog whose form has not loaded yet is not the editor, and
    //  treating it as one is how a run ends up reporting an empty dialog.
    //  The uploader frame is the exception (report-34): picMode says this
    //  world IS the page - it has a dropzone, not editor fields.
    if (cfg.picMode) {
      state.scope = document;
      return state.scope;
    }
    if (state.scope && attached(state.scope) && textInputs(state.scope).length) {
      return state.scope;
    }
    //  Told it lives in the editor's frame: this page is the editor, once
    //  its fields have rendered - and not a moment before.
    if (cfg.inFrame && textInputs(document).length) {
      state.scope = document;
      return state.scope;
    }
    state.scope = currentDialog();
    return state.scope;
  }
  function clickCandidates(match, where) {
    var pool = all("button, a, [role='button'], [role='tab'], input[type='button'], " +
                   "input[type='submit'], summary, div, span, li", where);
    var hits = pool.filter(function (el) {
      if (!enabled(el)) return false;
      var name = squash(nameOf(el));
      if (!name || name.length > 80) return false;
      if (!match(name)) return false;
      return allowed(name);
    });
    hits.sort(function (a, b) { return textOf(a).length - textOf(b).length; });
    return hits;
  }

  function findAttributeNameInput(where) {
    //  "Variation", "attribute", "name your variation" - and never a bare
    //  "custom": the listing form's own Custom label (SKU) field would take
    //  the variation's name if it were enough, and typing it there would be
    //  typing into the wrong box without a sign of it. The "Enter a unique
    //  attribute" box is excluded too: that one *creates* an attribute,
    //  which is ensureAttribute's job, not a place to rename anything.
    var inputs = textInputs(where);
    for (var i = 0; i < inputs.length; i++) {
      var meta = fieldMeta(inputs[i]);
      if (/variation|attribute|name your/i.test(meta) &&
          !/search|filter|title|sku|custom label|price|qty|quantity|description|parent-attribute|unique attribute/i.test(meta)) {
        return inputs[i];
      }
    }
    return null;
  }
  function findAddButton(where) {
    var pool = all("button, [role='button'], a, input[type='button'], input[type='submit']", where);
    var hits = pool.filter(function (el) {
      return enabled(el) && /^add\b/i.test(squash(nameOf(el))) && allowed(nameOf(el));
    });
    hits.sort(function (a, b) { return textOf(a).length - textOf(b).length; });
    return hits[0] || null;
  }
  function patternedValueInput(where) {
    //  A box that says what it wants: "Add a value", "Enter a value",
    //  "Type an option". Only the wording that names a value counts - an
    //  empty field somewhere else on the form is not the value box, and
    //  typing a card's name into it would be a mistake with no alarm.
    var inputs = textInputs(where), meta;
    for (var i = 0; i < inputs.length; i++) {
      meta = fieldMeta(inputs[i]);
      if (/(add|enter|type|new|another|choose).*(value|option|choice)|^(value|option)s?$/i.test(meta) &&
          !/search|filter|title|sku|price|qty|quantity|description/i.test(meta)) return inputs[i];
    }
    return null;
  }
  function findValueInput(where) {
    where = where || scopeEl();
    var direct = patternedValueInput(where);
    if (direct) return direct;
    var inputs = textInputs(where), i, el, meta;
    var add = findAddButton(where);
    if (add) {
      var host = add.parentElement;
      for (var up = 0; up < 3 && host; up++, host = host.parentElement) {
        var inner = textInputs(host);
        for (i = 0; i < inner.length; i++) {
          meta = fieldMeta(inner[i]);
          if (!/search|filter|title|sku|price|qty|quantity|description/i.test(meta)) return inner[i];
        }
      }
    }
    //  The last resort - any empty field with nothing in its way - only
    //  runs inside the editor this program opened. On the whole page it
    //  could be the title box.
    if (!state.scope) return null;
    for (i = 0; i < inputs.length; i++) {
      el = inputs[i];
      meta = fieldMeta(el);
      if (!el.value && !/search|filter|title|sku|price|qty|quantity|description|note|comment/i.test(meta)) {
        return el;
      }
    }
    return null;
  }
  function findValue(wanted) {
    //  The element that holds the card choice's name - a chip in the
    //  values list, or the typeahead's echo of it - so the run can say
    //  WHERE a match came from (report-23: forty "typed" answers from
    //  a hidden box, with no way to tell chips from the echo).
    wanted = squash(wanted).toLowerCase();
    if (!wanted) return null;
    var pool = all("li, span, div, option, td, th, [role='option'], [role='listitem'], button",
                   scopeEl());
    for (var i = 0; i < pool.length && i < 1500; i++) {
      var text = squash(pool[i].textContent).toLowerCase()
        .replace(/(…|\.{3})+$/, "");
      if (!text) continue;
      if (text === wanted) return pool[i];
      //  Where the page shows a value it cuts a long name at about fifty
      //  characters (report-15: every card choice that failed the exact
      //  match was longer than every one that passed, and the cut names
      //  were on the page all along). The chip that holds the start of
      //  the wanted name is the wanted name.
      if (text.length >= 24 && wanted.length > text.length &&
          wanted.indexOf(text) === 0) return pool[i];
    }
    return null;
  }
  function hasValue(wanted) { return !!findValue(wanted); }
  function valueEvidence(wanted) {
    //  What the page actually holds for this card choice: whether the
    //  value has its own delete control - "Remove <value> option", the
    //  marker only a committed value carries (the typeahead's echo has
    //  none) - whether the match sits inside the values list, and
    //  which element matched. The three fields travel in every
    //  addValue/checkValue answer so the next report can say whether
    //  "entered" meant a chip or the page's echo.
    var out = { listed: false, inList: false, via: "" };
    try {
      var el = findValue(wanted);
      if (el) {
        var tag = String(el.tagName || "?").toLowerCase();
        var id = el.id ? "#" + String(el.id).slice(0, 24) : "";
        var cls = "";
        if (el.className && typeof el.className === "string") {
          cls = "." + el.className.trim().split(/\s+/).slice(0, 2).join(".");
        }
        out.via = (tag + id + cls).slice(0, 60);
        var node = el;
        for (var up = 0; up < 7 && node; up++) {
          if (node.querySelectorAll) {
            var kids = node.querySelectorAll("button, [role='button']");
            for (var b = 0; b < kids.length; b++) {
              var kid = squash(kids[b].getAttribute &&
                               kids[b].getAttribute("aria-label"));
              if (OPTION_REMOVE.test(kid)) { out.inList = true; break; }
            }
          }
          if (out.inList) break;
          node = node.parentElement;
        }
      }
      var pool = all("button, [role='button']", scopeEl());
      var own = squash(wanted).toLowerCase();
      for (var p = 0; p < pool.length; p++) {
        var label = squash(pool[p].getAttribute &&
                           pool[p].getAttribute("aria-label"));
        var hit = OPTION_REMOVE.exec(label);
        if (hit && squash(hit[1]).toLowerCase() === own) {
          out.listed = true;
          break;
        }
      }
    } catch (error) {
      out.via = out.via ||
        ("evidence failed: " + String(error && error.message || error).slice(0, 40));
    }
    return out;
  }
  var KEEPER = /create your own|add (a |an |another |new |your )?(own )?(value|option|choice)/i;
  var BOX_ID = /custom.option|option.input|add.value|value.(box|input|field)/i;
  //  Word-bounded: the live box's own id is msku-custom-option-input, and
  //  an unbounded /sku/ would read the middle of "msku" as the bulk SKU
  //  field and skip the box this whole search is for.
  var NOT_BOX = /\b(search|filter|title|sku|price|qty|quantity|description|note|comment)\b/i;
  function valueBox() {
    //  The box a new value is typed into. First its own wording; then the
    //  box that is *named* for what it is - this editor's box carries an
    //  id like msku-custom-option-input and a label reading "Create your
    //  own - Cards", with no placeholder anywhere - then the box beside
    //  that control, and only last the old anywhere-in-the-dialog search,
    //  which on this page ends at the attributes' own Add button.
    var direct = patternedValueInput(scopeEl());
    if (direct) return direct;
    var inputs = textInputs(scopeEl()), i, meta;
    for (i = 0; i < inputs.length; i++) {
      meta = fieldMeta(inputs[i]);
      if (!NOT_BOX.test(meta) && KEEPER.test(meta)) return inputs[i];
    }
    for (i = 0; i < inputs.length; i++) {
      meta = fieldMeta(inputs[i]);
      if (!NOT_BOX.test(meta) && BOX_ID.test(meta)) return inputs[i];
    }
    var keepers = clickCandidates(function (name) { return KEEPER.test(name); }, scopeEl());
    for (var h = 0; h < keepers.length; h++) {
      var keeper = keepers[h];
      var host = keeper.parentElement;
      for (var up = 0; up < 3 && host; up++, host = host.parentElement) {
        var inner = textInputs(host), after = null, before = null;
        for (i = 0; i < inner.length; i++) {
          meta = fieldMeta(inner[i]);
          if (NOT_BOX.test(meta) || /variation|attribute|name your/i.test(meta)) {
            continue;
          }
          //  The box sits with the control that reveals it: after it in
          //  the document, or beside it - never an input that precedes
          //  the control and belongs to something else (the attribute's
          //  name field, say).
          var position = 0;
          try { position = keeper.compareDocumentPosition(inner[i]); } catch (e) { position = 0; }
          if (position & 4) { after = after || inner[i]; }
          else if (up === 0 && (position & 2)) { before = inner[i]; }
        }
        if (after || before) return after || before;
      }
    }
    //  Nothing here claims to be the box. The old anywhere-search is
    //  deliberately *not* tried as a fallback: on the live editor it
    //  ends at the bulk price bar and the grid, and typing into those
    //  is how a run fills the page with stray text. If the box is
    //  behind its control, ensureValueBox presses that control first.
    return null;
  }
  async function ensureValueBox() {
    var box = valueBox();
    if (box) return box;
    //  The box may be behind its own control: press "create your own" and
    //  look again - once, and only while there is still no box.
    var keepers = clickCandidates(function (name) { return KEEPER.test(name); }, scopeEl());
    if (keepers.length) {
      var clicked = safeClick(keepers[0]);
      if (clicked.ok) {
        await sleep(300);
        box = valueBox();
        if (box) return box;
        var active = document.activeElement;
        if (active && active.nodeType === 1 &&
            /^(input|textarea)$/i.test(active.tagName || "") && enabled(active)) {
          return active;
        }
      }
    }
    return null;
  }
  function boxDiagnosis(box) {
    //  What the run typed into and what was around it - the line that
    //  says where the next fix has to look. The field's own name first:
    //  the value it holds is what the run just typed, and reading that
    //  as the identity hides which box it was.
    if (!box) return "no value box";
    var identity = fieldMeta(box);
    if (!identity) {
      identity = squash(box.id || (box.getAttribute && box.getAttribute("name"))) ||
                 squash(box.tagName) + " field";
    }
    var held = squash(box.value);
    var near = [], host = box.parentElement, up, i;
    for (up = 0; up < 3 && host; up++, host = host.parentElement) {
      var buttons = all("button, [role='button'], input[type='button'], input[type='submit']", host);
      for (i = 0; i < buttons.length && near.length < 6; i++) {
        var name = squash(nameOf(buttons[i]));
        if (name && near.indexOf(name) === -1) near.push(name);
      }
    }
    var flags = [];
    if (box.disabled) flags.push("disabled");
    if (box.readOnly) flags.push("read-only");
    if (!visible(box)) flags.push("not visible");
    var active = document.activeElement;
    var elsewhere = "";
    if (active && active.nodeType === 1 && active !== box &&
        !/^(body|html)$/i.test(active.tagName || "")) {
      var activeName = squash(active.id || (active.getAttribute && active.getAttribute("name"))) ||
                       squash(active.tagName).toLowerCase();
      var activeHeld = squash(active.value);
      elsewhere = "; focus is on " + activeName.slice(0, 40) +
                  (activeHeld ? " (holding: " + activeHeld.slice(0, 40) + ")" : "");
    }
    return "typed into: " + String(identity).slice(0, 80) +
           (held ? " (holding: " + held.slice(0, 40) + ")" : " (the box held nothing)") +
           (flags.length ? " [" + flags.join(", ") + "]" : "") +
           elsewhere +
           (near.length ? "; buttons nearby: " + near.join(", ").slice(0, 160) : "");
  }
  function boxState(box) {
    //  What the box and the page's focus were doing when the card choice
    //  did not land - the fields the runner reads to decide whether the
    //  section's Edit has to be pressed before trying again (report-18:
    //  forty values typed into a box that held none of it, and the
    //  seller's own "only after I clicked edit" in reports 16-17).
    if (!box) return {};
    var active = document.activeElement;
    var state = {
      held: squash(box.value),
      disabled: !!box.disabled,
      readonly: !!box.readOnly,
      visible: visible(box),
      focused: active === box,
      active: "",
      active_held: ""
    };
    if (active && active.nodeType === 1 && active !== box) {
      state.active = squash(active.id || (active.getAttribute && active.getAttribute("name"))) ||
                     squash(active.tagName).toLowerCase();
      state.active_held = squash(active.value).slice(0, 60);
    }
    return state;
  }
  async function confirmNear(box) {
    //  The button that commits what is in the box. Nearest first: the
    //  control *after* the box in the same row - on the live editor that
    //    is the value row's own Add - then anything before it (the
    //  "create your own" control), and only then the same in a wider
    //    container. An Add that precedes the box belongs to the
    //  attributes above it and opens a dialog of its own, so following
    //    position is part of the rule, not a detail.
    var meta = fieldMeta(box);
    var isBox = KEEPER.test(meta) || BOX_ID.test(meta);
    var host = box.parentElement, up;
    for (up = 0; up < 3 && host; up++, host = host.parentElement) {
      var follow = null, precede = null;
      var buttons = all("button, [role='button'], input[type='button'], input[type='submit']", host);
      for (var i = 0; i < buttons.length; i++) {
        var el = buttons[i];
        if (!enabled(el)) continue;
        var words = squash(nameOf(el));
        if (!words || !allowed(words)) continue;
        var ok = /^(save|done|confirm|ok)\b/i.test(words) ||
                 (isBox && /^create\b/i.test(words)) ||
                 (/^add\b/i.test(words) &&
                  !/combination|row|attribute|photo|listing/i.test(words));
        if (!ok) continue;
        var position = 0;
        try { position = box.compareDocumentPosition(el); } catch (e) { position = 0; }
        if (position & 4) { follow = follow || el; }
        else if (position & 2) { precede = el; }
      }
      var pick = follow || precede;
      if (pick) {
        var clicked = safeClick(pick);
        if (clicked.ok) return clicked.clicked;
      }
    }
    return "";
  }
  function gridPresent(sample) {
    var hs = headers(), price = false, quantity = false;
    for (var i = 0; i < hs.length; i++) {
      if (fieldMatches(textOf(hs[i]), "price")) price = true;
      if (fieldMatches(textOf(hs[i]), "quantity")) quantity = true;
    }
    if (!(price && quantity)) return false;
    if (!sample) return true;
    var row = rowFor(sample);
    //  The row has to be a combinations row - never the value chip that
    //  carries the same words (report-15: the grid still held the
    //  template's rows while the new values had chips only).
    return !!row && isCombinationsRow(row);
  }
  async function waitFor(make, ms) {
    var until = Date.now() + ms;
    for (;;) {
      var value = make();
      if (value) return value;
      if (Date.now() > until) return null;
      await sleep(80);
    }
  }

  function openVariations() {
    var hits = clickCandidates(function (name) { return /variation/i.test(name); });
    if (!hits.length) return { ok: false, reason: "no variations control is visible yet" };
    var result = safeClick(hits[0]);
    if (!result.ok) return result;
    state.scope = containerOf(hits[0]) || state.scope;
    return { ok: true, clicked: result.clicked, scope: !!state.scope };
  }
  function inVariations() {
    //  Two tells, both strict: a dialog has opened, or the value box with
    //  its own wording is on the page. The variation *name* field is not
    //  one of them - searched across the whole page it matches fields that
    //  have nothing to do with variations, and the run would start typing
    //  into them.
    if (ensureScope()) return true;
    var box = patternedValueInput(document);
    if (box) {
      //  The box's own container is the dialog, when the dialog itself was
      //  not recognised by its wording: the scope has to be right for every
      //  step after this, or they search the listing form instead of the
      //  editor the box belongs to.
      state.scope = containerOf(box) || state.scope;
      return true;
    }
    return false;
  }
  function setAttributeName(name) {
    name = squash(name);
    var scope = ensureScope() || scopeEl(), i, o;
    var selects = all("select", scope).filter(enabled);
    for (i = 0; i < selects.length; i++) {
      var options = Array.prototype.slice.call(selects[i].options || []);
      for (o = 0; o < options.length; o++) {
        if (squash(options[o].text).toLowerCase() === name.toLowerCase()) {
          setNativeValue(selects[i], options[o].value);
          fire(selects[i], "change");
          return { ok: true, strategy: "picked from the list" };
        }
      }
    }
    var input = findAttributeNameInput(scope);
    if (input) {
      setNativeValue(input, name);
      blur(input);
      return { ok: true, strategy: "typed into the name field" };
    }
    var custom = clickCandidates(function (n) { return /custom|your own|create/i.test(n); }, scope);
    if (custom.length) {
      var clicked = safeClick(custom[0]);
      if (clicked.ok) {
        var again = findAttributeNameInput(scopeEl());
        if (again) {
          setNativeValue(again, name);
          blur(again);
          return { ok: true, strategy: "custom variation" };
        }
      }
    }
    //  An attribute the template already has is named already: there is no
    //  field to type a name into, and the values already listed under it
    //  are the tell that this editor is usable as it stands. Only inside a
    //  dialog - on the whole page this would be the wrong conclusion.
    if (state.scope) {
      var listed = all("li, tbody tr, [role='option'], [role='listitem']",
                       scopeEl());
      if (listed.length && findValueInput()) {
        return { ok: true, strategy: "the attribute already in the template",
                 existing: true };
      }
    }
    return { ok: false, reason: "no variation name field found (" +
             (state.scope ? "in the dialog" : "on the page") + "; " +
             textInputs(scope).length + " text fields visible)" };
  }

  function attributeChips() {
    //  Every attribute the editor holds, read off the remove control each
    //  one carries: aria "Remove Cards attribute" -> "Cards".
    var names = [];
    var pool = all("button, [role='button']", scopeEl());
    for (var i = 0; i < pool.length; i++) {
      var label = squash(pool[i].getAttribute && pool[i].getAttribute("aria-label"));
      var match = /^Remove (.+) attribute$/i.exec(label);
      if (match && names.indexOf(match[1]) === -1) names.push(match[1]);
    }
    return names;
  }
  function newAttributeInput() {
    //  The box that says "Enter a unique attribute ..." - named on the
    //  live page msku-custom-parent-attribute-input.
    var inputs = textInputs(scopeEl());
    for (var i = 0; i < inputs.length; i++) {
      var meta = fieldMeta(inputs[i]);
      if (/parent-attribute-input|enter a unique attribute/i.test(meta)) return inputs[i];
    }
    return null;
  }
  //  How long the create waits for eBay to answer: Enter's own beat, then
  //  the poll after each Save press. A save that lands slowly is still a
  //  save - one 700ms check called a success a failure (run 11:13).
  var saveTiming = { enterWaitMs: 400, pollMs: 400, tries: 10, attempts: 2 };
  var SAVE_SEARCH_DEPTH = 10;
  function saveCandidate(input, el, notes) {
    //  One button, tested: after the field, save-worded, allowed, live.
    //  A button that fails a test is recorded, not dropped - the failure
    //  line has to say whether there was no Save at all, or a Save that
    //  could not be pressed.
    var follow = 0;
    try { follow = input.compareDocumentPosition(el); } catch (e) { follow = 0; }
    if (!(follow & 4)) return null;
    var words = squash(nameOf(el));
    if (!/^save\b/i.test(words)) return null;
    if (!allowed(words)) {
      if (notes.indexOf("refused: " + words) === -1) notes.push("refused: " + words);
      return null;
    }
    if (!enabled(el)) {
      if (notes.indexOf("'" + words + "' not available") === -1) {
        notes.push("'" + words + "' not available");
      }
      return null;
    }
    return { el: el, words: words };
  }
  function findSaveFor(input) {
    //  The Save that belongs to this field. First its own row and the
    //  containers above it - nearest wins - up to ten levels, because the
    //  live page nests the field deeper than three (run 12:34 found
    //  nothing at three, with the Save plainly there in the snapshot).
    //  If the footer's buttons sit outside the field's branch entirely,
    //  the first save-worded button after it anywhere in the editor is
    //  the one - DOM order puts the field's own Save first.
    var notes = [];
    var host = input.parentElement, up;
    for (up = 0; up < SAVE_SEARCH_DEPTH && host; up++, host = host.parentElement) {
      var buttons = all("button, [role='button']", host);
      for (var i = 0; i < buttons.length; i++) {
        var hit = saveCandidate(input, buttons[i], notes);
        if (hit) return hit;
      }
    }
    var pool = all("button, [role='button']", scopeEl());
    for (var j = 0; j < pool.length; j++) {
      var scoped = saveCandidate(input, pool[j], notes);
      if (scoped) return scoped;
    }
    if (!notes.length) notes.push("no save found (looked in " + up + " containers)");
    return { el: null, notes: notes };
  }
  function findAttributeAdds() {
    //  The attributes' own Add control - the one whose aria-label is
    //  exactly "Add", not the value row's Add. This is the editor's own
    //  way to create an attribute: it opens the box the name goes into.
    return all("button, [role='button']", scopeEl()).filter(function (el) {
      if (!enabled(el)) return false;
      var aria = squash(el.getAttribute && el.getAttribute("aria-label"));
      return /^add$/i.test(aria) && allowed(aria);
    });
  }
  function popupAttributeInput(base) {
    //  The box inside the popup the Add opens: an attribute-named input
    //  in a dialog that is not the one the base field lives in. Overlays
    //  append last, so the newest dialog is asked first.
    var dialogs = all("[role='dialog'], [aria-modal='true']", scopeEl());
    for (var i = dialogs.length - 1; i >= 0; i--) {
      if (!enabled(dialogs[i])) continue;
      var inputs = textInputs(dialogs[i]);
      for (var j = 0; j < inputs.length; j++) {
        var meta = fieldMeta(inputs[j]);
        if (!/parent-attribute-input|enter a unique attribute/i.test(meta)) continue;
        if (inputs[j] !== base) return inputs[j];
      }
    }
    return null;
  }
  async function pressSaveFor(input, name, saveNotes) {
    //  Let go of the box first - some forms only take the value on blur -
    //  then press Save and watch the chips for as long as the round-trip
    //  can take, twice over. The box is re-read before every press: the
    //  page can clear it behind us (a re-render, a submit that consumed
    //  it), and a Save on an empty box does nothing at all. Every step is
    //  kept for the failure line: a create that fails without saying what
    //  the box held and what the dialog answered cannot be fixed from
    //  the log.
    blur(input);
    for (var attempt = 0;
         attempt < saveTiming.attempts; attempt++) {
      if (squash(input.value) !== name) {
        setNativeValue(input, name);
        try { input.focus(); } catch (e) { /* the browser keeps its own */ }
        saveNotes.push((attempt ? "again " : "") + "retyped the box before pressing");
      }
      var held = squash(input.value);
      var pick = findSaveFor(input);
      if (!pick.el) {
        for (var n = 0; n < pick.notes.length; n++) {
          if (saveNotes.indexOf(pick.notes[n]) === -1) saveNotes.push(pick.notes[n]);
        }
        break;
      }
      var clicked = safeClick(pick.el);
      saveNotes.push((attempt ? "again " : "") + (clicked.ok
        ? "clicked '" + squash(nameOf(pick.el)).slice(0, 40) + "' ok (box held '" +
          held.slice(0, 24) + "')"
        : "click refused: " + squash(clicked.reason || "")));
      if (!clicked.ok) break;
      var waited = 0;
      for (var poll = 0;
           poll < saveTiming.tries && attributeChips().indexOf(name) === -1;
           poll++) {
        await sleep(saveTiming.pollMs);
        waited += saveTiming.pollMs;
      }
      saveNotes.push("waited " + waited + "ms (box now '" +
                     squash(input.value).slice(0, 24) + "')");
      if (attributeChips().indexOf(name) !== -1) return;
    }
  }
  function findAttributeEdit() {
    //  The section's own Edit control - the button with the id the page
    //  gives it (msku-edit-variation-button), else the button whose
    //    words are exactly "Edit" beside the heading the attributes are
    //    listed under. Never a generic Edit anywhere else: the grid's
    //    rows carry their own, and pressing one of those does nothing
    //    for the attributes.
    var pool = all("button, [role='button'], a, input[type='button'], input[type='submit']",
                   scopeEl());
    for (var i = 0; i < pool.length; i++) {
      if (!enabled(pool[i])) continue;
      if ((pool[i].id || "") === "msku-edit-variation-button") return pool[i];
    }
    var marks = all("strong, b, h1, h2, h3, h4, legend, label, span, div", scopeEl());
    for (var m = 0; m < marks.length && m < 600; m++) {
      var text = squash(textOf(marks[m]));
      if (!/^attributes and options you['’]?ve selected$/i.test(text)) continue;
      var host = marks[m].parentElement;
      if (!host) continue;
      var btns = all("button, [role='button'], a", host);
      for (var b = 0; b < btns.length; b++) {
        if (enabled(btns[b]) && /^edit$/i.test(squash(nameOf(btns[b])))) return btns[b];
      }
    }
    return null;
  }
  async function pressAttributeEdit() {
    //  The section's own Edit, pressed on its own: the attributes sit
    //  in view mode until it is pressed (the seller's "I have to click
    //  the edit button to start to create the new attributes"), and a
    //  value box inside a section that is only being displayed takes
    //  none of the typing while looking perfectly healthy (report-18:
    //  forty card choices, zero landed). One press, then the run looks
    //  at the box again.
    if (!ensureScope()) return { ok: false, reason: "the editor was not identified" };
    var edit = findAttributeEdit();
    if (!edit) return { ok: false, reason: "no section Edit on the page" };
    var result = safeClick(edit);
    if (!result.ok) return result;
    await sleep(400);
    return { ok: true, clicked: result.clicked };
  }
  async function ensureAttribute(name) {
    //  The card choices go into their own attribute, not the one the
    //  template arrived with: create it here (or use it, on a listing
    //  that already has it) and say which other attributes were present.
    //  The editor's own way comes first - its Add opens the box, the name
    //  is typed into that box, Save commits it - the flow the seller uses
    //  by hand. An inline row, when there is no Add, types with Enter.
    name = squash(name);
    if (!name) return { ok: false, reason: "empty attribute name" };
    ensureScope();
    var before = attributeChips();
    if (before.indexOf(name) !== -1) {
      return { ok: true, existing: true, strategy: "already an attribute",
               others: before.filter(function (other) { return other !== name; }) };
    }
    var addNotes = [];
    var adds = findAttributeAdds();
    if (!adds.length && !newAttributeInput()) {
      //  The attributes sit behind the section's own Edit button - the
      //  seller presses it before creating anything ("I have to click
      //  the edit button to start to create the new attributes"), and
      //  the run presses it too when nothing else is on the page to
      //  create an attribute with.
      var editResult = await pressAttributeEdit();
      if (editResult.ok) adds = findAttributeAdds();
    }
    if (adds.length) {
      var pressed = safeClick(adds[0]);
      addNotes.push(pressed.ok ? "clicked 'Add'"
                               : "refused: " + squash(pressed.reason || ""));
      await sleep(saveTiming.enterWaitMs);
    }
    var base = newAttributeInput();
    var input = popupAttributeInput(base) || base;
    if (!input) {
      return { ok: false, reason: "no field to create an attribute in (attributes so far: " +
               (before.join(", ") || "none") +
               (addNotes.length ? "; add: " + addNotes.join(", ") : "") + ")" };
    }
    setNativeValue(input, name);
    try { input.focus(); } catch (e) { /* the browser keeps its own */ }
    if (!adds.length) {
      pressEnter(input);
      await sleep(saveTiming.enterWaitMs);
    }
    var saveNotes = [];
    if (attributeChips().indexOf(name) === -1) {
      await pressSaveFor(input, name, saveNotes);
    }
    var after = attributeChips();
    if (after.indexOf(name) === -1) {
      var parts = ["typed into: " +
                   (fieldMeta(input) || squash(input.tagName)).slice(0, 80)];
      if (addNotes.length) parts.push("add: " + addNotes.join(", "));
      parts.push("save: " + (saveNotes.join(", ") || "not tried"));
      var connected = false;
      try { connected = !!input.isConnected; } catch (e) { connected = false; }
      var host = null;
      try {
        host = input.closest &&
               input.closest("[role='dialog'], [aria-modal='true']");
      } catch (e) { host = null; }
      parts.push("box: '" + squash(input.value).slice(0, 24) + "' " +
                 (connected ? "connected" : "gone") +
                 (host ? ", in the dialog" : ""));
      var said = "";
      try {
        if (host && visible(host)) said = squash(textOf(host)).slice(0, 400);
      } catch (e) { said = ""; }
      if (said) parts.push("dialog says: \"" + said + "\"");
      parts.push("attributes now: " + (after.join(", ") || "none"));
      return { ok: false,
               reason: "the attribute did not appear (" + parts.join("; ") + ")" };
    }
    return { ok: true, strategy: "created the attribute",
             others: before.filter(function (other) { return other !== name; }) };
  }
  async function removeAttribute(name) {
    //  The one directed destructive click, and it is exact: a control
    //  whose own words are "Remove <name> attribute", where <name> is the
    //  old attribute spelled out by the caller - nothing else is ever
    //  pressed here, whatever else the page offers. The click is only
    //  half the job: the attribute has to actually be gone before the
    //  grid is opened, or every new card multiplies with every old one.
    name = squash(name);
    if (!name) return { ok: false, reason: "empty attribute name" };
    ensureScope();
    var escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    var want = new RegExp("^Remove " + escaped + " attribute$", "i");
    var pool = all("button, [role='button']", scopeEl()), target = null;
    for (var i = 0; i < pool.length; i++) {
      var label = squash(pool[i].getAttribute && pool[i].getAttribute("aria-label"));
      if (want.test(label)) { target = pool[i]; break; }
    }
    if (!target) return { ok: true, skipped: true, reason: "not there" };
    if (!enabled(target)) return { ok: false, reason: "the remove control is not pressable" };
    try { target.click(); } catch (e) { return { ok: false, reason: squash(e) }; }
    await sleep(600);
    var left = attributeChips();
    if (left.indexOf(name) !== -1) {
      return { ok: false, reason: "the attribute is still listed after the click" +
               (left.length ? " (attributes now: " + left.join(", ") + ")" : "") +
               " - a confirmation may be in the way" };
    }
    return { ok: true, clicked: "Remove " + name + " attribute" };
  }
  var OPTION_REMOVE = /^Remove (.+) option$/i;
  function escapeName(name) {
    return name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  }
  function optionRemovesIn(root) {
    var pool = all("button, [role='button']", root), out = [];
    for (var i = 0; i < pool.length; i++) {
      var label = squash(pool[i].getAttribute && pool[i].getAttribute("aria-label"));
      if (OPTION_REMOVE.test(label) && enabled(pool[i])) out.push(pool[i]);
    }
    return out;
  }
  function dormantIn(root) {
    //  A "Remove ... option" control that exists but cannot be
    //  pressed yet: the attribute's own controls, behind whatever
    //  state hides them.
    var pool = all("button, [role='button']", root);
    for (var i = 0; i < pool.length; i++) {
      var label = squash(pool[i].getAttribute && pool[i].getAttribute("aria-label"));
      if (OPTION_REMOVE.test(label) && !enabled(pool[i])) return true;
    }
    return false;
  }
  function optionRemoveButtons(name) {
    //  Every visible control that deletes one value of THIS attribute,
    //  found through the controls that name the attribute - the row
    //  "Create your own - Cards" or the header's own "Remove Cards
    //  attribute" - and collected only from the container that holds
    //  them. Never a sweep of every "Remove ... option" on the page:
    //  that would take other attributes' values with it, so with no
    //  scoped container the answer is a refusal saying what was seen,
    //  never a broader click.
    var pool = all("button, [role='button']", scopeEl());
    var escaped = escapeName(name);
    var named = new RegExp("^create your own\\s*-\\s*" + escaped + "$", "i");
    var wanted = new RegExp("^Remove " + escaped + " attribute$", "i");
    var roots = [], keeper = false, header = false, total = 0;
    for (var i = 0; i < pool.length; i++) {
      var label = squash(pool[i].getAttribute && pool[i].getAttribute("aria-label"));
      if (OPTION_REMOVE.test(label)) {
        if (enabled(pool[i])) total++;
        continue;
      }
      if (named.test(label)) { keeper = true; roots.push(pool[i]); }
      else if (wanted.test(label)) { header = true; roots.push(pool[i]); }
    }
    for (var r = 0; r < roots.length; r++) {
      var host = roots[r].parentElement, up;
      for (up = 0; up < 8 && host; up++, host = host.parentElement) {
        var found = optionRemovesIn(host);
        if (found.length) {
          return { buttons: found, host: host, total: total,
                   keeper: keeper, header: header };
        }
        //  The controls are in this host but not pressable - behind a
        //  dialog or hidden state. Climbing higher would leave this
        //  attribute's own panel for a shared ancestor holding every
        //  attribute's values (the sweep the fixture proved with a
        //  stray): stop here, and the door sequence opens the panel
        //  before this search runs again.
        if (dormantIn(host)) break;
      }
    }
    //  Last: an open dialog's own contents - the panel that revealed
    //  the controls (run 15:41's refusal is what sent this search
    //  here). The scope's own shell is never that panel: it holds the
    //  whole editor, and treating it as the container would sweep
    //  every attribute's values (the fixture proved it with a stray).
    var dlgs = openDialogs();
    for (var d = 0; d < dlgs.length; d++) {
      if (dlgs[d] === scopeEl()) continue;
      var inDialog = optionRemovesIn(dlgs[d]);
      if (inDialog.length) {
        return { buttons: inDialog, host: dlgs[d], total: total,
                 keeper: keeper, header: header };
      }
    }
    return { buttons: [], host: null, total: total, keeper: keeper, header: header };
  }
  function openDialogs() {
    var dlgs = all("[role='dialog'], [aria-modal='true']", scopeEl()), out = [];
    for (var i = 0; i < dlgs.length; i++) if (visible(dlgs[i])) out.push(dlgs[i]);
    return out;
  }
  function freshDialogs(before) {
    //  A dialog that was not on the page until our click - the page's
    //  own yes/no about losing the value's rows, never one that was
    //  already open for some other reason.
    var now = openDialogs(), out = [];
    for (var i = 0; i < now.length; i++) {
      if (before.indexOf(now[i]) === -1) out.push(now[i]);
    }
    return out;
  }
  function affirmativeIn(dlg) {
    var want = /^(yes|confirm|continue|ok|remove|delete|apply|save)$/i;
    var pool = all("button, [role='button']", dlg);
    for (var i = 0; i < pool.length; i++) {
      if (!enabled(pool[i])) continue;
      var words = squash(nameOf(pool[i]));
      if (want.test(words)) return pool[i];
    }
    return null;
  }
  async function clearOptions(name, opts) {
    //  The template's own values, deleted before the new cards go in:
    //  the directed destructive clicks of this run - one per value,
    //  each on a control whose words are exactly "Remove <value> option"
    //  inside the named attribute's own container, pressed raw (the way
    //  removeAttribute presses its own) because the click rule refuses
    //  "Remove" by wording - the exact match is the authorization. A
    //  yes/no the page raises about losing the value's rows is answered
    //  only when it appeared from this click, and only with its own
    //  affirmative control. Every step is kept for the failure line.
    //
    //  Two shapes, both keeping the attribute from ever reaching zero
    //  while a save can happen (report-22: a save with no values in it
    //  is what left the draft a listing eBay now refuses variations on -
    //  "the original listing did not include them. To use variations,
    //  create a new listing."): ``keep`` leaves that many of the listed
    //  values standing for the run to delete once the new cards are in,
    //  and ``only`` deletes exactly the values named - nothing else is
    //  ever touched.
    name = squash(name);
    if (!name) return { ok: false, reason: "empty attribute name" };
    opts = opts || {};
    ensureScope();
    var notes = [];
    var openedDoor = false;
    var probe = optionRemoveButtons(name);
    //  The seller's own first step comes before any door: the
    //  section's Edit opens the values in place (report-16's flow:
    //  Edit → editor → the x's on each card button). The door below
    //  - pressing "+ Add", then typing the attribute's OWN name into
    //  "Add your own attribute" and saving it - was found when Edit
    //  was not yet part of the run (runs 13:33/14:02), and typing an
    //  existing name into a create-box is exactly the kind of press
    //  that can leave the listing's attribute half-attached
    //  (report-24: forty values listed, zero rows).
    if (!probe.buttons.length) {
      var edited = await pressAttributeEdit();
      if (edited.ok) {
        notes.push("pressed the section's Edit");
        for (var e1 = 0; e1 < 8 && !probe.buttons.length; e1++) {
          await sleep(250);
          probe = optionRemoveButtons(name);
        }
        if (probe.buttons.length) {
          notes.push(probe.buttons.length +
                     " delete controls appeared after Edit");
        }
      } else {
        notes.push("no section Edit to press (" +
                   squash(edited.reason || "") + ")");
      }
    }
    //  The controls can be behind the panel's own opener. The run
    //  presses "+ Add" - the words that showed all 44 of them on the
    //  live page (runs 13:33 and 14:02) - and looks again; the user
    //  confirmed these are the x's on each card button.
    if (!probe.buttons.length) {
      var adds = findAttributeAdds();
      if (adds.length) {
        var pressed = safeClick(adds[0]);
        if (pressed.ok) {
          openedDoor = true;
          notes.push("pressed 'Add'");
        } else {
          notes.push("pressing 'Add' refused: " + squash(pressed.reason || ""));
        }
      } else {
        notes.push("no 'Add' control to open the panel with");
      }
      for (var d1 = 0; d1 < 8 && !probe.buttons.length; d1++) {
        await sleep(250);
        probe = optionRemoveButtons(name);
      }
      if (probe.buttons.length) {
        notes.push(probe.buttons.length + " delete controls appeared after 'Add'");
      }
    }
    //  Still hidden: the sequence the live page answered to next - the
    //  name typed into the box and Save pressed (the same presses runs
    //  13:33/14:02 made). The name is this attribute's own, so on a
    //  listing that already has it the press cannot create anything.
    if (!probe.buttons.length) {
      var base = newAttributeInput();
      var input = popupAttributeInput(base) || base;
      if (input) {
        setNativeValue(input, name);
        try { input.focus(); } catch (e) { /* the browser keeps its own */ }
        notes.push("typed '" + name.slice(0, 24) + "' into " +
                   (fieldMeta(input) || "the name box").slice(0, 40));
        var pick = findSaveFor(input);
        if (pick.el) {
          var saved = safeClick(pick.el);
          if (saved.ok) {
            notes.push("pressed 'Save'");
            //  This Save is a commit the page can refuse (report-23:
            //    the toast is gone before any later step looks) - catch
            //  the sentence while it is on the page.
            var doorSaid = await pageRefusal();
            if (doorSaid) notes.push("the page said: " + doorSaid);
          } else {
            notes.push("pressing 'Save' refused: " + squash(saved.reason || ""));
          }
        } else {
          notes.push("no Save for the name box" +
                     (pick.notes.length ? " (" + pick.notes.join(", ") + ")" : ""));
        }
      } else {
        notes.push("no box to type the name into");
      }
      for (var d2 = 0; d2 < 8 && !probe.buttons.length; d2++) {
        await sleep(250);
        probe = optionRemoveButtons(name);
      }
      if (probe.buttons.length) {
        notes.push(probe.buttons.length + " delete controls appeared after Save");
      }
    }
    if (!probe.buttons.length) {
      return { ok: false, notes: notes,
               reason: "no delete controls for the values of '" + name +
              "' (" + (probe.keeper ? "the 'Create your own - " + name +
                        "' row is there"
                      : "no 'Create your own - " + name + "' row") +
              "; " + (probe.header ? "its header is there"
                                  : "no 'Remove " + name + " attribute' header") +
              "; " + probe.total + " visible 'Remove ... option' buttons on the page" +
              (notes.length ? "; " + notes.join("; ") : "") +
              "; attributes now: " + (attributeChips().join(", ") || "none") + ")" };
    }
    //  The container found here is the attribute's own panel, and it is
    //  kept: re-climbing from the keeper on every round would walk past
    //  this panel the moment it empties and land on a shared ancestor
    //  holding other attributes' values (the run that proved it). A
    //  panel the page re-rendered away is the one case that re-derives.
    var panel = probe.host;
    var seen = probe.buttons.map(function (el) {
      var hit = OPTION_REMOVE.exec(squash(el.getAttribute("aria-label")));
      return hit ? hit[1] : "";
    }).filter(Boolean);
    var targets = seen;
    if (opts.only && opts.only.length) {
      var asked = opts.only.map(squash).filter(Boolean);
      var missing = asked.filter(function (value) {
        return seen.indexOf(value) === -1;
      });
      if (missing.length) {
        return { ok: false, removed: 0, values: [], notes: notes,
                 reason: "'" + missing[0].slice(0, 40) + "' is not among the " +
                         "values listed for '" + name + "' (" + seen.length +
                         " listed" + (seen.length ? ": " + seen.slice(0, 3).join(", ") :
                                     "; none at all") + ")" };
      }
      targets = seen.filter(function (value) {
        return asked.indexOf(value) !== -1;
      });
    }
    var keep = Math.max(0, parseInt(opts.keep, 10) || 0);
    var quota = Math.max(targets.length - keep, 0);
    var removed = [];
    while (removed.length < quota && removed.length < 150) {
      var buttons;
      if (panel && panel.isConnected) {
        buttons = optionRemovesIn(panel);
      } else {
        var derived = optionRemoveButtons(name);
        panel = derived.host;
        buttons = derived.buttons;
      }
      if (!buttons.length) break;
      //  The next value this call was asked to delete - never a new
      //  card's control that happens to be first in the list (only/
      //  keep narrow the target set; the default is every value here).
      var target = null, label = "", value = "";
      for (var b = 0; b < buttons.length; b++) {
        var tryLabel = squash(buttons[b].getAttribute("aria-label"));
        var tryHit = OPTION_REMOVE.exec(tryLabel);
        var tryValue = tryHit ? tryHit[1] : tryLabel;
        if (targets.indexOf(tryValue) !== -1 &&
            removed.indexOf(tryValue) === -1) {
          target = buttons[b];
          label = tryLabel;
          value = tryValue;
          break;
        }
      }
      if (!target) break;
      if (!enabled(target)) {
        return { ok: false, removed: removed.length, values: removed.slice(0, 8),
                 notes: notes,
                 reason: "the delete control for '" + value.slice(0, 40) +
                         "' is not pressable (" + removed.length +
                         " deleted so far)" };
      }
      var before = openDialogs();
      try {
        target.click();
      } catch (e) {
        return { ok: false, removed: removed.length, values: removed.slice(0, 8),
                 notes: notes,
                 reason: "pressing the delete control for '" + value.slice(0, 40) +
                         "' failed: " + squash(e) };
      }
      //  The value can go by itself, or behind the page's own yes/no -
      //  either way its control has to be gone before the next one is
      //  touched, so the wait reads the list rather than trusting the
      //  click.
      var gone = false, said = "";
      for (var poll = 0; poll < 10 && !gone; poll++) {
        await sleep(250);
        var check = (panel && panel.isConnected)
          ? optionRemovesIn(panel)
          : all("button, [role='button']", scopeEl());
        gone = true;
        for (var c = 0; c < check.length; c++) {
          var seenLabel = squash(check[c].getAttribute && check[c].getAttribute("aria-label"));
          if (seenLabel === label && enabled(check[c])) {
            gone = false;
            break;
          }
        }
        if (gone) break;
        if (!said) {
          var fresh = freshDialogs(before);
          if (fresh.length) {
            said = squash(textOf(fresh[0])).slice(0, 400);
            var yes = affirmativeIn(fresh[0]);
            if (yes) {
              try { yes.click(); } catch (e) { /* the line below says it all */ }
              notes.push("answered the page's '" + squash(nameOf(yes)) +
                         "' about '" + value.slice(0, 24) + "'");
            }
          }
        }
      }
      if (!gone) {
        if (!said) {
          var any = openDialogs();
          if (any.length) said = squash(textOf(any[0])).slice(0, 400);
        }
        return { ok: false, removed: removed.length, values: removed.slice(0, 8),
                 notes: notes,
                 reason: "'" + value.slice(0, 40) + "' is still listed after its " +
                         "delete control was pressed" +
                         (said ? " (the page said: \"" + said + "\")"
                               : " (the page gave no answer)") +
                         " - " + removed.length + " deleted so far" };
      }
      removed.push(value);
    }
    //  The panel this run opened stays open: its Cancel never closed it
    //  on the live page (report-21: four presses, "stayed open") and,
    //  worse, Cancel hides the value editor the new card choices are
    //  typed into (report-21/22: every box read [not visible]). The new
    //  values go into this open editor, and toGrid's Save commits them -
    //  the seller's own flow ends in save, never cancel.
    if (openedDoor) {
      notes.push("left the value editor open for the new values");
    }
    //  Every value this call was asked to delete must have lost its
    //  control - checked page-wide by the exact words, so a control the
    //  page moved out of the panel cannot pass as deleted, and another
    //  attribute's values are never in the arithmetic.
    var pool = all("button, [role='button']", scopeEl());
    var left = [];
    for (var s = 0; s < targets.length; s++) {
      var wantedLabel = "Remove " + targets[s] + " option";
      for (var p = 0; p < pool.length; p++) {
        if (enabled(pool[p]) &&
            squash(pool[p].getAttribute && pool[p].getAttribute("aria-label")) === wantedLabel) {
          left.push(targets[s]);
          break;
        }
      }
    }
    if (keep) {
      //  The values left standing are the ones the run comes back for
      //  once the new cards are in - the attribute is never without
      //  values while a save can happen (report-22: a save with no
      //  values is what eBay refuses variations on afterwards).
      if (left.length > keep) {
        return { ok: false, removed: removed.length, values: removed.slice(0, 8),
                 notes: notes,
                 reason: "'" + left.slice(0, 3).join("', '") + "' still " +
                         (left.length > 1 ? "have" : "has") + " a delete control after " +
                         removed.length + " were deleted - " + keep +
                         " was to be left standing" };
      }
      return { ok: true, removed: removed.length, values: removed.slice(0, 8),
               kept: left, notes: notes };
    }
    if (left.length) {
      return { ok: false, removed: removed.length, values: removed.slice(0, 8),
               notes: notes,
               reason: "'" + left.slice(0, 3).join("', '") + "' still " +
                       (left.length > 1 ? "have" : "has") + " a delete control after " +
                       removed.length + " were deleted - the list did not end" };
    }
    return { ok: true, removed: removed.length, values: removed.slice(0, 8),
             kept: [], notes: notes };
  }
  async function addValue(value) {
    value = squash(value);
    if (!value) return { ok: false, reason: "empty card choice" };
    ensureScope();
    if (hasValue(value)) {
      //  …unless it is only the typeahead's echo of an earlier try:
      //  empty the box - which closes the suggestion - and believe the
      //  skip only if the name stays AND carries its delete control,
      //  the marker only a committed value has (report-23).
      var held = valueBox();
      if (held) {
        if (squash(held.value)) setNativeValue(held, "");
        blur(held);
        await sleep(100);
      }
      if (hasValue(value)) {
        var first = valueEvidence(value);
        if (first.listed) {
          return { ok: true, skipped: true, listed: true, via: first.via };
        }
      }
    }
    var box = await ensureValueBox();
    if (!box) return { ok: false, reason: "no value box in the variations editor" };
    setNativeValue(box, value);
    pressEnter(box);
    //  The page's typeahead echoes the card's name as a suggestion the
    //  moment it is typed - words on the page committed nowhere, and
    //  what fooled every check through report-22 ("forty entered" that
    //  no save ever contained). An empty box closes the suggestion;
    //  chips stay. Only a name that survives that counts, and what the
    //  box alone could not commit is pressed with the Add beside it -
    //  the live editor's own rule: Enter does not commit here, the Add
    //  does. The box is NOT emptied after that press: a commit the
    //  button starts reads the box a beat later, and wiping it here
    //  took the text out from under that read (report-23). Whatever a
    //  match turns out to be is named by listed/via instead.
    await sleep(150);
    if (squash(box.value)) setNativeValue(box, "");
    blur(box);
    var took = await waitFor(function () {
      return hasValue(value) ? true : null;
    }, 700);
    if (took) {
      var ev = valueEvidence(value);
      return { ok: true, strategy: "typed",
               listed: ev.listed, inList: ev.inList, via: ev.via };
    }
    setNativeValue(box, value);
    var confirm = await confirmNear(box);
    if (confirm) {
      blur(box);
      took = await waitFor(function () { return hasValue(value) ? true : null; }, 1500);
      if (took) {
        var ev2 = valueEvidence(value);
        return { ok: true, strategy: "button " + confirm,
                 listed: ev2.listed, inList: ev2.inList, via: ev2.via };
      }
    }
    blur(box);
    var failed = { ok: false, retry: true,
                   reason: "the editor did not accept the card choice (" +
                           boxDiagnosis(box) + ")",
                   box: boxState(box) };
    failed.listed = valueEvidence(value).listed;
    return failed;
  }
  async function prepareValue(value) {
    //  Focus the box and select whatever is in it, so the browser's own
    //  typing replaces the text page script could not get accepted.
    value = squash(value);
    ensureScope();
    if (hasValue(value)) return { ok: true, skipped: true };
    var box = await ensureValueBox();
    if (!box) return { ok: false, reason: "no value box in the variations editor" };
    try {
      box.focus();
      if (typeof box.select === "function") box.select();
      else if (box.setSelectionRange) {
        box.setSelectionRange(0, String(box.value == null ? "" : box.value).length);
      }
    } catch (e) { /* the browser keeps its own focus */ }
    return { ok: true };
  }
  async function checkValue(value) {
    value = squash(value);
    ensureScope();
    //  The same verification as addValue: the typeahead's echo is not
    //  the value (report-22), so the box is emptied - which closes the
    //  suggestion - before any match is believed, and what did not
    //  commit gets the Add beside the box.
    var box = valueBox();
    if (box) {
      await sleep(150);
      if (squash(box.value)) setNativeValue(box, "");
      blur(box);
    }
    var took = await waitFor(function () {
      return hasValue(value) ? true : null;
    }, 800);
    if (took) {
      var ev = valueEvidence(value);
      return { ok: true, strategy: "typed",
               listed: ev.listed, inList: ev.inList, via: ev.via };
    }
    box = valueBox();
    if (box) setNativeValue(box, value);
    var confirm = box ? await confirmNear(box) : "";
    if (confirm) {
      //  No emptying after the press - the commit reads the box a beat
      //  later (report-23) - and a longer wait: the live page's own
      //  answer arrives after a round trip.
      blur(box);
      took = await waitFor(function () { return hasValue(value) ? true : null; }, 1500);
      if (took) {
        var ev2 = valueEvidence(value);
        return { ok: true, strategy: "button " + confirm,
                 listed: ev2.listed, inList: ev2.inList, via: ev2.via };
      }
    }
    var failed = { ok: false,
                   reason: "the editor did not accept the card choice (" +
                           boxDiagnosis(box) + ")",
                   box: boxState(box) };
    failed.listed = valueEvidence(value).listed;
    return failed;
  }
  function progressBadge(message) {
    //  Report-17: ninety seconds of typing with nothing moving on
    //  screen, so the seller clicked Edit just to see something
    //  happen. A small badge in the page's own corner carries the
    //  line the run is on - the card choice being typed, the seconds
    //  the rebuild has taken - floating above the page but never
    //  taking a click (pointer-events: none), gone again when the
    //  text is empty.
    var text = squash(message);
    var doc = document;
    var host = doc.documentElement || doc.body;
    if (!host) return { ok: false, reason: "no document to show it on" };
    var badge = doc.getElementById("ac-progress-badge");
    if (!text) {
      if (badge && badge.parentNode) badge.parentNode.removeChild(badge);
      return { ok: true, hidden: true };
    }
    if (text.length > 64) text = text.slice(0, 63) + "…";
    if (!badge) {
      badge = doc.createElement("div");
      badge.id = "ac-progress-badge";
      badge.setAttribute("aria-hidden", "true");
      badge.style.cssText = "position:fixed;right:18px;bottom:18px;" +
        "z-index:2147483647;pointer-events:none;display:flex;" +
        "align-items:center;gap:9px;background:#12529b;color:#fff;" +
        "padding:9px 15px;border-radius:18px;" +
        "font:600 13px/1.2 -apple-system,Segoe UI,sans-serif;" +
        "box-shadow:0 3px 10px rgba(0,0,0,.35);max-width:70vw;";
      var spin = doc.createElement("span");
      spin.style.cssText = "width:13px;height:13px;flex:none;" +
        "border:2px solid rgba(255,255,255,.35);border-top-color:#fff;" +
        "border-radius:50%;animation:ac-badge-spin .8s linear infinite;";
      badge.appendChild(spin);
      var label = doc.createElement("span");
      label.className = "ac-badge-text";
      badge.appendChild(label);
      var style = doc.createElement("style");
      style.id = "ac-badge-style";
      style.textContent = "@keyframes ac-badge-spin{to{transform:rotate(360deg)}}";
      (doc.head || host).appendChild(style);
      host.appendChild(badge);
    }
    var shown = badge.querySelector(".ac-badge-text");
    if (shown) shown.textContent = text;
    return { ok: true, shown: text };
  }
  function gridDiagnosis(sample, name) {
    //  What the combinations area shows when the wait gives up
    //  (report-17: the seller only ever saw "no variations were
    //  available" after saving - the refusal itself has to carry
    //  those words): the table's own words, its row count, the
    //  values the attribute holds with their own delete controls
    //  (report-23: chips vs the typeahead's echo), and the rows
    //  dialog if it is still open on the page.
    var out = { ok: true, text: "", rows: 0, dialogs: [], error: "",
                values: 0 };
    try {
      if (name) out.values = optionRemoveButtons(name).buttons.length;
      var hs = headers();
      var table = hs.length && hs[0].closest ? hs[0].closest("table") : null;
      if (table) {
        out.text = squash(table.textContent).slice(0, 200);
        out.rows = all("tbody tr", table).length;
      }
      if (!out.text && document.body) {
        var found = squash(document.body.textContent)
          .match(/no variations[^.;]{0,90}/i);
        if (found) out.text = squash(found[0]);
      }
      //  The page's own refusal when a save lands on a listing it will
      //  not carry variations for (report-22: "the original listing did
      //  not include them. To use variations, create a new listing.").
      //  It is the sentence the whole run has to be read against, so it
      //  travels in the diagnosis however the page shows it.
      if (document.body) {
        var refusal = squash(document.body.textContent)
          .match(/variations are not available[^]{0,8}because[^]{0,200}/i);
        if (refusal) out.error = squash(refusal[0]).slice(0, 220);
      }
      //  Every button the editor is showing - the controls the run has
      //  to choose from, in the words the page gives them (report-25:
      //  with no panel open there was no way to tell what Save, if any,
      //  the values section offers).
      var pressed = {}, buttons = [];
      var pool = all("button, [role='button'], a", scopeEl());
      for (var b2 = 0; b2 < pool.length && buttons.length < 40; b2++) {
        if (!enabled(pool[b2]) || !visible(pool[b2])) continue;
        var words = squash(nameOf(pool[b2]) || textOf(pool[b2]));
        if (!words || words.length > 40) continue;
        var key = words.toLowerCase();
        if (pressed[key]) continue;
        pressed[key] = true;
        buttons.push(words);
      }
      out.buttons = buttons;
      out.dialogs = dialogTexts();
    } catch (error) {
      out.ok = false;
      out.reason = String(error && error.message || error);
    }
    return out;
  }
  async function answerRowsDialog(baseline) {
    //  The dialog that asks how to rebuild the rows when the values
    //  changed: "Add rows automatically", "Update automatically", or a
    //  "Continue" that carries all three words (report-16's snapshot).
    //  Fresh from the baseline when there is one - the dialog our own
    //  click opened - otherwise any dialog on the page with these exact
    //  words, which no other dialog carries. Pressed raw: the exact
    //  match inside a dialog we advanced is the authorization, and
    //  these words are not on the click allow list.
    //  Polled rather than checked once (report-17): the page mounts
    //  its rows question a beat AFTER the click, and one look taken
    //  too early left the rebuild waiting on an answer that never
    //  came. A dialog already open when we arrive counts too - but
    //  only with the rows choice itself on it, since a stale generic
    //  "Continue" belongs to another step and is not ours to press.
    var want = [/^add rows automatically$/i, /^update automatically$/i,
                /^continue$/i, /^confirm$/i, /^yes$/i, /^ok$/i,
                /^continue/i];
    var rowsChoice = [/^add rows automatically$/i, /^update automatically$/i];
    var pool = "button, [role='button'], [role='menuitem'], a, " +
               "input[type='button'], input[type='submit']";
    async function press(dlg, words) {
      var btns = all(pool, dlg);
      for (var w = 0; w < words.length; w++) {
        for (var b = 0; b < btns.length; b++) {
          if (!enabled(btns[b])) continue;
          var text = squash(nameOf(btns[b]));
          if (!text || !words[w].test(text)) continue;
          try { btns[b].click(); } catch (e) { continue; }
          await sleep(300);
          return text;
        }
      }
      return "";
    }
    for (var attempt = 0; attempt < 8; attempt++) {
      if (attempt) await sleep(300);
      var dlgs = openDialogs();
      var fresh = [], stale = [];
      for (var d = 0; d < dlgs.length; d++) {
        if (!baseline || baseline.indexOf(dlgs[d]) === -1) fresh.push(dlgs[d]);
        else stale.push(dlgs[d]);
      }
      for (var f = 0; f < fresh.length; f++) {
        var said = await press(fresh[f], want);
        if (said) return said;
      }
      for (var s = 0; s < stale.length; s++) {
        var strong = await press(stale[s], rowsChoice);
        if (strong) return strong;
      }
    }
    return "";
  }
  function dialogTexts() {
    //  What is actually open, for the trace and the refusal: the
    //  snapshot pool has no visibility filter, so only this - dialogs
    //  that are showing right now - can say what stood in the way.
    var dlgs = openDialogs(), out = [];
    for (var i = 0; i < dlgs.length && i < 4; i++) {
      out.push(squash(textOf(dlgs[i])).slice(0, 120));
    }
    return out;
  }
  async function pageRefusal(fast) {
    //  eBay answers a refused save with a toast or banner that lives
    //  only a few seconds (report-22/23: "Variations are not available
    //  because the original listing did not include them. To use
    //  variations, create a new listing." never reached a single
    //  capture - dialogTexts only reads open dialogs). Polled right
    //  after each save press, so the sentence the page answered with
    //  travels into the trace and the refusal line, and the run can
    //  say WHICH save was refused. The words may arrive split across
    //  elements, so a few characters are allowed between them.
    //  ``fast`` is one look, no wait - for the grid-wait's per-second
    //  ticks, where the poll window itself would eat the toast
    //  (report-24: Continue's answer came back clean at +3s while the
    //  panel reopened somewhere in the following fifteen).
    var pattern = /variations are not available[^]{0,8}because[^]{0,200}/i;
    for (var t = 0; t < (fast ? 1 : 8); t++) {
      if (t) await sleep(400);
      try {
        if (!document.body) continue;
        var hit = squash(document.body.textContent).match(pattern);
        if (hit) return squash(hit[0]).slice(0, 220);
      } catch (error) { /* the page is mid-re-render */ }
    }
    return "";
  }
  async function dismissStaleDialogs() {
    //  The add-attribute panel this run opens to reach the values can
    //  outlive its Cancel (report-19: it was still on the page when the
    //  combinations gave up, and nothing rebuilds underneath an editing
    //  panel). It is *saved*, not cancelled, before Continue: the panel
    //  holds this run's deletions and the forty card choices, Cancel
    //  throws them away, and the listing keeps answering "Add variation
    //  attribute" with zero rows (report-21 - the seller's own flow ends
    //  "+Add, popup, type, save"). Save is the last save-worded control
    //  in the panel - the footer's; Cancel is the fallback for a panel
    //  with nothing to save, raw on its own button, the exact match
    //  inside the panel being the authorization. The rows question is
    //  left alone: that dialog is the one still to answer.
    if (!ensureScope()) return { ok: false, reason: "the editor was not identified" };
    var panelWords = /add variation attribute|add your own attribute/i;
    var rowsWords = /add rows automatically|update automatically/i;
    var closed = 0, saved = 0, panels = [];
    var dlgs = openDialogs();
    for (var d = 0; d < dlgs.length; d++) {
      var text = textOf(dlgs[d]);
      if (!panelWords.test(text) || rowsWords.test(text)) continue;
      panels.push(squash(text).slice(0, 120));
      var buttons = all("button, [role='button']", dlgs[d]);
      var pick = null;
      for (var c = 0; c < buttons.length; c++) {
        if (!enabled(buttons[c])) continue;
        var words = squash(nameOf(buttons[c]));
        if (/^save\b/i.test(words) && allowed(words)) pick = buttons[c];
      }
      if (pick) {
        var hit = safeClick(pick);
        if (hit.ok) {
          closed += 1;
          saved += 1;
          continue;
        }
      }
      for (var k = 0; k < buttons.length; k++) {
        if (!enabled(buttons[k])) continue;
        if (/^cancel$/i.test(squash(nameOf(buttons[k])))) {
          try { buttons[k].click(); closed += 1; } catch (e) { /* reported below */ }
          break;
        }
      }
    }
    if (closed) await sleep(400);
    //  Every Save here is a commit the page can refuse (report-23:
    //  the refusal toast was gone before any diagnosis ran).
    var pageSaid = saved ? await pageRefusal() : "";
    return { ok: true, closed: closed, saved: saved, panels: panels,
             pageSaid: pageSaid };
  }
  async function toGrid(sample) {
    //  The TABLE being there is what stops this - never the sample's
    //  own row (report-26: phases saved=86, after Continue=0). The
    //  sample is a NEW value; its row can only exist once "Update
    //  variations" rebuilds, so gating on it always failed and this
    //  function fell through to its dialog-advance Continue - pressed
    //  against a live eighty-six row table, which raised eBay's
    //  Confirm / "I'll do it myself" interstitial and left zero rows.
    //  Continue stays for a grid that is genuinely not there.
    if (gridPresent(null)) return { ok: true, strategy: "already open", action: "none" };
    if (!ensureScope()) return { ok: false, reason: "the editor was not identified, so nothing was pressed" };
    var dismissed = await dismissStaleDialogs();
    var before = openDialogs();
    var answered = "";
    var pool = all("button, [role='button'], a, input[type='button'], input[type='submit']",
                   scopeEl());
    //  Advance the dialog in the order a person would: continue or next
    //  first, and Apply only when the dialog has nothing gentler - Apply is
    //  also the button that *commits* the variations, so the runner is told
    //  which one it was and does not press it twice.
    var steps = [
      { action: "continue", pattern: /^continue\b/i },
      { action: "next", pattern: /^next$/i },
      { action: "done", pattern: /^done$/i },
      { action: "apply", pattern: /^apply$/i }
    ];
    for (var i = 0; i < steps.length; i++) {
      var want = steps[i];
      var hits = pool.filter(function (el) {
        if (!enabled(el)) return false;
        var name = squash(nameOf(el));
        return want.pattern.test(name) && allowed(name);
      });
      if (!hits.length) continue;
      var result = safeClick(hits[0]);
      if (!result.ok) return result;
      state.scope = containerOf(hits[0]) || state.scope;
      //  Advancing with Continue or Next can raise the page's own
      //  question about the rows ("Add rows automatically" / "Update
      //  automatically"): answered here, from this click's dialog,
      //  before the grid is waited on.
      if (want.action === "continue" || want.action === "next") {
        answered = await answerRowsDialog(before);
      }
      //  Continue is a save too - and its refusal is the sentence the
      //  whole run has to be read against (report-22/23).
      var pageSaid = await pageRefusal();
      if (!pageSaid && dismissed.pageSaid) pageSaid = dismissed.pageSaid;
      return { ok: true, clicked: result.clicked, action: want.action,
               answered: answered, dismissed: dismissed.closed,
               panel: dismissed.saved ? "saved"
                      : (dismissed.closed ? "cancelled" : ""),
               pageSaid: pageSaid,
               dialogs: dialogTexts() };
    }
    return { ok: false, reason: "no continue or apply control in the editor" };
  }
  async function updateVariations(sample) {
    //  The grid keeps the combinations the template had until the page
    //  is told to rebuild them from the values just entered (report-15:
    //  forty stale rows under thirty-six new chips, and no row for any
    //  of them). "Update variations" is that instruction; a yes/no it
    //  raises about rebuilding is answered with its own affirmative
    //  control, fresh from this click.
    if (gridPresent(sample)) return { ok: true, strategy: "already open", action: "none" };
    if (!ensureScope()) return { ok: false, reason: "the editor was not identified, so nothing was pressed" };
    var dismissed = await dismissStaleDialogs();
    var before = openDialogs();
    var pool = all("button, [role='button'], a, input[type='button'], input[type='submit']",
                   scopeEl());
    var hits = pool.filter(function (el) {
      if (!enabled(el)) return false;
      var name = squash(nameOf(el));
      return /^update variations$/i.test(name) && allowed(name);
    });
    if (!hits.length) return { ok: false, reason: "no 'Update variations' control in the editor" };
    var result = safeClick(hits[0]);
    if (!result.ok) return result;
    var said = await answerRowsDialog(before);
    if (!said) said = await answerRowsDialog(null);
    await sleep(400);
    var pageSaid = await pageRefusal();
    if (!pageSaid && dismissed.pageSaid) pageSaid = dismissed.pageSaid;
    return { ok: true, clicked: result.clicked, action: "update",
             answered: said || "", dismissed: dismissed.closed,
             panel: dismissed.saved ? "saved"
                    : (dismissed.closed ? "cancelled" : ""),
             pageSaid: pageSaid,
             dialogs: dialogTexts() };
  }
  async function pressSectionSave() {
    //  The editor's own bare Save - the commit at the end of the
    //  seller's "…type → save" (report-16's flow). With the Edit-first
    //  door (3.78) no panel is open to carry a Save anymore, so
    //  nothing was committing the forty before Continue (report-25:
    //  values listed 40, zero rows, no dialog, no refusal anywhere).
    //  Bare "^save$" only - never "Save and exit", which closes the
    //    tool. Raw press: the exact word inside the editor is the
    //  authorization, and "^save" is on the click allow list.
    if (!ensureScope()) return { ok: false, reason: "the editor was not identified" };
    var pool = all("button, [role='button'], a, input[type='button'], input[type='submit']",
                   scopeEl());
    for (var i = 0; i < pool.length; i++) {
      var el = pool[i];
      if (!enabled(el) || !visible(el)) continue;
      var label = squash(nameOf(el) || textOf(el));
      if (!/^save$/i.test(label)) continue;
      var hit = safeClick(el);
      if (hit.ok) {
        await sleep(600);
        return { ok: true, clicked: hit.clicked };
      }
      return { ok: false, reason: squash(hit.reason || "") };
    }
    return { ok: false, reason: "no bare Save control in the editor" };
  }
  async function applyVariations() {
    //  Apply is the button that *commits* the variations - the runner
    //  already treats it that way at the end of a run - and on the page
    //  the seller runs, Continue and Update variations both come back
    //  with an "Add variation attribute" prompt and zero rows
    //  (report-20): the forty values sit in chips the listing's model
    //  has not been told about. Press Apply once so it is told.
    if (!ensureScope()) return { ok: false, reason: "the editor was not identified" };
    var pool = all("button, [role='button'], a, input[type='button'], input[type='submit']",
                   scopeEl());
    var hits = pool.filter(function (el) {
      if (!enabled(el)) return false;
      var name = squash(nameOf(el));
      return /^apply$/i.test(name) && allowed(name);
    });
    if (!hits.length) return { ok: false, reason: "no Apply control in the editor" };
    var result = safeClick(hits[0]);
    if (!result.ok) return result;
    await sleep(400);
    return { ok: true, clicked: result.clicked, dialogs: dialogTexts(),
             pageSaid: await pageRefusal() };
  }
  function fieldInput(row, field) {
    var cell = cellFor(row, field);
    if (cell) {
      var inner = textInputs(cell);
      if (inner.length) return inner[0];
    }
    var inputs = textInputs(row);
    for (var i = 0; i < inputs.length; i++) {
      if (fieldMatches(fieldMeta(inputs[i]), field)) return inputs[i];
    }
    return null;
  }
  function dialogInput(field) {
    var active = document.activeElement;
    if (active && (active.tagName === "INPUT" || active.tagName === "TEXTAREA")) {
      var meta = fieldMeta(active);
      if (!meta || fieldMatches(meta, field)) return active;
    }
    var dialogs = all('[role="dialog"], .modal, [class*="modal"]');
    for (var i = 0; i < dialogs.length; i++) {
      var inputs = textInputs(dialogs[i]);
      for (var j = 0; j < inputs.length; j++) {
        if (fieldMatches(fieldMeta(inputs[j]), field)) return inputs[j];
      }
    }
    return null;
  }
  function keptValue(field, wanted, actual) {
    actual = squash(actual);
    if (actual === wanted) return true;
    //  The price field rewrites what it is given (report-27: every
    //  whole-number price came back "did not keep the value" - 35
    //  reads as 35.00 after the blur - while every two-decimal price
    //  passed). The money is the same; the string is not.
    if (field === "price") {
      var a = parseFloat(actual), w = parseFloat(wanted);
      if (!isNaN(a) && !isNaN(w)) return Math.abs(a - w) < 0.005;
    }
    return false;
  }
  async function setCell(wanted, field, value) {
    wanted = squash(wanted);
    value = squash(value);
    //  eBay's SKU ceiling is eighty characters (report-27: one card's
    //  grade notes rode along to 262 and the listing would not take
    //  it). Cap the input here, where every caller funnels through.
    if (field === "sku" && value.length > 80) value = value.slice(0, 80);
    var row = rowFor(wanted);
    if (!row) return { ok: false, reason: "no row for " + wanted.slice(0, 40) };
    var input = fieldInput(row, field);
    if (input) {
      if (keptValue(field, value, input.value)) return { ok: true, strategy: "already filled" };
      setNativeValue(input, value);
      blur(input);
      await sleep(70);
      if (keptValue(field, value, input.value)) return { ok: true, strategy: "typed into the field" };
      return { ok: false, reason: "the " + field + " field did not keep the value" };
    }
    var cell = cellFor(row, field);
    if (!cell) return { ok: false, reason: "no " + field + " cell on the row" };
    if (value && keptValue(field, value, textOf(cell))) return { ok: true, strategy: "already filled" };
    var attempts = [cell];
    var control = all("button, [role='button'], a", cell)[0];
    if (control) {
      var name = nameOf(control);
      if (!name || allowed(name)) attempts.push(control);
    }
    var opened = null;
    for (var step = 0; step < attempts.length && !opened; step++) {
      var clicked = click(attempts[step]);
      if (!clicked.ok) continue;
      opened = await waitFor(function () { return fieldInput(row, field); }, 1300);
      if (!opened) opened = await waitFor(function () { return dialogInput(field); }, 400);
    }
    if (!opened) return { ok: false, reason: "the " + field + " cell did not open an input" };
    setNativeValue(opened, value);
    pressEnter(opened);
    await sleep(90);
    var after = cellFor(row, field);
    if (after && keptValue(field, value, textOf(after))) return { ok: true, strategy: "typed into the cell" };
    blur(opened);
    await sleep(120);
    after = cellFor(row, field);
    if (after && keptValue(field, value, textOf(after))) return { ok: true, strategy: "typed into the cell" };
    if (keptValue(field, value, opened.value)) return { ok: true, strategy: "typed, still in the edit box" };
    return { ok: false, reason: "the " + field + " cell did not take the value" };
  }
  function mark(el) {
    if (!el || !el.setAttribute) return "";
    state.marks += 1;
    var key = "ac" + state.marks;
    el.setAttribute("data-ac-mark", key);
    return '[data-ac-mark="' + key + '"]';
  }
  function fileInput(wanted) {
    var row = rowFor(wanted);
    if (!row) return "";
    var inputs = all('input[type="file"]', row);
    return inputs.length ? mark(inputs[0]) : "";
  }
  function photoButton(wanted) {
    var row = rowFor(wanted);
    if (!row) return "";
    var pool = all("button, [role='button'], a, label", row);
    for (var i = 0; i < pool.length; i++) {
      if (/(photo|picture|image|upload|media)/i.test(squash(nameOf(pool[i])))) return mark(pool[i]);
    }
    var hs = headers(), index = -1;
    for (i = 0; i < hs.length; i++) {
      if (/photo|picture|image/i.test(textOf(hs[i]))) { index = i; break; }
    }
    var cells = all("td, [role='cell'], [role='gridcell']", row);
    var cell = (index >= 0 && index < cells.length) ? cells[index] : null;
    //  The live photo cell's control carries no words (report-27: the
    //  old fallback marked the cell itself, clicked a bare <td>, and
    //  no chooser ever opened - 0 of 80 attached). Any button inside
    //  the cell is the try before the cell itself.
    if (cell) {
      var inner = all("button, [role='button'], a, label", cell);
      if (inner.length) return mark(inner[0]);
      return mark(cell);
    }
    return "";
  }
  function uploadButton() {
    //  The page's own words for it (report-27's photo page: "Upload
    //  from computer or web"), on the toolbar - never a row's own
    //  control, which has its own attempt. Reachable when the row's
    //  click opened the photos panel but raised no chooser.
    if (!ensureScope()) return "";
    var pool = all("button, [role='button'], a, label", scopeEl());
    for (var i = 0; i < pool.length; i++) {
      var el = pool[i];
      if (!enabled(el)) continue;
      if (el.closest && el.closest("tr, [role='row']")) continue;
      if (!/(upload|browse|computer|choose|add photos?|variation photos?|\bfiles?\b)/i
          .test(squash(nameOf(el)))) continue;
      return mark(el);
    }
    return "";
  }
  function photoEvidence(wanted) {
    //  What the photo cell actually holds, into the trace when nothing
    //  attached (report-27: 0 of 80 with no way to see the control).
    var row = rowFor(wanted);
    if (!row) return "";
    var hs = headers(), index = -1;
    for (var i = 0; i < hs.length; i++) {
      if (/photo|picture|image/i.test(textOf(hs[i]))) { index = i; break; }
    }
    var cells = all("td, [role='cell'], [role='gridcell']", row);
    var el = (index >= 0 && index < cells.length) ? cells[index] : row;
    var html = "";
    try { html = el.outerHTML || ""; } catch (e) { html = ""; }
    return squash(html).slice(0, 400);
  }
  function setPhotoSource(text) {
    //  The editor's "Add variation photos" section (report-28: every
    //  photo cell held a bare <img> of the template's photo - no
    //  control at all - while this section's dropdown still said
    //  "Use default photos"; the community flow: uncheck it, pick the
    //  attribute, and each option gets a row that takes its own
    //  pictures). Point it at the attribute - "Use default photos"
    //  switches it back.
    if (!ensureScope()) return { ok: false, reason: "no editor" };
    var want = squash(text);
    var sels = all("select", scopeEl());
    var inventory = [];
    for (var i = 0; i < sels.length; i++) {
      var os = all("option", sels[i]);
      var texts = [], hit = null;
      for (var j = 0; j < os.length; j++) {
        var t = squash(textOf(os[j]));
        texts.push(t);
        if (want && t.toLowerCase() === want.toLowerCase()) hit = os[j];
      }
      var marker = texts.some(function (t) {
        return /^use default photos$/i.test(t);
      });
      if (texts.length) inventory.push(texts);
      if (!marker || !hit) continue;
      var to = squash(hit.value || textOf(hit));
      if (squash(sels[i].value) === to) {
        //  Already on it - but the option rows this section owes may
        //  never have been built; they appear on a change (report-29:
        //  "already on Cards", cells still bare <img>). Bounce
        //  through the other choice so the section rebuilds them.
        var other = null;
        for (var k = 0; k < os.length; k++) {
          if (squash(os[k].value || textOf(os[k])) !== to) {
            other = os[k];
            break;
          }
        }
        if (other) {
          setNativeValue(sels[i], squash(other.value || textOf(other)));
          setNativeValue(sels[i], to);
          return { ok: true,
                   strategy: "reselected " + want + " to wake the rows",
                   options: texts };
        }
        return { ok: true, strategy: "already on " + want, options: texts };
      }
      setNativeValue(sels[i], to);
      return { ok: true, strategy: "selected " + want, options: texts };
    }
    //  The checkbox wording the community describes ("uncheck 'use
    //  Default photos'"): toggle it when there is no dropdown.
    var boxes = all("input[type=\"checkbox\"]", scopeEl());
    for (i = 0; i < boxes.length; i++) {
      var b = boxes[i], lab = "";
      var id = b.getAttribute && b.getAttribute("id");
      if (id) {
        var l = all('label[for="' + id + '"]', scopeEl())[0];
        if (l) lab = textOf(l);
      }
      if (!lab && b.closest) {
        var pl = b.closest("label");
        if (pl) lab = textOf(pl);
      }
      if (!lab) lab = squash(b.getAttribute && b.getAttribute("aria-label"));
      if (!/^use default photos$/i.test(squash(lab))) continue;
      if (b.checked) {
        click(b);
        return { ok: true, strategy: "unchecked 'Use default photos'" };
      }
      return { ok: true, strategy: "'Use default photos' is already off" };
    }
    var names = [];
    var ctrls = all("button, [role='button'], a, label", scopeEl());
    for (i = 0; i < ctrls.length && names.length < 20; i++) {
      var n = squash(nameOf(ctrls[i]));
      if (n && /(photo|upload)/i.test(n)) names.push(n);
    }
    return { ok: false,
             reason: "no control with 'Use default photos'; selects: " +
                     JSON.stringify(inventory).slice(0, 240) +
                     "; photo controls: " + JSON.stringify(names).slice(0, 200) };
  }
  function photoHandleFor(wanted) {
    //  The section's own option row (report-29: the dropdown was
    //  already on Cards, yet the grid cells stayed bare <img> - the
    //  rows this section owes live apart from the grid). The smallest
    //  container holding the value: its file input is a direct hand,
    //  its Upload control is a chooser click. A wordless icon button
    //  counts only outside a grid-ish container - never next to the
    //  row's delete or Edit quantity.
    wanted = squash(wanted);
    if (!wanted || !ensureScope()) return { ok: false, reason: "no editor" };
    //  The section shows the value cut short - report-31: every name
    //  over fifty characters missed (HIT <= 50, MISS >= 51, clean
    //  split) while the row sat right there. The first thirty
    //  characters carry the card number, so they are unique.
    var key = wanted.slice(0, 30);
    var pool = all("div, li, tr, dd, section, p", scopeEl());
    var cands = [];
    for (var i = 0; i < pool.length; i++) {
      var t = squash(textOf(pool[i]));
      if (!t || t.length > 600) continue;
      if (t.indexOf(wanted) === -1 &&
          (wanted.length <= 30 || t.indexOf(key) === -1)) continue;
      cands.push({ el: pool[i], len: t.length,
                   exact: t.indexOf(wanted) !== -1,
                   starts: t.indexOf(wanted) === 0 ||
                           (wanted.length > 30 && t.indexOf(key) === 0) });
    }
    var named = /(upload|add|browse|choose|select|file|photo|picture|image)/i;
    var prepared = [];
    for (i = 0; i < cands.length; i++) {
      var bx = cands[i].el;
      var cs = all("button, [role='button'], a, label", bx);
      var gridish = false, namedHit = false;
      for (var c = 0; c < cs.length; c++) {
        var nm = squash(nameOf(cs[c]));
        if (/^Remove .+ option$/i.test(nm) || /Edit quantity/i.test(nm)) {
          gridish = true;
        }
        if (named.test(nm)) namedHit = true;
      }
      prepared.push({ el: bx, len: cands[i].len, gridish: gridish,
                      exact: cands[i].exact, starts: cands[i].starts,
                      ctrls: cs });
    }
    //  Report-34: the row that BEGINS with the value wins - the
    //  variation list's own <li> (name cut at fifty, matched by the
    //  thirty-char key) - over a big container that merely mentions
    //  the value among "Default photos" wording, which won every
    //  card in log-33. Grid rows last; shortest first.
    prepared.sort(function (a, b) {
      var sa = (a.starts ? 0 : 4) + (a.exact ? 0 : 1) +
               (a.gridish ? 8 : 0);
      var sb = (b.starts ? 0 : 4) + (b.exact ? 0 : 1) +
               (b.gridish ? 8 : 0);
      if (sa !== sb) return sa - sb;
      return a.len - b.len;
    });
    function ohs(el) {
      try { return squash(el && el.outerHTML || "").slice(0, 300); }
      catch (e) { return ""; }
    }
    for (i = 0; i < prepared.length; i++) {
      var box = prepared[i].el;
      var html = ohs(box);
      var inputs = all('input[type="file"]', box);
      if (inputs.length) {
        return { ok: true, kind: "input", selector: mark(inputs[0]),
                 control: ohs(inputs[0]), html: html };
      }
      var ctrls = prepared[i].ctrls;
      for (c = 0; c < ctrls.length; c++) {
        if (named.test(squash(nameOf(ctrls[c])))) {
          return { ok: true, kind: "button", selector: mark(ctrls[c]),
                   control: ohs(ctrls[c]), html: html };
        }
      }
      if (!prepared[i].gridish) {
        for (c = 0; c < ctrls.length; c++) {
          if (!squash(nameOf(ctrls[c]))) {
            return { ok: true, kind: "button", selector: mark(ctrls[c]),
                     control: ohs(ctrls[c]), html: html };
          }
        }
        //  The variation row's own link carries the value as its words
        //  (report-34): pressing it selects the row - that IS the click
        //  the seller describes.
        if (ctrls.length) {
          return { ok: true, kind: "button", selector: mark(ctrls[0]),
                   control: ohs(ctrls[0]), html: html, primary: true };
        }
      }
    }
    return { ok: false,
             reason: "no handle within reach of " + wanted.slice(0, 40) };
  }
  function photoPanelScan() {
    //  What the click left behind (report-31: the option row's own
    //  control was pressed and raised no chooser, no dialog input -
    //  the panel it opened, if any, is invisible to the dialog
    //  scan). One scan per run, into the trace - and now: are the
    //  option rows ON the page at all (the "(0/12 photos)" count),
    //  and what do the section's buttons actually call themselves?
    if (!ensureScope()) return "";
    var out = { files: 0, visibleFiles: 0, rows: 0, controls: [],
                buttons: [], texts: [] };
    var inputs = all('input[type="file"]');
    out.files = inputs.length;
    for (var i = 0; i < inputs.length; i++) {
      if (visible(inputs[i])) out.visibleFiles += 1;
    }
    var ul = all("#msku-photos_variations")[0];
    if (ul) {
      out.rows = ul.querySelectorAll("li").length;
      try {
        var li0 = ul.querySelector("li");
        if (li0) out.rowsHtml = squash(li0.outerHTML).slice(0, 300);
      } catch (e) { /* none */ }
    } else {
      var body = squash((document.documentElement ||
                         document).textContent || "");
      var hits = body.match(/\(\d+\s*\/\s*\d+(?:\s*photos?)?\)/g);
      out.rows = hits ? hits.length : 0;
    }
    var sc = scopeEl();
    out.scopeId = sc === document ? "document" :
      squash(((sc.id ? "#" + sc.id : "") + " " +
              (sc.className ? "." +
               String(sc.className).split(/\s+/).join(".") : "") +
              " " + (sc.tagName || ""))).slice(0, 60);
    var pool = all("button, [role='button'], a, label, input[type='button']",
                   scopeEl());
    for (i = 0; i < pool.length && out.controls.length < 25; i++) {
      var n = squash(nameOf(pool[i]));
      if (n && /(upload|browse|computer|choose|\bfiles?\b|photo|picture|image|media)/i
          .test(n)) out.controls.push(n.slice(0, 40));
    }
    var seen = {};
    for (i = 0; i < pool.length && out.buttons.length < 10; i++) {
      var bn = squash(nameOf(pool[i]));
      if (bn && bn.length <= 30 && !seen[bn]) {
        seen[bn] = 1;
        out.buttons.push(bn);
      }
    }
    var els = all("div, span, p, h1, h2, h3, h4, h5, h6", scopeEl());
    for (i = 0; i < els.length && out.texts.length < 12; i++) {
      var t = squash(textOf(els[i]));
      if (t && t.length < 80 && /(upload from|drag|drop|browse)/i.test(t)) {
        out.texts.push(t.slice(0, 80));
      }
    }
    return JSON.stringify(out).slice(0, 1400);
  }
  function boxFor(selector) {
    //  A real mouse at the control's centre (report-31: the DOM
    //  click landed and raised nothing - some pickers only answer a
    //  trusted event). Hover first, the way a person would: the
    //  upload affordance can be revealed by it. Coordinates climb
    //  out of embedded frames so CDP's viewport sees the same point
    //  - and when the frame is cross-origin (no frameElement to
    //  climb) the flag comes back false and the caller stays with
    //  the in-page click instead of trusting a wrong point.
    var hits = all(selector);
    if (!hits.length) return null;
    var el = hits[0];
    try {
      if (el.scrollIntoView) {
        try { el.scrollIntoView({ block: "center", inline: "center" }); }
        catch (e) { el.scrollIntoView(); }
      }
    } catch (e) { /* none */ }
    var evs = ["pointerover", "mouseover", "pointerenter", "mouseenter",
               "pointermove", "mousemove"];
    for (var i = 0; i < evs.length; i++) {
      try {
        el.dispatchEvent(new MouseEvent(evs[i], {
          bubbles: /over|move/.test(evs[i]),
          cancelable: true, view: window
        }));
      } catch (e) { /* none */ }
    }
    var r = el.getBoundingClientRect();
    var x = r.left, y = r.top;
    try {
      //  A same-origin frame on the main target: the rect is the
      //  frame's, CDP's viewport is the page's - climb to match.
      //  A cross-origin frame (no frameElement) is its OWN target
      //  here: evaluate reached this context through this target's
      //  connection, so Input dispatches into the same viewport
      //  the rect is in, and no climb is wanted.
      var f = window.frameElement, guard = 0;
      while (f && guard < 6) {
        var fr = f.getBoundingClientRect();
        x += fr.left; y += fr.top;
        f = f.frameElement; guard += 1;
      }
    } catch (e) { /* the rect stands */ }
    //  Always safe (report-33: safe:false silenced every trusted
    //  click - the script reached THIS window through THIS target,
    //  so the point is this target's own viewport).
    return { x: Math.round(x), y: Math.round(y),
             w: Math.round(r.width), h: Math.round(r.height),
             safe: true };
  }
  function uploadFromWeb() {
    //  The manual flow (report-33): click the variation, then
    //  "upload from the web" opens the Import from web dialog -
    //  URL 1, Add additional, Done. The URLs are ours, so this
    //  path needs no file chooser and no explorer at all.
    if (!ensureScope()) return "";
    var pool = all("button, [role='button'], a, label, span, div",
                   scopeEl());
    var best = null, bestLen = 1e9;
    for (var i = 0; i < pool.length; i++) {
      var n = squash(nameOf(pool[i])) || squash(textOf(pool[i]));
      if (!n || n.length > 60) continue;
      if (!/upload.{0,20}web|import from web|from the web/i.test(n)) continue;
      //  The button, not the block that wraps it (report-35: the
      //  container's whole "Drag and drop...Upload from web" text
      //  matched first and the click opened nothing).
      if (n.length < bestLen) { best = pool[i]; bestLen = n.length; }
    }
    return best ? mark(best) : "";
  }
  function webImport(urls) {
    //  The Import from web dialog, filled by hand (report-33):
    //  "Enter the URL for photos you have permission to use." -
    //  URL 1, Add additional for the second, Done to import.
    if (!ensureScope() || !urls || !urls.length) {
      return { ok: false, reason: "no urls" };
    }
    var roots = all("div, section, aside, [role='dialog']", scopeEl());
    var best = null, bestLen = 0;
    for (var i = 0; i < roots.length; i++) {
      var tx = squash(textOf(roots[i]));
      if (tx.indexOf("Import from web") === -1) continue;
      if (tx.length > 4000) continue;
      if (!best || tx.length < bestLen) { best = roots[i]; bestLen = tx.length; }
    }
    if (!best) return { ok: false, reason: "no Import from web dialog" };
    function inputs() {
      return all("input", best).filter(function (el) {
        if (!enabled(el)) return false;
        var t = squash(el.type || "text").toLowerCase();
        return t === "text" || t === "url" || t === "" || t === "search";
      });
    }
    function named(re) {
      var cs = all("button, [role='button'], a, label", best);
      for (var j = 0; j < cs.length; j++) {
        if (re.test(squash(nameOf(cs[j])) || squash(textOf(cs[j])))) {
          return cs[j];
        }
      }
      return null;
    }
    var filled = 0, done = false;
    for (var u = 0; u < urls.length; u++) {
      var ins = inputs(), target = null;
      for (var k = 0; k < ins.length; k++) {
        if (!squash(ins[k].value)) { target = ins[k]; break; }
      }
      if (!target && u > 0) {
        var add = named(/^add additional$/i);
        if (add) {
          click(add);
          ins = inputs();
          target = ins[ins.length - 1] || null;
        }
      }
      if (!target && ins.length) target = ins[Math.min(u, ins.length - 1)];
      if (!target) break;
      if (setNativeValue(target, String(urls[u]))) filled += 1;
    }
    var doneBtn = named(/^done$/i);
    if (doneBtn) { click(doneBtn); done = true; }
    return { ok: filled > 0, filled: filled, done: done,
             html: squash(textOf(best)).slice(0, 300) };
  }
  function picScan() {
    //  What the uploader frame holds (report-34): the dropzone, the
    //  computer path and "upload from the web" all live inside the
    //  picupload iframe, not in the editor's document.
    var out = { url: String(location.href || "").slice(0, 160),
                files: 0, fileVis: 0, buttons: [], dialogs: [],
                texts: [] };
    var ins = all('input[type="file"]');
    out.files = ins.length;
    for (var i = 0; i < ins.length; i++) {
      if (visible(ins[i])) out.fileVis += 1;
    }
    var pool = all("button, [role='button'], a, label, input[type='button']");
    var seen = {};
    for (i = 0; i < pool.length && out.buttons.length < 14; i++) {
      var n = squash(nameOf(pool[i]));
      if (n && n.length <= 40 && !seen[n]) { seen[n] = 1; out.buttons.push(n); }
    }
    var dlgs = all('[role="dialog"], .modal, [class*="modal"], [class*="dialog"]');
    for (i = 0; i < dlgs.length && out.dialogs.length < 4; i++) {
      var dt = squash(textOf(dlgs[i]));
      if (dt) out.dialogs.push(dt.slice(0, 120));
    }
    var els = all("div, span, p, h1, h2, h3, h4");
    for (i = 0; i < els.length && out.texts.length < 8; i++) {
      var et = squash(textOf(els[i]));
      if (et && et.length < 70 && /(upload|drop|browse|computer|from the web)/i
          .test(et)) out.texts.push(et);
    }
    return JSON.stringify(out).slice(0, 1200);
  }
  function variationPhotos(wanted) {
    //  The row's own counter - "(0/12 photos)" - the number the
    //  uploader frame increments when photos land (report-34).
    var ul = all("#msku-photos_variations")[0];
    if (!ul) return "";
    var key = squash(wanted).slice(0, 30);
    var lis = all("li", ul);
    for (var i = 0; i < lis.length; i++) {
      if (squash(textOf(lis[i])).indexOf(key) !== -1) {
        var c = lis[i].querySelector(".pics-count");
        return squash(c ? textOf(c) : "");
      }
    }
    return "";
  }
  function selectVariation(wanted) {
    //  The seller clicks each variation in turn before assigning
    //  photos (report-35: all six landed on The Champs - the other
    //  rows were never selected). Press the whole row the way a
    //  mouse does - pointer and button events, not just click -
    //  then read which row holds the select class now.
    var ul = all("#msku-photos_variations")[0];
    if (!ul) return { ok: false, reason: "no variation list" };
    var key = squash(wanted).slice(0, 30);
    var target = null, lis = all("li", ul);
    for (var i = 0; i < lis.length; i++) {
      if (squash(textOf(lis[i])).indexOf(key) !== -1) { target = lis[i]; break; }
    }
    if (!target) return { ok: false, reason: "no row for " + key };
    var seq = ["pointerover", "mouseover", "pointerenter", "mouseenter",
               "pointerdown", "mousedown", "pointerup", "mouseup", "click"];
    function burst(el) {
      for (var j = 0; j < seq.length; j++) {
        try {
          el.dispatchEvent(new MouseEvent(seq[j], {
            bubbles: /over|down|up|click/.test(seq[j]),
            cancelable: true, view: window, button: 0, detail: 1
          }));
        } catch (e) { /* none */ }
      }
    }
    function state() {
      var rows = all("li", ul), sel = null;
      for (var k = 0; k < rows.length; k++) {
        if (/(^|\s)select(\s|$)/.test(String(rows[k].className || ""))) {
          sel = rows[k];
          break;
        }
      }
      return sel;
    }
    //  One press at a time: a second burst on a child would bubble
    //  up and toggle the row straight back off.
    burst(target);
    var sel = state();
    if (sel !== target) {
      var a = target.querySelector("a");
      if (a) burst(a);
      sel = state();
    }
    if (sel !== target) {
      var arrow = target.querySelector(".arrow");
      if (arrow) burst(arrow);
      sel = state();
    }
    return { ok: true, selector: mark(target),
             pressed: squash(textOf(target)).slice(0, 50),
             selected: sel ? squash(textOf(sel)).slice(0, 50) : "",
             moved: sel === target };
  }
  function variationState(wanted) {
    //  Read-only: which row holds the select class now (report-35).
    var ul = all("#msku-photos_variations")[0];
    if (!ul) return { ok: false };
    var key = squash(wanted).slice(0, 30);
    var target = null, sel = null, lis = all("li", ul);
    for (var i = 0; i < lis.length; i++) {
      var t = squash(textOf(lis[i]));
      if (!target && t.indexOf(key) !== -1) target = lis[i];
      if (/(^|\s)select(\s|$)/.test(String(lis[i].className || ""))) {
        sel = lis[i];
      }
    }
    return { ok: true,
             selected: sel ? squash(textOf(sel)).slice(0, 50) : "",
             moved: !!target && sel === target };
  }
  function photoSectionEvidence() {
    //  The section's own markup, once per run, into the trace
    //  (report-29: the dropdown was on Cards and the rows still were
    //  not there - the next report has to SEE them).
    if (!ensureScope()) return "";
    var sels = all("select", scopeEl());
    for (var i = 0; i < sels.length; i++) {
      var os = all("option", sels[i]), marker = false;
      for (var j = 0; j < os.length; j++) {
        if (/^use default photos$/i.test(squash(textOf(os[j])))) marker = true;
      }
      if (!marker) continue;
      //  The whole section, not just the dropdown (report-31: the
      //  capture stopped at span+select even after the settle - the
      //  option rows, when they build, sit beside or above the
      //  select, never under it). Climb while the parent is still
      //  section-sized; past that, take a window centred on the
      //  select so the rows land without swallowing the editor.
      //  Scroll it into view first: a list built only when seen
      //  (IntersectionObserver) never renders for a script that
      //  never scrolls. And capture the container that holds the
      //  select's SIBLINGS - the list lands beside the select's
      //  own box, which the old climb missed (report-33: the
      //  capture stopped at span+select while the list, if built,
      //  would sit next to it).
      try {
        if (sels[i].scrollIntoView) {
          try { sels[i].scrollIntoView({ block: "center" }); }
          catch (e0) { sels[i].scrollIntoView(); }
        }
      } catch (e) { /* none */ }
      var root = sels[i], wide = null;
      for (var up = 0; up < 4 && root.parentElement; up++) {
        var ph = "";
        try { ph = root.parentElement.outerHTML || ""; } catch (e) { break; }
        if (!ph) break;
        if (ph.length > 3000) { wide = root.parentElement; break; }
        root = root.parentElement;
      }
      var from = wide || root, h = "";
      try { h = from.outerHTML || ""; } catch (e) { h = ""; }
      if (h.length > 2000) {
        var at = h.indexOf("msku-photos_options");
        if (at < 0) at = h.indexOf("<select");
        if (at < 0) at = 0;
        var start = at > 700 ? at - 700 : 0;
        h = h.slice(start, start + 2000);
      }
      return squash(h) + " [photos select=" + squash(sels[i].value) + "]";
    }
    return "";
  }
  function anyFileInput() {
    var dialogs = all('[role="dialog"], .modal, [class*="modal"]');
    for (var i = 0; i < dialogs.length; i++) {
      var found = all('input[type="file"]', dialogs[i]);
      if (found.length) return mark(found[0]);
    }
    var allInputs = all('input[type="file"]');
    for (i = 0; i < allInputs.length; i++) {
      if (visible(allInputs[i])) return mark(allInputs[i]);
    }
    //  The uploader frame hides its input until it is asked (report-34):
    //  a hidden input still answers DOM.setFileInputFiles. The LAST one
    //  is the freshest - each upload leaves its spent input behind
    //  (report-35: files 1, 2, 3 as the run went on).
    if (allInputs.length) return mark(allInputs[allInputs.length - 1]);
    return "";
  }
  function clickSelector(selector) {
    //  The mark may sit in an embedded frame; the search reaches there.
    var hits = all(selector);
    if (!hits.length) return { ok: false, reason: "the photo control is not on the page" };
    return click(hits[0]);
  }
  function node(selector) {
    //  The element itself, for CDP's file APIs - a selector string can
    //  only be resolved against the top document, and the file inputs are
    //  not all there.
    var hits = all(selector);
    return hits.length ? hits[0] : null;
  }
  function _meta(el) {
    //  The words that call a control by name: its own attributes, the
    //  label bound to it, and a short slice of its class (3.90).
    var bits = [];
    try { if (el.id) bits.push(el.id); } catch (e) { /* none */ }
    try { if (el.name) bits.push(el.name); } catch (e) { /* none */ }
    try { bits.push(el.getAttribute("aria-label") || ""); } catch (e) { /* none */ }
    try { bits.push(el.getAttribute("placeholder") || ""); } catch (e) { /* none */ }
    try { bits.push(el.getAttribute("title") || ""); } catch (e) { /* none */ }
    try { bits.push(el.getAttribute("data-testid") || ""); } catch (e) { /* none */ }
    try {
      if (el.id && el.ownerDocument) {
        var lab = el.ownerDocument.querySelector('label[for="' + el.id + '"]');
        if (lab) bits.push(textOf(lab));
      }
    } catch (e) { /* none */ }
    try {
      if (typeof el.className === "string") bits.push(el.className.slice(0, 60));
    } catch (e) { /* none */ }
    return squash(bits.filter(Boolean).join(" "));
  }
  function _titleBox() {
    //  The listing form's own title box (3.90): a text control that
    //  calls itself the title, never the grid's cells or the search.
    var pool = all("input[type='text'], input:not([type]), textarea");
    var best = null, bestScore = -1;
    for (var i = 0; i < pool.length; i++) {
      var el = pool[i];
      if (!enabled(el)) continue;
      var meta = _meta(el);
      if (!/title/i.test(meta)) continue;
      if (/search|filter|sku|price|qty|quantity|description|note|comment|keyword|alt.?text|custom.?label/i.test(meta)) continue;
      var score = 1;
      if (/listing/i.test(meta)) score += 4;
      if (String(el.getAttribute("maxlength") || "") === "80") score += 3;
      if (squash(String(el.value || ""))) score += 2;
      if (visible(el)) score += 1;
      if (score > bestScore) { best = el; bestScore = score; }
    }
    return best;
  }
  function setListingTitle(wanted) {
    //  Type the builder's title into the form (3.90), read it back.
    var want = squash(wanted).slice(0, 80);
    if (!want) return { ok: false, reason: "no title was given" };
    var box = _titleBox();
    if (!box) return { ok: false, reason: "no title box on the page" };
    var before = squash(String(box.value || "")).slice(0, 80);
    setNativeValue(box, want);
    var now = squash(String(box.value || "")).slice(0, 80);
    if (now.toLowerCase() !== want.toLowerCase()) {
      return { ok: false, reason: "the title box did not keep the text",
               value: now };
    }
    return { ok: true, value: now, before: before };
  }
  function _descriptionBox() {
    //  The description itself - never the short one (3.90).
    var pool = all("textarea, [contenteditable='true'], input[type='text']");
    var best = null, bestScore = -1;
    for (var i = 0; i < pool.length; i++) {
      var el = pool[i];
      var meta = _meta(el);
      if (!/description/i.test(meta)) continue;
      if (/short|summary|alt|meta/i.test(meta)) continue;
      var text = (el.tagName === "TEXTAREA" || el.tagName === "INPUT")
        ? String(el.value || "") : String(el.textContent || "");
      var score = 1;
      if (/authentic/i.test(text)) score += 5;
      if (el.tagName === "TEXTAREA" || el.isContentEditable) score += 2;
      if (text.length > 40) score += 1;
      if (visible(el)) score += 1;
      if (score > bestScore) { best = el; bestScore = score; }
    }
    return best;
  }
  function rewriteDescription(count, year, brand, sport) {
    //  The seller's sentence, with this run's count, year, brand and
    //  sport in it (3.90): "44 authentic 1968 O-Pee-Chee Baseball
    //  Cards." becomes this run's own words; the rest stays.
    var el = _descriptionBox();
    if (!el) return { ok: false, reason: "no description on the page" };
    var isBox = el.tagName === "TEXTAREA" || el.tagName === "INPUT";
    var text = isBox ? String(el.value || "") : String(el.textContent || "");
    if (!squash(text)) return { ok: false, reason: "the description is empty" };
    var want = String(count);
    var next = text, changed = false;
    var segment = /(\d+)\s+authentic\s+\d{4}\s+[^.]*?\s+Cards\b/i;
    if (segment.test(text) && year && brand && sport) {
      next = text.replace(segment,
                          want + " authentic " + year + " " + brand + " " +
                          sport + " Cards");
      changed = next !== text;
    } else if (/authentic/i.test(text)) {
      //  Without the run's own words only the count can change.
      next = text.replace(/(\d+)(\s+authentic\b)/i, want + "$2");
      changed = next !== text;
    } else {
      return { ok: false, reason: "the sentence was not found" };
    }
    if (!changed) {
      return { ok: true, changed: false, after: squash(text).slice(0, 140) };
    }
    if (isBox) {
      setNativeValue(el, next);
    } else {
      try { el.textContent = next; } catch (e) {
        return { ok: false, reason: "the description would not take the text" };
      }
      fire(el, "input");
    }
    var now = isBox ? String(el.value || "") : String(el.textContent || "");
    if (now !== next) {
      return { ok: false, refused: true, reason: "the description kept its old text" };
    }
    return { ok: true, changed: true, after: squash(next).slice(0, 160) };
  }
  function _entryName(name, want) {
    //  The entry's own words against the one the run wants: exact, a
    //  prefix ("Sport / Game"), or the suffix ("Card Set" for Set).
    name = squash(name).toLowerCase();
    want = squash(want).toLowerCase();
    if (!name || !want) return false;
    if (name === want) return true;
    if (name.indexOf(want + " ") === 0) return true;
    if (name.length > want.length + 1 &&
        name.slice(-(want.length + 1)) === " " + want) return true;
    return false;
  }
  function _entry(wanted) {
    //  One item-specifics entry: the label and the control that holds
    //  its value (3.90).
    var want = squash(wanted).toLowerCase();
    var labels = all("label, dt, th, legend, [class*='label']");
    for (var i = 0; i < labels.length; i++) {
      var name = squash(textOf(labels[i]));
      if (!name || name.length > 40) continue;
      if (!_entryName(name, want)) continue;
      var root = labels[i], ctrl = null;
      try { ctrl = root.control || null; } catch (e) { ctrl = null; }
      if (!ctrl && root.htmlFor) {
        try { ctrl = root.ownerDocument.getElementById(root.htmlFor); }
        catch (e) { ctrl = null; }
      }
      if (!ctrl) {
        ctrl = root.querySelector("input, textarea, select, " +
                                  "[contenteditable='true'], button");
      }
      if (!ctrl && root.parentElement) {
        ctrl = root.parentElement.querySelector(
          "input, textarea, select, [contenteditable='true'], button");
      }
      var display = "";
      var sib = root.nextElementSibling;
      if (sib) display = squash(textOf(sib)) || squash(String(sib.value || ""));
      if (!display && root.parentElement && root !== root.parentElement) {
        display = squash(textOf(root.parentElement)).slice(0, 80);
      }
      return { label: root, control: ctrl, display: display };
    }
    var pool = all("input, textarea, select, [contenteditable='true']");
    for (var j = 0; j < pool.length; j++) {
      if (_entryName(_meta(pool[j]), want)) {
        return { label: null, control: pool[j],
                 display: squash(String(pool[j].value || "")) };
      }
    }
    return null;
  }
  function setSpecific(wanted, value) {
    //  One listing-level item specific (3.90): a box takes the value
    //  and the value is read back; a picker is pressed and answered
    //  by specificChoose after the page has had a moment.
    var want = squash(wanted), val = squash(value);
    if (!want || !val) return { ok: false, reason: "no value to enter" };
    var entry = _entry(want);
    if (!entry || !entry.control) {
      return { ok: false, reason: "no entry called " + want };
    }
    var ctrl = entry.control;
    var tag = String(ctrl.tagName || "").toLowerCase();
    if (tag === "select") {
      var opts = ctrl.options || [];
      for (var i = 0; i < opts.length; i++) {
        if (squash(opts[i].text).toLowerCase() === val.toLowerCase()) {
          setNativeValue(ctrl, opts[i].value);
          return { ok: String(ctrl.value) === opts[i].value,
                   value: squash(String(ctrl.value)) };
        }
      }
      return { ok: false, refused: true, reason: "the list has no " + val };
    }
    var editable = tag === "input" || tag === "textarea" ||
                   ctrl.isContentEditable ||
                   ctrl.getAttribute("contenteditable") === "true";
    if (editable) {
      var kind = tag === "input" ? String(ctrl.type || "text").toLowerCase() : "text";
      if (tag === "input" && kind !== "text" && kind !== "search") {
        return { ok: false, reason: "the " + want + " entry is not a box" };
      }
      if (ctrl.isContentEditable || ctrl.getAttribute("contenteditable") === "true") {
        try { ctrl.focus(); } catch (e) { /* none */ }
        ctrl.textContent = val;
        fire(ctrl, "input");
        fire(ctrl, "change");
        var rich = squash(String(ctrl.textContent || ""));
        return { ok: rich.toLowerCase() === val.toLowerCase(), value: rich.slice(0, 60) };
      }
      setNativeValue(ctrl, val);
      var now = squash(String(ctrl.value || ""));
      if (now.toLowerCase() === val.toLowerCase()) return { ok: true, value: now };
      return { ok: false, refused: true,
               reason: "the box did not keep the value", value: now };
    }
    var res = click(ctrl);
    if (res && res.ok) return { ok: false, opened: true, reason: "picker pressed" };
    return { ok: false, refused: true,
             reason: (res && res.reason) || ("the " + want + " picker would not open") };
  }
  function specificChoose(wanted, value) {
    //  After setSpecific pressed a picker: the option the value names,
    //  or a box that opened inside the popup (3.90).
    var want = squash(wanted), val = squash(value);
    if (!want || !val) return { ok: false, reason: "no value to choose" };
    var low = val.toLowerCase();
    var roots = all("[role='dialog'], [role='listbox'], [class*='dropdown'], " +
                    "[class*='suggest'], [class*='popover'], [class*='menu']");
    for (var r = 0; r < roots.length; r++) {
      if (!visible(roots[r])) continue;
      var pool = all("li, [role='option'], button, a, span, div", roots[r]);
      for (var i = 0; i < pool.length; i++) {
        var text = squash(textOf(pool[i]));
        if (!text || text.length > 60 || text.toLowerCase() !== low) continue;
        if (!enabled(pool[i])) continue;
        var res = click(pool[i]);
        if (res && res.ok) {
          var entry = _entry(want);
          var now = entry ? (entry.display || "") : "";
          return { ok: true, clicked: text.slice(0, 40), now: now.slice(0, 60) };
        }
      }
    }
    var inputs = all("input, textarea");
    for (var j = 0; j < inputs.length; j++) {
      if (!visible(inputs[j]) || !enabled(inputs[j])) continue;
      setNativeValue(inputs[j], val);
      pressEnter(inputs[j]);
      var entry2 = _entry(want);
      var now2 = entry2 ? (entry2.display || "") : "";
      if (now2.toLowerCase().indexOf(low) >= 0) {
        return { ok: true, typed: val.slice(0, 40), now: now2.slice(0, 60) };
      }
    }
    return { ok: false, reason: "nothing open offers " + val };
  }
  function formScan() {
    //  What the listing form carries before Edit variations is opened
    //  (3.90): the title as it stands, a few labelled entries, and
    //  whether a description is there at all.
    var out = { title: "", entries: [], description: false };
    var box = _titleBox();
    if (box) out.title = squash(String(box.value || "")).slice(0, 80);
    var labels = all("label, dt, th, legend");
    var seen = {};
    for (var i = 0; i < labels.length && out.entries.length < 12; i++) {
      var name = squash(textOf(labels[i]));
      if (!name || name.length > 40 || seen[name]) continue;
      var entry = _entry(name);
      if (!entry) continue;
      seen[name] = 1;
      out.entries.push({ label: name.slice(0, 40),
                         value: (entry.display || "").slice(0, 40) });
    }
    out.description = !!_descriptionBox();
    return out;
  }
  function commit() {
    if (!ensureScope()) return { ok: false, reason: "the editor was not identified, so nothing was pressed" };
    var pool = all("button, [role='button'], a, input[type='button'], input[type='submit']",
                   scopeEl());
    var hits = pool.filter(function (el) {
      if (!enabled(el)) return false;
      var name = squash(nameOf(el));
      return /^(apply|done|save and close)$/i.test(name) && allowed(name);
    });
    if (!hits.length) return { ok: false, reason: "no Apply control in the editor" };
    return safeClick(hits[hits.length - 1]);
  }
  function snapshot() {
    var out = { url: "", controls: [] };
    try { out.url = String(root.location && root.location.href || ""); } catch (e) { out.url = ""; }
    var pool = all("button, a, [role='button'], input, textarea, select, th, [role='columnheader']");
    for (var i = 0; i < pool.length && out.controls.length < 300; i++) {
      var el = pool[i];
      if (!visible(el)) continue;
      var entry = {
        tag: el.tagName || "",
        text: textOf(el).slice(0, 60),
        aria: squash(el.getAttribute && el.getAttribute("aria-label")).slice(0, 60),
        ph: squash(el.getAttribute && el.getAttribute("placeholder")).slice(0, 60),
        type: squash(el.type || "")
      };
      if (el.tagName === "INPUT" || el.tagName === "TEXTAREA") {
        //  What the field is called and what it holds - the difference
        //  between the value box and a box that only looks like one.
        entry.name = squash(el.getAttribute && el.getAttribute("name")).slice(0, 40);
        entry.id = squash(el.id).slice(0, 40);
        entry.val = squash(el.value).slice(0, 40);
      }
      out.controls.push(entry);
    }
    //  Every text field the editor can see, with the wording that names
    //  it and what is typed inside - the whole set, past the control cap.
    out.text_inputs = textInputs(document).slice(0, 40).map(function (el) {
      return { meta: fieldMeta(el).slice(0, 80),
               val: squash(el.value).slice(0, 40),
               focused: document.activeElement === el };
    });
    out.frames = all("iframe, frame").slice(0, 12).map(function (frame) {
      return {src: squash(frame.getAttribute && frame.getAttribute("src")).slice(0, 120),
              visible: visible(frame)};
    });
    out.dialogs = all('[role="dialog"], .modal').length;
    var shown = all('[role="dialog"], .modal').filter(visible);
    out.dialogs_visible = shown.length;
    //  What each open dialog actually holds - the shell, its fields, its
    //  frames: an editor behind glass looks exactly like an empty dialog
    //  unless this says which it was.
    out.dialogs_seen = shown.map(function (dlg) {
      return {text: squash(dlg.textContent).slice(0, 160),
              inputs: textInputs(dlg).length,
              frames: all("iframe, frame", dlg).length};
    });
    return out;
  }

  var api = {
    init: function (options) {
      cfg = options || { allow: [], forbid: [] };
      compile();
      //  Inside the editor's own frame the page it is on IS the editor:
      //  there is no dialog to find, and the scope is the whole page.
      state.scope = cfg.inFrame ? document : null;
      state.marks = 0;
      return true;
    },
    ready: function () {
      var body = document.body;
      var url = String(root.location && root.location.href || "");
      //  eBay's bot check is a page of its own (report-30:
      //  splashui/challenge answered ready - it has buttons - the
      //  install died on it, and the run stopped at the first page).
      //  Never the listing form, however many controls it carries.
      var challenge = /splashui\/challenge|\/captcha|security-check/i.test(url);
      return { ready: !challenge &&
                      !!(body && body.querySelectorAll &&
                         body.querySelectorAll("button, input, select, a").length > 0),
               challenge: challenge,
               url: url };
    },
    openVariations: openVariations,
    inVariations: inVariations,
    node: node,
    gridReady: function (sample) { return gridPresent(sample); },
    setAttributeName: setAttributeName,
    ensureAttribute: ensureAttribute,
    removeAttribute: removeAttribute,
    clearOptions: clearOptions,
    addValue: addValue,
    prepareValue: prepareValue,
    checkValue: checkValue,
    toGrid: toGrid,
    updateVariations: updateVariations,
    answerRowsDialog: function (baseline) { return answerRowsDialog(baseline || null); },
    gridDiagnosis: function (sample, name) { return gridDiagnosis(sample, name); },
    pageRefusal: function (fast) { return pageRefusal(!!fast); },
    valueEvidence: valueEvidence,
    progressBadge: function (text) { return progressBadge(text || ""); },
    pressAttributeEdit: function () { return pressAttributeEdit(); },
    applyVariations: function () { return applyVariations(); },
    pressSectionSave: function () { return pressSectionSave(); },
    setCell: setCell,
    fileInput: fileInput,
    photoButton: photoButton,
    anyFileInput: anyFileInput,
    uploadButton: uploadButton,
    photoEvidence: photoEvidence,
    setPhotoSource: setPhotoSource,
    photoHandleFor: photoHandleFor,
    photoSectionEvidence: photoSectionEvidence,
    photoPanelScan: photoPanelScan,
    boxFor: boxFor,
    uploadFromWeb: uploadFromWeb,
    webImport: webImport,
    picScan: picScan,
    variationPhotos: variationPhotos,
    selectVariation: selectVariation,
    variationState: variationState,
    setListingTitle: setListingTitle,
    formScan: formScan,
    setSpecific: setSpecific,
    specificChoose: specificChoose,
    rewriteDescription: rewriteDescription,
    clickSelector: clickSelector,
    commit: commit,
    snapshot: snapshot,
    _helpers: {
      allowed: allowed,
      nameOf: nameOf,
      textOf: textOf,
      squash: squash,
      safeClick: safeClick,
      click: click,
      setNativeValue: setNativeValue,
      fieldMatches: fieldMatches,
      rowFor: rowFor,
      hasValue: hasValue,
      saveTiming: saveTiming,
      optionRemoveButtons: optionRemoveButtons
    }
  };

  if (root && typeof root === "object") root.__ac = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof window !== "undefined" ? window :
   (typeof globalThis !== "undefined" ? globalThis : this));
"""


def new_report(settings=None):
    """An empty run report: the shape every path fills in and returns."""
    return {"ok": False, "error": "", "browser": "", "template": template_url(settings),
            "attribute": ATTRIBUTE, "steps": [], "manual": [], "manual_omitted": 0,
            "counts": {"values": 0, "values_skipped": 0, "values_failed": 0,
                       "values_listed": 0,
                       "fields": 0, "fields_wanted": 0, "fields_failed": 0,
                       "photos": 0, "photos_failed": 0,
                       "title": 0, "specifics": 0, "specifics_wanted": 0,
                       "description": 0},
            "snapshot": None, "log": ""}


def _step(report, name, ok, detail="", progress=None):
    report["steps"].append({"name": name, "ok": bool(ok), "detail": squash(detail)})
    if progress:
        progress("%s%s" % (name.capitalize(), (": " + squash(detail)) if detail else ""))


def _manual(report, text):
    """Record something left for the seller, keeping the dialog readable."""
    text = squash(text)
    if not text:
        return
    if len(report["manual"]) < MANUAL_LIMIT:
        report["manual"].append(text)
    else:
        report["manual_omitted"] += 1


def _save_report(report, base):
    try:
        path = Path(base) / REPORT_FILE
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        return str(path)
    except OSError:
        return ""


def _trusted_retry(session, ac, label, fallback):
    """Type the card choice again through the browser's own input pipeline.

    Page script types with events it builds itself, and some editors only
    answer events the browser produced. The box is focused and its text
    selected, the browser inserts the card's name and presses Enter the
    way a person's typing would, and the page script checks whether it
    took. Anything the browser refuses to do leaves the first answer - the
    script's own diagnosis of where it typed - as the one worth reading.
    """
    try:
        prepared = ac("prepareValue", label, timeout=20.0) or {}
        if not prepared.get("ok"):
            return fallback
        session.insert_text(label)
        session.press_enter()
        trusted = ac("checkValue", label, timeout=20.0) or {}
    except Exception:
        return fallback
    if trusted.get("ok"):
        trusted = dict(trusted)
        trusted.setdefault("strategy", "typed with the browser's own keys")
        return trusted
    #  The box's state at the moment the typing did not land travels with
    #  the answer: the runner reads it to decide whether the section's Edit
    #  has to be pressed before the value is tried again.
    if isinstance(trusted.get("box"), dict) and trusted["box"]:
        fallback = dict(fallback)
        fallback["box"] = trusted["box"]
    return fallback


def _box_is_dead(box):
    """The value box was on the page but took none of the typing: hidden,
    disabled, read-only, or empty after the browser's own keys went in.

    That is the state the section's Edit fixes - the seller pressed it by
    hand in reports 16-17 ("only after I clicked edit"), and report-18's
    forty failures all diagnosed a box holding nothing. A box that *held*
    the text is a different problem (the commit), not an Edit problem.
    """
    if not isinstance(box, dict) or not box:
        return False
    if box.get("disabled") or box.get("readonly") or box.get("visible") is False:
        return True
    return not squash(box.get("held"))


def _grid_note(seen, opened, rebuild, phases=None):
    """The parenthetical on a grid refusal: what the grid area says, how
    many rows it holds, whether the rows dialog is still open, and whether
    the two rebuild asks were answered.

    Report-17's seller only ever saw "no variations were available" after
    saving - the run itself has to carry those words when it stops.
    ``phases`` is the row count at each step of the run: the bisect that
    says which press, if any, emptied the grid (report-25: 0 rows from
    the first look to the last).
    """
    if not isinstance(seen, dict):
        return ""
    parts = []
    text = squash(seen.get("text"))[:180]
    if text:
        parts.append("grid says: %s" % text)
    rows = seen.get("rows")
    if isinstance(rows, int):
        parts.append("%d row%s" % (rows, "" if rows == 1 else "s"))
    dialogs = seen.get("dialogs")
    if not isinstance(dialogs, list):
        dialogs = [seen.get("dialog")] if seen.get("dialog") else []
    dialogs = [squash(item)[:120] for item in dialogs if squash(item)]
    if dialogs:
        parts.append("open dialogs: " + " | ".join(dialogs)[:300])
    elif seen.get("ok") is not False:
        parts.append("no dialog open")
    panel = squash(opened.get("panel")) if isinstance(opened, dict) else ""
    if panel:
        parts.append("panel: %s" % panel)
    refusal = squash(seen.get("error")) if isinstance(seen, dict) else ""
    if refusal:
        parts.append("page says: %s" % refusal[:220])
    values = seen.get("values") if isinstance(seen, dict) else None
    if isinstance(values, int):
        parts.append("values listed: %d" % values)
    buttons = seen.get("buttons") if isinstance(seen, dict) else None
    if isinstance(buttons, list) and buttons:
        parts.append("buttons: " +
                     ", ".join(squash(item)[:24] for item in buttons[:10]))
    if phases:
        parts.append("phases: " + ", ".join(str(item) for item in phases))
    for label, answer in (("after Continue", opened), ("after Update", rebuild)):
        if isinstance(answer, dict) and "answered" in answer:
            said = squash(answer.get("answered"))
            parts.append("%s: %s" % (label, said or "nothing answered"))
        if isinstance(answer, dict) and squash(answer.get("pageSaid")):
            parts.append("%s the page said: %s"
                         % (label, squash(answer.get("pageSaid"))[:200]))
    return " (%s)" % "; ".join(parts) if parts else ""


def fill(rows, base, settings=None, attribute=ATTRIBUTE, photos=True, progress=None,
         executable=None, session=None, sleep=time.sleep, get=None, title=""):
    """Type ``rows`` into eBay's Edit variations form; return the run's report.

    Never raises: a browser that will not start, a page that will not load
    and a dialog that has changed shape all come back as a report with the
    error in it, the steps that finished before it, and the list of what is
    left for a person. The browser window stays open at the end, because the
    listing is the seller's to look at.
    """
    rows = list(rows or [])
    report = new_report(settings)
    report["counts"]["fields_wanted"] = len(rows) * 3
    trace = Tracer(base, head="template=%s rows=%d attribute=%r photos=%s"
                   % (report["template"] or "(not set)", len(rows), attribute,
                      "on" if photos else "off"))
    report["log"] = str(trace.path) if trace.path else ""

    badge_live = False

    def badge(message):
        #  The page's own corner badge (report-17: ninety seconds of
        #  typing with nothing moving on screen): the same line the
        #  status bar shows, in the window the seller is actually
        #  watching. Quiet and best-effort - a run whose script never
        #  installed simply never shows one.
        if not badge_live or session is None:
            return
        try:
            session.ac("progressBadge", message or "", timeout=5.0)
        except Exception:
            pass

    def say(message):
        #  The status bar keeps only the line it is on; the trace keeps all
        #  of them, in order, with the calls that produced them.
        trace.write(message)
        if progress:
            try:
                progress(message)
            except Exception:
                pass
        badge(message)

    session_error = None
    try:
        check_rows(rows)
    except ValueError as exc:
        report["error"] = str(exc)
        _step(report, "check", False, str(exc), say)
        trace.write("error: %s" % report["error"])
        _save_report(report, base)
        trace.write("report saved: %s" % (Path(base) / REPORT_FILE))
        return report

    def ac(name, *args, **kwargs):
        """Ask the page, and put both the question and the answer in the trace."""
        extra = {key: value for key, value in kwargs.items() if key != "timeout"}
        trace.write("→ %s %s%s" % (name, _brief(args),
                                   (" " + _brief(extra)) if extra else ""))
        try:
            out = session.ac(name, *args, **kwargs)
        except Exception as exc:
            trace.write("✗ %s: %s" % (name, squash(exc)))
            raise
        trace.write("← %s" % _brief(out))
        return out

    def ensure():
        trace.write("→ install the page script")
        try:
            session.ensure_script()
        except Exception as exc:
            trace.write("✗ install: %s" % squash(exc))
            #  A navigation between the load and this install takes
            #  ``__ac`` with it (report-30: the challenge page moved
            #  under the installer). One breath, one more try, then
            #  say what a person can do about it.
            sleep(1.5)
            try:
                session.ensure_script()
                trace.write("→ install the page script (after the page moved)")
                return
            except Exception as exc2:
                trace.write("✗ install: %s" % squash(exc2))
                if "__ac" in squash(exc2):
                    raise CDPError(
                        "the page moved while the script was being installed "
                        "(%s). If eBay is showing a verification page, "
                        "complete it in the open window and run Fill again"
                        % squash(exc2))
                raise

    def _save_watch(where):
        """One pass over BOTH documents for eBay's refusal sentence.

        The editor's script reads only its own frame; the listing form
        outside draws its own toast (report-24: the editor's window
        came back clean at +3s while the panel reopened somewhere in
        the following fifteen). Silent unless something is caught -
        the grid wait ticks every second and the trace would drown.
        """
        said = ""
        try:
            answer = session.ac("pageRefusal", True, timeout=8.0)
            #  Only the page's own sentence counts: a session that
            #  answers anything else (a canned {"ok": True}) is not a
            #  refusal.
            if isinstance(answer, str):
                said = squash(answer)
        except Exception:
            said = ""
        if not said:
            try:
                said = squash(session.page_refusal_top() or "")
            except Exception:
                said = ""
        if said:
            trace.write("refusal at %s: %s" % (where, said))
        return said

    def _refused(where, said):
        return CDPError("eBay refused the variations (%s) - the page said: %s"
                        % (where, said))

    phases = []

    def _rows_now(where):
        """The combinations table's row count at this step - the bisect
        that says which press, if any, emptied the grid (report-25:
        zero from the first look to the last, so nothing built rows)."""
        try:
            diag = ac("gridDiagnosis", "", attribute, timeout=10.0) or {}
            rows = diag.get("rows") if isinstance(diag, dict) else None
        except Exception:
            rows = None
        if not isinstance(rows, int):
            rows = -1
        phases.append("%s=%d" % (where, rows))
        trace.write("grid rows %s: %d" % (where, rows))
        return rows

    try:
        if session is None:
            url = report["template"]
            if not url:
                raise CDPError("The Variations template URL is not set. Add it "
                               "in User Settings (eBay card set handoff) - that "
                               "is the page these card choices are typed into.")
            say("Opening a window Alex Collect can type into…")
            session = open_session(base, settings, url, progress=say, executable=executable)
        report["browser"] = getattr(session, "browser", "") or ""
        _step(report, "open", True, report["browser"] or "browser", say)

        ready = None
        last_problem, repeats = "", 0
        challenged = False
        for attempt in range(READY_TRIES):
            #  The script is (re)installed every attempt: a page that is
            #  still loading replaces the context it was given, and the
            #  first real navigation would take ``__ac`` with it.
            try:
                ensure()
                badge_live = True
                ready = ac("ready", timeout=15.0)
                last_problem, repeats = "", 0
            except Exception as exc:
                ready = None
                problem = squash(exc)
                repeats = repeats + 1 if problem == last_problem else 0
                last_problem = problem
                #  A connection that has gone away answers the same way
                #  every time: retrying it for a minute helps nobody, and
                #  its own words are what the report should carry.
                if repeats >= 5:
                    break
            if isinstance(ready, dict):
                challenged = bool(ready.get("challenge"))
            if isinstance(ready, dict) and ready.get("ready"):
                break
            if challenged and attempt % 4 == 0:
                say("eBay is checking the browser - waiting for the "
                    "listing form…")
            elif attempt % 4 == 0:
                say("Waiting for the eBay listing form to load…")
            sleep(READY_INTERVAL)
        if not (isinstance(ready, dict) and ready.get("ready")):
            if challenged:
                raise CDPError(
                    "eBay is showing a verification page (splashui/challenge) "
                    "instead of the listing form. Complete it in the open "
                    "window, then run Fill again")
            raise CDPError("the eBay page did not finish loading - open the "
                           "template yourself and run Fill again"
                           + (": %s" % last_problem if last_problem else ""))
        _step(report, "wait", True, "", say)

        #  One more installation before the page is touched: a redirect
        #  after the load event would have taken the script with it.
        ensure()

        #  The listing form's own sections, before Edit variations
        #  covers them (3.90): the title the builder was given, the
        #  item specifics every card in this run shares, and the
        #  description's sentence with this run's count, year, brand
        #  and sport. The form lives in the editor's frame - step into
        #  it now, or ask the page itself.
        try:
            if session.enter_form():
                trace.write("the listing form's frame answered")
            else:
                trace.write("no form frame yet - asking the page itself")
        except Exception as exc:
            trace.write("form frame: %s" % squash(exc))
        try:
            scan = ac("formScan", timeout=15.0) or {}
        except Exception:
            scan = {}
        if isinstance(scan, dict) and isinstance(scan.get("entries"), list):
            trace.write("form: title=%r entries=%s description=%s" % (
                squash(scan.get("title"))[:60],
                [(squash(e.get("label"))[:24], squash(e.get("value"))[:24])
                 for e in scan.get("entries") if isinstance(e, dict)][:10],
                bool(scan.get("description"))))
        title_ok = True
        if squash(title):
            try:
                tans = ac("setListingTitle", squash(title)[:80],
                          timeout=20.0) or {}
            except Exception as exc:
                tans = {"ok": False, "reason": squash(exc)}
            if isinstance(tans, dict) and tans.get("ok"):
                report["counts"]["title"] = 1
                trace.write("title set: %s" % squash(tans.get("value"))[:80])
            else:
                title_ok = False
                reason = squash((tans or {}).get("reason")
                                if isinstance(tans, dict) else "")                     or "the box refused it"
                _manual(report, "Set the listing title yourself: %s (%s)"
                        % (squash(title)[:80], reason))
                trace.write("title not set: %s" % reason)
        shared = set_facts(rows, settings)
        specifics = list(shared.get("specifics") or [])
        report["counts"]["specifics_wanted"] = len(specifics)
        specific_set, specific_refused = 0, 0
        for slabel, svalue in specifics:
            say("Item specific: %s = %s" % (slabel, svalue))
            try:
                sans = ac("setSpecific", slabel, svalue, timeout=20.0) or {}
            except Exception as exc:
                sans = {"ok": False, "reason": squash(exc)}
            if isinstance(sans, dict) and not sans.get("ok") and sans.get("opened"):
                sleep(0.8)
                try:
                    sans = ac("specificChoose", slabel, svalue,
                              timeout=15.0) or {}
                except Exception as exc:
                    sans = {"ok": False, "reason": squash(exc)}
            if isinstance(sans, dict) and sans.get("ok"):
                specific_set += 1
                trace.write("specific %s set" % slabel)
            elif isinstance(sans, dict) and sans.get("refused"):
                specific_refused += 1
                _manual(report, "Set %s to %s yourself (%s)"
                        % (slabel, svalue,
                           squash(sans.get("reason")) or "the entry refused it"))
                trace.write("specific %s refused: %s"
                            % (slabel, squash(sans.get("reason"))))
            else:
                trace.write("specific %s: %s" % (
                    slabel, squash((sans or {}).get("reason")
                                   if isinstance(sans, dict) else "")
                    or "not on the page"))
        report["counts"]["specifics"] = specific_set
        try:
            dans = ac("rewriteDescription", len(rows),
                      shared.get("year") or "", shared.get("brand") or "",
                      shared.get("sport") or "", timeout=20.0) or {}
        except Exception as exc:
            dans = {"ok": False, "reason": squash(exc)}
        if isinstance(dans, dict) and dans.get("ok"):
            report["counts"]["description"] = 1
            trace.write("description: %s" % squash(dans.get("after") or
                                                   "updated")[:140])
        else:
            trace.write("description: %s" % squash(
                (dans or {}).get("reason") if isinstance(dans, dict) else "")
                or "not on the page")
        detail_bits = []
        if squash(title):
            detail_bits.append("title " + ("set" if title_ok else "left for you"))
        if specifics:
            detail_bits.append("%d of %d specifics" % (specific_set,
                                                      len(specifics)))
        if report["counts"]["description"]:
            detail_bits.append("description updated")
        _step(report, "details",
              title_ok and specific_refused == 0,
              "; ".join(detail_bits) or "nothing to set", say)

        opened = False
        entered = ""
        clicks = 0
        followed = 0
        for attempt in range(OPEN_TRIES):
            try:
                if ac("inVariations", timeout=15.0):
                    opened = True
                    break
            except Exception:
                pass
            if attempt % 2 == 0:
                say("Looking for Edit variations on the page…")
            clicked = {}
            try:
                clicked = ac("openVariations", timeout=15.0) or {}
            except Exception:
                #  The page may have navigated and taken the script with it:
                #  put it back and let the next attempt ask again.
                try:
                    ensure()
                except Exception:
                    pass
            if clicked.get("ok"):
                clicks += 1
                entered = "clicked %s" % (clicked.get("clicked")
                                          or "Edit variations")
                #  The dialog opens *after* the click: poll for it before
                #  anything is pressed again - a second click on a dialog
                #  that is on its way in would toggle it shut, and a dialog
                #  that never comes must not be clicked at forty times over.
                for _poll in range(8):
                    sleep(0.3)
                    try:
                        if ac("inVariations", timeout=15.0):
                            opened = True
                            break
                    except Exception:
                        #  The page navigated away under the script: put it
                        #  back and keep asking.
                        try:
                            ensure()
                        except Exception:
                            pass
                if opened:
                    break
                #  The click may have opened the editor as its own page.
                #  Going there is the point; clicking again here is not.
                if followed < 2:
                    moved = follow_page(session)
                    if moved is not None:
                        trace.write("the click opened its own page: %s"
                                    % (moved.target.get("url") or ""))
                        say("Following the page the click opened…")
                        session = moved
                        followed += 1
                        try:
                            ensure()
                        except Exception:
                            pass
                        continue
            #  Nothing new on top: the editor may be in an embedded frame
            #  the top document cannot reach into (another origin - the
            #  shell is ours, the fields are not). CDP can; go there.
            try:
                in_frame = session.enter_editor()
            except Exception as exc:
                in_frame = False
                trace.write("frame entry raised: %s" % squash(exc))
            if in_frame:
                trace.write("the editor is served in the page's embedded frame")
                say("Typing into the editor's own frame…")
                continue
            problem = getattr(session, "enter_problem", "") or ""
            trace.write("frame entry: %s" % (problem or "no editor frame"))
            if clicked.get("ok") and clicks >= 5:
                break
            sleep(OPEN_INTERVAL)
        if not opened:
            try:
                opened = bool(ac("inVariations", timeout=15.0))
            except Exception:
                opened = False
        if not opened:
            raise CDPError("Edit variations could not be found on the page - "
                           "open it by hand and run Fill again")
        _step(report, "variations", True, entered or "already open", say)

        answer = ac("ensureAttribute", attribute, timeout=30.0) or {}
        if not answer.get("ok"):
            raise CDPError("the attribute %r could not be created (%s). Create it "
                           "in the editor yourself, then run Fill again - the card "
                           "choices were not entered."
                           % (attribute, answer.get("reason") or "no field found"))
        _step(report, "attribute", True, answer.get("strategy", ""), say)
        _rows_now("open")

        #  The attribute the template arrives with holds the previous
        #  set's values - what the combinations would multiply the new
        #  cards by. They go now, while the editor is open and before
        #  anything new is typed: one click per value, each on a control
        #  whose words are exactly "Remove <value> option" inside this
        #  attribute's own panel, and never anything else on the page.
        #  The attribute itself stays - the new cards go into it. One of
        #  the template's values stays standing until the new cards are
        #  in (report-22): a save with no values in it is what leaves a
        #  listing eBay refuses variations on afterwards - "the original
        #  listing did not include them. To use variations, create a new
        #  listing."
        answer = ac("clearOptions", attribute, {"keep": 1}, timeout=90.0) or {}
        if not answer.get("ok"):
            raise CDPError("the values already in %r could not be deleted "
                           "(%s). Delete them in the editor yourself, then run "
                           "Fill again - the card choices were not entered."
                           % (attribute, answer.get("reason") or "no control found"))
        caught = _save_watch("the attribute door")
        if caught:
            raise _refused("the attribute door", caught)
        cleared = int(answer.get("removed") or 0)
        kept = [squash(item) for item in (answer.get("kept") or [])
                if squash(item)]
        cleanup_detail = ((("deleted %d value%s the template had"
                            % (cleared, "s" if cleared != 1 else ""))
                           + (", kept %d until the new cards are in" % len(kept)
                              if kept else ""))
                          if cleared else "the attribute had no values to delete")
        for note in (answer.get("notes") or []):
            #  A refused door-Save is the first sentence the page
            #  answered with (report-23: the toast died before any
            #  later step looked) - it belongs in the step, not just
            #  the trace.
            if squash(note).startswith("the page said:"):
                cleanup_detail += "; " + squash(note)[:220]
        _step(report, "cleanup", True, cleanup_detail, say)
        _rows_now("cleanup")

        def _enter(label):
            #  One card choice, one full attempt: page script first, then
            #  the browser's own keys when the editor did not take it.
            answer = ac("addValue", label, timeout=60.0) or {}
            if (not answer.get("ok")) and answer.get("retry"):
                trace.write("typing it again with the browser's own keys: %s"
                            % label)
                answer = _trusted_retry(session, ac, label, answer)
            return answer

        present, refused, newly, skipped = [], [], 0, 0
        listed_hits = []
        edit_pressed = False
        for number, row in enumerate(rows, 1):
            label = squash(row.get("label"))
            say("Card choice %d of %d: %s" % (number, len(rows), label))
            if number % 10 == 0:
                caught = _save_watch("the values loop")
                if caught:
                    raise _refused("the values loop", caught)
            try:
                answer = _enter(label)
            except Exception as exc:
                answer = {"ok": False, "reason": squash(exc)}
            if (not answer.get("ok") and not edit_pressed and
                    _box_is_dead(answer.get("box"))):
                #  The box is on the page and takes nothing (report-18:
                #  forty card choices, zero landed): the section is in
                #  view mode. Press its Edit once, the way the seller
                #  does, and give this value another go before the run
                #  moves on.
                edit_pressed = True
                say("The value box is not taking text - pressing the section's Edit…")
                try:
                    pressed = ac("pressAttributeEdit", timeout=10.0) or {}
                except Exception:
                    pressed = {}
                if pressed.get("ok"):
                    try:
                        answer = _enter(label)
                    except Exception as exc:
                        answer = {"ok": False, "reason": squash(exc)}
            if answer.get("ok"):
                present.append(label)
                if answer.get("listed"):
                    listed_hits.append(label)
                if answer.get("skipped"):
                    skipped += 1
                else:
                    newly += 1
            else:
                refused.append((label, answer.get("reason") or "the editor refused it"))
        if refused:
            #  The editor answers slowly right after the values it had
            #  were deleted (report-15: the first four never landed while
            #  the panel was still re-rendering). Everything still missing
            #  gets one more full attempt before the run calls it refused.
            say("%d card choice%s not on the page yet - trying again"
                % (len(refused), "s" if len(refused) != 1 else ""))
            again = []
            for label, reason in refused:
                try:
                    answer = _enter(label)
                except Exception as exc:
                    answer = {"ok": False, "reason": squash(exc)}
                if answer.get("ok"):
                    present.append(label)
                    if answer.get("listed"):
                        listed_hits.append(label)
                    if answer.get("skipped"):
                        skipped += 1
                    else:
                        newly += 1
                else:
                    again.append((label, answer.get("reason") or reason))
            refused = again
        for label, reason in refused:
            _manual(report, "Card choice %s was not entered: %s" % (label, reason))
        report["counts"]["values"] = newly
        report["counts"]["values_skipped"] = skipped
        report["counts"]["values_failed"] = len(refused)
        #  Only a value with its own delete control is provably in the
        #  listing's list - the typeahead's echo has none (report-23:
        #  forty "entered" answers the run could not tell apart).
        report["counts"]["values_listed"] = len(listed_hits)
        values_ok = not refused
        _step(report, "values", values_ok,
              "%d entered, %d already there, %d failed; %d with their "
              "delete control shown"
              % (newly, skipped, len(refused), len(listed_hits)), say)
        if not present:
            raise CDPError("no card choices were entered - check the variations "
                           "dialog on screen and run Fill again")
        _rows_now("values")

        #  The template's last value goes now that the new cards are in -
        #  exactly that one, nothing else (clearOptions' ``only``), so the
        #  attribute carried values through every moment a save could land
        #  (report-22) and holds only the forty when the next one does.
        if kept:
            say("Deleting the last of the template's values…")
            trace.write("clearOptions only=%r" % (kept,))
            last = ac("clearOptions", attribute, {"only": kept},
                      timeout=60.0) or {}
            if not last.get("ok"):
                raise CDPError("the last of the template's values could not be "
                               "deleted (%s). Delete it in the editor yourself, "
                               "then run Fill again - the card choices were "
                               "not entered."
                               % (last.get("reason") or "no control found"))
            trace.write("the template's last values are gone")

        #  The seller's own last step before the grid: Save ("…type →
        #  save", report-16). With the Edit-first door no panel is open
        #  to carry one anymore, and nothing else committed the forty
        #  to the listing (report-25: values listed 40, zero rows, no
        #  refusal anywhere - the commit itself was missing). A bare
        #  Save in the editor only; the refusal, if this is the draw,
        #  is caught on both documents right after the press.
        save_answer = ac("pressSectionSave", timeout=15.0) or {}
        if save_answer.get("ok"):
            trace.write("the editor's Save pressed (%s)"
                        % squash(save_answer.get("clicked") or ""))
            caught = _save_watch("the editor's Save")
            if caught:
                raise _refused("the editor's Save", caught)
        else:
            trace.write("no editor Save: %s"
                        % squash(save_answer.get("reason") or ""))
        _rows_now("saved")

        #  A value that is actually on the page, not the first row of the
        #  template: report-15 waited on a card choice that had failed to
        #  enter and never saw the grid that was in front of it.
        sample = present[0]
        opened = ac("toGrid", sample, timeout=30.0) or {}
        if not opened.get("ok"):
            raise CDPError("the variation combinations did not open (%s)"
                           % (opened.get("reason") or "no control found"))
        caught = squash(opened.get("pageSaid") or "")
        if not caught:
            caught = _save_watch("Continue")
        if caught:
            raise _refused("Continue", caught)
        #  A dialog that was advanced with Apply or Done has already saved
        #  the variations: pressing Apply again at the end would be pressing
        #  a button that is no longer there.
        committed = opened.get("action") in ("apply", "done")
        #  The combinations can take a moment to build after the click; wait
        #  for the grid itself rather than assuming the click was enough.

        def _grid_builds():
            #  The rebuild is server-side (report-16 answered nothing in
            #  five seconds): give it fifteen, reading the grid itself.
            #  The wait ticks out loud (report-17: thirty silent seconds
            #  is what made the seller click Edit mid-run).
            for _attempt in range(15):
                say("Waiting for the combinations table… %ds" % (_attempt + 1))
                caught = _save_watch("the grid wait")
                if caught:
                    raise _refused("the grid wait", caught)
                try:
                    if ac("gridReady", sample, timeout=15.0):
                        return True
                except Exception:
                    pass
                sleep(1.0)
            return False

        grid_ready = _grid_builds()
        _rows_now("after Continue")
        applied = {}
        if not grid_ready and not committed:
            #  Continue and Update variations both come back with an
            #  "Add variation attribute" prompt and zero rows (report-20):
            #  Apply is the button that commits the values to the
            #  listing, and nothing rebuilds until the listing has them.
            applied = ac("applyVariations", timeout=15.0) or {}
            if applied.get("ok"):
                trace.write("applied the variations so the page has them")
                committed = True
                grid_ready = _grid_builds()
        rebuild = {}
        if not grid_ready:
            #  The page keeps the combinations the template had until it
            #  is told to rebuild them from the values just entered
            #  (report-15: forty stale rows, no row for any new value).
            rebuild = ac("updateVariations", sample, timeout=20.0) or {}
            if rebuild.get("ok"):
                trace.write("asked the page to rebuild the combinations")
                caught = squash(rebuild.get("pageSaid") or "")
                if not caught:
                    caught = _save_watch("Update variations")
                if caught:
                    raise _refused("Update variations", caught)
                grid_ready = _grid_builds()
                _rows_now("after Update")
        if not grid_ready:
            seen = {}
            try:
                seen = ac("gridDiagnosis", sample, attribute,
                          timeout=10.0) or {}
            except Exception:
                seen = {}
            #  The seller's own last click: the listing form's Save.
            #  The refusal they quoted comes from THERE - pressed here,
            #  both documents are watched while it lands, and the
            #  listing form's own words are read back either way.
            top_save = ""
            try:
                top_save = session.press_top_save()
            except Exception:
                top_save = ""
            caught = ""
            if top_save:
                trace.write("the listing form's Save pressed: %s" % top_save)
                for _tick in range(6):
                    sleep(0.8)
                    caught = _save_watch("the listing form's Save")
                    if caught:
                        break
            else:
                trace.write("no bare Save on the listing form")
            if caught:
                raise _refused("the listing form's Save", caught)
            state_note = ""
            try:
                state = session.page_state_top() or {}
                if isinstance(state, dict):
                    bits = []
                    if squash(state.get("refusal")):
                        bits.append("refusal: " + squash(state["refusal"]))
                    snip = squash(state.get("variation"))
                    #  The top document's config JSON carries the word
                    #  too (report-26: '"a11yCloseText":"Close"}},"msku"'):
                    #  only a plain-text context belongs in the note.
                    if snip and '"' not in snip and "{" not in snip:
                        bits.append(snip)
                    if bits:
                        state_note = "; listing form: " + " | ".join(bits)[:300]
            except Exception:
                state_note = ""
            raise CDPError("the variation combinations did not appear on the page"
                           + _grid_note(seen, opened, rebuild, phases)
                           + state_note)
        _step(report, "grid", True, opened.get("strategy") or opened.get("clicked", ""), say)

        for number, row in enumerate(rows, 1):
            label = squash(row.get("label"))
            say("Row %d of %d: %s" % (number, len(rows), label))
            for field, key in (("sku", "sku"), ("price", "price"), ("quantity", "quantity")):
                value = squash(row.get(key))
                if not value:
                    report["counts"]["fields_failed"] += 1
                    _manual(report, "%s: no %s to enter" % (label, field))
                    continue
                try:
                    answer = ac("setCell", label, field, value, timeout=60.0) or {}
                except Exception as exc:
                    answer = {"ok": False, "reason": squash(exc)}
                if answer.get("ok"):
                    report["counts"]["fields"] += 1
                else:
                    report["counts"]["fields_failed"] += 1
                    _manual(report, "%s: %s was not filled (%s)"
                            % (label, field, answer.get("reason") or "the cell refused it"))
        _step(report, "fields", report["counts"]["fields_failed"] == 0,
              "%d of %d filled" % (report["counts"]["fields"],
                                   report["counts"]["fields_wanted"]), say)

        if photos:
            wanted = photo_plan(rows)
            if wanted:
                folder = Path(base) / PHOTO_DIR
                files, problems = fetch_photos(wanted, folder, progress=say, get=get)
                for problem in problems:
                    _manual(report, "Photo could not be downloaded: %s" % problem)
                #  The grid's photo cells are a bare <img> of the
                #  template's photo while the "Add variation photos"
                #  section still says "Use default photos" (report-28:
                #  no control in the cell at all). Point it at the
                #  attribute first - and put it back below if not one
                #  photo lands, so the listing never ends worse.
                pick = {}
                try:
                    pick = ac("setPhotoSource", attribute, timeout=15.0) or {}
                except Exception:
                    pick = {}
                picked = isinstance(pick, dict) and bool(pick.get("ok"))
                panel_scanned = False
                handle_scanned = False
                if picked:
                    trace.write("photo section on %s (%s)"
                                % (attribute,
                                   squash(pick.get("strategy") or "")))
                    #  After the settle: the rows the bounce owed are
                    #  built on the change, and the first capture
                    #  (report-31) came back before they rendered.
                    sleep(0.8)
                    #  A NATIVE change is what builds the section's
                    #  list (report-33: rows:0 - the DOM said Cards,
                    #  the list never came). A real mouse focuses the
                    #  select and the arrow keys walk it up and back
                    #  down, so the browser fires the change itself.
                    try:
                        geo = ac("boxFor", "#msku-photos_options",
                                 timeout=10.0)
                    except Exception:
                        geo = None
                    if (isinstance(geo, dict) and geo.get("w", 0) > 0):
                        try:
                            session.click_at(
                                geo["x"] + geo["w"] / 2.0,
                                geo["y"] + geo["h"] / 2.0)
                            session.press_key("ArrowUp")
                            session.press_key("ArrowDown")
                            session.press_key("Enter")
                            trace.write("select driven with a real mouse "
                                        "and arrow keys")
                        except Exception:
                            trace.write("native select drive failed - "
                                        "the scripted change stands")
                        sleep(0.8)
                    try:
                        sec = ac("photoSectionEvidence", timeout=10.0)
                    except Exception:
                        sec = ""
                    if isinstance(sec, str) and sec:
                        trace.write("photo section html: %s" % sec)
                else:
                    trace.write("photo section: %s" % squash(
                        (pick.get("reason") if isinstance(pick, dict)
                         else "") or "not found"))
                for index in sorted(files):
                    paths = files[index]
                    label = squash(rows[index].get("label"))
                    say("Photos for %s" % label)
                    attached = False
                    def _press(sel, how):
                        #  A click that owes the page nothing - no
                        #  chooser wait - trusted where the target
                        #  allows it (report-33).
                        trace.write("press %s: %s" % (how, sel))
                        try:
                            geo = ac("boxFor", sel, timeout=10.0)
                        except Exception:
                            geo = None
                        if (isinstance(geo, dict)
                                and geo.get("w", 0) > 0
                                and geo.get("h", 0) > 0):
                            try:
                                session.click_at(
                                    geo["x"] + geo["w"] / 2.0,
                                    geo["y"] + geo["h"] / 2.0)
                                return True
                            except Exception:
                                pass
                        try:
                            r = ac("clickSelector", sel, timeout=15.0)
                            return (isinstance(r, dict)
                                    and r.get("ok") is True)
                        except Exception:
                            return False

                    def _counted(lbl):
                        #  The row's own counter - "(0/12 photos)" - is
                        #  what the uploader increments when photos land.
                        for _wait in range(4):
                            sleep(1.5)
                            cnt = ""
                            try:
                                cnt = ac("variationPhotos", lbl,
                                         timeout=10.0)
                            except Exception:
                                cnt = ""
                            if (isinstance(cnt, str) and cnt.strip()
                                    and cnt.strip() != "0"):
                                trace.write("variation shows %s photos"
                                            % cnt.strip())
                                return True
                        trace.write("the uploader never counted a photo")
                        return False

                    def _pic_upload(lbl, paths, urls):
                        #  The uploader frame (report-34): the section
                        #  builds an lstng/picupload iframe, and the
                        #  dropzone, "upload from computer" and "upload
                        #  from the web" all live inside it - a frame of
                        #  its own, with our script's world in it.
                        try:
                            ok = session.enter_picupload()
                        except Exception:
                            ok = False
                        if not ok:
                            trace.write("picupload frame: not reached")
                            return False
                        ctx = getattr(session, "pic_context", None)
                        try:
                            scan = ac("picScan", timeout=15.0, context=ctx)
                        except Exception:
                            scan = ""
                        if isinstance(scan, str) and scan:
                            trace.write("picupload: %s" % scan)
                        fin = ""
                        try:
                            fin = ac("anyFileInput", timeout=10.0,
                                     context=ctx)
                        except Exception:
                            fin = ""
                        if isinstance(fin, str) and fin:
                            try:
                                hand = session.node_id(fin, timeout=15.0,
                                                       context=ctx)
                            except Exception:
                                hand = None
                            if hand:
                                try:
                                    session.set_files(files=paths,
                                                      object_id=hand)
                                    trace.write(
                                        "photos handed to the uploader "
                                        "frame: %s" % _brief(paths))
                                    if _counted(lbl):
                                        return True
                                except Exception:
                                    pass
                        websel = ""
                        try:
                            websel = ac("uploadFromWeb", timeout=10.0,
                                        context=ctx)
                        except Exception:
                            websel = ""
                        if not (isinstance(websel, str) and websel):
                            trace.write("picupload: no file input and "
                                        "no web control")
                            return False
                        try:
                            ac("clickSelector", websel, timeout=15.0,
                               context=ctx)
                            trace.write("pic web pressed")
                        except Exception:
                            trace.write("pic web: nothing to press")
                            return False
                        sleep(1.0)
                        wres = {}
                        try:
                            wres = ac("webImport", urls, timeout=25.0,
                                      context=ctx)
                        except Exception:
                            wres = {}
                        trace.write("pic web import: %s" % str(wres)[:400])
                        if isinstance(wres, dict) and wres.get("ok"):
                            if _counted(lbl):
                                return True
                        return False

                    def _chooser_attach(sel, how):
                        #  Click a control with the chooser window open
                        #  and hand it the files when it raises one
                        #  (report-27's machinery, shared by every
                        #  control that opens a picker).
                        trace.write("answer the file chooser for %s (%s)"
                                    % (label, how))
                        if session.chooser(True) is False:
                            trace.write("chooser intercept refused - "
                                        "clicking without it")
                        try:
                            #  A trusted mouse where the target allows one
                            #  (report-31: the DOM click landed and
                            #  raised nothing); boxFor also hovers the
                            #  control first, the way a person would.
                            clicked = False
                            try:
                                geo = ac("boxFor", sel, timeout=15.0)
                            except Exception:
                                geo = None
                            if (isinstance(geo, dict)
                                    and geo.get("safe")
                                    and geo.get("w", 0) > 0
                                    and geo.get("h", 0) > 0):
                                cx = geo["x"] + geo["w"] / 2.0
                                cy = geo["y"] + geo["h"] / 2.0
                                try:
                                    session.click_at(cx, cy)
                                    clicked = True
                                    trace.write("trusted click at "
                                                "%.0f,%.0f" % (cx, cy))
                                except Exception:
                                    clicked = False
                            if not clicked:
                                ac("clickSelector", sel, timeout=20.0)
                            node = session.wait_chooser(timeout=6.0)
                            trace.write("\u2190 chooser %s" % (
                                "a file input" if node is not None
                                else "no dialog"))
                            if node is not None:
                                session.set_files(backend_node=node,
                                                  files=paths)
                                return True
                            s2 = ac("anyFileInput", timeout=15.0)
                            if isinstance(s2, str) and s2:
                                session.set_files(selector=s2, files=paths)
                                return True
                            return False
                        except Exception:
                            return False
                        finally:
                            session.chooser(False)
                    try:
                        selector = ac("fileInput", label, timeout=20.0)
                        if selector:
                            hand = session.node_id(selector)
                            if hand:
                                session.set_files(files=paths,
                                                  object_id=hand)
                                trace.write("photos handed to the file "
                                            "input: %s" % _brief(paths))
                                attached = True
                    except Exception:
                        attached = False
                    if not attached:
                        #  The section's own option row (report-29: the
                        #  dropdown was already on the attribute and the
                        #  grid cells stayed bare images): its file
                        #  input is a direct hand, its Upload control a
                        #  chooser click.
                        handle = {}
                        row_selected = True
                        try:
                            handle = ac("photoHandleFor", label,
                                        timeout=15.0) or {}
                        except Exception:
                            handle = {}
                        if isinstance(handle, dict) and handle.get("ok"):
                            hsel = handle.get("selector")
                            hkind = squash(handle.get("kind"))
                            hhtml = squash(handle.get("html") or "")
                            hctrl = squash(handle.get("control") or "")
                            if hhtml or hctrl:
                                trace.write(
                                    "value handle: %s control=%s box=%s"
                                    % (hkind, hctrl, hhtml))
                            if isinstance(hsel, str) and hsel:
                                if hkind == "input":
                                    try:
                                        hand = session.node_id(hsel)
                                        if hand:
                                            session.set_files(files=paths,
                                                              object_id=hand)
                                            trace.write("photos handed to "
                                                        "the option's own "
                                                        "input")
                                            attached = True
                                    except Exception:
                                        attached = False
                                else:
                                    if handle.get("primary"):
                                        #  The seller clicks each
                                        #  variation in turn before
                                        #  assigning photos (report-35:
                                        #  all six landed on The Champs
                                        #  - the other rows were never
                                        #  selected). Press the row the
                                        #  way a mouse does, read which
                                        #  row holds the select class,
                                        #  and if it did not move, a
                                        #  real mouse at the row's
                                        #  main-frame position tries
                                        #  once.
                                        row_selected = False
                                        try:
                                            sres = ac("selectVariation",
                                                      label,
                                                      timeout=15.0)
                                        except Exception:
                                            sres = {}
                                        if isinstance(sres, dict):
                                            trace.write(
                                                "row select: selected=%s "
                                                "moved=%s" % (
                                                    squash(sres.get(
                                                        "selected"))[:60],
                                                    sres.get("moved")))
                                            row_selected = bool(
                                                sres.get("moved"))
                                            if (not row_selected
                                                    and sres.get("selector")):
                                                try:
                                                    if session.click_trusted(
                                                            sres["selector"]):
                                                        trace.write(
                                                            "trusted click "
                                                            "on the row")
                                                except Exception:
                                                    pass
                                                try:
                                                    st = ac(
                                                        "variationState",
                                                        label,
                                                        timeout=10.0)
                                                except Exception:
                                                    st = {}
                                                if isinstance(st, dict):
                                                    trace.write(
                                                        "row state: "
                                                        "selected=%s "
                                                        "moved=%s" % (
                                                            squash(st.get(
                                                                "selected"))[:60],
                                                            st.get("moved")))
                                                    row_selected = bool(
                                                        st.get("moved"))
                                        if not row_selected:
                                            trace.write(
                                                "row not selected - "
                                                "holding photos back")
                                    else:
                                        attached = _chooser_attach(
                                            hsel, "value")
                                    if not attached and not handle.get("primary"):
                                        #  The click may have opened the
                                        #  panel that carries the input
                                        #  (report-31: no chooser came).
                                        again = {}
                                        try:
                                            again = ac("photoHandleFor",
                                                       label,
                                                       timeout=15.0) or {}
                                        except Exception:
                                            again = {}
                                        rsel = (again.get("selector")
                                                if isinstance(again, dict)
                                                else None)
                                        if (isinstance(again, dict)
                                                and again.get("ok")
                                                and squash(again.get("kind")) == "input"
                                                and isinstance(rsel, str)
                                                and rsel):
                                            try:
                                                hand = session.node_id(rsel)
                                                if hand:
                                                    session.set_files(
                                                        files=paths,
                                                        object_id=hand)
                                                    trace.write(
                                                        "photos handed after "
                                                        "the panel opened")
                                                    attached = True
                                            except Exception:
                                                attached = False
                                if (not attached and not handle_scanned
                                        and not handle.get("primary")):
                                    #  What the handle's click opened -
                                    #  a row menu, the photos area -
                                    #  before anything else touches it.
                                    handle_scanned = True
                                    try:
                                        hscan = ac("photoPanelScan",
                                                   timeout=10.0)
                                    except Exception:
                                        hscan = ""
                                    if isinstance(hscan, str) and hscan:
                                        trace.write("after handle: %s"
                                                    % hscan)
                    if not attached:
                        #  Then the row's own photo control, and the
                        #  toolbar's "Upload from computer" if the row's
                        #  click opened the photos panel without one.
                        for attempt in ("row", "upload"):
                            if attached:
                                break
                            try:
                                which = ("photoButton" if attempt == "row"
                                         else "uploadButton")
                                button = ac(which, label, timeout=20.0)
                            except Exception:
                                button = ""
                            if not isinstance(button, str) or not button:
                                continue
                            attached = _chooser_attach(button, attempt)
                    if not attached:
                        #  The manual flow (report-33): click the
                        #  variation, then "upload from the web"
                        #  opens Import from web - URL 1, Add
                        #  additional, Done. The URLs are ours; no
                        #  chooser, no explorer.
                        try:
                            websel = ac("uploadFromWeb", timeout=10.0)
                        except Exception:
                            websel = ""
                        if isinstance(websel, str) and websel:
                            trace.write("upload from the web: %s" % websel)
                            urls = [u for i, u in wanted if i == index]
                            if _press(websel, "web"):
                                sleep(1.0)
                                try:
                                    wres = ac("webImport", urls,
                                              timeout=25.0)
                                except Exception:
                                    wres = {}
                                trace.write("web import: %s" %
                                            str(wres)[:400])
                                if (isinstance(wres, dict)
                                        and wres.get("ok")):
                                    sleep(1.5)
                                    try:
                                        ev2 = ac("photoEvidence", label,
                                                 timeout=10.0)
                                    except Exception:
                                        ev2 = ""
                                    if (isinstance(ev2, str) and ev2
                                            and "set_id=880000500F"
                                            not in ev2):
                                        attached = True
                                        trace.write(
                                            "photos imported from "
                                            "the web")
                                    else:
                                        trace.write(
                                            "web import ran but the "
                                            "cell still shows the "
                                            "default")
                    if not attached and row_selected:
                        #  The uploader frame (report-34): the section
                        #  builds an lstng/picupload iframe - the
                        #  dropzone and both upload paths live there.
                        #  Only with the row SELECTED (report-35: all
                        #  six photos landed on The Champs).
                        urls = [u for i, u in wanted if i == index]
                        attached = _pic_upload(label, paths, urls)
                    if not attached:
                        #  What the photo cell actually holds - the
                        #  control itself, for the next report.
                        try:
                            cell_html = ac("photoEvidence", label, timeout=10.0)
                        except Exception:
                            cell_html = ""
                        if isinstance(cell_html, str) and cell_html:
                            trace.write("photo cell: %s" % cell_html)
                        if not panel_scanned:
                            panel_scanned = True
                            try:
                                scan = ac("photoPanelScan", timeout=10.0)
                            except Exception:
                                scan = ""
                            if isinstance(scan, str) and scan:
                                trace.write("photo panel: %s" % scan)
                    if attached:
                        report["counts"]["photos"] += len(paths)
                        trace.write("photos attached for %s: %d"
                                    % (label, len(paths)))
                    else:
                        report["counts"]["photos_failed"] += len(paths)
                        trace.write("photos NOT attached for %s" % label)
                        for url in [u for i, u in wanted if i == index]:
                            _manual(report, "Photo for %s: upload it yourself (%s)"
                                    % (label, url))
                if picked and report["counts"]["photos"] == 0:
                    #  Not one landed - put the defaults back so the
                    #  saved listing is never photo-less because of us.
                    try:
                        back = ac("setPhotoSource", "Use default photos",
                                  timeout=10.0)
                        if isinstance(back, dict) and back.get("ok"):
                            trace.write("default photos restored - not one "
                                        "landed")
                    except Exception:
                        pass
            _step(report, "photos", report["counts"]["photos_failed"] == 0,
                  "%d attached, %d left for you" % (report["counts"]["photos"],
                                                    report["counts"]["photos_failed"]), say)
        else:
            _step(report, "photos", True, "skipped", say)

        if committed:
            _step(report, "apply", True, "saved when the combinations opened", say)
        else:
            answer = ac("commit", timeout=30.0) or {}
            if answer.get("ok"):
                _step(report, "apply", True, answer.get("clicked", ""), say)
            else:
                _step(report, "apply", False, answer.get("reason") or "", say)
                _manual(report, "Press Apply in the Edit variations dialog yourself - "
                                "the grid may not keep the values without it")

        #  "ok" means one thing: nothing is left for the seller to do. Every
        #  path that leaves work behind records it in ``manual`` first, so the
        #  two can never disagree.
        report["ok"] = not report["error"] and not report["manual"]
    except Exception as exc:                       # CDPError and anything else
        report["error"] = squash(exc) or exc.__class__.__name__
        _step(report, "stopped", False, report["error"], say)
        session_error = exc
        trace.write(traceback.format_exc())
    badge("")                                      # the corner badge is done either way
    if session is not None and session_error is not None:
        snapshot = None
        try:
            snapshot = session.snapshot()
        except Exception:
            snapshot = None
        if snapshot:
            report["snapshot"] = snapshot
            trace.write("the page showed: %s" % _brief(snapshot, 4000))
    for line in report["manual"]:
        trace.write("left for you: %s" % line)
    trace.write("finished ok=%s error=%s counts=%s"
                % (report["ok"], report["error"] or "-", _brief(report["counts"])))
    _save_report(report, base)
    trace.write("report saved: %s" % (Path(base) / REPORT_FILE))
    return report
