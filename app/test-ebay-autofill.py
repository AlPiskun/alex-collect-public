#!/usr/bin/env python3
"""Offline checks for the browser step that types a card set into eBay.

Three layers are covered without eBay: the wire (a fake DevTools endpoint on
localhost, so the WebSocket client and the request/event plumbing are
exercised for real), the runner (a fake session that answers the page's
functions with canned replies, so every path through ``fill`` - success,
refusal, failure - is checked for what it reports), and the page script
(against node, and against a fixture listing form under jsdom when that is
installed, so the control-finding itself is tested rather than assumed).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import ebay_autofill as af

NODE = shutil.which("node")

#: Where a jsdom install is looked for: an explicit path first, then the
#: usual probe folder. Without it the DOM test skips with a note rather than
#: failing - a Windows machine running the checklist has no node by default.
JSDOM_ENV = "ALEX_COLLECT_NODE_MODULES"


def sample_rows(count=3):
    """Rows shaped the way the builder hands them over."""
    rows = []
    for number in range(1, count + 1):
        rows.append({"label": "Card %d" % number,
                     "sku": "SKU-%d" % number,
                     "price": "%d.50" % (10 + number),
                     "quantity": str(number),
                     "images": ["https://example.com/%d-front.jpg" % number,
                                "https://example.com/%d-back.jpg" % number]})
    return rows


class FakeSession:
    """A page session that answers every call with a canned reply.

    ``responses`` maps a function name to a value: a dict returned as itself
    (copied, so a caller cannot mutate the script), a list popped once per
    call, a callable run with the arguments, or ``None`` for the default
    ``{"ok": True}``. Everything the runner does is recorded in ``calls``.
    """

    def __init__(self, responses=None, browser="Fake Chrome"):
        self.responses = dict(responses or {})
        self.calls = []
        self.browser = browser
        self.chooser_states = []
        self.chooser_node = None
        self.snapshot_calls = 0

    def ac(self, name, *args, timeout=45.0):
        self.calls.append((name, tuple(args)))
        value = self.responses.get(name, None)
        if isinstance(value, list):
            return value.pop(0) if len(value) > 1 else value[0]
        if callable(value):
            return value(*args)
        if isinstance(value, dict):
            return dict(value)
        if value is None:
            return {"ok": True}
        return value

    def ensure_script(self):
        self.calls.append(("init", ({"allow": list(af.ALLOW_CLICK),
                                     "forbid": list(af.FORBIDDEN_CLICK)},)))
        return {"ok": True}

    def node_id(self, selector, timeout=15.0):
        self.calls.append(("node_id", selector))
        return "object:%s" % selector

    def enter_form(self):
        self.calls.append(("enter_form", ()))
        return True

    def enter_editor(self):
        self.calls.append(("enter_editor",))
        self.enter_problem = "no editor frame"
        return False

    def insert_text(self, text):
        self.calls.append(("insert_text", text))

    def press_enter(self):
        self.calls.append(("press_enter",))

    def set_files(self, files=(), selector=None, backend_node=None, object_id=None):
        self.calls.append(("set_files", selector, backend_node, object_id,
                           tuple(files)))

    def chooser(self, enabled):
        self.chooser_states.append(bool(enabled))

    def wait_chooser(self, timeout=6.0):
        return self.chooser_node

    def snapshot(self):
        self.snapshot_calls += 1
        return {"controls": [{"tag": "BUTTON", "text": "List item", "aria": "",
                              "ph": "", "type": ""}], "dialogs": 1}


class Frames:
    """Reading masked client frames off a socket, for the fake endpoint."""

    def __init__(self, sock):
        self.sock = sock

    def read(self, size):
        data = b""
        while len(data) < size:
            chunk = self.sock.recv(size - len(data))
            if not chunk:
                raise EOFError("the client went away")
            data += chunk
        return data

    def frame(self):
        first, second = self.read(2)
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        size = second & 0x7F
        if size == 126:
            size = struct.unpack("!H", self.read(2))[0]
        elif size == 127:
            size = struct.unpack("!Q", self.read(8))[0]
        mask = self.read(4) if masked else b""
        payload = self.read(size)
        if mask:
            payload = bytes(byte ^ mask[index % 4]
                            for index, byte in enumerate(payload))
        return opcode, payload


def server_frame(payload, opcode=0x1, fin=True):
    """A frame a server sends - never masked, the protocol says so."""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    header = bytearray([(0x80 if fin else 0x00) | opcode])
    size = len(payload)
    if size < 126:
        header.append(size)
    elif size < 65536:
        header.append(126)
        header += struct.pack("!H", size)
    else:
        header.append(127)
        header += struct.pack("!Q", size)
    return bytes(header) + payload


class FakeDevTools:
    """A DevTools endpoint on a thread: handshake first, then the script.

    ``handshake=False`` skips the upgrade and lets the script answer the
    raw request itself - that is how a refusal looks on the wire.
    """

    def __init__(self, script, handshake=True):
        self.script = script
        self.handshake = handshake
        self.error = None
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(1)
        self.port = self.listener.getsockname()[1]
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        try:
            connection, _address = self.listener.accept()
            with connection:
                connection.settimeout(15)
                head = b""
                while b"\r\n\r\n" not in head:
                    chunk = connection.recv(4096)
                    if not chunk:
                        return
                    head += chunk
                if self.handshake:
                    match = re.search(rb"Sec-WebSocket-Key: (\S+)", head)
                    key = match.group(1).decode("ascii") if match else ""
                    accept = base64.b64encode(hashlib.sha1(
                        (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                    ).digest()).decode("ascii")
                    connection.sendall((
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        "Sec-WebSocket-Accept: %s\r\n\r\n" % accept).encode("ascii"))
                self.script(connection, Frames(connection))
        except Exception as exc:              # surfaced by the test itself
            self.error = exc
        finally:
            try:
                self.listener.close()
            except OSError:
                pass


class WireTests(unittest.TestCase):
    """The WebSocket client and the request/event plumbing, on a real socket."""

    def connect(self, port):
        socket_obj = af.WebSocket.connect("ws://127.0.0.1:%d/devtools/page/TEST" % port)
        self.addCleanup(socket_obj.close)
        return socket_obj

    def test_request_gets_its_answer_and_events_are_kept(self):
        def script(connection, frames):
            event = json.dumps({"method": "Page.loadEventFired",
                                "params": {"timestamp": 1}})
            half = len(event) // 2
            connection.sendall(server_frame(event[:half], fin=False))
            connection.sendall(server_frame(event[half:], opcode=0x0))
            connection.sendall(server_frame(b"ping-payload", opcode=0x9))
            opcode, payload = frames.frame()
            assert opcode == 0x1, "the client sent a text frame"
            request = json.loads(payload)
            pong_opcode, _pong = frames.frame()
            assert pong_opcode == 0xA, "the client answered the ping with a pong"
            connection.sendall(server_frame(
                json.dumps({"id": request["id"], "result": {"value": 42}})))

        endpoint = FakeDevTools(script)
        connection = af.Connection(self.connect(endpoint.port))
        result = connection.call("Runtime.evaluate", {"expression": "1"})
        self.assertEqual(result, {"value": 42})
        event = connection.wait_event("Page.loadEventFired", timeout=3)
        self.assertEqual(event, {"timestamp": 1})
        self.assertIsNone(endpoint.error)

    def test_a_reply_larger_than_64k_is_read_whole(self):
        big = "x" * 70000

        def script(connection, frames):
            _opcode, payload = frames.frame()
            request = json.loads(payload)
            connection.sendall(server_frame(
                json.dumps({"id": request["id"], "result": {"value": big}})))

        endpoint = FakeDevTools(script)
        connection = af.Connection(self.connect(endpoint.port))
        self.assertEqual(connection.call("Big"), {"value": big})
        self.assertIsNone(endpoint.error)

    def test_an_error_reply_is_named_rather_than_returned(self):
        def script(connection, frames):
            _opcode, payload = frames.frame()
            request = json.loads(payload)
            connection.sendall(server_frame(
                json.dumps({"id": request["id"],
                            "error": {"message": "Permission denied"}})))

        endpoint = FakeDevTools(script)
        connection = af.Connection(self.connect(endpoint.port))
        with self.assertRaisesRegex(af.CDPError, "Permission denied"):
            connection.call("DOM.enable")
        self.assertIsNone(endpoint.error)

    def test_a_refused_handshake_says_the_browser_refused_it(self):
        def script(connection, _frames):
            connection.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")

        endpoint = FakeDevTools(script, handshake=False)
        with self.assertRaisesRegex(af.CDPError, "refused"):
            af.WebSocket.connect("ws://127.0.0.1:%d/devtools/page/X" % endpoint.port)

    def test_a_closed_connection_is_reported_not_silently_empty(self):
        def script(connection, _frames):
            connection.close()

        endpoint = FakeDevTools(script)
        socket_obj = self.connect(endpoint.port)
        with self.assertRaisesRegex(af.CDPError, "closed"):
            socket_obj.recv_text(timeout=5)

    def test_an_event_that_never_arrives_comes_back_as_none(self):
        def script(connection, frames):
            _opcode, payload = frames.frame()
            request = json.loads(payload)
            connection.sendall(server_frame(
                json.dumps({"id": request["id"], "result": {}})))
            # then say nothing at all

        endpoint = FakeDevTools(script)
        connection = af.Connection(self.connect(endpoint.port))
        connection.call("Page.navigate")
        self.assertIsNone(connection.wait_event("Page.loadEventFired", timeout=0.3))


class TabTests(unittest.TestCase):
    """Choosing and opening the tab the fill runs in."""

    def serve(self, targets):
        recorded = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def reply(self, payload):
                body = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                recorded.append(("GET", self.path))
                if self.path.startswith("/json/list"):
                    self.reply(list(targets))
                elif self.path.startswith("/json/new"):
                    query = urllib.parse.urlsplit(self.path).query
                    self.reply({"type": "page",
                                "url": urllib.parse.unquote(query),
                                "webSocketDebuggerUrl": "ws://127.0.0.1/new"})
                else:
                    self.send_error(404)

            def do_PUT(self):
                recorded.append(("PUT", self.path))
                if self.path.startswith("/json/new"):
                    query = urllib.parse.urlsplit(self.path).query
                    self.reply({"type": "page",
                                "url": urllib.parse.unquote(query),
                                "webSocketDebuggerUrl": "ws://127.0.0.1/new"})
                else:
                    self.send_error(404)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1], recorded

    def test_an_open_listing_page_is_used_as_it_stands(self):
        port, _recorded = self.serve([
            {"type": "page", "url": "chrome://newtab",
             "webSocketDebuggerUrl": "ws://127.0.0.1/other"},
            {"type": "page", "url": "https://www.ebay.ca/lstng/template?mode=edit",
             "webSocketDebuggerUrl": "ws://127.0.0.1/the-template"},
        ])
        target = af.ensure_tab(port, "https://www.ebay.ca/lstng/template?mode=edit")
        self.assertEqual(target["webSocketDebuggerUrl"], "ws://127.0.0.1/the-template")

    def test_a_leftover_draft_is_never_taken_over(self):
        #  Run 12:52 readied on the failed run's draft page and clicked
        #  into a dialog that would never load: a page that is not the
        #  template is left alone and a new tab opens on the template.
        port, recorded = self.serve([
            {"type": "page",
             "url": "https://www.ebay.ca/lstng?draftId=5289691966500&mode=SellSimilarItem",
             "webSocketDebuggerUrl": "ws://127.0.0.1/stale"},
        ])
        url = "https://www.ebay.ca/sl/list?itemId=800990450322&mode=SellSimilarItem"
        target = af.ensure_tab(port, url)
        self.assertEqual(target["webSocketDebuggerUrl"], "ws://127.0.0.1/new")
        self.assertEqual(target["url"], url)
        self.assertTrue(any(method in ("PUT", "GET") and path.startswith("/json/new?")
                            for method, path in recorded), recorded)

    def test_the_template_page_opened_by_hand_is_used_as_it_stands(self):
        #  "Open the template yourself and run Fill again" still works:
        #  the same listing's page, in whatever shape eBay left it in.
        port, _recorded = self.serve([
            {"type": "page",
             "url": "https://www.ebay.ca/lstng?itemId=800990450322"
                    "&mode=SellSimilarItem&bltUuid=x",
             "webSocketDebuggerUrl": "ws://127.0.0.1/hand"},
        ])
        url = "https://www.ebay.ca/sl/list?itemId=800990450322&mode=SellSimilarItem"
        target = af.ensure_tab(port, url)
        self.assertEqual(target["webSocketDebuggerUrl"], "ws://127.0.0.1/hand")

    def test_a_page_that_is_not_a_listing_gets_a_new_tab_on_the_template(self):
        port, recorded = self.serve([
            {"type": "page", "url": "https://example.com/",
             "webSocketDebuggerUrl": "ws://127.0.0.1/elsewhere"},
        ])
        url = "https://www.ebay.ca/lstng/template?mode=edit&templateId=6765153012"
        target = af.ensure_tab(port, url)
        self.assertEqual(target["webSocketDebuggerUrl"], "ws://127.0.0.1/new")
        self.assertEqual(target["url"], url)
        self.assertTrue(any(method == "PUT" and path.startswith("/json/new?")
                            for method, path in recorded), recorded)

    def test_the_tab_our_click_opened_is_the_one_followed(self):
        port, _recorded = self.serve([
            {"type": "page", "id": "mine",
             "url": "https://www.ebay.ca/lstng?draftId=1&mode=SellSimilarItem",
             "webSocketDebuggerUrl": "ws://127.0.0.1/mine"},
            {"type": "page", "id": "child", "openerId": "mine",
             "url": "https://www.ebay.ca/lstng?draftId=2&mode=SellSimilarItem",
             "webSocketDebuggerUrl": "ws://127.0.0.1/child"},
        ])
        target = af.find_follow_target(port, {"id": "mine"}, seen={"mine"})
        self.assertEqual(target["id"], "child")

    def test_a_new_listing_page_is_followed_even_without_an_opener(self):
        port, _recorded = self.serve([
            {"type": "page", "id": "mine",
             "url": "https://www.ebay.ca/lstng?draftId=1",
             "webSocketDebuggerUrl": "ws://127.0.0.1/mine"},
            {"type": "page", "id": "fresh",
             "url": "https://www.ebay.ca/lstng?draftId=9&mode=SellSimilarItem",
             "webSocketDebuggerUrl": "ws://127.0.0.1/fresh"},
        ])
        target = af.find_follow_target(port, {"id": "mine"}, seen={"mine"})
        self.assertEqual(target["id"], "fresh")

    def test_a_listing_page_that_was_already_open_is_left_alone(self):
        port, _recorded = self.serve([
            {"type": "page", "id": "mine",
             "url": "https://www.ebay.ca/lstng?draftId=1",
             "webSocketDebuggerUrl": "ws://127.0.0.1/mine"},
            {"type": "page", "id": "old",
             "url": "https://www.ebay.ca/lstng?draftId=0",
             "webSocketDebuggerUrl": "ws://127.0.0.1/old"},
        ])
        self.assertIsNone(af.find_follow_target(port, {"id": "mine"},
                                                seen={"mine", "old"}))

    def test_a_new_tab_that_is_not_a_listing_is_left_alone(self):
        port, _recorded = self.serve([
            {"type": "page", "id": "mine",
             "url": "https://www.ebay.ca/lstng?draftId=1",
             "webSocketDebuggerUrl": "ws://127.0.0.1/mine"},
            {"type": "page", "id": "news", "url": "https://example.com/news",
             "webSocketDebuggerUrl": "ws://127.0.0.1/news"},
        ])
        self.assertIsNone(af.find_follow_target(port, {"id": "mine"},
                                                seen={"mine"}))

    def test_the_frame_bound_to_our_draft_is_the_editor(self):
        tree = {"frameTree": {
            "frame": {"id": "root",
                      "url": "https://www.ebay.ca/lstng?draftId=42&mode=SellSimilarItem"},
            "childFrames": [
                {"frame": {"id": "bind",
                           "url": "https://devicebind.ebay.ca/signin/sub/tt.html"}},
                {"frame": {"id": "edit",
                           "url": "https://bulkedit.ebay.ca/msku?draftId=42&listingMode=x"}},
            ]}}
        self.assertEqual(af.editor_frame(tree)["frameId"], "edit")

    def test_an_editor_shaped_frame_is_found_without_a_draft_hint(self):
        tree = {"frameTree": {
            "frame": {"id": "root", "url": "https://www.ebay.ca/lstng/template"},
            "childFrames": [
                {"frame": {"id": "edit", "url": "https://bulkedit.ebay.ca/msku?categoryId=1"}},
            ]}}
        self.assertEqual(af.editor_frame(tree)["frameId"], "edit")

    def test_a_blank_frame_is_never_the_editor(self):
        tree = {"frameTree": {
            "frame": {"id": "root", "url": "https://www.ebay.ca/lstng?draftId=42"},
            "childFrames": [
                {"frame": {"id": "blank", "url": "about:blank"}},
                {"frame": {"id": "blank2", "url": ""}},
            ]}}
        self.assertIsNone(af.editor_frame(tree))

    def test_a_page_with_no_frames_has_no_editor_frame(self):
        tree = {"frameTree": {"frame": {"id": "root",
                                        "url": "https://www.ebay.ca/lstng"}}}
        self.assertIsNone(af.editor_frame(tree))

    def test_the_only_real_frame_left_is_the_editor(self):
        #  No draft hint, no editor-shaped words - but one frame that is
        #  not a sign-in shim or a photo uploader: that one is it.
        tree = {"frameTree": {
            "frame": {"id": "root", "url": "https://www.ebay.ca/lstng?x=1"},
            "childFrames": [
                {"frame": {"id": "bind",
                           "url": "https://devicebind.ebay.ca/signin/sub/tt.html"}},
                {"frame": {"id": "other",
                           "url": "https://some.other.example/embed"}},
            ]}}
        self.assertEqual(af.editor_frame(tree)["frameId"], "other")

    def test_a_page_of_shims_and_blanks_has_no_editor_frame(self):
        tree = {"frameTree": {
            "frame": {"id": "root", "url": "https://www.ebay.ca/lstng?x=1"},
            "childFrames": [
                {"frame": {"id": "bind",
                           "url": "https://devicebind.ebay.ca/signin/sub/tt.html"}},
                {"frame": {"id": "shots",
                           "url": "https://www.ebay.ca/lstng/picupload?allowedUrl=x"}},
                {"frame": {"id": "blank", "url": "about:blank"}},
            ]}}
        self.assertIsNone(af.editor_frame(tree))

    def test_no_template_url_is_named_rather_than_opened_anywhere(self):
        port, _recorded = self.serve([])
        with self.assertRaisesRegex(af.CDPError, "Variations template URL"):
            af.ensure_tab(port, "")


class PageRuleTests(unittest.TestCase):
    """The click rule, in Python, holding the line the page script holds."""

    def test_editing_controls_are_allowed(self):
        for text in ("Edit variations", "Add variations", "Variations",
                     "Add", "Add variation options", "Continue", "Apply",
                     "Done", "Next", "Save and close", "Edit price",
                     "Edit quantity", "Create your own - Cards", "Save",
                     "Confirm"):
            self.assertTrue(af.click_allowed(text), text)

    def test_publishing_controls_are_refused(self):
        for text in ("List item", "List", "Publish", "Submit your listing",
                     "Review listing", "Schedule", "Relist", "End listing",
                     "Delete", "Remove", "Cancel", "Put it on sale",
                     "Activate listing", ""):
            self.assertFalse(af.click_allowed(text), text)

    def test_a_control_that_says_both_is_refused(self):
        #  The block list is checked first, so wording cannot smuggle a
        #  publish past the allow list.
        self.assertFalse(af.click_allowed("Edit and relist"))

    def test_removing_an_attribute_is_refused_for_every_caller_but_the_one(self):
        #  The run's single directed destructive click goes through the
        #  script's own exact-match path, never the click rule: nothing
        #  else on any page gets to press Remove through allowed().
        self.assertFalse(af.click_allowed("Remove Cards attribute"))
        self.assertFalse(af.click_allowed("Remove Cards: attribute"))
        self.assertFalse(af.click_allowed("Delete"))

    def test_the_lists_the_script_gets_are_the_python_ones(self):
        session = FakeSession({"ready": {"ready": True}})
        with tempfile.TemporaryDirectory() as folder:
            af.fill(sample_rows(2), folder,
                    settings={"ebay_variations_template_url": "https://example.com/t"},
                    session=session, sleep=lambda _s: None, photos=False)
        first = session.calls[0]
        self.assertEqual(first[0], "init")
        self.assertEqual(first[1][0]["allow"], list(af.ALLOW_CLICK))
        self.assertEqual(first[1][0]["forbid"], list(af.FORBIDDEN_CLICK))


class PlanTests(unittest.TestCase):
    """What the seller is told before the typing starts, and after."""

    def test_plan_lists_the_work_in_order(self):
        steps = af.plan(sample_rows(3))
        self.assertEqual([step["name"] for step in steps],
                         ["open", "variations", "attribute", "cleanup",
                          "values", "grid", "fields", "photos", "apply"])
        self.assertIn("delete the values", steps[3]["detail"])
        self.assertIn("Cards", steps[3]["detail"])
        self.assertIn("enter 3 card choices", steps[4]["detail"])
        self.assertIn("9 fields", steps[6]["detail"])
        self.assertIn("6 files", steps[7]["detail"])

    def test_plan_leaves_photos_out_when_there_are_none(self):
        rows = sample_rows(2)
        for row in rows:
            row["images"] = []
        self.assertNotIn("photos", [step["name"] for step in af.plan(rows)])

    def test_describe_says_what_will_never_be_pressed(self):
        text = af.describe(sample_rows(2))
        self.assertIn("never presses List, Publish or Submit", text)
        self.assertIn("open Edit variations", text)
        self.assertIn("sign in to eBay there the first time", text)

    def test_summary_reports_counts_and_that_nothing_was_published(self):
        report = {"error": "", "manual": ["Card Two: price was not filled"],
                  "counts": {"values": 2, "values_skipped": 1, "fields": 5,
                             "fields_wanted": 6, "photos": 4}}
        text = af.summary(report)
        self.assertIn("Entered 2 card choices (1 already there)", text)
        self.assertIn("filled 5 of 6 fields", text)
        self.assertIn("Card Two: price was not filled", text)
        self.assertIn("Nothing was published.", text)

    def test_the_manual_list_is_capped_with_a_count_of_the_rest(self):
        report = af.new_report({})
        for number in range(af.MANUAL_LIMIT + 7):
            af._manual(report, "problem %d" % number)
        self.assertEqual(len(report["manual"]), af.MANUAL_LIMIT)
        self.assertEqual(report["manual_omitted"], 7)

    def test_rows_are_checked_before_anything_is_touched(self):
        with self.assertRaisesRegex(ValueError, "between 2 and 250"):
            af.check_rows(sample_rows(1))
        duplicate = sample_rows(2)
        duplicate[1]["label"] = "Card 1"
        with self.assertRaisesRegex(ValueError, "unique"):
            af.check_rows(duplicate)
        missing = sample_rows(2)
        missing[1]["price"] = ""
        with self.assertRaisesRegex(ValueError, "price"):
            af.check_rows(missing)
        #  eBay cuts a variation value at fifty characters rather than refusing
        #  it, and two cards cut at the same place become one value: a run
        #  stops before it types a choice the seller cannot get back.
        cut = sample_rows(2)
        cut[1]["label"] = "1969-70 O-Pee-Chee Bobby Rousseau #9 Montreal Canadiens"
        self.assertGreater(len(cut[1]["label"]), af.card_words.VARIATION_LIMIT)
        with self.assertRaisesRegex(ValueError, "at most 50 characters"):
            af.check_rows(cut)
        exact = sample_rows(2)
        exact[1]["label"] = "x" * af.card_words.VARIATION_LIMIT
        af.check_rows(exact)          # exactly the limit is still a value eBay keeps

    def test_a_shared_custom_label_is_refused_with_ebays_own_words(self):
        #  eBay's answer to two variations holding one SKU is "Duplicate custom
        #  variation label." and a refused listing, so a run stops first.
        shared = sample_rows(2)
        shared[1]["sku"] = shared[0]["sku"].lower()
        with self.assertRaisesRegex(ValueError, "Duplicate custom variation label"):
            af.check_rows(shared)
        no_sku = sample_rows(2)
        no_sku[1]["sku"] = ""
        af.check_rows(no_sku)             # eBay fills a missing one in itself

    def test_photo_plan_takes_two_http_photos_per_card(self):
        rows = sample_rows(2)
        rows[0]["images"] = ["not-a-url", "https://example.com/only.jpg",
                             "https://example.com/two.jpg",
                             "https://example.com/three.jpg"]
        rows[1]["images"] = []
        self.assertEqual(af.photo_plan(rows),
                         [(0, "https://example.com/only.jpg"),
                          (0, "https://example.com/two.jpg")])


class LaunchTests(unittest.TestCase):
    """Starting (or reusing) a browser this program can type into."""

    def test_launch_args_carry_the_profile_port_and_page(self):
        #  A relative folder, spelled the same way on every platform: a
        #  POSIX-style absolute path reads as "\app\..." on Windows, and
        #  the assertion would fail for the separator alone.
        profile = Path("app") / "ebay-browser"
        args = af.launch_args("/opt/chrome/chrome", profile,
                              9333, "https://www.ebay.ca/lstng/template?x=1")
        self.assertEqual(args[0], "/opt/chrome/chrome")
        self.assertIn("--remote-debugging-port=9333", args)
        self.assertIn("--user-data-dir=%s" % profile, args)
        self.assertIn("--no-first-run", args)
        self.assertEqual(args[-1], "https://www.ebay.ca/lstng/template?x=1")

    def test_the_profile_lives_under_the_app_folder(self):
        self.assertEqual(af.profile_dir("/somewhere/app"),
                         Path("/somewhere/app") / af.PROFILE_NAME)

    def test_firefox_is_named_rather_than_silently_swapped(self):
        with self.assertRaisesRegex(af.CDPError, "Firefox"):
            af.resolve_executable({"browser_name": "firefox"})

    def test_the_chosen_browser_is_the_one_used(self):
        found = {"chrome": "/bin/chrome", "brave": "/bin/brave"}
        with patch.object(af, "browser_executable",
                          side_effect=lambda key: found.get(key, "")):
            self.assertEqual(af.resolve_executable({"browser_name": "chrome"}),
                             "/bin/chrome")
            self.assertEqual(af.resolve_executable({"browser_name": "brave"}),
                             "/bin/brave")
            #  "system" means whichever Chrome-family browser is there, in
            #  the order Edge, Chrome, Brave.
            self.assertEqual(af.resolve_executable({"browser_name": "system"}),
                             "/bin/chrome")
        with patch.object(af, "browser_executable", return_value=""):
            with self.assertRaisesRegex(af.CDPError, "Chrome, Edge or Brave"):
                af.resolve_executable({"browser_name": ""})

    def test_browser_names_reads_back_human(self):
        self.assertEqual(af.browser_label("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe"),
                         "Microsoft Edge")
        self.assertEqual(af.browser_label("/usr/bin/google-chrome"), "Google Chrome")
        self.assertEqual(af.browser_label("/opt/BraveBrowser"), "Brave")


class PhotoTests(unittest.TestCase):
    """Downloading the photos that are attached to each variation."""

    def test_photos_are_saved_per_row_and_failures_are_named(self):
        def get(url):
            if "missing" in url:
                raise ValueError("404")
            if url.endswith(".png"):
                return "image/png", b"\x89PNG\r\n\x1a\n" + b"rest"
            return "image/jpeg", b"\xff\xd8\xff" + b"rest"

        wanted = [(0, "https://example.com/a.jpg"),
                  (0, "https://example.com/missing.jpg"),
                  (1, "https://example.com/b.png")]
        with tempfile.TemporaryDirectory() as folder:
            files, problems = af.fetch_photos(wanted, folder, get=get)
            self.assertEqual([path.name for path in files[0]],
                             ["row001-1.jpg"])
            self.assertEqual([path.name for path in files[1]],
                             ["row002-1.png"])
            self.assertEqual(len(problems), 1)
            self.assertIn("missing.jpg", problems[0])
            self.assertTrue((Path(folder) / "row002-1.png").is_file())

    def test_a_photo_that_cannot_be_prepared_is_a_problem_not_a_crash(self):
        #  A webp the shop serves cannot be turned into a JPEG without
        #  Pillow; with Pillow it still fails on these bytes. Either way the
        #  run carries on and says which photo it was.
        def get(_url):
            return "image/webp", b"not really an image"

        with tempfile.TemporaryDirectory() as folder:
            files, problems = af.fetch_photos([(0, "https://example.com/x.webp")],
                                              folder, get=get)
            self.assertEqual(files, {})
            self.assertEqual(len(problems), 1)
            self.assertIn("x.webp", problems[0])

    def test_the_download_uses_the_shops_own_url(self):
        seen = []

        def get(url):
            seen.append(url)
            return "image/jpeg", b"\xff\xd8\xffdata"

        with tempfile.TemporaryDirectory() as folder:
            af.fetch_photos([(0, "https://shop.example/photo.jpg")], folder, get=get)
        self.assertEqual(seen, ["https://shop.example/photo.jpg"])


class FakeFillTests(unittest.TestCase):
    """The runner, end to end against a session that answers like a page."""

    def run_fill(self, responses, rows=None, **kwargs):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        settings = kwargs.pop("settings", {
            "ebay_variations_template_url":
                "https://www.ebay.ca/lstng/template?mode=edit&templateId=1"})
        kwargs.setdefault("sleep", lambda _seconds: None)
        kwargs.setdefault("session", FakeSession(responses))
        #  The photos come from a shop that is not reachable from a test, so
        #  the download is answered here unless a test brings its own.
        kwargs.setdefault("get", lambda _url: ("image/jpeg", b"\xff\xd8\xffdata"))
        report = af.fill(rows or sample_rows(), folder, settings=settings, **kwargs)
        return report, kwargs["session"], Path(folder)

    def test_a_whole_run_types_everything_and_reports_clean(self):
        responses = {"ready": {"ready": True},
                     "inVariations": True,
                     "ensureAttribute": {"ok": True, "strategy": "typed into the name field"},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True, "strategy": "already open"},
                     "setCell": {"ok": True, "strategy": "typed into the cell"},
                     "fileInput": '[data-ac-mark="ac9"]',
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, session, folder = self.run_fill(responses)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["error"], "")
        self.assertEqual(report["browser"], "Fake Chrome")
        counts = report["counts"]
        self.assertEqual(counts["values"], 3)
        self.assertEqual(counts["fields"], 9)
        self.assertEqual(counts["photos"], 6)
        self.assertEqual(report["manual"], [])
        names = [step["name"] for step in report["steps"]]
        self.assertEqual(names, ["open", "wait", "details", "variations",
                                 "attribute", "cleanup", "values", "grid",
                                 "fields", "photos", "apply"])
        #  every row got its three fields and its two photos
        self.assertEqual(sum(1 for name, *_rest in session.calls if name == "setCell"), 9)
        self.assertEqual(sum(1 for name, *_rest in session.calls if name == "set_files"), 3)
        #  the page's corner badge carried every progress line and was
        #  taken away again when the run ended (report-17)
        badges = [rest[0] for name, *rest in session.calls
                  if name == "progressBadge" and rest]
        self.assertTrue(badges, "the run showed progress in the page")
        self.assertEqual(badges[-1], ("",), "the badge was cleared at the end")
        saved = json.loads((folder / af.REPORT_FILE).read_text(encoding="utf-8"))
        self.assertEqual(saved["counts"]["fields"], 9)

    def test_every_run_leaves_a_trace_of_what_it_asked_the_page(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True},
                     "setCell": {"ok": True},
                     "fileInput": '[data-ac-mark="ac9"]',
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, _session, folder = self.run_fill(responses)
        self.assertEqual(report["log"], str(folder / af.LOG_FILE))
        text = (folder / af.LOG_FILE).read_text(encoding="utf-8")
        self.assertIn("=== fill ", text)                  # one header per run
        self.assertIn("template=https://www.ebay.ca", text)
        self.assertIn("→ ready", text)                    # every call, in order
        self.assertIn("→ setCell", text)
        self.assertIn("← ", text)                         # and every answer
        self.assertIn("Card choice 1 of 3", text)         # the progress lines
        self.assertIn("report saved:", text)

    def test_a_session_with_no_port_does_not_go_following_pages(self):
        #  A test double - and any window whose port we never learned -
        #  has nowhere to follow to, and the run must carry on here.
        self.assertIsNone(af.follow_page(FakeSession()))

    def test_the_variations_step_says_how_the_editor_was_opened(self):
        responses = {"ready": {"ready": True}, "inVariations": [False, True],
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True},
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertTrue(report["ok"], report)
        step = report["steps"][3]
        self.assertEqual(step["name"], "variations")
        self.assertIn("clicked", step["detail"])
        self.assertTrue(any(name == "openVariations"
                            for name, *_rest in session.calls))

    def test_plan_and_describe_name_the_title_when_there_is_one(self):
        steps = af.plan(sample_rows(3),
                        title="1967 O-Pee-Chee Baseball - 3 cards")
        self.assertEqual([s["name"] for s in steps],
                         ["open", "details", "variations", "attribute",
                          "cleanup", "values", "grid", "fields", "photos",
                          "apply"])
        self.assertIn("1967 O-Pee-Chee Baseball - 3 cards", steps[1]["detail"])
        text = af.describe(sample_rows(2), title="My Set Title")
        self.assertIn("My Set Title", text)

    def test_set_facts_reads_the_run_and_never_guesses_a_sport(self):
        rows = [{"label": "#100 Frank Robinson 1967 O-Pee-Chee",
                 "facts": {"Year": "1967", "Set": "1967 O-Pee-Chee",
                           "Brand": "O-Pee-Chee", "Sport": "Baseball"}}]
        shared = af.set_facts(rows, {})
        self.assertEqual(shared["sport"], "Baseball")
        self.assertEqual(shared["year"], "1967")
        pairs = dict(shared["specifics"])
        self.assertEqual(pairs["Season"], "1967")
        self.assertEqual(pairs["Year"], "1967")
        self.assertEqual(pairs["Set"], "1967 O-Pee-Chee")
        self.assertEqual(pairs["Manufacturer"], "O-Pee-Chee")
        #  a label that names no sport is never guessed as hockey
        bare = [{"label": "#1 The Champs (Frank Robinson / Hank Bauer)",
                 "facts": {"Year": "1967"}}]
        self.assertEqual(af.set_facts(bare, {})["sport"], "")
        #  a label that does name one is believed
        named = [{"label": "1967 O-Pee-Chee Baseball Cards", "facts": {}}]
        self.assertEqual(af.set_facts(named, {})["sport"], "Baseball")
        #  the settings fill in the one fact no card carries
        with_auto = af.set_facts(rows, {"ebay_default_autographed": "Yes"})
        self.assertEqual(dict(with_auto["specifics"])["Autographed"], "Yes")

    def test_the_title_the_builder_gave_is_typed_into_the_form(self):
        responses = {"ready": {"ready": True},
                     "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True},
                     "setCell": {"ok": True},
                     "fileInput": '[data-ac-mark="ac9"]',
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, session, _folder = self.run_fill(
            responses, photos=False,
            title="1967 O-Pee-Chee Baseball Cards - 3 cards")
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["counts"]["title"], 1)
        asked = [rest[0] for name, *rest in session.calls
                 if name == "setListingTitle" and rest]
        self.assertEqual(asked, [("1967 O-Pee-Chee Baseball Cards - 3 cards",)])
        details = [s for s in report["steps"] if s["name"] == "details"]
        self.assertTrue(details and details[0]["ok"], report["steps"])
        self.assertIn("title set", details[0]["detail"])

    def test_the_shared_facts_become_item_specifics(self):
        rows = sample_rows(3)
        for row in rows:
            row["facts"] = {"Year": "1967", "Set": "1967 O-Pee-Chee",
                            "Brand": "O-Pee-Chee", "Sport": "Baseball"}
        responses = {"ready": {"ready": True},
                     "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True},
                     "setCell": {"ok": True},
                     "fileInput": '[data-ac-mark="ac9"]',
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, session, _folder = self.run_fill(responses, rows=rows,
                                                 photos=False)
        self.assertTrue(report["ok"], report)
        asked = [tuple(rest[0]) for name, *rest in session.calls
                 if name == "setSpecific" and rest]
        for pair in (("Sport", "Baseball"), ("Season", "1967"),
                     ("Year", "1967"), ("Set", "1967 O-Pee-Chee"),
                     ("Manufacturer", "O-Pee-Chee"),
                     ("Brand", "O-Pee-Chee")):
            self.assertIn(pair, asked)
        self.assertEqual(report["counts"]["specifics"], len(asked))
        self.assertEqual(report["counts"]["specifics_wanted"], len(asked))
        details = [s for s in report["steps"] if s["name"] == "details"]
        self.assertTrue(details and details[0]["ok"], report["steps"])
        self.assertIn("%d of %d specifics" % (len(asked), len(asked)),
                      details[0]["detail"])

    def test_a_title_the_page_refuses_is_left_for_the_seller(self):
        responses = {"ready": {"ready": True},
                     "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True},
                     "setCell": {"ok": True},
                     "setListingTitle": {"ok": False,
                                         "reason": "no title box on the page"},
                     "fileInput": '[data-ac-mark="ac9"]',
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, _session, _folder = self.run_fill(responses, photos=False,
                                                  title="A Title For Cards")
        self.assertFalse(report["ok"])
        self.assertEqual(report["error"], "")
        self.assertEqual(report["counts"]["title"], 0)
        self.assertTrue(any("listing title" in item
                            for item in report["manual"]), report["manual"])
        details = [s for s in report["steps"] if s["name"] == "details"]
        self.assertTrue(details and not details[0]["ok"], report["steps"])
        self.assertIn("title left for you", details[0]["detail"])

    def test_the_summary_of_a_failed_run_points_at_the_trace(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True},
                     "setCell": {"ok": False, "reason": "no price cell on the row"},
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, _session, folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        text = af.summary(report)
        self.assertIn("Full trace:", text)
        self.assertIn(str(folder / af.LOG_FILE), text)

    def test_photos_are_skipped_when_they_are_not_asked_for(self):
        report, session, _folder = self.run_fill({"ready": {"ready": True}},
                                                 photos=False)
        self.assertTrue(report["ok"], report)
        self.assertFalse(any(name == "set_files"
                             for name, *_rest in session.calls))
        self.assertEqual(report["counts"]["photos"], 0)

    def test_a_field_the_page_refuses_is_left_for_the_seller(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True},
                     "setCell": {"ok": False, "reason": "no price cell on the row"},
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, _session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertEqual(report["error"], "")
        self.assertEqual(report["counts"]["fields_failed"], 9)
        self.assertEqual(len(report["manual"]), 9)
        self.assertIn("Card 1: sku was not filled", report["manual"][0])

    def test_a_card_choice_the_editor_refuses_stops_before_the_grid(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": False, "reason": "no value box in the variations editor"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("no card choices were entered", report["error"])
        self.assertEqual(report["counts"]["values_failed"], 3)
        #  every card choice got its second full attempt first
        self.assertEqual(sum(1 for name, *_rest in session.calls
                             if name == "addValue"), 6)
        self.assertFalse(any(name == "setCell" for name, *_rest in session.calls))

    def test_a_card_choice_that_misses_the_first_time_is_tried_again(self):
        #  report-15: right after the template's values were deleted the
        #  editor did not take the first choices, and took them all later
        #  in the same run - so a miss gets one more full attempt before
        #  the run calls it refused.
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": [{"ok": False, "retry": True,
                                   "reason": "the editor did not accept it"},
                                  {"ok": False, "retry": True,
                                   "reason": "the editor did not accept it"},
                                  {"ok": False, "retry": True,
                                   "reason": "the editor did not accept it"},
                                  {"ok": True}, {"ok": True}, {"ok": True}],
                     "prepareValue": {"ok": True},
                     "checkValue": {"ok": False, "reason": "not yet"},
                     "toGrid": {"ok": True}, "setCell": {"ok": True},
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertTrue(report["ok"], report)
        counts = report["counts"]
        self.assertEqual(counts["values"], 3)
        self.assertEqual(counts["values_failed"], 0)
        self.assertEqual(report["manual"], [])
        self.assertEqual(sum(1 for name, *_rest in session.calls
                             if name == "addValue"), 6)

    def test_the_editor_being_unnameable_says_what_to_do_by_hand(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": False,
                                          "reason": "no variation name field found"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn(af.ATTRIBUTE, report["error"])
        self.assertIn("in the editor yourself", report["error"])
        self.assertFalse(any(name == "addValue" for name, *_rest in session.calls))

    def test_the_template_values_are_deleted_before_the_new_cards_go_in(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True,
                                         "strategy": "already an attribute"},
                     "clearOptions": {"ok": True, "removed": 44},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True}, "setCell": {"ok": True},
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertTrue(report["ok"], report)
        #  the attribute itself is never removed now - its values are
        self.assertNotIn("removeAttribute",
                         [name for name, *_rest in session.calls])
        cleared = [(name, args) for name, args in session.calls
                   if name == "clearOptions"]
        self.assertEqual(cleared, [("clearOptions",
                                    (af.ATTRIBUTE, {"keep": 1}))])
        #  and before the values, before the grid
        names = [name for name, *_rest in session.calls]
        self.assertLess(names.index("clearOptions"), names.index("addValue"))
        self.assertLess(names.index("clearOptions"), names.index("toGrid"))
        cleanup_step = [s for s in report["steps"] if s["name"] == "cleanup"]
        self.assertTrue(cleanup_step and cleanup_step[0]["ok"], report["steps"])
        self.assertIn("44", cleanup_step[0]["detail"])

    def test_the_template_last_value_goes_after_the_new_cards(self):
        #  report-22: a save with no values in it is what leaves a
        #  listing eBay refuses variations on ("the original listing did
        #  not include them. To use variations, create a new listing.") -
        #  so one of the template's values stands until the forty are
        #  in, and then exactly that one is deleted.
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True,
                                         "strategy": "already an attribute"},
                     "clearOptions": {"ok": True, "removed": 43,
                                      "kept": ["Old Last"]},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True}, "setCell": {"ok": True},
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertTrue(report["ok"], report)
        cleared = [(name, args) for name, args in session.calls
                   if name == "clearOptions"]
        self.assertEqual(cleared, [
            ("clearOptions", (af.ATTRIBUTE, {"keep": 1})),
            ("clearOptions", (af.ATTRIBUTE, {"only": ["Old Last"]})),
        ])
        names = [name for name, *_rest in session.calls]
        positions = [i for i, name in enumerate(names)
                     if name == "clearOptions"]
        self.assertEqual(len(positions), 2, names)
        #  the last value goes only after the new cards are in
        self.assertGreater(positions[1], names.index("addValue"), names)

    def test_a_template_that_cannot_be_cleared_stops_before_anything_is_typed(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True,
                                         "strategy": "already an attribute"},
                     "clearOptions": {"ok": False,
                                      "reason": "'Old One' is still listed "
                                                "after its delete control was "
                                                "pressed (the page said: "
                                                "\"Lose its rows?\")"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("could not be deleted", report["error"])
        self.assertIn("Lose its rows?", report["error"])
        self.assertIn(af.ATTRIBUTE, report["error"])
        names = [name for name, *_rest in session.calls]
        self.assertNotIn("addValue", names)
        self.assertNotIn("toGrid", names)

    def test_a_refusal_at_the_door_stops_before_anything_is_typed(self):
        #  report-24: eBay's answer lands on either document, seconds
        #  after the save, and is gone before any diagnosis looks -
        #  caught at the seam right after the door, the run stops with
        #  the sentence instead of typing forty values into a listing
        #  that will not take them.
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True,
                                         "strategy": "already an attribute"},
                     "clearOptions": {"ok": True, "removed": 43,
                                      "kept": ["Old Last"]},
                     "pageRefusal": "Variations are not available because "
                                    "the original listing did not include "
                                    "them. To use variations, create a new "
                                    "listing."}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("the page said", report["error"])
        self.assertIn("original listing did not include them",
                      report["error"])
        names = [name for name, *_rest in session.calls]
        self.assertNotIn("addValue", names)

    def test_the_attribute_is_kept_even_when_no_card_choices_went_in(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "clearOptions": {"ok": True, "removed": 2},
                     "addValue": {"ok": False, "reason": "no value box"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        names = [name for name, *_rest in session.calls]
        self.assertIn("clearOptions", names)
        self.assertNotIn("removeAttribute", names)
        self.assertNotIn("toGrid", names)

    def test_a_value_the_editor_refuses_is_typed_again_with_real_keys(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": False, "retry": True,
                                  "reason": "the editor did not accept the card choice"},
                     "prepareValue": {"ok": True},
                     "checkValue": {"ok": True},
                     "toGrid": {"ok": True}, "setCell": {"ok": True},
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["counts"]["values"], 3)
        names = [name for name, *_rest in session.calls]
        self.assertIn("insert_text", names)
        self.assertIn("press_enter", names)
        self.assertEqual(names.count("checkValue"), 3)

    def test_a_value_that_went_in_first_time_is_never_typed_twice(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True}, "setCell": {"ok": True},
                     "commit": {"ok": True, "clicked": "Apply"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertTrue(report["ok"], report)
        names = [name for name, *_rest in session.calls]
        self.assertNotIn("insert_text", names)
        self.assertNotIn("checkValue", names)

    def test_a_page_that_never_shows_variations_saves_a_snapshot(self):
        responses = {"ready": {"ready": True}, "inVariations": False,
                     "openVariations": {"ok": False, "reason": "nothing visible"}}
        report, session, folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("Edit variations could not be found", report["error"])
        self.assertEqual(session.snapshot_calls, 1)
        self.assertEqual(report["snapshot"]["controls"][0]["text"], "List item")
        #  the run looked for the editor's frame before giving up, and
        #  said in the log why each attempt did not stick
        self.assertTrue(any(name == "enter_editor" for name, *_rest in session.calls))
        text = (Path(folder) / af.LOG_FILE).read_text(encoding="utf-8")
        self.assertIn("frame entry:", text)

    def test_a_grid_that_never_appears_is_reported_as_such(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True, "strategy": "clicked Continue"},
                     "gridReady": False}
        report, _session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("combinations did not appear", report["error"])

    def test_a_grid_that_does_not_build_is_asked_to_update_variations(self):
        #  report-15: the grid still held the template's combinations and
        #  had no row for any value just entered - the page is asked to
        #  rebuild them before the run gives up on the grid.
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True, "strategy": "clicked Continue"},
                     "gridReady": False,
                     "updateVariations": {"ok": True,
                                          "clicked": "Update variations"}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("combinations did not appear", report["error"])
        self.assertTrue(any(name == "updateVariations"
                            for name, *_rest in session.calls))

    def test_the_grid_refusal_says_what_the_page_showed(self):
        #  report-17: the seller only ever saw "no variations were
        #  available" after saving - the refusal has to carry those
        #  words itself, and the wait has to tick out loud while it
        #  runs.
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True, "strategy": "clicked Continue"},
                     "gridReady": False,
                     "updateVariations": {"ok": True,
                                          "clicked": "Update variations"},
                     "gridDiagnosis": {"ok": True,
                                       "text": "no variations were available",
                                       "rows": 0, "dialog": "",
                                       "error": "Variations are not available "
                                                "because the original listing "
                                                "did not include them. To use "
                                                "variations, create a new "
                                                "listing."}}
        report, session, folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("no variations were available", report["error"])
        self.assertIn("original listing did not include them",
                      report["error"])
        #  the diagnosis-time scan still carries the words when no
        #  earlier seam caught them (the save-time path has its own
        #  test: a refusal at the door stops before anything is typed)
        self.assertIn("page says", report["error"])
        #  …and the row count at each step: the bisect that says which
        #  press emptied the grid (report-25: zero from open to end)
        self.assertIn("phases:", report["error"])
        self.assertTrue(any(name == "gridDiagnosis"
                            for name, *_rest in session.calls))
        text = (folder / af.LOG_FILE).read_text(encoding="utf-8")
        self.assertIn("Waiting for the combinations table", text)

    def test_the_values_are_applied_when_continue_builds_no_rows(self):
        #  report-20: Continue and Update variations both came back to an
        #  "Add variation attribute" prompt with zero rows - the values
        #  were chips the listing had never been told about. Apply is the
        #  commit; the run presses it when the first wait is empty, and
        #  never twice when the open already applied.
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True},
                     "toGrid": {"ok": True, "strategy": "clicked Continue",
                                "action": "continue"},
                     "gridReady": False,
                     "applyVariations": {"ok": True, "clicked": "Apply"},
                     "updateVariations": {"ok": True, "clicked": "Update variations"},
                     "gridDiagnosis": {"ok": True, "text": "", "rows": 0,
                                       "dialogs": []}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertTrue(any(name == "applyVariations"
                            for name, *_rest in session.calls))
        responses["toGrid"] = {"ok": True, "strategy": "clicked Apply",
                               "action": "apply"}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(any(name == "applyVariations"
                             for name, *_rest in session.calls),
                         "the open already applied the variations")

    def test_a_value_box_that_takes_nothing_gets_the_sections_edit(self):
        #  report-18: forty card choices typed into a box that held none
        #  of them - the section was in view mode, and the seller's own
        #  Edit click is what has always unstuck it. One press, then the
        #  value is tried again.
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": False, "retry": True,
                                  "reason": "the editor did not accept the card choice "
                                            "(typed into: msku-custom-option-input "
                                            "(the box held nothing))"},
                     "prepareValue": {"ok": True},
                     "checkValue": {"ok": False,
                                    "reason": "the editor did not accept the card choice "
                                              "(the box held nothing)",
                                    "box": {"held": "", "disabled": False,
                                            "readonly": False, "visible": True,
                                            "focused": True, "active": "",
                                            "active_held": ""}}}
        report, session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        presses = [name for name, *_rest in session.calls
                   if name == "pressAttributeEdit"]
        self.assertEqual(len(presses), 1, "the Edit is pressed once: %r" % presses)
        #  A box that held the text is a commit problem, not an Edit one:
        #  pressing Edit over that would only close a working panel.
        responses["checkValue"] = dict(
            responses["checkValue"],
            box={"held": "The Champs 1967 O-Pee-Chee", "disabled": False,
                 "readonly": False, "visible": True, "focused": True,
                 "active": "", "active_held": ""})
        report, session, _folder = self.run_fill(responses, photos=False)
        presses = [name for name, *_rest in session.calls
                   if name == "pressAttributeEdit"]
        self.assertEqual(presses, [], "a box that held the text is left alone")

    def test_a_page_that_never_loads_is_named_not_hung_on(self):
        report, _session, _folder = self.run_fill({"ready": {"ready": False}},
                                                  photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("did not finish loading", report["error"])

    def test_a_verification_page_says_what_a_person_can_do(self):
        #  Report-30: eBay served splashui/challenge instead of the
        #  listing form; it answered ready (it has buttons), the
        #  install died on it, and the run stopped at the first page
        #  with "__ac is not defined" - words nobody can act on.
        report, _session, _folder = self.run_fill(
            {"ready": {"ready": False, "challenge": True,
                       "url": "https://www.ebay.ca/splashui/challenge?ap=1"}},
            photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("verification page", report["error"])
        self.assertIn("run Fill again", report["error"])

    def test_applying_is_left_for_the_seller_when_the_dialog_has_no_apply(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True},
                     "addValue": {"ok": True}, "toGrid": {"ok": True},
                     "setCell": {"ok": True},
                     "commit": {"ok": False, "reason": "no Apply control in the editor"}}
        report, _session, _folder = self.run_fill(responses, photos=False)
        self.assertFalse(report["ok"])
        self.assertTrue(any("Press Apply" in item for item in report["manual"]))

    def test_photos_go_through_a_file_input_when_the_page_has_one(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True}, "addValue": {"ok": True},
                     "toGrid": {"ok": True}, "setCell": {"ok": True},
                     "fileInput": '[data-ac-mark="ac1"]',
                     "commit": {"ok": True}}
        report, session, _folder = self.run_fill(responses)
        attached = [call for call in session.calls if call[0] == "set_files"]
        self.assertEqual(len(attached), 3)
        #  The mark is resolved to a page reference before the files are
        #  handed over: a selector string only resolves against the top
        #  document, and the file input may not be in it.
        handles = [call for call in session.calls if call[0] == "node_id"]
        self.assertTrue(handles and
                        all(call[1] == '[data-ac-mark="ac1"]' for call in handles),
                        handles)
        self.assertTrue(all(call[3] == 'object:[data-ac-mark="ac1"]'
                            for call in attached), attached)
        self.assertTrue(report["ok"], report)

    def test_photos_go_through_a_file_chooser_when_there_is_no_input(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True}, "addValue": {"ok": True},
                     "toGrid": {"ok": True}, "setCell": {"ok": True},
                     "fileInput": "", "photoButton": '[data-ac-mark="ac2"]',
                     "commit": {"ok": True}}
        session = FakeSession(responses)
        session.chooser_node = 4242
        report, session, _folder = self.run_fill(responses, session=session)
        order = [name for name, *_rest in session.calls]
        self.assertIn("clickSelector", order)
        attached = [call for call in session.calls if call[0] == "set_files"]
        self.assertEqual(len(attached), 3)
        self.assertTrue(all(call[2] == 4242 for call in attached), attached)
        self.assertEqual(session.chooser_states, [True, False] * 3)
        self.assertTrue(report["ok"], report)

    def test_a_photo_with_no_control_to_attach_it_is_left_with_its_url(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True}, "addValue": {"ok": True},
                     "toGrid": {"ok": True}, "setCell": {"ok": True},
                     "fileInput": "", "photoButton": "",
                     "commit": {"ok": True}}
        report, _session, _folder = self.run_fill(responses)
        self.assertFalse(report["ok"])
        self.assertEqual(report["counts"]["photos"], 0)
        self.assertEqual(report["counts"]["photos_failed"], 6)
        self.assertTrue(any(
            item.startswith("Photo for Card 1: upload it yourself "
                            "(https://example.com/1-front.jpg)")
            for item in report["manual"]), report["manual"])

    def test_a_photo_that_cannot_be_downloaded_is_reported(self):
        responses = {"ready": {"ready": True}, "inVariations": True,
                     "ensureAttribute": {"ok": True}, "addValue": {"ok": True},
                     "toGrid": {"ok": True}, "setCell": {"ok": True},
                     "commit": {"ok": True}}

        def no_photos(_url):
            raise ValueError("the shop refused the request")

        report, _session, _folder = self.run_fill(responses, get=no_photos)
        self.assertFalse(report["ok"])
        self.assertTrue(any("Photo could not be downloaded" in item
                            for item in report["manual"]))

    def test_the_run_never_raises_no_matter_what_breaks(self):
        class Exploding(FakeSession):
            def ensure_script(self):
                raise af.CDPError("the socket went away")

            def ac(self, name, *args, **kwargs):
                raise af.CDPError("the socket went away")

        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        report = af.fill(sample_rows(), folder,
                         settings={"ebay_variations_template_url": "https://example.com/t"},
                         session=Exploding(), sleep=lambda _s: None, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("the socket went away", report["error"])
        #  and the reason is in the trace too, with the calls that led to it
        text = (Path(folder) / af.LOG_FILE).read_text(encoding="utf-8")
        self.assertIn("the socket went away", text)
        self.assertIn("Traceback", text)

    def test_no_template_url_stops_the_run_with_the_setting_named(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        report = af.fill(sample_rows(), folder, settings={}, session=None,
                         sleep=lambda _s: None, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("Variations template URL", report["error"])

    def test_a_firefox_choice_is_reported_before_anything_starts(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        report = af.fill(sample_rows(), folder,
                         settings={"browser_name": "firefox",
                                   "ebay_variations_template_url": "https://example.com/t"},
                         session=None, sleep=lambda _s: None, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("Firefox", report["error"])

    def test_a_row_missing_its_price_stops_before_the_browser_opens(self):
        rows = sample_rows(2)
        rows[1]["price"] = ""
        report, session, _folder = self.run_fill({}, rows=rows, photos=False)
        self.assertFalse(report["ok"])
        self.assertIn("price", report["error"])
        self.assertEqual(session.calls, [])


class SessionScriptTests(unittest.TestCase):
    """Installing the page script: present or not, and configured either way."""

    class StubConnection:
        def __init__(self, present=False):
            self.present = present
            self.expressions = []

        def evaluate(self, expression, timeout=40.0):
            self.expressions.append(expression)
            if expression.startswith("typeof __ac"):
                return self.present
            if expression == af.SCRIPT:
                self.present = True
                return None
            return {"ok": True}

    def test_the_script_is_installed_when_the_page_has_not_it(self):
        connection = self.StubConnection(present=False)
        session = af.Session(connection, browser="test")
        session.ensure_script()
        self.assertTrue(connection.expressions[0].startswith("typeof __ac"))
        self.assertEqual(connection.expressions[1], af.SCRIPT)
        self.assertTrue(connection.expressions[2].startswith("__ac.init"))

    def test_a_page_that_already_has_the_script_is_not_rewritten(self):
        connection = self.StubConnection(present=True)
        session = af.Session(connection, browser="test")
        session.ensure_script()
        self.assertEqual(len(connection.expressions), 2)
        self.assertNotIn(af.SCRIPT, connection.expressions)
        self.assertTrue(connection.expressions[1].startswith("__ac.init"))

    class FrameStub:
        """A connection whose page keeps its editor in a child frame."""

        def __init__(self, frames=True):
            self.frames = frames
            self.calls = []
            self.expressions = []      # (expression, context_id)

        def call(self, method, params=None, timeout=30.0):
            self.calls.append((method, params))
            if method == "Page.getFrameTree":
                if not self.frames:
                    return {"frameTree": {"frame": {"id": "root",
                                                    "url": "https://www.ebay.ca/lstng?draftId=42"}}}
                return {"frameTree": {
                    "frame": {"id": "root",
                              "url": "https://www.ebay.ca/lstng?draftId=42"},
                    "childFrames": [
                        {"frame": {"id": "edit",
                                   "url": "https://bulkedit.ebay.ca/msku?draftId=42"}}]}}
            if method == "Page.createIsolatedWorld":
                return {"executionContextId": 77}
            return {}

        def evaluate(self, expression, timeout=30.0, context_id=None):
            self.expressions.append((expression, context_id))
            if expression.startswith("typeof __ac"):
                return False
            if expression == af.SCRIPT:
                return None
            return {"ok": True}

    def test_the_editor_frame_gets_its_own_script_and_context(self):
        connection = self.FrameStub()
        session = af.Session(connection, browser="test")
        self.assertTrue(session.enter_editor())
        self.assertEqual(session.editor_context, 77)
        injected = [item for item in connection.expressions
                    if item[0] == af.SCRIPT]
        self.assertTrue(injected and injected[0][1] == 77, connection.expressions)
        init = [item for item in connection.expressions
                if item[0].startswith("__ac.init")][0]
        self.assertEqual(init[1], 77)
        self.assertIn("inFrame", init[0])
        #  every later call is answered in the frame, and a re-install
        #  keeps configuring it as the editor's own page
        session.js("1 + 1")
        self.assertEqual(connection.expressions[-1], ("1 + 1", 77))
        session.ensure_script()
        last = connection.expressions[-1]
        self.assertEqual(last[1], 77)
        self.assertIn("inFrame", last[0])

    def test_a_page_with_no_editor_frame_is_left_in_the_top_document(self):
        connection = self.FrameStub(frames=False)
        session = af.Session(connection, browser="test")
        self.assertFalse(session.enter_editor())
        self.assertIsNone(session.editor_context)
        self.assertIn("no editor frame", session.enter_problem)
        session.js("1 + 1")
        self.assertEqual(connection.expressions[-1], ("1 + 1", None))

    def test_the_frame_is_entered_once_its_editor_answers(self):
        #  The fields arrive a beat after the frame does: the gate waits
        #  for them instead of giving up on the first silence.
        connection = self.AnswersConnection({"inVariations": [False, False, True]})
        session = af.Session(connection, browser="test")
        self.assertTrue(session.enter_editor())
        self.assertEqual(session.editor_context, 77)
        self.assertEqual(session.enter_problem, "")
        polls = [item for item in connection.expressions
                 if item.startswith("__ac.inVariations")]
        self.assertEqual(len(polls), 3)

    def test_a_frame_that_never_shows_fields_is_left_with_a_reason(self):
        connection = self.AnswersConnection({"inVariations": False})
        session = af.Session(connection, browser="test")
        self.assertFalse(session.enter_editor())
        self.assertIsNone(session.editor_context)
        self.assertIn("showed no fields", session.enter_problem)
        polls = [item for item in connection.expressions
                 if item.startswith("__ac.inVariations")]
        self.assertEqual(len(polls), 6)

    class AnswersConnection:
        """A connection that answers each script call from a table."""

        def __init__(self, answers):
            self.answers = answers
            self.expressions = []
            self.calls = []

        def call(self, method, params=None, timeout=30.0):
            self.calls.append((method, params))
            if method == "Page.getFrameTree":
                return {"frameTree": {
                    "frame": {"id": "root",
                              "url": "https://www.ebay.ca/lstng?draftId=42"},
                    "childFrames": [
                        {"frame": {"id": "edit",
                                   "url": "https://bulkedit.ebay.ca/msku?draftId=42"}}]}}
            if method == "Page.createIsolatedWorld":
                return {"executionContextId": 77}
            return {}

        def evaluate(self, expression, timeout=40.0, context_id=None):
            self.expressions.append(expression)
            if expression.startswith("typeof __ac"):
                return False
            match = re.match(r"__ac\.(\w+)\(", expression)
            if match and match.group(1) in self.answers:
                answer = self.answers[match.group(1)]
                if isinstance(answer, list):
                    return answer.pop(0) if len(answer) > 1 else answer[0]
                return answer
            return {"ok": True}

    def test_a_refused_value_is_typed_again_with_the_browsers_own_keys(self):
        connection = self.AnswersConnection({
            "addValue": {"ok": False, "retry": True,
                         "reason": "the editor did not accept the card choice "
                                   "(typed into: value)"},
            "prepareValue": {"ok": True},
            "checkValue": {"ok": True},
        })
        session = af.Session(connection, browser="test")
        answer = af._trusted_retry(session, session.ac, "Card One",
                                   {"ok": False, "retry": True,
                                    "reason": "the editor did not accept the card choice"})
        self.assertTrue(answer["ok"], answer)
        methods = [name for name, _params in connection.calls]
        self.assertIn("Input.insertText", methods)
        self.assertEqual(methods.count("Input.dispatchKeyEvent"), 2)
        inserted = [params for name, params in connection.calls
                    if name == "Input.insertText"][0]
        self.assertEqual(inserted.get("text"), "Card One")

    def test_a_box_the_browser_cannot_type_into_keeps_the_scripts_own_words(self):
        connection = self.AnswersConnection({
            "addValue": {"ok": False, "retry": True,
                         "reason": "the editor did not accept the card choice "
                                   "(typed into: name)"},
            "prepareValue": {"ok": False, "reason": "no value box"},
        })
        session = af.Session(connection, browser="test")
        fallback = {"ok": False, "retry": True,
                    "reason": "the editor did not accept the card choice (typed into: name)"}
        answer = af._trusted_retry(session, session.ac, "Card One", fallback)
        self.assertEqual(answer, fallback)
        self.assertEqual(connection.calls, [])


def node_available():
    return bool(NODE)


def write_script(folder):
    path = Path(folder) / "script.js"
    path.write_text(af.SCRIPT, encoding="utf-8")
    return path


class ScriptTests(unittest.TestCase):
    """The page script, checked by node: syntax first, then its own rule."""

    def run_node(self, source, name="driver.js"):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        script = write_script(folder)
        driver = Path(folder) / name
        driver.write_text(source.replace("__SCRIPT__", str(script)),
                          encoding="utf-8")
        return subprocess.run([NODE, str(driver)], capture_output=True,
                              text=True, timeout=120)

    @unittest.skipUnless(node_available(), "node is not installed")
    def test_the_script_parses(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        script = write_script(folder)
        result = subprocess.run([NODE, "--check", str(script)],
                                capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(node_available(), "node is not installed")
    def test_the_click_rule_and_value_typer_work_in_node(self):
        #  Double-encoded: the driver reads a JSON string and parses it, the
        #  same way a page would be handed its configuration.
        cfg = json.dumps(json.dumps({"allow": list(af.ALLOW_CLICK),
                                     "forbid": list(af.FORBIDDEN_CLICK)}))
        driver = """
const ac = require("__SCRIPT__");
const cfg = JSON.parse(%s);
ac.init(cfg);
const helpers = ac._helpers;
function assert(condition, what) {
  if (!condition) { console.error("FAIL: " + what); process.exit(1); }
}
assert(helpers.allowed("Edit variations") === true, "Edit variations is allowed");
assert(helpers.allowed("Apply") === true, "Apply is allowed");
assert(helpers.allowed("List item") === false, "List item is refused");
assert(helpers.allowed("Publish") === false, "Publish is refused");
assert(helpers.allowed("Review listing") === false, "Review is refused");
assert(helpers.allowed("") === false, "nothing to click is refused");

let clicks = 0;
const good = { nodeType: 1, textContent: "Edit variations", disabled: false,
               getAttribute: function () { return null; },
               click: function () { clicks += 1; } };
const bad = { nodeType: 1, textContent: "List item", disabled: false,
              getAttribute: function () { return null; },
              click: function () { clicks += 1; } };
assert(helpers.safeClick(good).ok === true, "the allowed control is clicked");
assert(helpers.safeClick(bad).ok === false, "the publishing control is refused");
assert(clicks === 1, "only the allowed control was clicked");

const input = { value: "old" };
helpers.setNativeValue(input, "12.50");
assert(input.value === "12.50", "the value was set the way React notices");
assert(helpers.fieldMatches("Start price", "price") === true, "price header found");
assert(helpers.fieldMatches("Custom label (SKU)", "sku") === true, "sku header found");
assert(helpers.fieldMatches("Card choice", "sku") === false, "card choice is not a sku");
assert(helpers.squash("  a\\n b  ") === "a b", "whitespace is squashed");
console.log("node ok");
""" % cfg
        result = self.run_node(driver)
        self.assertEqual(result.returncode, 0,
                         result.stdout + result.stderr)
        self.assertIn("node ok", result.stdout)


FIXTURE = """<!doctype html>
<html><head><meta charset="utf-8"><title>listing form fixture</title></head>
<body>
<button id="editVars" aria-label="Edit variations">Edit variations</button>
<button id="listItem">List item</button>
<input id="customLabel" placeholder="Custom label (SKU)">
<input id="listingTitle" type="text" maxlength="80" aria-label="Listing title" value="Old template title 1968">
<label for="spec-sport">Sport</label><input id="spec-sport" type="text" value="">
<label for="spec-season">Season</label><input id="spec-season" type="text" value="">
<label for="spec-cardset">Card Set</label><input id="spec-cardset" type="text" value="">
<textarea id="listingDesc" aria-label="Description" rows="3">44 authentic 1968 O-Pee-Chee Baseball Cards. Select one card or several for combined shipping!</textarea>
<div id="editor" role="dialog" hidden>
  <h2>Edit variations</h2>
  <label for="attrName">Variation name</label>
  <input id="attrName" placeholder="Name your variation">
  <button id="removeCards" aria-label="Remove Cards attribute">Remove</button>
  <div id="attrChips"></div>
  <input id="msku-custom-parent-attribute-input"
         placeholder="Enter a unique attribute that helps describe how your items vary">
  <button id="parentSave">Save</button>
  <input id="valueBox" placeholder="Add a value">
  <button id="addBtn">Add</button>
  <button id="createOwn" aria-label="Create your own - Cards">+ Create your own - Cards</button>
  <input id="ownValue" hidden>
  <label for="msku-custom-option-input">+ Create your own - Cards</label>
  <input id="msku-custom-option-input">
  <button id="valueAdd">Add</button>
  <ul id="chips"></ul>
  <button id="continueBtn">Continue</button>
  <div id="grid" hidden>
    <table>
      <thead><tr><th>Card choice</th><th>SKU</th><th>Price</th>
      <th>Quantity</th><th>Photo</th></tr></thead>
      <tbody id="gridBody"></tbody>
    </table>
  </div>
  <button id="applyBtn">Apply</button>
</div>
<script>
(function () {
  var editor = document.getElementById("editor");
  document.getElementById("editVars").addEventListener("click", function () {
    editor.hidden = false;
  });
  document.getElementById("listItem").addEventListener("click", function () {
    window.__listed = true;
  });
  document.getElementById("applyBtn").addEventListener("click", function () {
    window.__applied = true;
  });
  function appendChip(value) {
    var li = document.createElement("li");
    li.textContent = value;
    //  A committed value carries its own delete control - the marker
    //  that separates a chip from the typeahead's echo (report-23).
    //  No text of its own: the chip's text has to stay exactly the
    //  value the checks match against.
    var del = document.createElement("button");
    del.type = "button";
    del.setAttribute("aria-label", "Remove " + value + " option");
    del.addEventListener("click", function () { li.remove(); });
    li.appendChild(del);
    document.getElementById("chips").appendChild(li);
  }
  function addNow() {
    var box = document.getElementById("valueBox");
    var value = box.value.trim();
    if (!value) return;
    appendChip(value);
    box.value = "";
  }
  document.getElementById("addBtn").addEventListener("click", addNow);
  document.getElementById("valueBox").addEventListener("keydown", function (event) {
    if (event.key === "Enter") { event.preventDefault(); addNow(); }
  });
  //  This editor's value box has no wording of its own: it belongs to the
  //  "create your own" control and appears when that control is pressed.
  document.getElementById("createOwn").addEventListener("click", function () {
    window.__createPressed = (window.__createPressed || 0) + 1;
    document.getElementById("ownValue").hidden = false;
    document.getElementById("ownValue").focus();
  });
  function addFrom(box) {
    var value = box.value.trim();
    if (!value) return;
    appendChip(value);
    box.value = "";
  }
  document.getElementById("ownValue").addEventListener("keydown", function (event) {
    if (event.key === "Enter") { event.preventDefault(); addFrom(event.target); }
  });
  //  This editor's real box: an id like the live page's msku-custom-option-input,
  //  a label, no placeholder of its own - and Enter does NOT commit here,
  //  the same as the live editor: the Add beside the box does.
  document.getElementById("valueAdd").addEventListener("click", function () {
    addFrom(document.getElementById("msku-custom-option-input"));
  });
  //  The live editor's typeahead echoes whatever is typed as a
  //  suggestion on the page - words committed nowhere. An empty box
  //  closes it; a chip stays. The run's own check has to tell them
  //  apart (report-22: forty "entered" values that no save contained).
  function acEcho(event) {
    var text = String(event.target.value || "").trim();
    var old = document.getElementById("acEcho");
    if (old) old.parentNode.removeChild(old);
    if (!text) return;
    var div = document.createElement("div");
    div.id = "acEcho";
    div.textContent = text;
    document.getElementById("editor").appendChild(div);
  }
  function acEchoOff() {
    var old = document.getElementById("acEcho");
    if (old) old.parentNode.removeChild(old);
  }
  document.getElementById("valueBox").addEventListener("input", acEcho);
  document.getElementById("valueBox").addEventListener("blur", acEchoOff);
  document.getElementById("msku-custom-option-input")
    .addEventListener("input", acEcho);
  document.getElementById("msku-custom-option-input")
    .addEventListener("blur", acEchoOff);
  //  The attribute row: the template's own attribute, and the form that
  //  creates a new one.
  document.getElementById("removeCards").addEventListener("click", function () {
    this.remove();
    window.__cardsRemoved = true;
  });
  function createAttribute() {
    var box = document.getElementById("msku-custom-parent-attribute-input");
    var name = box.value.trim();
    if (!name) return;
    var chip = document.createElement("button");
    chip.setAttribute("aria-label", "Remove " + name + " attribute");
    chip.textContent = "Remove";
    document.getElementById("attrChips").appendChild(chip);
    box.value = "";
    window.__createdAttribute = name;
  }
  document.getElementById("msku-custom-parent-attribute-input").addEventListener(
    "keydown", function (event) {
      if (event.key === "Enter") { event.preventDefault(); createAttribute(); }
    });
  document.getElementById("parentSave").addEventListener("click", createAttribute);
  document.getElementById("continueBtn").addEventListener("click", function () {
    document.getElementById("grid").hidden = false;
    var body = document.getElementById("gridBody");
    body.innerHTML = "";
    Array.prototype.forEach.call(document.querySelectorAll("#chips li"), function (chip) {
      var tr = document.createElement("tr");
      function textCell(text) {
        var td = document.createElement("td");
        td.textContent = text;
        tr.appendChild(td);
      }
      textCell(chip.textContent);
      var sku = document.createElement("td");
      var skuInput = document.createElement("input");
      skuInput.placeholder = "SKU";
      sku.appendChild(skuInput);
      tr.appendChild(sku);
      var price = document.createElement("td");
      var priceInput = document.createElement("input");
      priceInput.placeholder = "Price";
      price.appendChild(priceInput);
      tr.appendChild(price);
      var qty = document.createElement("td");
      var qtyButton = document.createElement("button");
      qtyButton.setAttribute("aria-label", "Edit quantity");
      qtyButton.textContent = "Edit";
      qty.appendChild(qtyButton);
      tr.appendChild(qty);
      var photo = document.createElement("td");
      var photoButton = document.createElement("button");
      photoButton.setAttribute("aria-label", "Add photo");
      photoButton.textContent = "Add photo";
      var fileInput = document.createElement("input");
      fileInput.type = "file";
      photo.appendChild(photoButton);
      photo.appendChild(fileInput);
      tr.appendChild(photo);
      body.appendChild(tr);
    });
  });
  document.getElementById("gridBody").addEventListener("click", function (event) {
    var target = event.target;
    var button = target && target.closest ?
      target.closest('button[aria-label="Edit quantity"]') : null;
    if (!button) return;
    var td = button.parentNode;
    td.innerHTML = "";
    var input = document.createElement("input");
    input.placeholder = "Quantity";
    td.appendChild(input);
    input.focus();
  });
})();
</script>
</body></html>"""

DOM_DRIVER = """
const fs = require("fs");
const path = require("path");
const { JSDOM } = require("jsdom");
const html = fs.readFileSync(path.join(__dirname, "fixture.html"), "utf8");
const script = fs.readFileSync("__SCRIPT__", "utf8");
const cfg = JSON.parse(fs.readFileSync(path.join(__dirname, "cfg.json"), "utf8"));
const dom = new JSDOM(html, {
  runScripts: "dangerously",
  url: "https://www.ebay.ca/lstng/template?mode=edit&templateId=6765153012"
});
dom.window.eval(script);
const ac = dom.window.__ac;
const document = dom.window.document;
function assert(condition, what) {
  if (!condition) { console.error("FAIL: " + what); process.exit(1); }
}
(async function () {
  ac.init(cfg);
  assert(ac._helpers.allowed("List item") === false, "the List item button is refused");

  //  eBay's bot check is a page of its own (report-30: it has
  //  buttons, so the old ready() counted it as the listing form and
  //  the install died there - the run stopped at the first page).
  //  It is never ready, and it says so.
  const realUrl = dom.window.location.href;
  dom.window.history.replaceState(null, "",
                                  "/splashui/challenge?ap=1&appName=orch");
  let readyState = ac.ready();
  assert(readyState.challenge === true && readyState.ready === false,
         "the verification page is never ready: " +
         JSON.stringify(readyState));
  dom.window.history.replaceState(null, "", realUrl);
  readyState = ac.ready();
  assert(readyState.ready === true && readyState.challenge === false,
         "the listing form is ready again: " + JSON.stringify(readyState));

  //  Before the dialog is open: the listing form alone is not the
  //  variations editor, and its own Custom label field is not the field
  //  the variation's name goes into.
  assert(ac.inVariations() === false, "the listing form alone does not count as the editor");
  let result = ac.setAttributeName("Card choice");
  assert(result.ok === false, "with no dialog open there is no name field to type into");
  assert(document.getElementById("customLabel").value === "",
         "the Custom label field is never touched");

  result = ac.openVariations();
  assert(result.ok && result.clicked === "Edit variations",
         "Edit variations clicked: " + JSON.stringify(result));
  assert(ac.inVariations(), "the dialog counts as the variations editor");
  assert(document.getElementById("editor").hidden === false, "the dialog is open");

  //  An attribute the template already has: no name field is shown, and
  //  the values already listed under it are what says this editor is
  //  usable as it stands.
  const nameField = document.getElementById("attrName");
  const listed = document.createElement("li");
  listed.textContent = "Card One";
  document.getElementById("chips").appendChild(listed);
  nameField.hidden = true;
  result = ac.setAttributeName("Card choice");
  assert(result.ok && result.existing,
         "the attribute already in the template is used as it is: " + JSON.stringify(result));
  listed.remove();
  result = ac.setAttributeName("Card choice");
  assert(!result.ok, "no name field and nothing listed: stop, do not guess");
  nameField.hidden = false;

  //  The editor's form can live in an embedded frame: the dialog is in the
  //  page, the fields are in the frame, and the search has to reach in.
  const frame = document.createElement("iframe");
  frame.id = "tool";
  document.getElementById("editor").appendChild(frame);
  await new Promise(function (resolve) { setTimeout(resolve, 0); });  // the frame's document
  const frameDoc = frame.contentDocument;
  frameDoc.body.innerHTML =
    '<input id="frameName" placeholder="Name your variation">' +
    '<input id="frameValue" placeholder="Add a value">';
  nameField.hidden = true;
  result = ac.setAttributeName("Card choice");
  assert(result.ok, "the name field inside the embedded frame is found: " + JSON.stringify(result));
  assert(frameDoc.getElementById("frameName").value === "Card choice",
         "typed into the frame's field, not somewhere on the page");
  nameField.hidden = false;
  frame.remove();

  result = ac.setAttributeName("Card choice");
  assert(result.ok, "the variation was named: " + JSON.stringify(result));
  assert(!result.existing, "the name field is used when there is one");
  assert(document.getElementById("attrName").value === "Card choice",
         "the name field holds Card choice");

  //  The card choices get their own attribute: created here, used if the
  //  listing already has it, and the template's old one removed on order -
  //  the one directed destructive click, on a control whose words are
  //  exactly "Remove Cards attribute".
  result = await ac.ensureAttribute("Cards:");
  assert(result.ok && !result.existing,
         "the new attribute was created: " + JSON.stringify(result));
  assert(dom.window.__createdAttribute === "Cards:",
         "the editor was told the name Cards:");
  result = await ac.ensureAttribute("Cards:");
  assert(result.ok && result.existing,
         "the second time it is simply there: " + JSON.stringify(result));
  assert(result.others.indexOf("Cards") !== -1,
         "the old attribute is reported as present: " + JSON.stringify(result.others));
  result = await ac.removeAttribute("Cards");
  assert(result.ok && !result.skipped,
         "the old attribute was removed: " + JSON.stringify(result));
  assert(dom.window.__cardsRemoved, "the remove control was pressed");
  assert(!document.getElementById("removeCards"), "the control is gone with it");
  result = await ac.removeAttribute("Cards");
  assert(result.ok && result.skipped,
         "removing what is not there says so: " + JSON.stringify(result));
  result = await ac.ensureAttribute("Cards:");
  assert(result.ok && result.existing,
         "still there after the cleanup: " + JSON.stringify(result));

  //  The template's own values, deleted before the new cards go in:
  //  each carries the words "Remove <value> option" and lives in the
  //  attribute's own panel - the scoped container is what makes this
  //  safe, so another attribute's values are never in reach, and with
  //  no container that names the attribute the answer is a refusal,
  //  never a sweep of every remove on the page.
  const editor = document.getElementById("editor");
  function optionPanel(id, attribute, values) {
    const panel = document.createElement("div");
    panel.id = id;
    const keeper = document.createElement("button");
    keeper.setAttribute("aria-label", "Create your own - " + attribute);
    keeper.textContent = "+ Create your own - " + attribute;
    panel.appendChild(keeper);
    for (const value of values) {
      const row = document.createElement("div");
      const chip = document.createElement("span");
      chip.textContent = value;
      const del = document.createElement("button");
      del.className = "optDel";
      del.setAttribute("aria-label", "Remove " + value + " option");
      del.textContent = "x";
      del.addEventListener("click", function () {
        dom.window.__removedValues = (dom.window.__removedValues || []);
        dom.window.__removedValues.push(value);
        del.remove();
      });
      row.appendChild(chip);
      row.appendChild(del);
      panel.appendChild(row);
    }
    editor.appendChild(panel);
    return panel;
  }
  const stylesPanel = optionPanel("stylesPanel", "Styles", ["Red", "Blue"]);
  const customPanel = optionPanel("customPanel", "Customized", ["Yes"]);
  result = await ac.clearOptions("Styles");
  assert(result.ok && result.removed === 2,
         "both values of Styles were deleted: " + JSON.stringify(result));
  assert(result.values.join(",") === "Red,Blue",
         "the deleted values are reported: " + JSON.stringify(result.values));
  assert(dom.window.__removedValues.join(",") === "Red,Blue",
         "the page's own controls were pressed, in order");
  assert(!stylesPanel.querySelector('[aria-label="Remove Red option"]') &&
         !stylesPanel.querySelector('[aria-label="Remove Blue option"]'),
         "both delete controls are gone with their values");
  assert(!!customPanel.querySelector('[aria-label="Remove Yes option"]'),
         "the other attribute's values are not in reach");

  //  The header's own "Remove <name> attribute" is the second way in,
  //  for an attribute with no create-your-own row.
  const legacyPanel = document.createElement("div");
  legacyPanel.id = "legacyPanel";
  const legacyHeader = document.createElement("button");
  legacyHeader.setAttribute("aria-label", "Remove Legacy attribute");
  legacyHeader.textContent = "Remove";
  legacyPanel.appendChild(legacyHeader);
  const legacyDel = document.createElement("button");
  legacyDel.className = "optDel";
  legacyDel.setAttribute("aria-label", "Remove Old Time option");
  legacyDel.textContent = "x";
  legacyDel.addEventListener("click", function () {
    dom.window.__legacyGone = true;
    legacyDel.remove();
  });
  legacyPanel.appendChild(legacyDel);
  editor.appendChild(legacyPanel);
  result = await ac.clearOptions("Legacy");
  assert(result.ok && result.removed === 1,
         "the header's panel is found too: " + JSON.stringify(result));
  assert(dom.window.__legacyGone === true, "its control was pressed");

  //  No container that names the attribute: a stray delete control
  //  elsewhere on the page is reported, never pressed. The name box is
  //  hidden for this one: the door sequence would type into it and the
  //  page would answer with an attribute chip whose header climbs to
  //  the whole editor - the trail has to be testable without that
  //  side effect.
  const strayPanel = document.createElement("div");
  strayPanel.id = "strayPanel";
  const strayDel = document.createElement("button");
  strayDel.className = "optDel";
  strayDel.setAttribute("aria-label", "Remove Stray option");
  strayDel.textContent = "x";
  strayPanel.appendChild(strayDel);
  editor.appendChild(strayPanel);
  const nameBox = document.getElementById("msku-custom-parent-attribute-input");
  nameBox.hidden = true;
  result = await ac.clearOptions("Nothing");
  nameBox.hidden = false;
  assert(!result.ok, "without a container that names it, nothing is swept: " +
         JSON.stringify(result));
  assert(result.reason.indexOf("no delete controls") === 0,
         "the refusal says what was missing: " + result.reason);
  assert(result.reason.indexOf("visible 'Remove ... option' buttons") !== -1,
         "and how many delete controls were seen: " + result.reason);
  assert(result.reason.indexOf("no 'Add' control") !== -1 &&
         result.reason.indexOf("no box to type the name into") !== -1,
         "both doors tried and both refused are in the trail: " + result.reason);
  assert(!!document.querySelector('[aria-label="Remove Stray option"]'),
         "the stray control was never pressed");

  //  The live page keeps its delete controls behind the panel's own
  //  opener: with none visible the run presses "+ Add" - the words
  //  that showed all 44 on the live page - and leaves what it opened
  //  open: the new card choices are typed into that editor, and the
  //  panel's own Cancel only ever hid it (report-21/22 - the boxes
  //  every value went into read [not visible]).
  const hiddenPanel = document.createElement("div");
  hiddenPanel.id = "hiddenPanel";
  const hiddenKeeper = document.createElement("button");
  hiddenKeeper.setAttribute("aria-label", "Create your own - Hidden");
  hiddenKeeper.textContent = "+ Create your own - Hidden";
  hiddenPanel.appendChild(hiddenKeeper);
  const hiddenDlg = document.createElement("div");
  hiddenDlg.setAttribute("role", "dialog");
  hiddenDlg.hidden = true;
  const hiddenNote = document.createElement("p");
  hiddenNote.textContent = "Add variation attribute";
  hiddenDlg.appendChild(hiddenNote);
  const hiddenCancel = document.createElement("button");
  hiddenCancel.type = "button";
  hiddenCancel.textContent = "Cancel";
  hiddenCancel.addEventListener("click", function () {
    dom.window.__doorClosed = true;
    hiddenDlg.hidden = true;
  });
  hiddenDlg.appendChild(hiddenCancel);
  for (const value of ["Gone One", "Gone Two"]) {
    const del = document.createElement("button");
    del.className = "optDel";
    del.setAttribute("aria-label", "Remove " + value + " option");
    del.textContent = "x";
    del.addEventListener("click", function () {
      dom.window.__hiddenGone = (dom.window.__hiddenGone || []);
      dom.window.__hiddenGone.push(value);
      del.remove();
    });
    hiddenDlg.appendChild(del);
  }
  hiddenPanel.appendChild(hiddenDlg);
  editor.appendChild(hiddenPanel);
  const addOpener = document.createElement("button");
  addOpener.setAttribute("aria-label", "Add");
  addOpener.textContent = "+ Add";
  addOpener.addEventListener("click", function () {
    dom.window.__addPressed = (dom.window.__addPressed || 0) + 1;
    hiddenDlg.hidden = false;
  });
  editor.appendChild(addOpener);
  result = await ac.clearOptions("Hidden");
  assert(result.ok && result.removed === 2,
         "the panel's opener revealed the controls: " + JSON.stringify(result));
  assert(dom.window.__addPressed === 1, "'+ Add' was pressed exactly once");
  assert(dom.window.__hiddenGone.join(",") === "Gone One,Gone Two",
         "the page's own controls were pressed, in order");
  assert(dom.window.__doorClosed !== true,
         "the panel is left open for the new values - Cancel only hid " +
         "the editor");
  assert(result.notes && result.notes.join(" ").indexOf("'Add'") !== -1,
         "the opener is in the log: " + JSON.stringify(result.notes));
  assert(result.notes.join(" ")
             .indexOf("left the value editor open for the new values") !== -1,
         "the open editor is in the log: " + JSON.stringify(result.notes));
  hiddenPanel.remove();
  addOpener.remove();

  //  report-22: a save with no values in it is what makes eBay refuse
  //  variations on the listing ("the original listing did not include
  //  them. To use variations, create a new listing."). One of the
  //  template's values stays standing until the new cards are in, and
  //  then exactly that one is deleted - never a new card's control.
  const keepPanel = document.createElement("div");
  keepPanel.id = "keepPanel";
  const keepKeeper = document.createElement("button");
  keepKeeper.setAttribute("aria-label", "Create your own - Kept");
  keepKeeper.textContent = "+ Create your own - Kept";
  keepPanel.appendChild(keepKeeper);
  for (const value of ["Old One", "Old Two", "Old Three"]) {
    const del = document.createElement("button");
    del.className = "optDel";
    del.setAttribute("aria-label", "Remove " + value + " option");
    del.textContent = "x";
    del.addEventListener("click", function () { del.remove(); });
    keepPanel.appendChild(del);
  }
  editor.appendChild(keepPanel);
  result = await ac.clearOptions("Kept", {keep: 1});
  assert(result.ok && result.removed === 2,
         "all but one of the template's values are deleted: " +
         JSON.stringify(result));
  assert(result.kept && result.kept.length === 1 &&
             result.kept[0] === "Old Three",
         "the value left standing is named: " + JSON.stringify(result.kept));
  //  a new card lands while the old value still stands, with its own
  //  control beside it in the same panel
  const newDel = document.createElement("button");
  newDel.className = "optDel";
  newDel.setAttribute("aria-label",
                      "Remove New Card 1972 O-Pee-Chee option");
  newDel.textContent = "x";
  keepPanel.appendChild(newDel);
  result = await ac.clearOptions("Kept", {only: result.kept});
  assert(result.ok && result.removed === 1,
         "only the kept value is deleted: " + JSON.stringify(result));
  assert(!document.querySelector('[aria-label="Remove Old Three option"]'),
         "the kept value's control is gone");
  assert(!!document.querySelector(
             '[aria-label="Remove New Card 1972 O-Pee-Chee option"]'),
         "the new card's control is untouched by the cleanup");
  keepPanel.remove();

  //  report-24: the seller's own first step comes before any door -
  //  the section's Edit opens the values in place, so the run never
  //  types the attribute's own name into "Add your own attribute"
  //  and saves it (a press that can leave the listing's attribute
  //  half-attached: forty values listed, zero rows).
  const editPanel = document.createElement("div");
  editPanel.id = "editPanel";
  const editKeeper = document.createElement("button");
  editKeeper.setAttribute("aria-label", "Create your own - Edited");
  editKeeper.textContent = "+ Create your own - Edited";
  editPanel.appendChild(editKeeper);
  const editList = document.createElement("div");
  editList.hidden = true;
  for (const value of ["Shown One", "Shown Two"]) {
    const del = document.createElement("button");
    del.className = "optDel";
    del.setAttribute("aria-label", "Remove " + value + " option");
    del.textContent = "x";
    del.addEventListener("click", function () { del.remove(); });
    editList.appendChild(del);
  }
  editPanel.appendChild(editList);
  editor.appendChild(editPanel);
  const editOpener = document.createElement("button");
  editOpener.id = "msku-edit-variation-button";
  editOpener.textContent = "Edit";
  editOpener.addEventListener("click", function () { editList.hidden = false; });
  editor.appendChild(editOpener);
  const addsBefore = dom.window.__addPressed || 0;
  result = await ac.clearOptions("Edited");
  assert(result.ok && result.removed === 2,
         "the Edit revealed the controls: " + JSON.stringify(result));
  assert((dom.window.__addPressed || 0) === addsBefore,
         "the Add door was not needed once Edit opened the section");
  assert(result.notes.join(" ")
             .indexOf("delete controls appeared after Edit") !== -1,
         "the Edit is in the log: " + JSON.stringify(result.notes));
  editPanel.remove();
  editOpener.remove();

  //  ...and when the opener alone is not enough, the sequence the
  //  live page answered to next: the name typed into the box and Save
  //  pressed (the presses runs 13:33/14:02 made).
  const latePanel = document.createElement("div");
  latePanel.id = "latePanel";
  const lateKeeper = document.createElement("button");
  lateKeeper.setAttribute("aria-label", "Create your own - Late");
  lateKeeper.textContent = "+ Create your own - Late";
  latePanel.appendChild(lateKeeper);
  const lateDel = document.createElement("button");
  lateDel.className = "optDel";
  lateDel.setAttribute("aria-label", "Remove Hidden Value option");
  lateDel.textContent = "x";
  lateDel.hidden = true;
  lateDel.addEventListener("click", function () {
    dom.window.__lateGone = true;
    lateDel.remove();
  });
  latePanel.appendChild(lateDel);
  const lateHost = document.createElement("div");
  lateHost.id = "lateHost";
  const lateBox = document.createElement("input");
  lateBox.id = "lateBox";
  lateBox.placeholder = "Enter a unique attribute that helps describe how your items vary";
  const lateSave = document.createElement("button");
  lateSave.type = "button";
  lateSave.textContent = "Save";
  lateHost.appendChild(lateBox);
  lateHost.appendChild(lateSave);
  latePanel.appendChild(lateHost);
  editor.appendChild(latePanel);
  lateBox.addEventListener("input", function () {
    if (lateBox.value === "Late") dom.window.__lateTyped = true;
  });
  lateSave.addEventListener("click", function () {
    if (dom.window.__lateTyped) {
      dom.window.__lateSaved = true;
      lateDel.hidden = false;
    }
  });
  nameBox.hidden = true;
  result = await ac.clearOptions("Late");
  nameBox.hidden = false;
  assert(result.ok && result.removed === 1,
         "Save revealed the last hidden control: " + JSON.stringify(result));
  assert(dom.window.__lateTyped === true && dom.window.__lateSaved === true,
         "the name was typed and Save pressed: " + JSON.stringify(result.notes));
  assert(dom.window.__lateGone === true, "the revealed control was pressed");
  latePanel.remove();

  //  A dialog that is not the scope's shell, found with no named
  //  control anywhere: the last root the search is allowed to try.
  const vividDlg = document.createElement("div");
  vividDlg.id = "vividDlg";
  vividDlg.setAttribute("role", "dialog");
  const vividKeeperGone = document.createElement("button");
  vividKeeperGone.setAttribute("aria-label", "Remove Loud option");
  vividKeeperGone.textContent = "x";
  vividKeeperGone.addEventListener("click", function () {
    dom.window.__vividGone = true;
    vividKeeperGone.remove();
  });
  vividDlg.appendChild(vividKeeperGone);
  editor.appendChild(vividDlg);
  result = await ac.clearOptions("Vivid");
  assert(result.ok && result.removed === 1,
         "a dialog's own controls are the last root: " + JSON.stringify(result));
  assert(dom.window.__vividGone === true, "its control was pressed");
  vividDlg.remove();

  //  A yes/no the page raises about losing a value's rows: answered
  //  only when it appeared from this click, and only with its own
  //  affirmative control.
  const stickyPanel = document.createElement("div");
  stickyPanel.id = "stickyPanel";
  const stickyKeeper = document.createElement("button");
  stickyKeeper.setAttribute("aria-label", "Create your own - Sticky");
  stickyKeeper.textContent = "+ Create your own - Sticky";
  stickyPanel.appendChild(stickyKeeper);
  const stickyDel = document.createElement("button");
  stickyDel.className = "optDel";
  stickyDel.setAttribute("aria-label", "Remove Held Back option");
  stickyDel.textContent = "x";
  const stickyDlg = document.createElement("div");
  stickyDlg.setAttribute("role", "dialog");
  stickyDlg.hidden = true;
  const stickyNote = document.createElement("p");
  stickyNote.textContent = "Lose its rows?";
  const stickyYes = document.createElement("button");
  stickyYes.type = "button";
  stickyYes.textContent = "Yes";
  stickyDlg.appendChild(stickyNote);
  stickyDlg.appendChild(stickyYes);
  stickyDel.addEventListener("click", function () {
    stickyDlg.hidden = false;
  });
  stickyYes.addEventListener("click", function () {
    dom.window.__stickyConfirmed = true;
    stickyDlg.hidden = true;
    stickyDel.remove();
  });
  stickyPanel.appendChild(stickyDel);
  stickyPanel.appendChild(stickyDlg);
  editor.appendChild(stickyPanel);
  result = await ac.clearOptions("Sticky");
  assert(result.ok && result.removed === 1,
         "the page's yes/no was answered: " + JSON.stringify(result));
  assert(dom.window.__stickyConfirmed === true, "its Yes control was pressed");
  assert(result.notes && result.notes.length &&
         result.notes.join(" ").indexOf("Yes") !== -1,
         "the answer is kept for the log: " + JSON.stringify(result.notes));

  //  A control that answers nothing: the wait ends in a failure line
  //  that names the value, not a silent move on to the next one.
  const frozenPanel = document.createElement("div");
  frozenPanel.id = "frozenPanel";
  const frozenKeeper = document.createElement("button");
  frozenKeeper.setAttribute("aria-label", "Create your own - Frozen");
  frozenKeeper.textContent = "+ Create your own - Frozen";
  frozenPanel.appendChild(frozenKeeper);
  const frozenDel = document.createElement("button");
  frozenDel.className = "optDel";
  frozenDel.setAttribute("aria-label", "Remove Stuck option");
  frozenDel.textContent = "x";
  frozenPanel.appendChild(frozenDel);
  editor.appendChild(frozenPanel);
  result = await ac.clearOptions("Frozen");
  assert(!result.ok, "a delete that answers nothing stops: " +
         JSON.stringify(result));
  assert(result.reason.indexOf("Stuck") !== -1,
         "the value is named: " + result.reason);
  assert(result.reason.indexOf("still listed") !== -1,
         "and so is what happened: " + result.reason);
  for (const id of ["stylesPanel", "customPanel", "legacyPanel", "strayPanel",
                    "stickyPanel", "frozenPanel"]) {
    const gone = document.getElementById(id);
    if (gone) gone.remove();
  }

  //  Creating the attribute against the live page's shape: a Save buried
  //  under wrappers (run 12:34 found nothing at three containers, with
  //  the Save plainly there in the snapshot), a Save that answers only
  //  after a round-trip, a Save that cannot be pressed, and a form with
  //  no Save at all - each failure line has to say which it met.
  const timing = ac._helpers.saveTiming;
  const originalInput = document.getElementById("msku-custom-parent-attribute-input");
  originalInput.remove();
  function scenarioRow(opts) {
    const row = document.createElement("div");
    row.id = opts.id + "-row";
    const box = document.createElement("input");
    box.id = opts.id + "-box";
    box.placeholder = "Enter a unique attribute that helps describe";
    if (opts.clears) {
      //  The page wiping the box behind us, as run 13:33 left it: a Save
      //  pressed on an empty box does nothing.
      box.addEventListener("input", function () {
        setTimeout(function () { box.value = ""; }, 0);
      });
    }
    let holder = box;
    for (let d = 0; d < (opts.depth || 0); d++) {
      const wrap = document.createElement("div");
      wrap.appendChild(holder);
      holder = wrap;
    }
    const host = document.createElement("div");
    if (opts.dialog) {
      host.setAttribute("role", "dialog");
      const note = document.createElement("p");
      note.textContent = opts.dialogText || "";
      host.appendChild(note);
    }
    host.appendChild(holder);
    if (!opts.bare) {
      const save = document.createElement("button");
      save.type = "button";
      save.textContent = "Save";
      if (opts.disabled) save.disabled = true;
      save.addEventListener("click", function () {
        if (opts.dead) return;
        if (opts.clears && !box.value) return;   // an empty box creates nothing
        setTimeout(function () {
          const chip = document.createElement("button");
          chip.setAttribute("aria-label", "Remove " + opts.name + " attribute");
          chip.textContent = "Remove";
          document.getElementById("attrChips").appendChild(chip);
          box.value = "";
        }, opts.delay || 0);
      });
      host.appendChild(save);
    }
    row.appendChild(host);
    document.getElementById("editor").appendChild(row);
    return row;
  }

  const deepRow = scenarioRow({ id: "deep", name: "Deep:", depth: 5 });
  result = await ac.ensureAttribute("Deep:");
  assert(result.ok && !result.existing,
         "a Save above five wrappers is still the field's own: " + JSON.stringify(result));
  const deepChip = document.querySelector('[aria-label="Remove Deep: attribute"]');
  assert(deepChip, "the deep Save created the attribute");
  deepChip.remove();
  deepRow.remove();

  const lateRow = scenarioRow({ id: "late", name: "Late:", delay: 1200 });
  result = await ac.ensureAttribute("Late:");
  assert(result.ok && !result.existing,
         "a save that lands slowly is still waited for: " + JSON.stringify(result));
  const lateChip = document.querySelector('[aria-label="Remove Late: attribute"]');
  assert(lateChip, "the chip arrived once the save did");
  lateChip.remove();
  lateRow.remove();

  timing.pollMs = 20;
  timing.tries = 3;
  timing.attempts = 1;
  const deadRow = scenarioRow({ id: "dead", name: "Never:", dead: true,
                                dialog: true, dialogText: "That name is taken." });
  result = await ac.ensureAttribute("Never:");
  assert(!result.ok, "a save that does nothing fails: " + JSON.stringify(result));
  assert(/save: clicked 'Save' ok \(box held 'Never:'\)/.test(result.reason),
         "the failure line says the Save was pressed and what the box held: " +
         result.reason);
  assert(/box: 'Never:' connected, in the dialog/.test(result.reason),
         "the failure line says where the box ended up: " + result.reason);
  assert(/dialog says: "[^"]*That name is taken/.test(result.reason),
         "the failure line quotes what the dialog answered: " + result.reason);
  deadRow.remove();

  const offRow = scenarioRow({ id: "off", name: "Off:", disabled: true });
  result = await ac.ensureAttribute("Off:");
  assert(!result.ok && /not available/.test(result.reason),
         "the failure line names a Save that could not be pressed: " + result.reason);
  offRow.remove();

  //  The page clears the box between the typing and the press (run
  //  13:33's empty box): the name is typed again before Save, or the
  //  press lands on nothing.
  const wipeRow = scenarioRow({ id: "wipe", name: "Wipe:", clears: true });
  result = await ac.ensureAttribute("Wipe:");
  assert(result.ok && !result.existing,
         "a box cleared behind us is typed into again before the press: " +
         JSON.stringify(result));
  const wipeChip = document.querySelector('[aria-label="Remove Wipe: attribute"]');
  assert(wipeChip, "the retyped name reached Save");
  wipeChip.remove();
  wipeRow.remove();

  const bareRow = scenarioRow({ id: "bare", name: "Bare:", bare: true });
  result = await ac.ensureAttribute("Bare:");
  assert(!result.ok && /no save found/.test(result.reason),
         "the failure line says no Save was there: " + result.reason);
  bareRow.remove();

  //  The editor's own way to create an attribute, the flow the seller
  //  uses by hand: its Add opens the box, the name goes into that box,
  //  Save commits it - and the Add's box wins over an inline field of
  //  the same wording.
  const addState = { pressed: 0 };
  function addScenarioRow(opts) {
    const row = document.createElement("div");
    row.id = opts.id + "-row";
    const add = document.createElement("button");
    add.type = "button";
    add.setAttribute("aria-label", "Add");
    add.textContent = "+ Add";
    add.addEventListener("click", function () { addState.pressed += 1; });
    row.appendChild(add);
    if (opts.inline) {
      const inline = document.createElement("input");
      inline.id = opts.id + "-inline";
      inline.placeholder = "Enter a unique attribute that helps describe";
      row.appendChild(inline);
    }
    const popup = document.createElement("div");
    popup.setAttribute("role", "dialog");
    const box = document.createElement("input");
    box.id = opts.id + "-box";
    box.placeholder = "Enter a unique attribute that helps describe";
    popup.appendChild(box);
    const save = document.createElement("button");
    save.type = "button";
    save.textContent = "Save";
    save.addEventListener("click", function () {
      const chip = document.createElement("button");
      chip.setAttribute("aria-label", "Remove " + opts.name + " attribute");
      chip.textContent = "Remove";
      document.getElementById("attrChips").appendChild(chip);
      box.value = "";
    });
    popup.appendChild(save);
    row.appendChild(popup);
    document.getElementById("editor").appendChild(row);
    return row;
  }

  const popRow = addScenarioRow({ id: "pop", name: "Pop:", inline: true });
  result = await ac.ensureAttribute("Pop:");
  assert(result.ok && !result.existing,
         "the Add's box took the name and Save committed it: " + JSON.stringify(result));
  assert(addState.pressed === 1,
         "the attributes' own Add was pressed: " + addState.pressed);
  assert(!popRow.querySelector("#pop-inline").value,
         "the name went into the Add's box, not the inline field");
  const popChip = document.querySelector('[aria-label="Remove Pop: attribute"]');
  assert(popChip, "the popup's Save created the attribute");
  popChip.remove();
  popRow.remove();

  timing.pollMs = 400;
  timing.tries = 10;
  timing.attempts = 2;
  document.getElementById("editor").insertBefore(
    originalInput, document.getElementById("parentSave"));

  //  The attributes sit behind the section's own Edit button (the
  //  seller: "I have to click the edit button to start to create the
  //  new attributes") - with nothing else on the page to create an
  //  attribute in, the run presses it itself: first by the id the page
  //  gives the button, then by the heading it sits beside.
  const parentBox = document.getElementById("msku-custom-parent-attribute-input");
  parentBox.hidden = true;
  let editPressed = 0;
  const editById = document.createElement("button");
  editById.id = "msku-edit-variation-button";
  editById.type = "button";
  editById.textContent = "Edit";
  editById.addEventListener("click", function () {
    editPressed += 1;
    parentBox.hidden = false;
  });
  document.getElementById("editor").appendChild(editById);
  result = await ac.ensureAttribute("EditMade:");
  assert(result.ok && result.strategy === "created the attribute",
         "the Edit button opened the attributes: " + JSON.stringify(result));
  assert(editPressed === 1, "Edit was pressed exactly once: " + editPressed);
  const editChip = document.querySelector('[aria-label="Remove EditMade: attribute"]');
  assert(editChip, "the attribute was created through Edit");
  if (editChip) editChip.remove();
  editById.remove();

  parentBox.hidden = true;
  const editHead = document.createElement("strong");
  editHead.textContent = "Attributes and options you've selected";
  const editByHead = document.createElement("button");
  editByHead.type = "button";
  editByHead.textContent = "Edit";
  editByHead.addEventListener("click", function () {
    editPressed += 1;
    parentBox.hidden = false;
  });
  const editRow = document.createElement("div");
  editRow.appendChild(editHead);
  editRow.appendChild(editByHead);
  document.getElementById("editor").appendChild(editRow);
  result = await ac.ensureAttribute("ViaHeading:");
  assert(result.ok && result.strategy === "created the attribute",
         "the heading's Edit opened the attributes: " + JSON.stringify(result));
  assert(editPressed === 2, "both Edits were pressed: " + editPressed);
  const headChip = document.querySelector('[aria-label="Remove ViaHeading: attribute"]');
  assert(headChip, "the attribute was created through the heading");
  if (headChip) headChip.remove();
  editRow.remove();
  parentBox.hidden = false;

  result = await ac.addValue("Card One");
  assert(result.ok && !result.skipped, "first card choice typed: " + JSON.stringify(result));
  //  report-23: "entered" has to mean a chip with its own delete
  //  control - the echo of a typed name carries no such control.
  assert(result.listed === true,
         "the value carries its delete control: " + JSON.stringify(result));
  assert(/li/.test(result.via || ""),
         "the match was found in the values list: " + JSON.stringify(result.via));
  result = await ac.addValue("Card Two");
  assert(result.ok, "second card choice typed: " + JSON.stringify(result));
  assert(result.listed === true,
         "the second value carries its delete control too: " + JSON.stringify(result));
  result = await ac.addValue("Card One");
  assert(result.ok && result.skipped, "the repeat was noticed, not typed twice");
  assert(result.listed === true,
         "the skip is backed by the delete control: " + JSON.stringify(result));
  assert(document.querySelectorAll("#chips li").length === 2, "two chips in the dialog");

  //  Where the page shows a value it cuts a long name short (report-15:
  //  every card choice that failed the exact match was longer than every
  //  one that passed, and the cut names were on the page all along): the
  //  chip holds the start of the name, the run holds all of it.
  const longName = "#1 The Champs (Frank Robinson / Hank Bauer / Brooks Robinson) 1967 O-Pee-Chee";
  const cutChip = document.createElement("li");
  cutChip.textContent = longName.slice(0, 50);
  document.getElementById("chips").appendChild(cutChip);
  assert(ac._helpers.hasValue(longName), "a cut chip is the value");
  assert(!ac._helpers.hasValue("No Such Card Choice 1967 O-Pee-Chee Extra Long Name Here"),
         "another name is not this value");
  cutChip.remove();

  //  Continue raises the page's own question about the rows ("Add rows
  //  automatically" / "Update automatically" - report-16's snapshot):
  //  the run answers it from this click's dialog before waiting on the
  //  grid.
  const rowsDlg = document.createElement("div");
  rowsDlg.setAttribute("role", "dialog");
  rowsDlg.hidden = true;
  const addRowsBtn = document.createElement("button");
  addRowsBtn.type = "button";
  addRowsBtn.textContent = "Add rows automatically";
  addRowsBtn.addEventListener("click", function () {
    dom.window.__rowsAnswered = (dom.window.__rowsAnswered || 0) + 1;
    rowsDlg.hidden = true;
  });
  rowsDlg.appendChild(addRowsBtn);
  document.getElementById("editor").appendChild(rowsDlg);
  const openRowsDlg = function () { rowsDlg.hidden = false; };
  document.getElementById("continueBtn").addEventListener("click", openRowsDlg);

  result = await ac.toGrid("Card One");
  assert(result.ok, "the combinations were opened: " + JSON.stringify(result));
  assert(dom.window.__rowsAnswered === 1,
         "the rows question was answered: " + dom.window.__rowsAnswered);
  document.getElementById("continueBtn").removeEventListener("click", openRowsDlg);
  rowsDlg.remove();
  assert(ac.gridReady("Card One") === true, "the grid is ready");
  assert(document.querySelectorAll("#gridBody tr").length === 2, "one row per card");

  result = await ac.setCell("Card One", "sku", "ABC-1");
  assert(result.ok, "sku typed: " + JSON.stringify(result));
  result = await ac.setCell("Card One", "price", "12.50");
  assert(result.ok, "price typed: " + JSON.stringify(result));
  result = await ac.setCell("Card One", "quantity", "3");
  assert(result.ok, "quantity typed through its edit button: " + JSON.stringify(result));
  result = await ac.setCell("Card One", "sku", "ABC-1");
  assert(result.ok && result.strategy === "already filled",
         "a filled cell is left alone: " + JSON.stringify(result));

  const row = ac._helpers.rowFor("Card One");
  assert(row, "the row for Card One is found");
  const values = Array.prototype.map.call(
    row.querySelectorAll("input"), function (input) { return input.value; });
  assert(values.indexOf("ABC-1") !== -1, "the sku input holds ABC-1: " + values.join("|"));
  assert(values.indexOf("12.50") !== -1, "the price input holds 12.50: " + values.join("|"));
  assert(values.indexOf("3") !== -1, "the quantity input holds 3: " + values.join("|"));

  //  eBay's SKU ceiling is eighty characters (report-27: one card's
  //  grade notes rode along to 262 and the listing would not take
  //  it). The cap is on the input, where every caller funnels.
  result = await ac.setCell("Card One", "sku",
                           "OPC1967-6-Simpson-" + "grade-notes-".repeat(30));
  assert(result.ok, "an over-long SKU still fills: " + JSON.stringify(result));
  const skuNow = ac._helpers.rowFor("Card One").querySelectorAll("input")[0];
  assert(skuNow.value.length === 80,
         "the SKU is capped at eighty characters: " + skuNow.value.length);
  result = await ac.setCell("Card One", "sku", "ABC-1");
  assert(result.ok && skuNow.value === "ABC-1",
         "the short SKU fills as itself: " + JSON.stringify(result));

  //  The price field rewrites what it is given (report-27: every
  //  whole-number price came back "did not keep the value" - 35
  //  reads as 35.00 after the blur - while every two-decimal price
  //  passed). The money is the same; the string is not.
  const priceNow = ac._helpers.rowFor("Card One").querySelectorAll("input")[1];
  const reformatPrice = function () {
    if (this.value) this.value = parseFloat(this.value).toFixed(2);
  };
  priceNow.addEventListener("blur", reformatPrice);
  result = await ac.setCell("Card One", "price", "35");
  assert(result.ok,
         "a whole number survives the field's own reformat: " +
         JSON.stringify(result));
  assert(priceNow.value === "35.00", "the field kept the money: " + priceNow.value);
  priceNow.removeEventListener("blur", reformatPrice);
  result = await ac.setCell("Card One", "price", "12.50");
  assert(result.ok && priceNow.value === "12.50",
         "the decimal price is left exact: " + JSON.stringify(result));

  //  The value chip carries the same words as the row and a delete button
  //  of its own: the grid's row is still the row - the chip's lone button
  //  must never make it the row the fields are filled in (report-15's
  //  chips sit in the same list as the words the grid rows carry).
  const collideChip = document.createElement("li");
  collideChip.textContent = "Card One";
  const collideDel = document.createElement("button");
  collideDel.setAttribute("aria-label", "Remove Card One option");
  collideDel.textContent = "x";
  collideChip.appendChild(collideDel);
  document.getElementById("chips").insertBefore(
    collideChip, document.getElementById("chips").firstChild);
  assert(ac.gridReady("Card One") === true, "the chip does not un-ready the grid");
  result = await ac.setCell("Card One", "sku", "ABC-1");
  assert(result.ok && result.strategy === "already filled",
         "the field still goes to the grid row: " + JSON.stringify(result));
  const chipRow = ac._helpers.rowFor("Card One");
  assert(chipRow && chipRow !== collideChip && !collideChip.contains(chipRow),
         "the row is not the chip: " + (chipRow && chipRow.tagName));
  collideChip.remove();

  //  A row's own label is cut where the page shows it (report-16: every
  //  row label stopped at about fifty characters): the full name still
  //  finds the row, and the grid still reads as ready for it.
  const longRowLabel = "#1 The Champs (Frank Robinson / Hank Bauer / Brooks Robinson) 1967 O-Pee-Chee";
  const longTr = document.createElement("tr");
  const longTd = document.createElement("td");
  longTd.textContent = longRowLabel.slice(0, 50);
  longTr.appendChild(longTd);
  const longSku = document.createElement("td");
  longSku.appendChild(document.createElement("input"));
  longTr.appendChild(longSku);
  document.getElementById("gridBody").appendChild(longTr);
  assert(ac.gridReady(longRowLabel) === true,
         "the grid is ready for the cut row's full name");
  const cutFound = ac._helpers.rowFor(longRowLabel);
  assert(cutFound === longTr,
         "the cut row is the row: " + (cutFound && cutFound.tagName));
  longTr.remove();

  const fileSelector = ac.fileInput("Card One");
  assert(/^\\[data-ac-mark=/.test(fileSelector), "the photo input is marked: " + fileSelector);
  assert(document.querySelector(fileSelector), "the selector finds the file input");
  const photoSelector = ac.photoButton("Card One");
  assert(photoSelector, "the photo control is marked: " + photoSelector);
  result = ac.clickSelector(photoSelector);
  assert(result.ok, "the photo control clicks: " + JSON.stringify(result));

  //  The live photo cell's control carries no words (report-27: the
  //  old fallback marked the cell itself, clicked a bare <td>, and no
  //  chooser ever opened - 0 of 80 attached). A wordless button
  //  inside the cell is still the control.
  const oneRow = ac._helpers.rowFor("Card One");
  const onePhoto = oneRow.querySelector('button[aria-label="Add photo"]');
  const keptAria = onePhoto.getAttribute("aria-label");
  const keptText = onePhoto.textContent;
  onePhoto.removeAttribute("aria-label");
  onePhoto.textContent = "";
  const wordless = ac.photoButton("Card One");
  assert(wordless && document.querySelector(wordless) === onePhoto,
         "the wordless button in the cell is the photo control: " + wordless);
  onePhoto.setAttribute("aria-label", keptAria);
  onePhoto.textContent = keptText;

  //  The toolbar's own words for it - "Upload from computer" from the
  //  photo page - and never a row's control, which has its own try.
  const upload = document.createElement("button");
  upload.type = "button";
  upload.textContent = "Upload from computer";
  document.getElementById("editor").appendChild(upload);
  const rowUpload = document.createElement("button");
  rowUpload.type = "button";
  rowUpload.textContent = "Upload photos";
  oneRow.lastChild.appendChild(rowUpload);
  const foundUpload = ac.uploadButton();
  assert(foundUpload && document.querySelector(foundUpload) === upload,
         "the toolbar's upload control, not the row's: " + foundUpload);
  upload.remove();
  rowUpload.remove();

  //  When nothing attached, the trace gets the cell itself - the
  //  control the next report has to see.
  const evidence = ac.photoEvidence("Card One");
  assert(/<td|<tr/i.test(evidence) && evidence.length > 10,
         "the photo cell is captured: " + evidence.slice(0, 60));

  //  Report-28: every photo cell held a bare <img> of the template's
  //  photo - no control at all - while the "Add variation photos"
  //  section still said "Use default photos". The switch points it
  //  at the attribute; without the section the miss says what there
  //  is, so the next report shows the real control.
  let source = ac.setPhotoSource("Cards");
  assert(source && source.ok === false && /selects/i.test(source.reason || ""),
         "without the section, the miss lists the selects: " +
         JSON.stringify(source));
  const photoSection = document.createElement("div");
  const photoSelect = document.createElement("select");
  photoSelect.id = "photoAttr";
  ["Use default photos", "Cards", "Customized"].forEach(function (opt) {
    const option = document.createElement("option");
    option.textContent = opt;
    photoSelect.appendChild(option);
  });
  photoSection.appendChild(photoSelect);
  document.getElementById("editor").appendChild(photoSection);
  source = ac.setPhotoSource("Cards");
  assert(source.ok && photoSelect.value === "Cards",
         "the section points at the attribute: " + JSON.stringify(source));
  source = ac.setPhotoSource("Use default photos");
  assert(source.ok && photoSelect.value === "Use default photos",
         "and back to the default: " + JSON.stringify(source));
  //  Already on it - the option rows appear on a change, so the
  //  section is bounced through the other choice to rebuild them
  //  (report-29: "already on Cards", cells still bare images).
  source = ac.setPhotoSource("Use default photos");
  assert(source.ok && /wake/.test(source.strategy || "") &&
         photoSelect.value === "Use default photos",
         "already on it, the section reselects to wake the rows: " +
         JSON.stringify(source));
  //  The section's own markup goes into the trace once per run.
  const sectionHtml = ac.photoSectionEvidence();
  assert(/select|photoAttr/i.test(sectionHtml),
         "the section's markup is captured: " + sectionHtml.slice(0, 60));
  photoSection.remove();

  //  The section's option row, not the grid: its file input is a
  //  direct hand and its Upload control is a chooser click - the
  //  smallest container holding the value decides (report-29).
  const handle = ac.photoHandleFor("Card One");
  assert(handle && handle.ok === true && handle.kind === "input",
         "the row's file input is a direct hand: " + JSON.stringify(handle));
  assert(handle.html && handle.html.length > 10,
         "the handle carries the container's own markup: " +
         (handle.html || "").slice(0, 60));
  const optRow = document.createElement("div");
  optRow.textContent = "Card Two (0/12 photos) ";
  const optUpload = document.createElement("button");
  optUpload.type = "button";
  optUpload.textContent = "Upload from computer";
  optRow.appendChild(optUpload);
  document.getElementById("editor").appendChild(optRow);
  const optHandle = ac.photoHandleFor("Card Two");
  assert(optHandle && optHandle.ok && optHandle.kind === "button" &&
         document.querySelector(optHandle.selector) === optUpload,
         "the option row's Upload is the handle: " +
         JSON.stringify(optHandle));
  optRow.remove();
  const noHandle = ac.photoHandleFor("No Such Option On This Page 1967");
  assert(noHandle && noHandle.ok === false,
         "no handle for a value that is not there: " +
         JSON.stringify(noHandle));

  //  The section shows the value cut short - report-31: every name
  //  over fifty characters missed while the row sat right there.
  //  The first thirty characters carry the card number, so they
  //  still find it.
  const cutLongName = "#1 The Champs (Frank Robinson / Hank Bauer / Brooks Robinson) 1967 O-Pee-Chee";
  const cutRow = document.createElement("div");
  cutRow.textContent = cutLongName.slice(0, 50) + " (0/12 photos) ";
  const cutUpload = document.createElement("button");
  cutUpload.type = "button";
  cutUpload.textContent = "Upload from computer";
  cutRow.appendChild(cutUpload);
  document.getElementById("editor").appendChild(cutRow);
  const cutHandle = ac.photoHandleFor(cutLongName);
  assert(cutHandle && cutHandle.ok &&
         document.querySelector(cutHandle.selector) === cutUpload,
         "the cut name still finds its row: " + JSON.stringify(cutHandle));
  cutRow.remove();

  //  What a dead click left behind, once per run, for the trace -
  //  and whether the option rows are on the page at all: the
  //  "(0/12 photos)" count is the section's own signature
  //  (report-31: controls were listed, rows never counted).
  const panelScan = ac.photoPanelScan();
  assert(panelScan && /"files"/.test(panelScan),
         "the panel scan reports what is on the page: " +
         String(panelScan).slice(0, 80));
  const rowA = document.createElement("div");
  rowA.textContent = "Alpha (0/12 photos) Upload";
  const rowB = document.createElement("div");
  rowB.textContent = "Beta (1/2 photos) Upload";
  document.getElementById("editor").appendChild(rowA);
  document.getElementById("editor").appendChild(rowB);
  const rowScan = ac.photoPanelScan();
  assert(rowScan && /"rows":2/.test(rowScan),
         "the panel scan counts the option rows: " +
         String(rowScan).slice(0, 200));
  rowA.remove();
  rowB.remove();

  //  The handle carries the CONTROL it would press, not just its
  //  container - report-31 could not tell which element the click
  //  landed on (a grid checkbox? the Upload button?).
  const ctlRow = document.createElement("div");
  ctlRow.textContent = "Card Three (0/12 photos) ";
  const ctlUpload = document.createElement("button");
  ctlUpload.type = "button";
  ctlUpload.textContent = "Upload photos";
  ctlRow.appendChild(ctlUpload);
  document.getElementById("editor").appendChild(ctlRow);
  const ctlHandle = ac.photoHandleFor("Card Three");
  assert(ctlHandle && ctlHandle.ok && ctlHandle.control &&
         /button/i.test(ctlHandle.control),
         "the handle carries the control's own markup: " +
         JSON.stringify(ctlHandle).slice(0, 180));
  //  The control's box, for the trusted mouse - hover first, and
  //  never trust a point from a frame we cannot climb out of.
  const ctlBox = ctlHandle && ctlHandle.selector
    ? ac.boxFor(ctlHandle.selector) : null;
  assert(ctlBox && typeof ctlBox.x === "number" &&
         typeof ctlBox.w === "number" && typeof ctlBox.safe === "boolean",
         "the control's box is measured: " + JSON.stringify(ctlBox));
  ctlRow.remove();
  const noBox = ac.boxFor('[data-ac-mark="ac-does-not-exist"]');
  assert(noBox === null,
         "no box for a control that is not there: " + JSON.stringify(noBox));

  //  The manual flow (report-33): "upload from the web" opens the
  //  Import from web dialog - URL 1, Add additional, Done - and the
  //  URLs are typed straight in. No chooser, no explorer.
  const webBtn = document.createElement("button");
  webBtn.type = "button";
  webBtn.textContent = "Upload from the web";
  document.getElementById("editor").appendChild(webBtn);
  const webSel = ac.uploadFromWeb();
  assert(webSel && document.querySelector(webSel) === webBtn,
         "upload from the web is found: " + JSON.stringify(webSel));
  const dlg = document.createElement("div");
  dlg.setAttribute("role", "dialog");
  const dlgTitle = document.createElement("strong");
  dlgTitle.textContent = "Import from web";
  const dlgNote = document.createElement("p");
  dlgNote.textContent = "Only certain photo formats can be imported from web. Enter the URL for photos you have permission to use.";
  const dlgLab = document.createElement("label");
  dlgLab.textContent = "URL 1";
  const dlgIn = document.createElement("input");
  dlgIn.type = "text";
  const dlgAdd = document.createElement("button");
  dlgAdd.type = "button";
  dlgAdd.textContent = "Add additional";
  const dlgDone = document.createElement("button");
  dlgDone.type = "button";
  dlgDone.textContent = "Done";
  let dlgAdded = 0;
  dlgAdd.addEventListener("click", function () {
    dlgAdded += 1;
    const more = document.createElement("input");
    more.type = "text";
    dlg.appendChild(more);
  });
  let dlgDonePressed = 0;
  dlgDone.addEventListener("click", function () { dlgDonePressed += 1; });
  dlg.appendChild(dlgTitle);
  dlg.appendChild(dlgNote);
  dlg.appendChild(dlgLab);
  dlg.appendChild(dlgIn);
  dlg.appendChild(dlgAdd);
  dlg.appendChild(dlgDone);
  document.getElementById("editor").appendChild(dlg);
  const wres = ac.webImport(["https://example.test/a.webp",
                             "https://example.test/b.webp"]);
  assert(wres && wres.ok && wres.filled === 2 && wres.done === true &&
         dlgIn.value === "https://example.test/a.webp" &&
         dlgAdded === 1 && dlgDonePressed === 1,
         "the dialog takes both urls and Done: " + JSON.stringify(wres));
  dlg.remove();
  webBtn.remove();
  const noWeb = ac.uploadFromWeb();
  assert(noWeb === "",
         "no web control when none is there: " + JSON.stringify(noWeb));
  const noDlg = ac.webImport(["https://example.test/c.webp"]);
  assert(noDlg && noDlg.ok === false,
         "no dialog is a refusal: " + JSON.stringify(noDlg));

  //  The variation list's own row beats a box that merely mentions
  //  the value (report-34: "Default photos" won every card in
  //  log-33) - and the row's link IS the handle, pressed to select
  //  the row the uploader frame serves.
  const bigBox = document.createElement("div");
  bigBox.innerHTML = "<h3>Add default photos</h3><a>Default photos</a>";
  const vlist = document.createElement("ul");
  vlist.id = "msku-photos_variations";
  const vli = document.createElement("li");
  const vname = "#1 The Champs (Frank Robinson / Hank Bauer / Brooks Robinson) 1967 O-Pee-Chee";
  vli.innerHTML = "<a></a><b>(<span class=\\"pics-count\\">0</span>/12 photos)</b>";
  vli.querySelector("a").textContent = vname.slice(0, 50);
  vlist.appendChild(vli);
  bigBox.appendChild(vlist);
  document.getElementById("editor").appendChild(bigBox);
  const vhandle = ac.photoHandleFor(vname);
  assert(vhandle && vhandle.ok && vhandle.primary === true &&
         document.querySelector(vhandle.selector) === vli.querySelector("a"),
         "the variation row wins and its link is the handle: " +
         JSON.stringify(vhandle).slice(0, 220));
  assert(ac.variationPhotos(vname) === "0",
         "the row's own counter is read: " +
         JSON.stringify(ac.variationPhotos(vname)));
  const idRowScan = ac.photoPanelScan();
  assert(idRowScan && /"rows":1/.test(idRowScan) && /rowsHtml/.test(idRowScan),
         "the scan counts the list by id and shows a row: " +
         String(idRowScan).slice(0, 220));
  //  The uploader frame has no editor fields - its scope must not
  //  depend on them (report-34).
  const picInfo = ac.picScan();
  assert(picInfo && /"url"/.test(picInfo) && /"buttons"/.test(picInfo),
         "the uploader scan reports: " + String(picInfo).slice(0, 90));
  ac.init(Object.assign({}, cfg, { picMode: true }));
  const picModeScan = ac.photoPanelScan();
  assert(picModeScan && /"files"/.test(picModeScan),
         "picMode scopes to the page: " + String(picModeScan).slice(0, 70));
  vli.classList.add("select");
  const sres = ac.selectVariation(vname);
  assert(sres && sres.ok && sres.moved === true && sres.selector
         && sres.pressed,
         "the row holding the class reads as moved: "
         + JSON.stringify(sres));
  const stRes = ac.variationState(vname);
  assert(stRes && stRes.ok && stRes.moved === true,
         "the state read agrees: " + JSON.stringify(stRes));
  vli.classList.remove("select");
  const sres2 = ac.selectVariation(vname);
  assert(sres2 && sres2.ok && sres2.moved === false && sres2.pressed,
         "a press with no page handler cannot move the class: "
         + JSON.stringify(sres2));
  ac.init(cfg);
  bigBox.remove();

  //  3.89: the web path must pick the BUTTON, not the block around
  //  it (report-35: the container's whole text matched first and the
  //  click opened nothing).
  const webWrap = document.createElement("div");
  webWrap.textContent = "Photos Upload from computer Upload from web here";
  const webReal = document.createElement("button");
  webReal.type = "button";
  webReal.textContent = "Upload from web";
  webWrap.appendChild(webReal);
  document.getElementById("editor").appendChild(webWrap);
  const webSel2 = ac.uploadFromWeb();
  assert(webSel2 && document.querySelector(webSel2) === webReal,
         "the shortest match wins: " + JSON.stringify(webSel2));
  webWrap.remove();

  //  3.89: the freshest file input answers - spent ones are stale
  //  (report-35: inputs 1, 2, 3 piled up and every hand fed row 1).
  const fin1 = document.createElement("input");
  fin1.type = "file";
  fin1.style.display = "none";
  const fin2 = document.createElement("input");
  fin2.type = "file";
  fin2.style.display = "none";
  const finWrap = document.createElement("div");
  finWrap.appendChild(fin1);
  finWrap.appendChild(fin2);
  document.body.appendChild(finWrap);
  //  The fixture's grid rows carry visible file inputs; the fallback
  //  only answers when every input is hidden (the uploader's way),
  //  so hide them all for the moment, then put them back.
  //  The editor carries role="dialog", so the dialog scan would answer
  //  with its own file input; step aside for the moment, hide every
  //  input (the uploader's way), and let the fallback be asked.
  const editorEl = document.getElementById("editor");
  const hadRole = editorEl.getAttribute("role");
  editorEl.removeAttribute("role");
  const allInputs = Array.from(document.querySelectorAll("input"));
  allInputs.forEach(function (el) { el.style.display = "none"; });
  const anySel = ac.anyFileInput();
  allInputs.forEach(function (el) { el.style.display = ""; });
  if (hadRole !== null) editorEl.setAttribute("role", hadRole);
  const hits = anySel ? Array.from(document.querySelectorAll(anySel)) : [];
  assert(hits.length && hits[hits.length - 1] === fin2,
         "the last input answers: " + JSON.stringify(anySel)
         + " hits=" + hits.length
         + " fin2mark=" + (fin2.getAttribute("data-ac-mark") || "-"));
  finWrap.remove();

  //  3.90: the listing form's own sections - the title the builder
  //  gave, the item specifics this run shares, and the description's
  //  sentence with this run's count, year, brand and sport.
  const tRes = ac.setListingTitle("1967 O-Pee-Chee Baseball Cards - 3 cards");
  assert(tRes && tRes.ok &&
         tRes.value === "1967 O-Pee-Chee Baseball Cards - 3 cards",
         "the title box took the text: " + JSON.stringify(tRes));
  assert(document.getElementById("listingTitle").value ===
         "1967 O-Pee-Chee Baseball Cards - 3 cards",
         "the title landed in the box on the page");
  const scan = ac.formScan();
  assert(scan && typeof scan.title === "string" &&
         scan.title.indexOf("1967") === 0,
         "formScan reads the title as it stands: " +
         JSON.stringify(scan && scan.title));
  assert(Array.isArray(scan.entries) &&
         scan.entries.some(function (e) { return e.label === "Sport"; }) &&
         scan.entries.some(function (e) { return e.label === "Card Set"; }),
         "formScan lists the labelled entries: " +
         JSON.stringify(scan && scan.entries));
  assert(scan.description === true, "formScan sees the description");
  const spRes = ac.setSpecific("Sport", "Baseball");
  assert(spRes && spRes.ok &&
         document.getElementById("spec-sport").value === "Baseball",
         "the Sport entry took the value: " + JSON.stringify(spRes));
  const csRes = ac.setSpecific("Card Set", "1967 O-Pee-Chee");
  assert(csRes && csRes.ok &&
         document.getElementById("spec-cardset").value === "1967 O-Pee-Chee",
         "Card Set matched by its own words: " + JSON.stringify(csRes));
  const missRes = ac.setSpecific("League", "MLB");
  assert(missRes && missRes.ok === false &&
         /no entry/.test(missRes.reason || ""),
         "an entry the form does not show is not guessed: " +
         JSON.stringify(missRes));
  const dRes = ac.rewriteDescription(3, "1967", "O-Pee-Chee", "Baseball");
  assert(dRes && dRes.ok && dRes.changed,
         "the description sentence was rewritten: " + JSON.stringify(dRes));
  const descNow = document.getElementById("listingDesc").value;
  assert(descNow.indexOf("3 authentic 1967 O-Pee-Chee Baseball Cards") === 0,
         "count, year, brand and sport are in place: " + descNow);
  assert(descNow.indexOf("Select one card or several for combined shipping!") >= 0,
         "the rest of the sentence stayed");
  document.getElementById("listingDesc").value =
      "9 authentic 1966 Topps Football Cards. Another line entirely.";
  const dRes2 = ac.rewriteDescription(7, "", "", "");
  assert(dRes2 && dRes2.ok && dRes2.changed &&
         document.getElementById("listingDesc").value.indexOf(
             "7 authentic 1966") === 0,
         "without year, brand and sport only the count changes: " +
         JSON.stringify(dRes2));

  //  The page keeps the combinations the template had until it is told to
  //  rebuild them from the values just entered (report-15): "Update
  //  variations" is that word, and the rebuilt grid answers gridReady.
  document.getElementById("grid").hidden = true;
  const updateBtn = document.createElement("button");
  updateBtn.type = "button";
  updateBtn.textContent = "Update variations";
  let updatePressed = 0;
  updateBtn.addEventListener("click", function () {
    updatePressed += 1;
    document.getElementById("grid").hidden = false;
  });
  document.getElementById("editor").appendChild(updateBtn);
  result = await ac.updateVariations("Card One");
  assert(result.ok && updatePressed === 1,
         "Update variations was pressed: " + JSON.stringify(result));
  assert(ac.gridReady("Card One") === true, "the rebuilt grid is ready");
  updateBtn.remove();

  //  The table with the template's rows is not a reason to press
  //  Continue (report-26's phases: saved=86, after Continue=0). The
  //  sample is a NEW value - its row can only exist after "Update
  //  variations" rebuilds - so toGrid's gate always failed and its
  //  dialog-advance Continue destroyed the live table instead, with
  //  eBay's Confirm / "I'll do it myself" interstitial over the
  //  wreckage. The table being there leaves the step alone.
  let gridContinue = 0;
  const countGridContinue = function () { gridContinue += 1; };
  document.getElementById("continueBtn").addEventListener("click", countGridContinue);
  result = await ac.toGrid("A Card Choice Not In The Grid Yet 1967 O-Pee-Chee");
  assert(result.ok && result.action === "none",
         "a live table is already open: " + JSON.stringify(result));
  assert(gridContinue === 0,
         "Continue is never pressed over a live table: " + gridContinue);
  document.getElementById("continueBtn").removeEventListener("click", countGridContinue);

  //  Report-17: the page opens its rows question a beat AFTER the
  //  click, and the rebuild waited forever on a dialog one early look
  //  never saw. The answer is polled for - and a dialog already open
  //  when the run arrives counts only with the rows choice on it: a
  //  stale generic "Continue" belongs to another step.
  document.getElementById("grid").hidden = true;
  const lateDlg = document.createElement("div");
  lateDlg.setAttribute("role", "dialog");
  lateDlg.hidden = true;
  const lateBtn = document.createElement("button");
  lateBtn.type = "button";
  lateBtn.textContent = "Update automatically";
  lateBtn.addEventListener("click", function () {
    dom.window.__rowsAnswered = (dom.window.__rowsAnswered || 0) + 1;
    lateDlg.hidden = true;
  });
  lateDlg.appendChild(lateBtn);
  document.getElementById("editor").appendChild(lateDlg);
  const openLate = function () {
    setTimeout(function () { lateDlg.hidden = false; }, 450);
  };
  document.getElementById("continueBtn").addEventListener("click", openLate);
  result = await ac.toGrid("Card One");
  assert(result.ok, "the combinations opened past a late dialog: " + JSON.stringify(result));
  assert(dom.window.__rowsAnswered === 2,
         "the late rows question was answered: " + dom.window.__rowsAnswered);
  assert(result.answered === "Update automatically",
         "the run says what it answered: " + JSON.stringify(result.answered));
  document.getElementById("continueBtn").removeEventListener("click", openLate);
  lateDlg.remove();

  const staleDlg = document.createElement("div");
  staleDlg.setAttribute("role", "dialog");
  const staleBtn = document.createElement("button");
  staleBtn.type = "button";
  staleBtn.textContent = "Continue";
  staleBtn.addEventListener("click", function () {
    dom.window.__staleClicked = (dom.window.__staleClicked || 0) + 1;
  });
  staleDlg.appendChild(staleBtn);
  document.getElementById("editor").appendChild(staleDlg);
  result = await ac.answerRowsDialog([staleDlg]);
  assert(result === "" && !dom.window.__staleClicked,
         "a stale generic dialog is left to its own step: " + JSON.stringify(result));
  staleBtn.textContent = "Add rows automatically";
  result = await ac.answerRowsDialog([staleDlg]);
  assert(result === "Add rows automatically" && dom.window.__staleClicked === 1,
         "the rows choice on an open dialog is answered: " + JSON.stringify(result));
  staleDlg.remove();

  //  The refusal has to carry what the page showed (report-17: "no
  //  variations were available" was seen only after saving), and the
  //  corner badge is what keeps ninety seconds of typing from looking
  //  like a hang.
  let diag = ac.gridDiagnosis("Card One");
  assert(diag.ok && diag.rows >= 1,
         "the diagnosis counts the rows: " + JSON.stringify(diag));
  assert(/Price/.test(diag.text),
         "the diagnosis carries the table's words: " + diag.text);
  document.getElementById("grid").hidden = true;
  diag = ac.gridDiagnosis("Card One");
  assert(diag.ok && diag.rows === 0, "no table, no rows: " + JSON.stringify(diag));
  const emptyMsg = document.createElement("div");
  emptyMsg.textContent = "No variations were available for this item.";
  document.getElementById("editor").appendChild(emptyMsg);
  diag = ac.gridDiagnosis("Card One");
  assert(/no variations were available/i.test(diag.text),
         "the empty-state words reach the report: " + diag.text);
  emptyMsg.remove();
  document.getElementById("grid").hidden = false;
  //  report-22: the page's own refusal when a save lands on a listing
  //  it will not carry variations for - "the original listing did not
  //  include them. To use variations, create a new listing." - travels
  //  in the diagnosis however the page shows it: it is the sentence the
  //  whole run has to be read against, and it never reached the log.
  const refusalMsg = document.createElement("div");
  refusalMsg.textContent = "Variations are not available because the " +
    "original listing did not include them. To use variations, create " +
    "a new listing.";
  document.getElementById("editor").appendChild(refusalMsg);
  diag = ac.gridDiagnosis("Card One");
  assert(/original listing did not include them/i.test(diag.error || ""),
         "the page's own refusal reaches the report: " +
         JSON.stringify(diag.error));
  refusalMsg.remove();
  //  …and the count of values that hold their own delete control -
  //  the number only committed values reach (report-23).
  const countPanel = document.createElement("div");
  countPanel.id = "countPanel";
  const countKeeper = document.createElement("button");
  countKeeper.setAttribute("aria-label", "Create your own - Counted");
  countKeeper.textContent = "+ Create your own - Counted";
  countPanel.appendChild(countKeeper);
  for (const value of ["Counted One", "Counted Two"]) {
    const del = document.createElement("button");
    del.className = "optDel";
    del.setAttribute("aria-label", "Remove " + value + " option");
    del.textContent = "x";
    del.addEventListener("click", function () { del.remove(); });
    countPanel.appendChild(del);
  }
  editor.appendChild(countPanel);
  diag = ac.gridDiagnosis("Card One", "Counted");
  assert(diag.values === 2,
         "the value count reaches the diagnosis: " + JSON.stringify(diag.values));
  //  …and every button the editor is showing, in the page's own words
  //  (report-25: with no panel open there was no way to tell what
  //  Save, if any, the values section offers).
  assert(Array.isArray(diag.buttons) && diag.buttons.length > 0,
         "the visible buttons reach the diagnosis: " +
         JSON.stringify(diag.buttons));
  assert(diag.buttons.some(function (w) { return /^Continue$/i.test(w); }),
         "the Continue button is among them: " + JSON.stringify(diag.buttons));
  countPanel.remove();

  //  report-22/23: eBay's refusal lives in a toast that dies in
  //  seconds - caught right after each save press, not at diagnosis
  //  time when it is already gone.
  result = await ac.pageRefusal();
  assert(result === "", "a clean page refuses nothing: " + JSON.stringify(result));
  result = await ac.pageRefusal(true);
  assert(result === "", "one quick look on a clean page says nothing: " +
         JSON.stringify(result));
  const toast = document.createElement("div");
  toast.id = "acToast";
  toast.textContent = "Variations are not available because the " +
    "original listing did not include them. To use variations, create " +
    "a new listing.";
  document.getElementById("editor").appendChild(toast);
  result = await ac.pageRefusal();
  assert(/original listing did not include them/i.test(result),
         "the toast is caught while it is up: " + JSON.stringify(result));
  result = await ac.pageRefusal(true);
  assert(/original listing did not include them/i.test(result),
         "one quick look catches it too: " + JSON.stringify(result));
  toast.remove();

  //  …and the evidence names the echo for what it is: a suggestion
  //  div holds the typed name but no delete control.
  const probeBox = document.getElementById("msku-custom-option-input");
  probeBox.value = "Echo Probe 1967";
  probeBox.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  const echoEv = ac.valueEvidence("Echo Probe 1967");
  assert(/acEcho/.test(echoEv.via || ""),
         "the echo is named: " + JSON.stringify(echoEv));
  assert(echoEv.listed === false,
         "the echo holds no delete control: " + JSON.stringify(echoEv));
  const echoNode = document.getElementById("acEcho");
  if (echoNode) echoNode.remove();
  probeBox.value = "";

  //  report-25: with no panel open nothing committed the forty - the
  //  seller's flow ends "…type → save". A bare Save in the editor is
  //  the commit; "Save and exit" closes the tool and is never ours
  //  to press.
  const bareSave = document.createElement("button");
  bareSave.type = "button";
  bareSave.textContent = "Save";
  let bareSaved = 0;
  bareSave.addEventListener("click", function () { bareSaved += 1; });
  const exitSave = document.createElement("button");
  exitSave.type = "button";
  exitSave.textContent = "Save and exit";
  let exitSaved = 0;
  exitSave.addEventListener("click", function () { exitSaved += 1; });
  //  First in the editor's own order: the fixture carries a static
  //  "Save" (the attribute form's) further down, and the first bare
  //  Save wins.
  editor.insertBefore(bareSave, editor.firstChild);
  editor.appendChild(exitSave);
  result = await ac.pressSectionSave();
  assert(result.ok && result.clicked === "Save",
         "the bare Save presses: " + JSON.stringify(result));
  assert(bareSaved === 1 && exitSaved === 0,
         "only the bare Save, never 'Save and exit': bare=" + bareSaved +
         " exit=" + exitSaved);
  bareSave.remove();
  exitSave.remove();

  result = ac.progressBadge("Card choice 3 of 40");
  assert(result.ok, "the badge shows: " + JSON.stringify(result));
  const badge = document.getElementById("ac-progress-badge");
  assert(badge, "badge is on the page");
  assert(/Card choice 3 of 40/.test(badge.textContent),
         "the badge carries the line: " + badge.textContent);
  assert(badge.style.pointerEvents === "none",
         "the badge cannot take a click: " + badge.style.pointerEvents);
  ac.progressBadge("");
  assert(!document.getElementById("ac-progress-badge"),
         "an empty line takes the badge away");

  //  The section's Edit, pressed on its own (report-18: the value box
  //  took none of the typing until the seller pressed it - the run
  //  presses it too, once, when a box diagnoses as holding nothing).
  const sectionEdit = document.createElement("button");
  sectionEdit.id = "msku-edit-variation-button";
  sectionEdit.textContent = "Edit";
  let sectionPressed = 0;
  sectionEdit.addEventListener("click", function () { sectionPressed += 1; });
  document.getElementById("editor").appendChild(sectionEdit);
  result = await ac.pressAttributeEdit();
  assert(result.ok && sectionPressed === 1,
         "the section Edit presses: " + JSON.stringify(result));
  sectionEdit.remove();
  result = await ac.pressAttributeEdit();
  assert(!result.ok, "with no Edit on the page the press says so: " + JSON.stringify(result));

  //  The add-attribute panel can outlive its Cancel (report-19: it was
  //  still open when the combinations gave up) - toGrid closes it before
  //  Continue, and the diagnosis lists what is open.
  document.getElementById("grid").hidden = true;
  const staleAttr = document.createElement("div");
  staleAttr.setAttribute("role", "dialog");
  const attrTitle = document.createElement("div");
  attrTitle.textContent = "Add variation attribute Cards Customized Add your own attribute";
  const staleCancel = document.createElement("button");
  staleCancel.type = "button";
  staleCancel.textContent = "Cancel";
  let attrCancelled = 0;
  staleCancel.addEventListener("click", function () {
    attrCancelled += 1;
    staleAttr.hidden = true;
  });
  staleAttr.appendChild(attrTitle);
  staleAttr.appendChild(staleCancel);
  document.getElementById("editor").appendChild(staleAttr);
  result = await ac.gridDiagnosis("Card One");
  assert(Array.isArray(result.dialogs) &&
         result.dialogs.some(function (text) { return /add variation attribute/i.test(text); }),
         "the diagnosis lists what is open: " + JSON.stringify(result.dialogs));
  result = await ac.toGrid("Card One");
  assert(result.ok, "the combinations open past the stale panel: " + JSON.stringify(result));
  assert(attrCancelled === 1, "the stale add-attribute panel was cancelled: " + attrCancelled);
  assert(result.dismissed === 1, "the run says it dismissed a panel: " + JSON.stringify(result.dismissed));
  assert(result.panel === "cancelled",
         "the run says the panel had nothing to save: " + JSON.stringify(result.panel));
  staleAttr.remove();

  //  report-21: the panel the run opened to reach the values holds the
  //  deletions and the forty card choices - Cancel throws them away, so
  //  before Continue the panel is *saved* (the seller's own flow ends
  //  "+Add, popup, type, save"), and the run says which it did.
  document.getElementById("grid").hidden = true;
  const savedAttr = document.createElement("div");
  savedAttr.setAttribute("role", "dialog");
  const savedTitle = document.createElement("div");
  savedTitle.textContent = "Add variation attribute Cards Customized Add your own attribute";
  const savedSave = document.createElement("button");
  savedSave.type = "button";
  savedSave.textContent = "Save";
  let attrSaved = 0;
  savedSave.addEventListener("click", function () {
    attrSaved += 1;
    savedAttr.hidden = true;
  });
  const savedCancel = document.createElement("button");
  savedCancel.type = "button";
  savedCancel.textContent = "Cancel";
  let attrCancelTried = 0;
  savedCancel.addEventListener("click", function () {
    attrCancelTried += 1;
    savedAttr.hidden = true;
  });
  savedAttr.appendChild(savedTitle);
  savedAttr.appendChild(savedSave);
  savedAttr.appendChild(savedCancel);
  document.getElementById("editor").appendChild(savedAttr);
  result = await ac.toGrid("Card One");
  assert(result.ok, "the combinations open past the panel: " + JSON.stringify(result));
  assert(attrSaved === 1 && attrCancelTried === 0,
         "the panel was saved, not cancelled: save=" + attrSaved +
         " cancel=" + attrCancelTried);
  assert(result.panel === "saved",
         "the run says the panel was saved: " + JSON.stringify(result.panel));
  assert(result.dismissed === 1,
         "the saved panel counts as dismissed: " + JSON.stringify(result.dismissed));
  savedAttr.remove();

  //  Apply commits the values to the listing (report-20: Continue and
  //  Update variations both came back to an "Add variation attribute"
  //  prompt with zero rows - the chips were all the page had). The
  //  runner presses it when the first wait comes up empty.
  result = await ac.applyVariations();
  assert(result.ok && dom.window.__applied,
         "Apply presses and commits: " + JSON.stringify(result));
  dom.window.__applied = false;

  result = ac._helpers.safeClick(document.getElementById("listItem"));
  assert(result.ok === false, "the List item button is refused by the script");
  assert(!dom.window.__listed, "nothing published by the refusal");

  //  told it is running in the editor's own frame, the script treats the
  //  page it is on as the editor - that is how a cross-origin frame is
  //  driven: the script runs *there*, not here
  ac.init(Object.assign({}, cfg, { inFrame: true }));
  assert(ac.inVariations(), "inside the frame, the page itself is the editor");
  ac.init(cfg);

  //  This editor's value box has no wording - it belongs to the "create
  //  your own" control, and appears only when that control is pressed.
  //  With every worded box hidden, the run has to press the control and
  //  type into the box it reveals.
  document.getElementById("attrName").hidden = true;
  document.getElementById("valueBox").hidden = true;
  document.getElementById("msku-custom-option-input").hidden = true;
  result = await ac.addValue("Card Three");
  assert(result.ok, "the box beside Create your own is found: " + JSON.stringify(result));
  assert(Array.prototype.some.call(document.querySelectorAll("#chips li"), function (li) {
    return li.textContent === "Card Three";
  }), "the card choice landed in the values list");
  document.getElementById("attrName").hidden = false;
  document.getElementById("valueBox").hidden = false;
  document.getElementById("msku-custom-option-input").hidden = false;

  //  The box the live editor names by id - msku-custom-option-input - with
  //  a label and no placeholder: found by its name, with no control to
  //  press first.
  dom.window.__createPressed = 0;
  document.getElementById("valueBox").hidden = true;
  result = await ac.addValue("Card Named");
  assert(result.ok, "the box named custom-option-input is found: " + JSON.stringify(result));
  assert(dom.window.__createPressed === 0,
         "no control was pressed to find a box that was already there");
  assert(Array.prototype.some.call(document.querySelectorAll("#chips li"), function (li) {
    return li.textContent === "Card Named";
  }), "the card choice from the named box landed in the values list");
  document.getElementById("valueBox").hidden = false;

  //  Typed but never committed: the typeahead's echo is not the value
  //  (report-22 - forty "entered" choices that no save ever contained).
  //  The box is emptied - which closes the suggestion - before any
  //  match is believed, and what did not commit gets the Add beside
  //  the box, which the live editor's own note names as the control
  //  that commits.
  dom.window.__createPressed = 0;
  document.getElementById("valueBox").hidden = true;
  result = await ac.addValue("Card Echo");
  assert(result.ok && result.strategy === "button Add",
         "the echo is not believed - the Add commits: " +
         JSON.stringify(result));
  assert(Array.prototype.some.call(document.querySelectorAll("#chips li"), function (li) {
    return li.textContent === "Card Echo";
  }), "the card choice landed in the values list");
  assert(!document.getElementById("acEcho"),
         "no echo is left on the page");
  assert(dom.window.__createPressed === 0,
         "no control was pressed to find a box that was already there");
  document.getElementById("valueBox").hidden = false;

  const snapshot = ac.snapshot();
  assert(Array.isArray(snapshot.frames), "the snapshot lists the page's frames");
  assert(Array.isArray(snapshot.text_inputs),
         "the snapshot lists every text field the editor can see");
  assert(snapshot.controls.some(function (control) {
    return /Edit variations/.test(control.aria + " " + control.text);
  }), "the snapshot lists the control the run used");

  result = ac.commit();
  assert(result.ok && dom.window.__applied,
         "Apply pressed inside the dialog: " + JSON.stringify(result));
  console.log("jsdom ok");
})().catch(function (error) {
  console.error("FAIL: " + (error && error.stack || error));
  process.exit(1);
});
"""


def jsdom_folder():
    """The folder whose ``node_modules`` holds jsdom, or ``None``.

    Asked for through ``ALEX_COLLECT_NODE_MODULES`` (the install folder or
    its ``node_modules``), then the usual probe folder, then beside the test.
    """
    candidates = []
    if os.environ.get(JSDOM_ENV):
        candidates.append(Path(os.environ[JSDOM_ENV]))
    candidates.append(Path(tempfile.gettempdir()) / "jsdom-probe")
    candidates.append(Path(__file__).resolve().parent)
    for candidate in candidates:
        if (candidate / "jsdom" / "package.json").is_file():
            return candidate.parent if candidate.name == "node_modules" else candidate
        if (candidate / "node_modules" / "jsdom" / "package.json").is_file():
            return candidate
    return None


@unittest.skipUnless(node_available() and jsdom_folder(),
                     "jsdom is not installed (npm install jsdom, "
                     "then set %s)" % JSDOM_ENV)
class DomTests(unittest.TestCase):
    """The script against a fixture listing form: the real control-finding."""

    def test_the_script_fills_a_listing_form_like_ebays(self):
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        script = write_script(folder)
        (Path(folder) / "fixture.html").write_text(FIXTURE, encoding="utf-8")
        (Path(folder) / "cfg.json").write_text(
            json.dumps({"allow": list(af.ALLOW_CLICK),
                        "forbid": list(af.FORBIDDEN_CLICK)}), encoding="utf-8")
        driver = Path(folder) / "dom-driver.js"
        driver.write_text(DOM_DRIVER.replace("__SCRIPT__", str(script)),
                          encoding="utf-8")
        #  node finds jsdom through NODE_PATH, so the driver stays in its own
        #  folder beside the fixture it reads.
        environment = dict(os.environ)
        environment["NODE_PATH"] = str(jsdom_folder() / "node_modules")
        result = subprocess.run([NODE, str(driver)], capture_output=True,
                                text=True, timeout=180, cwd=str(folder),
                                env=environment)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("jsdom ok", result.stdout)


if __name__ == "__main__":
    unittest.main()
