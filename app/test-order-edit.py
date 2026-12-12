#!/usr/bin/env python3
"""Exercise order changes, payments and the real panel without a live shop.

Use the existing order panel's fake Tk, app and urlopen. No order, customer
note, refund or message actually leaves the test.
"""
import importlib.util
import json
import shutil
import sys
import unittest
import urllib.request
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

APP = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("order_panel", APP / "test-order-panel.py")
fakes = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fakes)

import gui  # noqa: E402
import order_edit as edit  # noqa: E402
from woo_orders import OrderError  # noqa: E402

SITE = "https://shop.example/store"
LOGIN = SITE, "ck_private", "cs_private"
DELIVERY = {"first_name": "Dana", "last_name": "Lee", "address_1": "12 Cedar St",
            "address_2": "Unit 7", "city": "Orangeville", "state": "ON",
            "postcode": "L9W 2C3", "country": "CA"}


def order(paid=False, pickup=True):
    return {
        "id": 77, "number": "WC-1042", "currency": "CAD", "customer_id": 0,
        "status": "processing" if paid else "pending", "needs_payment": not paid,
        "date_paid": "2026-10-12" if paid else None, "is_editable": not paid,
        "total": "50.00" if pickup else "55.00", "total_tax": "0.00",
        "shipping_total": "0.00" if pickup else "5.00",
        "order_key": "wc_order_original",
        "payment_url": SITE + "/checkout/order-pay/77/?pay_for_order=true&key=wc_order_original",
        "billing": dict(DELIVERY, email="dana+cards@example.net", phone="123"),
        "shipping": {} if pickup else dict(DELIVERY),
        "line_items": [{"id": 31, "name": "1989 #1", "product_id": 111,
                        "quantity": 1, "total": "30.05"},
                       {"id": 32, "name": "1990 #2", "product_id": 112,
                        "quantity": 2, "variation_id": 4, "subtotal": "23.00",
                        "total": "19.95"}],
        "shipping_lines": [{"id": 12, "method_id": "local_pickup" if pickup else "flat_rate",
                            "method_title": "Local pickup" if pickup else "Post",
                            "instance_id": "4", "total": "0.00" if pickup else "5.00"}],
        "customer_note": "Keep this", "fee_lines": [], "refunds": [],
    }


def shipping_order():
    return dict(order(), id=93, number="WC-1051", parent_id=77,
                order_key="wc_order_extra", line_items=[], shipping=dict(DELIVERY),
                total="14.13", total_tax="1.63", shipping_total="12.50",
                shipping_lines=[{"id": 200, "method_id": "flat_rate",
                                 "method_title": "Shipping for order #WC-1042",
                                 "total": "12.50"}],
                payment_url=SITE + "/pay-now/order-pay/93/?pay_for_order=true&key=wc_order_extra",
                meta_data=[{"key": "_alex_shipping_for", "value": "WC-1042"}])


def answer(data):
    if isinstance(data, (tuple, Exception)):
        return data
    return 200, json.dumps(data).encode()


class FakeWoo(unittest.TestCase):
    def mock(self, target, name, *args, **kwargs):
        change = patch.object(target, name, *args, **kwargs)
        self.addCleanup(change.stop)
        return change.start()

    def shop(self, *replies):
        net = fakes.FakeNet(*map(answer, replies))
        self.mock(urllib.request, "urlopen", net)
        return net.requests


class ShopTest(FakeWoo):
    def test_linked_shipping_only_with_tax(self):
        old, child = order(True), shipping_order()
        before = deepcopy(old)
        change = edit.plan(old, edit.PICKUP, "12.50", shipping=DELIVERY)
        self.assertIn("ONLY CAD 12.50", change.preview(SITE))
        calls = self.shop(old, [], child, {"id": 6, "customer_note": False})
        saved = edit.save(*LOGIN, change)
        self.assertEqual(old, before)
        self.assertEqual([r["method"] for r in calls], ["GET", "GET", "POST", "POST"])
        self.assertIn("parent=77", calls[1]["url"])
        self.assertEqual(urlsplit(calls[2]["url"]).path, "/store/wp-json/wc/v3/orders")
        body = calls[2]["body"]
        self.assertEqual((body["status"], body["set_paid"], body["parent_id"]),
                         ("pending", False, 77))
        self.assertFalse({"line_items", "fee_lines", "payment_method", "transaction_id",
                          "total", "customer_note"} & body.keys())
        self.assertEqual(body["shipping_lines"], [{"method_id": "flat_rate",
                         "method_title": "Shipping for order #WC-1042", "total": "12.50"}])
        self.assertEqual(body["currency"], "CAD")
        self.assertEqual(body["billing"], old["billing"])
        self.assertNotIn("email", body["shipping"])
        self.assertEqual(body["shipping"]["address_1"], DELIVERY["address_1"])
        self.assertIn("/orders/77/notes?", calls[3]["url"])
        self.assertIs(calls[3]["body"]["customer_note"], False)
        self.assertIn("WC-1051", calls[3]["body"]["note"])
        self.assertNotIn("key=", calls[3]["body"]["note"])
        mail = edit.compose(SITE, saved, "Card shop", change)
        self.assertEqual(mail.payment_url, child["payment_url"])
        self.assertNotIn(old["payment_url"], mail.as_text())
        self.assertIn("order-received/77/?key=wc_order_original", mail.view_url)
        self.assertIn("WC-1042", mail.subject)
        for text in ("Hi Dana", "pickup", "Only CAD 14.13", "CAD 1.63 tax", "Card shop",
                     "log out of a different store account", "private browser window"):
            self.assertIn(text, mail.body)
        self.assertNotIn("ck_private", mail.as_text())
        self.assertNotIn("cs_private", mail.as_text())
        self.assertNotIn("consumer_secret", mail.as_text())
        self.assertNotIn("wp-admin", mail.as_text())
        self.assertNotIn("wp-json", mail.as_text())

    def test_rate_difference_not_entire_rate_on_a_paid_sale(self):
        old = dict(order(True, False), customer_id=234, status="completed")
        change = edit.plan(old, edit.RATE, "8.80")
        self.assertEqual(change.payload["shipping_lines"][0]["total"], "3.80")
        self.assertEqual(change.payload["customer_id"], 234)
        self.assertIn("CAD 5.00 to CAD 8.80", change.description)
        self.assertNotIn("id", change.payload["shipping_lines"][0])

    def test_pickup_replaced_in_place_unpaid(self):
        old = order()
        change = edit.plan(old, edit.PICKUP, "12.50", shipping=DELIVERY, service="Canada Post")
        kept = dict(old, shipping=dict(DELIVERY), shipping_total="12.50",
                    shipping_lines=[{"id": 12, "method_id": "flat_rate",
                                     "method_title": "Canada Post", "total": "12.50"}],
                    total="64.13", total_tax="1.63")
        calls = self.shop(old, kept)
        saved = edit.save(*LOGIN, change)
        self.assertEqual([c["method"] for c in calls], ["GET", "PUT"])
        self.assertIn("/orders/77?", calls[1]["url"])
        self.assertEqual(set(calls[1]["body"]), {"shipping", "shipping_lines"})
        self.assertEqual(calls[1]["body"]["shipping_lines"], [{
            "id": 12, "method_id": "flat_rate", "instance_id": "0",
            "method_title": "Canada Post", "total": "12.50"}])
        self.assertIn("FULL", change.preview(SITE))
        mail = edit.compose(SITE, saved, change=change)
        self.assertIn("full order total of CAD 64.13", mail.body)
        self.assertIn(kept["payment_url"], mail.body)
        self.assertIn("Canada Post", mail.body)
        self.assertIn("CAD 50.00", mail.body)

    def test_add_a_new_rate_and_revise_an_existing_rate_or_quote_fee(self):
        old = dict(order(), shipping_lines=[])
        new_line = edit.plan(old, edit.PICKUP, "4", shipping=DELIVERY).payload["shipping_lines"][0]
        self.assertNotIn("id", new_line)
        self.assertEqual(new_line["total"], "4.00")
        change = edit.plan(order(False, False), edit.RATE, "0")
        self.assertEqual(change.delta, Decimal("-5.00"))
        self.assertEqual(change.payload, {"shipping_lines": [{"id": 12, "total": "0.00"}]})
        old["fee_lines"] = [{"id": 51, "name": "Shipping", "total": "5.00"},
                            {"id": 55, "name": "Discount", "total": "-5.00"}]
        change = edit.plan(old, edit.RATE, "9.1")
        self.assertEqual(change.delta, Decimal("4.10"))
        self.assertEqual(change.payload, {"fee_lines": [{"id": 51, "total": "9.10"}]})

    def test_discount_is_on_one_current_line_not_each_unit(self):
        old = order()
        change = edit.plan(old, edit.DISCOUNT, "10", line_id=32, percent=True)
        self.assertEqual(change.delta, Decimal("-2.00"))  # 1.995 rounded once
        self.assertEqual(change.payload, {"line_items": [{"id": 32, "total": "17.95"}]})
        fixed = edit.plan(old, edit.DISCOUNT, "4.05", line_id=31)
        self.assertEqual(fixed.payload, {"line_items": [{"id": 31, "total": "26.00"}]})
        kept = deepcopy(old)
        kept["line_items"][1]["total"] = "17.95"
        kept["total"] = "48.00"
        calls = self.shop(old, kept)
        mail = edit.compose(SITE, edit.save(*LOGIN, change), change=change)
        self.assertIn("discount", mail.subject)
        self.assertIn("1990 #2 (x2)", mail.body)
        self.assertIn("CAD 48.00", mail.body)
        self.assertEqual(calls[1]["body"], change.payload)

    def test_no_payment_for_zero_or_free_delivery_on_paid_sale(self):
        paid = order(True)
        change = edit.plan(paid, edit.PICKUP, "0", shipping=DELIVERY)
        calls = self.shop(paid, [], {"id": 12, "customer_note": False})
        saved = edit.save(*LOGIN, change)
        self.assertEqual(len(calls), 3)
        self.assertIn("/77/notes?", calls[-1]["url"])
        self.assertNotIn("order-pay", edit.compose(SITE, saved, change=change).body)
        zero = dict(order(), total="0.00", needs_payment=False)
        mail = edit.compose(SITE, zero)
        self.assertFalse(mail.payment_url)
        self.assertIn("No further payment", mail.body)
        self.assertIn("order-received/77/", mail.body)

    def test_paid_credit_needs_a_matching_real_refund(self):
        paid = order(True, False)
        for change in (edit.plan(paid, edit.DISCOUNT, "3.50", line_id=31),
                       edit.plan(paid, edit.RATE, "1.50")):
            self.assertEqual(change.mode, "refund")
            self.assertIn("refund", change.preview(SITE))
            kept = dict(paid, refunds=[{"id": 99, "total": "-3.96", "total_tax": "-0.46"}])
            wrong = dict(paid, refunds=[{"id": 101, "total": "-3.00"}])
            calls = self.shop(paid, wrong, kept)
            with self.assertRaises(OrderError):
                edit.save(*LOGIN, change)
            for _ in range(2):
                with self.assertRaises(OrderError):
                    edit.check_refund(*LOGIN, change)
            saved = edit.check_refund(*LOGIN, change)
            self.assertEqual([c["method"] for c in calls], ["GET"] * 3)
            mail = edit.compose(SITE, saved, change=change)
            self.assertIn("refund of CAD 3.96", mail.body)
            self.assertFalse(mail.payment_url)
            self.assertNotIn("order-pay", mail.body)
            self.assertIn(mail.view_url, mail.body)

    def test_safety_checks_before_writing(self):
        old = order()
        for value in ("", "-5", "free", "NaN", "inf", "1.234", "1,5", "1e3"):
            with self.subTest(value=value), self.assertRaises(OrderError):
                edit.plan(old, edit.PICKUP, value, shipping=DELIVERY)
        for value, line, percent in [(0, 31, False), (101, 32, True), (20, 32, False),
                                     (5, 99, False), (5, None, False)]:
            with self.assertRaises(OrderError):
                edit.plan(old, edit.DISCOUNT, value, line_id=line, percent=percent)
        for bad in (dict(status="cancelled"), dict(status="on-hold"),
                    dict(status="refunded"), dict(date_paid="2026-10-01"),
                    dict(transaction_id="maybe_paid"), dict(needs_payment=False),
                    dict(is_editable=False), dict(parent_id=94), dict(refunds=[{"id": 8}]),
                    dict(billing={}), dict(shipping_total="7"), dict(currency=""),
                    dict(shipping_lines=old["shipping_lines"] * 2),
                    dict(shipping_lines=[{"method_id": "local_pickup", "total": "0"}])):
            with self.subTest(bad=bad), self.assertRaises(OrderError):
                edit.plan(dict(old, **bad), edit.PICKUP, "12.50", shipping=DELIVERY)
        with self.assertRaises(OrderError):
            edit.plan(old, edit.PICKUP, "4")  # empty shipping, no silent billing copy
        with self.assertRaises(OrderError):
            edit.plan(old, edit.RATE, "4")  # don't leave the pickup method in place
        with self.assertRaises(OrderError):
            edit.plan(order(False, False), edit.RATE, "5")

    def test_stale_order_or_duplicate_child_stops_the_save(self):
        paid, child = order(True), shipping_order()
        change = edit.plan(paid, edit.PICKUP, "12.50", shipping=DELIVERY)
        reads = self.shop(paid, [child])
        with self.assertRaisesRegex(OrderError, "WC-1051 already exists"):
            edit.save(*LOGIN, change)
        self.assertTrue(all(r["method"] == "GET" for r in reads))
        pending = edit.plan(order(), edit.PICKUP, "12.50", shipping=DELIVERY)
        for row in (paid, dict(order(), id=92), dict(order(), total="52.00"),
                    dict(order(), billing={"email": "new@example.net"})):
            reads = self.shop(row)
            with self.assertRaisesRegex(OrderError, "changed"):
                edit.save(*LOGIN, pending)
            self.assertEqual([r["method"] for r in reads], ["GET"])

    def test_ignored_or_unexpected_writes_and_lost_replies(self):
        paid, child = order(True), shipping_order()
        change = edit.plan(paid, edit.PICKUP, "12.50", shipping=DELIVERY)
        for bad in (dict(child, total="64.13"), dict(child, parent_id=70),
                    dict(child, line_items=paid["line_items"]), dict(child, currency="USD"),
                    dict(child, id=77), dict(child, status="completed"),
                    dict(child, billing={"email": "wrong@example.net"}),
                    dict(child, shipping_lines=[]), {}, TimeoutError(), (503, b"{}")):
            calls = self.shop(paid, [], bad)
            with self.assertRaises(OrderError):
                edit.save(*LOGIN, change)
            self.assertEqual(len(calls), 3)  # no retry of a POST, no note
        calls = self.shop(paid, [], child, TimeoutError())
        with self.assertRaisesRegex(OrderError, "WC-1051 exists"):
            edit.save(*LOGIN, change)
        self.assertEqual(len(calls), 4)
        old = order(False, False)
        self.shop(old, old)
        with self.assertRaises(OrderError):
            edit.save(*LOGIN, edit.plan(old, edit.RATE, "6"))

    def test_links_are_for_the_customer_and_correct_order(self):
        row = dict(order(), payment_url="", order_key="wc_order_A+B/C=")
        view, pay = edit.customer_links(SITE, row)
        self.assertIn("/store/checkout/order-pay/77/", pay)
        self.assertIn("pay_for_order=true", pay)
        self.assertIn("A%2BB%2FC%3D", pay)
        self.assertIn("A%2BB%2FC%3D", view)
        account, pay = edit.customer_links(SITE, dict(order(True), customer_id=5))
        self.assertEqual(account, SITE + "/my-account/view-order/77/")
        self.assertEqual(pay, "")
        real = order()["payment_url"]
        for bad in (real.replace("https:", "http:"), real.replace("shop.", "other."),
                    real.replace("77/", "78/"), real.replace("original", "other"),
                    real.replace("checkout", "wp-admin"), real + "&consumer_secret=bad"):
            with self.subTest(url=bad), self.assertRaises(OrderError):
                edit.compose(SITE, dict(order(), payment_url=bad))
        with self.assertRaises(OrderError):
            edit.compose(SITE, dict(row, order_key=""))
        with self.assertRaises(OrderError):
            edit.compose(SITE, dict(row, billing={"email": "a@b.ca\nBcc: e@f.ca"}))
        mail = edit.compose(SITE, order(), "My Cards & More")
        parsed = urlsplit(mail.mailto())
        self.assertEqual(unquote(parsed.path), "dana+cards@example.net")
        params = parse_qs(parsed.query)
        self.assertEqual(params["subject"], [mail.subject])
        self.assertEqual(params["body"][0].replace("\r\n", "\n"), mail.body)

    def test_email_is_a_separate_write_rechecked_and_never_retried(self):
        row = order()
        mail = edit.compose(SITE, row)
        for response in (order(True), dict(row, billing={"email": "someone@example.net"}),
                         dict(row, total="999")):
            calls = self.shop(response)
            with self.assertRaises(OrderError):
                edit.notify(*LOGIN, mail)
            self.assertEqual([r["method"] for r in calls], ["GET"])
        for response in (TimeoutError(), {"id": 10, "customer_note": False}):
            calls = self.shop(row, response)
            with self.assertRaises(OrderError):
                edit.notify(*LOGIN, mail)
            self.assertEqual(len(calls), 2)


class PanelTest(FakeWoo):
    def setUp(self):
        self.app = fakes.FakeApp()
        self.app.settings["store_name"] = "Dana's Cards"
        self.addCleanup(shutil.rmtree, self.app.folder, True)
        self.parent = fakes.FakeWidget()
        self.panel = gui.PANEL_BUILDERS["orderedit"](self.parent, self.app)
        self.panel.term.set("#77")
        self.buttons = {w.cget("text"): w for w in self.parent.walk()
                        if isinstance(w, gui.ttk.Button)}
        self.keys = self.mock(gui, "read_woo_credentials", return_value=LOGIN)
        self.ask = self.mock(gui.messagebox, "askyesno", return_value=False)
        self.mock(gui.threading, "Thread", fakes.SyncThread)
        fakes.BOX.shown.clear()

    def test_after_sale_works_with_or_without_plugin_or_keys(self):
        for addon in (True, False):
            self.assertIn("orderedit", dict(gui.groups_for(addon))["After a sale"])
        self.assertFalse(gui.tips_missing(self.parent))
        self.keys.return_value = ("", "", "")
        calls = self.shop()
        self.buttons["Load order"].invoke()
        self.assertIn("Read/Write", self.ask.call_args.args[1])
        self.assertFalse(calls)
        self.assertFalse(self.panel.editor.packed)
        self.buttons["Open the order list"].invoke()
        self.assertIn("wc-orders", self.app.opened[0])

    def test_pickup_to_shipping_then_only_send_after_confirmation(self):
        paid, child = order(True), shipping_order()
        calls = self.shop(paid, paid, [], child, {"id": 80, "customer_note": False},
                          paid, child, {"id": 81, "customer_note": True})
        p = self.panel
        self.buttons["Load order"].invoke()
        self.assertEqual(p.kind.get(), edit.PICKUP)
        self.assertTrue(p.editor.packed)
        self.assertIn("Dana Lee", p.summary.cget("text"))
        self.assertIn("Local pickup", p.summary.cget("text"))
        p.rate.set("12.50")
        self.buttons["Use billing address"].invoke()
        self.assertEqual(p.destination["city"].get(), DELIVERY["city"])
        self.buttons["Preview changes..."].invoke()
        self.assertIn("CAD 12.50", self.ask.call_args.args[1])
        self.assertEqual(len(calls), 1)  # Cancel
        self.assertIsNone(p.email)
        self.ask.return_value = True
        self.buttons["Preview changes..."].invoke()
        self.buttons["Preview changes..."].invoke()
        self.assertFalse(p.editor.packed)
        self.assertTrue(p.message.packed, fakes.BOX.shown)
        self.assertIn("Dana's Cards", p.email.body)
        self.buttons["Copy customer link"].invoke()
        self.assertEqual(self.app.clipboard, child["payment_url"])
        self.buttons["Copy email"].invoke()
        self.assertEqual(self.app.clipboard, p.email.as_text())
        with patch.object(gui.webbrowser, "open") as launch:
            self.buttons["Open email draft"].invoke()
            launch.assert_called_once_with(p.email.mailto())
        self.ask.return_value = False
        self.buttons["Send via WooCommerce..."].invoke()
        self.assertEqual(len(calls), 5)
        self.assertIn(p.email.recipient, self.ask.call_args.args[1])
        self.ask.return_value = True
        self.buttons["Send via WooCommerce..."].invoke()
        self.buttons["Send via WooCommerce..."].invoke()
        self.assertEqual(len(calls), 8)
        self.assertIn("/orders/93/notes?", calls[-1]["url"])
        self.assertEqual(calls[-1]["body"], {"note": p.email.body, "customer_note": True})
        self.assertIn("accepted", p.status.cget("text"))
        for private in ("wc_order", "dana+cards", "12 Cedar", "cs_private"):
            self.assertNotIn(private, str(self.app.lines))

    def test_email_existing_order_and_clear_on_next_failed_lookup(self):
        calls = self.shop(shipping_order(), shipping_order(), [], [])
        self.panel.term.set("93")
        self.buttons["Load order"].invoke()
        self.buttons["Email current order"].invoke()
        self.assertTrue(self.panel.message.packed)
        self.assertEqual(self.panel.email.payment_url, shipping_order()["payment_url"])
        self.panel.term.set("WC-missing")
        self.buttons["Load order"].invoke()
        self.assertFalse(self.panel.message.packed)
        self.assertIsNone(self.panel.email)
        self.assertTrue(all(r["method"] == "GET" for r in calls))

    def test_paid_product_discount_opens_dashboard_and_verifies_credit(self):
        paid = order(True)
        credit = dict(paid, refunds=[{"id": 32, "total": "-2.00"}])
        calls = self.shop(paid, paid, credit)
        self.ask.return_value = True
        p = self.panel
        p.load()
        p.kind.set(edit.DISCOUNT)
        p.choose()
        p.cards.selection_set(1)
        p.discount.set("10")
        p.unit.set("Percent")
        p.review()
        self.assertIn("post=77", self.app.opened[0])
        self.assertTrue(p.refund.packed)
        p.check_refund()
        self.assertIsNone(p.email)
        p.check_refund()
        self.assertIn("refund of CAD 2.00", p.email.body)
        self.assertNotIn("order-pay", p.email.body)
        self.assertTrue(all(r["method"] == "GET" for r in calls))


if __name__ == "__main__":
    unittest.main(testRunner=unittest.TextTestRunner(stream=sys.stdout, verbosity=2))
