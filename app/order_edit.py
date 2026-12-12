"""Review a WooCommerce order change, then prepare the customer's email.

Woo's order-pay link collects the *whole* total of one unpaid order. It is
not a link for an arbitrary amount. We edit an unpaid order in place. For a
paid sale we keep the invoice, tax, stock and payment intact and put just the
extra shipping on a linked pending order. Money going the other way requires
a real refund in WooCommerce, not a negative payment request.

No Tk here. Planning and composing are local. Saving and asking WooCommerce
to notify a customer are separate, explicitly confirmed operations.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import woo_orders
from woo_orders import ORDERS_PATH, OrderError

PICKUP = "Pickup to shipping"
RATE = "Change shipping rate"
DISCOUNT = "Product discount"
ADDRESS_FIELDS = ("first_name", "last_name", "company", "address_1",
                  "address_2", "city", "state", "postcode", "country")
CENT = Decimal("0.01")


def _text(value):
    return " ".join(str(value or "").split())


def number(order):
    return _text(order.get("number") or order.get("id")).lstrip("#")


def _id(value):
    if not re.fullmatch(r"[1-9][0-9]*", str(value)):
        raise OrderError("The shop did not supply a usable order or line ID.")
    return int(value)


def amount(value, label="amount"):
    """Reject ambiguous, negative and non-finite inputs, never silently round."""
    text = str(value).strip()
    if not re.fullmatch(r"(?:[0-9]{1,12}(?:\.[0-9]{1,2})?|\.[0-9]{1,2})", text):
        raise OrderError("Use a non-negative number for the %s, with at most "
                         "two decimal places (for example 12.50)." % label)
    return Decimal(text)


def money(order, value):
    currency = str(order.get("currency") or "")
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise OrderError("Check the order currency in WooCommerce first.")
    return "%s %s" % (currency, format(value, ".2f"))


def _total(order):
    return amount(order.get("total"), "order total")


def _tax(order):
    return amount(order.get("total_tax", 0), "order tax")


def _recipient(order):
    email = str((order.get("billing") or {}).get("email") or "").strip()
    if not re.fullmatch(r"[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}", email):
        raise OrderError("Set a single valid billing email on the order in "
                         "WooCommerce, then load it again.")
    return email


def _paid(order):
    """Don't turn an uncertain payment, a hold, or a refund into a new bill."""
    status = order.get("status")
    if status in ("processing", "completed") and not order.get("needs_payment"):
        return True
    if (status in ("pending", "failed") and not order.get("date_paid") and
            not order.get("date_paid_gmt") and not order.get("transaction_id")
            and (order.get("needs_payment") is not False or not _total(order))):
        return False
    raise OrderError("This order's payment state (%s) needs review in "
                     "WooCommerce. Do not request another payment here."
                     % (status or "unknown"))


def is_pickup(order):
    for row in order.get("shipping_lines") or []:
        label = "%s %s" % (row.get("method_id"), row.get("method_title"))
        if re.search(r"pick[\s_-]*up", label, re.I):
            return True
    return False


def _shipping_line(order):
    """One existing rate, or none. Quotes from this app use a Shipping fee."""
    lines = order.get("shipping_lines") or []
    fees = [row for row in order.get("fee_lines") or []
            if _text(row.get("name")).casefold() == "shipping"]
    if len(lines) + len(fees) > 1:
        raise OrderError("There is more than one shipping line. Choose the "
                         "right package in WooCommerce instead.")
    rate = amount(lines[0].get("total") if lines else 0, "shipping rate")
    if amount(order.get("shipping_total", rate), "shipping total") != rate:
        raise OrderError("The shipping total does not match a single rate. "
                         "Check the shipping lines in WooCommerce.")
    if fees:
        return "fee_lines", fees[0], amount(fees[0].get("total"), "shipping fee")
    return "shipping_lines", lines[0] if lines else {}, rate


def describe(order):
    """What was loaded, including the actual order number and payment state."""
    _id(order.get("id"))
    try:
        _key, line, rate = _shipping_line(order)
        shipping = "%s: %s" % (line.get("method_title") or "Shipping",
                               money(order, rate))
    except OrderError as exc:
        shipping = exc.message
    return ("#%s   |   %s   |   %s   |   %s\n%s   |   %s" % (
        number(order), woo_orders.order_customer(order), order.get("status"),
        money(order, _total(order)), shipping,
        (order.get("billing") or {}).get("email") or "No billing email"))


def address(fields):
    """Only delivery fields; never copy billing email or arbitrary metadata."""
    result = {key: _text((fields or {}).get(key)) for key in ADDRESS_FIELDS}
    result["country"] = result["country"].upper()
    if result["country"] in ("CA", "US"):
        result["state"] = result["state"].upper()
    return result


def _check_address(fields):
    if (not (fields["first_name"] or fields["last_name"] or fields["company"])
            or not fields["address_1"] or not fields["city"]
            or not re.fullmatch("[A-Z]{2}", fields["country"])
            or (fields["country"] in ("CA", "US") and
                not (fields["state"] and fields["postcode"]))):
        raise OrderError("Confirm the delivery name, street, city and two-letter "
                         "country code. Include province/state and postal code "
                         "for Canada and the US. Use billing only if confirmed.")


@dataclass(frozen=True)
class Change:
    order: dict
    kind: str
    description: str
    delta: Decimal
    mode: str           # update, balance, note (free delivery), or refund
    payload: dict

    def preview(self, site):
        order = self.order
        lines = [site, describe(order), "", self.description,
                 "Change before tax: %s" % money(order, self.delta)]
        if self.payload.get("shipping"):
            lines.append("Ship to: " + ", ".join(
                part for part in self.payload["shipping"].values() if part))
        if self.mode == "update":
            lines += ["Estimated new total: %s" % money(
                order, _total(order) + self.delta),
                "This order is unpaid. Update it in place. The payment link "
                "will collect the FULL revised order total, not just the change."]
        elif self.mode == "refund":
            lines += ["This sale is paid. Issue the refund in WooCommerce, "
                      "including any applicable tax, then return here to check "
                      "it. Alex Collect does not issue refunds.", "",
                      "Open this order in WooCommerce?"]
            return "\n".join(lines)
        elif self.mode == "balance":
            lines += ["Treat the original as PAID. Create one linked pending "
                      "order for ONLY %s plus applicable tax, with no products."
                      % money(order, self.delta),
                      "Add a private delivery note on the original. Its pickup "
                      "or shipping line, payment and total stay on record."]
        else:
            lines.append("Paid order: record free delivery and the address in "
                         "a private note only. Its invoice stays unchanged.")
        lines += ["", "WooCommerce calculates the final tax. Nothing is "
                  "charged or emailed by this step.", "", "Save this change?"]
        return "\n".join(lines)


def plan(order, kind, value, *, service="Shipping", shipping=None,
         line_id=None, percent=False):
    """Build a minimal, reviewable change. A rate is a replacement, not a fee."""
    parent = _id(order.get("id"))
    paid = _paid(order)
    if order.get("refunds") or order.get("parent_id"):
        raise OrderError("This is a refunded or linked order. Review it in "
                         "WooCommerce rather than adding another adjustment.")
    if not paid and order.get("is_editable") is False:
        raise OrderError("WooCommerce says this order is not editable.")
    _recipient(order)
    if kind == DISCOUNT:
        rows = [r for r in order.get("line_items") or []
                if line_id and str(r.get("id")) == str(line_id)]
        if len(rows) != 1:
            raise OrderError("Select the product line to discount first.")
        row = rows[0]
        old = amount(row.get("total"), "product line total")
        off = amount(value, "discount")
        if percent:
            if off > 100:
                raise OrderError("A discount cannot be more than 100%.")
            off = (old * off / 100).quantize(CENT, rounding=ROUND_HALF_UP)
        if not 0 < off <= old:
            raise OrderError("The discount must be at least one cent and no "
                             "more than the selected line's current total.")
        delta = -off
        # Leave the subtotal, quantity, variation and catalogue price alone.
        payload = {"line_items": [{"id": _id(row["id"]),
                                   "total": format(old - off, ".2f")}]}
        description = ("Discount on %s (x%s): %s off. Line total before tax: "
                       "%s to %s." % (_text(row.get("name")) or "your item",
                                      row.get("quantity") or 1, money(order, off),
                                      money(order, old), money(order, old - off)))
    elif kind in (PICKUP, RATE):
        key, row, old = _shipping_line(order)
        rate = amount(value, "new shipping rate")
        delta = rate - old
        if kind == RATE and is_pickup(order):
            raise OrderError("Select Pickup to shipping to replace pickup.")
        if kind == PICKUP and row and not is_pickup(order):
            raise OrderError("There is already a delivery rate. Select Change "
                             "shipping rate instead.")
        if kind == RATE and not delta:
            raise OrderError("The shipping rate is already that amount.")
        service = _text(service) if kind == PICKUP else (
            _text(row.get("method_title")) or "Shipping")
        if not service or len(service) > 80 or re.search(r"pick[\s_-]*up", service, re.I):
            raise OrderError("Enter a delivery service, such as Canada Post.")
        delivery = address(shipping if shipping is not None else order.get("shipping"))
        changed_address = delivery != address(order.get("shipping"))
        if paid and delta < 0 and changed_address:
            raise OrderError("A refund does not change the shipping address. "
                             "Check the address in WooCommerce first.")
        include_address = kind == PICKUP or not row or (paid and delta > 0) or changed_address
        if include_address:
            _check_address(delivery)
        line = {"total": format(rate, ".2f")}
        if row:
            line["id"] = _id(row.get("id"))
        if not row or kind == PICKUP or (row.get("method_id") == "free_shipping" and rate):
            if kind == RATE and row:
                service = "Shipping"
            line.update(method_id="flat_rate", method_title=service, instance_id="0")
        payload = {key: [line]}
        if include_address:
            payload["shipping"] = delivery
        if kind == PICKUP:
            description = ("As requested, we'll ship your order instead of "
                           "holding it for pickup. %s: %s before tax."
                           % (service, money(order, rate)))
        else:
            description = ("The shipping rate has changed from %s to %s "
                           "before tax." % (money(order, old), money(order, rate)))
    else:
        raise OrderError("Choose a change to make first.")

    if _total(order) - _tax(order) + delta < 0:
        raise OrderError("This would reduce the order below zero before tax.")
    if not paid:
        return Change(order, kind, description, delta, "update", payload)
    if delta < 0:
        return Change(order, kind, description, delta, "refund", {})
    if not delta:
        return Change(order, kind, description, delta, "note", {"shipping": delivery})
    # Do NOT edit shipping_lines or the address on a paid invoice. Even an
    # address-only PUT can recalculate tax on every product in the old sale.
    billing = {k: v for k, v in order["billing"].items()
               if k in ADDRESS_FIELDS + ("email", "phone") and v}
    extra = {"parent_id": parent, "status": "pending", "set_paid": False,
             "customer_id": order.get("customer_id") or 0,
             "currency": order["currency"], "billing": billing,
             "shipping": delivery,
             "shipping_lines": [{"method_id": "flat_rate",
                                 "method_title": "%s for order #%s" % (
                                     service, number(order)),
                                 "total": format(delta, ".2f")}],
             "meta_data": [{"key": "_alex_shipping_for", "value": number(order)}]}
    return Change(order, kind, description, delta, "balance", extra)


# ------------------------------------------------------------- the website

def _site(site):
    root = str(site or "").strip().rstrip("/")
    parts = urlsplit(root)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment or re.search(r"[\s\\]", root)):
        raise OrderError("Set your store's HTTPS address in woo-keys.txt first.")
    return root


def load(site, key, secret, term, opener=None):
    """Use the same exact number/ID lookup as the order photo queue."""
    order = woo_orders.find_order(_site(site), key, secret, term, opener=opener)
    describe(order)  # An incomplete read isn't a starting point for a write.
    return order


def refresh(site, key, secret, order, opener=None):
    """Refuse a stale preview, especially an order paid in the meantime."""
    current = woo_orders.read_order(_site(site), key, secret, _id(order.get("id")),
                                    opener=opener)
    fields = ("id", "number", "parent_id", "customer_id", "date_modified_gmt",
              "status", "is_editable", "date_paid", "date_paid_gmt", "transaction_id",
              "needs_payment", "billing", "shipping", "currency", "total", "total_tax",
              "line_items", "shipping_lines", "shipping_total", "fee_lines",
              "coupon_lines", "refunds", "order_key", "payment_url")
    if any(current.get(k) != order.get(k) for k in fields):
        raise OrderError("Order #%s has changed on the website. Load it again "
                         "and review the new details first." % number(order))
    return current


def _write(site, key, secret, path, method, payload, opener):
    # A timeout can mean the order or notification landed but its answer was
    # lost. In particular, NEVER silently retry a POST for money or email.
    _status, answer = woo_orders.api_request(
        site, key, secret, path, method=method, payload=payload, retries=1,
        opener=opener)
    if not isinstance(answer, dict):
        raise OrderError("The website did not confirm the request.")
    _id(answer.get("id"))
    return answer


def _note(site, key, secret, order, text, customer, opener):
    answer = _write(site, key, secret, "%s/%d/notes" % (ORDERS_PATH, order["id"]),
                    "POST", {"note": text, "customer_note": customer}, opener)
    if answer.get("customer_note") is not customer:
        raise OrderError("The website did not confirm the order note.")


def _check_children(site, key, secret, order, opener):
    """Also catches a previous shipping request whose response was lost."""
    _status, rows = woo_orders.api_request(
        site, key, secret, ORDERS_PATH, params={"parent": order["id"], "per_page": 100},
        opener=opener)
    if not isinstance(rows, list) or len(rows) >= 100:
        raise OrderError("Could not check for an existing shipping order.")
    for child in rows:
        if not isinstance(child, dict) or child.get("parent_id") != order["id"]:
            raise OrderError("The shop did not confirm the linked orders. "
                             "Check for an existing shipping order first.")
        if child.get("status") != "cancelled":
            raise OrderError("Linked order #%s already exists (%s). Check it "
                             "in WooCommerce. To resend its link, load that "
                             "order and choose Email current order."
                             % (number(child), child.get("status")))


def _same_customer(order, saved):
    return (order.get("currency") == saved.get("currency") and
            (order.get("customer_id") or 0) == (saved.get("customer_id") or 0)
            and _recipient(order) == _recipient(saved))


def _verify(change, saved):
    """A 200 alone doesn't mean the order, line or amount is the one asked for."""
    old = change.order
    error = OrderError("The shop did not confirm the expected line, customer "
                       "and total for #%s. Check the order in WooCommerce "
                       "before sending anything." % number(saved))
    if (not _same_customer(old, saved) or saved.get("refunds") or _paid(saved)):
        raise error
    if change.mode == "balance":
        if (saved["id"] == old["id"] or saved.get("parent_id") != old["id"]
                or saved.get("status") != "pending" or saved.get("line_items")
                or saved.get("fee_lines") or saved.get("coupon_lines")):
            raise error
        expected = change.delta
    else:
        if saved["id"] != old["id"] or saved.get("status") != old["status"]:
            raise error
        expected = _total(old) - _tax(old) + change.delta
    # The website determines tax, not the estimate in the preview. Never
    # request an unexplained difference (or the original total a second time).
    if _total(saved) != expected + _tax(saved):
        raise error
    if "shipping" in change.payload and address(saved.get("shipping")) != change.payload["shipping"]:
        raise error
    for key in ("shipping_lines", "line_items", "fee_lines"):
        if key not in change.payload:
            continue
        wanted = change.payload[key][0]
        matches = [row for row in saved.get(key) or []
                   if "id" not in wanted or row.get("id") == wanted["id"]]
        if len(matches) != 1 or amount(matches[0].get("total")) != amount(wanted["total"]):
            raise error
        if any(matches[0].get(k) != wanted[k]
               for k in ("method_id", "method_title") if k in wanted):
            raise error


def _refund_amount(row):
    return amount(str(row.get("total")).removeprefix("-"), "refund")


def check_refund(site, key, secret, change, opener=None):
    """Read only. Don't claim the credit was made just because it was planned."""
    old = change.order
    if change.mode != "refund" or old.get("refunds"):
        raise OrderError("This change does not need a new refund.")
    saved = woo_orders.read_order(_site(site), key, secret, old["id"], opener=opener)
    rows = saved.get("refunds") or []
    if (saved["id"] != old["id"] or not _same_customer(old, saved)
            or saved.get("status") not in ("processing", "completed", "refunded")
            or len(rows) != 1):
        raise OrderError("The shop has not confirmed a single refund for "
                         "this order yet. Check it in WooCommerce first.")
    tax = amount(str(rows[0].get("total_tax", 0)).removeprefix("-"), "refund tax")
    if _refund_amount(rows[0]) - tax != -change.delta:
        raise OrderError("The refund does not match the change before tax. "
                         "Review it in WooCommerce; no email was prepared.")
    return saved


def save(site, key, secret, change, opener=None):
    """Apply the confirmed plan once. Never charge, refund, or email here."""
    site = _site(site)
    if change.mode not in ("balance", "note", "update"):
        raise OrderError("Refunds can only be made in WooCommerce.")
    old = refresh(site, key, secret, change.order, opener)
    if change.mode == "update":
        saved = _write(site, key, secret, "%s/%d" % (ORDERS_PATH, old["id"]),
                       "PUT", change.payload, opener)
        _verify(change, saved)
        return saved

    _check_children(site, key, secret, old, opener)
    if change.mode == "note":
        destination = ", ".join(v for v in change.payload["shipping"].values() if v)
        _note(site, key, secret, old, "SHIP instead of pickup at no extra charge. "
              "Deliver to: %s" % destination, False, opener)
        return old

    saved = _write(site, key, secret, ORDERS_PATH, "POST", change.payload, opener)
    _verify(change, saved)
    # A private note is visible to the packer on the original sale. Keep the
    # address on the shipping order and keep checkout keys out of admin notes.
    note = ("SHIP - do not hold for pickup. Check payment of %s on shipping "
            "order #%s before dispatch. Use the delivery address on #%s. "
            "The original invoice has not been recalculated." % (
                money(saved, _total(saved)), number(saved), number(saved)))
    try:
        _note(site, key, secret, old, note, False, opener)
    except OrderError as exc:
        raise OrderError("Shipping order #%s exists but the private delivery "
                         "note on #%s was not confirmed. Check both in "
                         "WooCommerce. Do not create another charge. Load #%s "
                         "to email its existing link." % (
                             number(saved), number(old), number(saved))) from exc
    return saved


# ------------------------------------------------------- customer links/mail

def customer_links(site, order):
    """Return (view, pay) URLs, never REST/dashboard links or API credentials.

    Prefer Woo's checkout URL: the checkout page may have a custom slug. On
    older sites without payment_url, use the normal order-pay endpoint with
    the order's own key. For guests the receipt also needs that private key.
    """
    site = _site(site)
    oid = str(_id(order.get("id")))
    refunded = order.get("status") == "refunded" and order.get("refunds")
    payable = not refunded and not _paid(order) and _total(order) > 0
    if payable and order.get("refunds"):
        raise OrderError("Check the existing refunds before requesting payment.")
    checkout = site + "/checkout"
    token = str(order.get("order_key") or "").strip()
    pay = ""
    if payable and order.get("payment_url"):
        pay = str(order["payment_url"]).strip()
        url = urlsplit(pay)
        query = parse_qs(url.query, keep_blank_values=True)
        keys = query.get("key", [])
        if (url.scheme != "https" or url.netloc.lower() != urlsplit(site).netloc.lower()
                or url.fragment or re.search(r"[\s\\<>]", pay)
                or re.search(r"/wp-(?:admin|json)(?:/|$)", url.path, re.I)
                or any(k.lower().startswith("consumer_") for k in query)
                or len(keys) != 1 or not keys[0] or (token and keys[0] != token)
                or not (url.path.rstrip("/").endswith("/" + oid)
                        or query.get("order-pay") == [oid])):
            raise OrderError("WooCommerce did not return a secure payment link "
                             "for this order on your website. Check it there.")
        token = keys[0]
        if url.path.rstrip("/").endswith("/order-pay/" + oid):
            checkout = pay.split("/order-pay/")[0]
    elif payable and token:
        pay = "%s/order-pay/%s/?%s" % (checkout, oid, urlencode(
            {"pay_for_order": "true", "key": token}))
    if payable and not pay:
        raise OrderError("WooCommerce supplied no payment link or order key. "
                         "Use the order in WooCommerce instead.")
    if order.get("customer_id"):
        view = "%s/my-account/view-order/%s/" % (site, oid)
    elif token:
        view = "%s/order-received/%s/?%s" % (checkout, oid, urlencode({"key": token}))
    else:
        raise OrderError("No private order key was supplied for this guest. "
                         "Check the customer link in WooCommerce.")
    return view, pay


@dataclass(frozen=True)
class Email:
    recipient: str
    subject: str
    body: str
    view_url: str
    payment_url: str
    order: dict
    original: dict | None = None

    def as_text(self):
        return "To: %s\nSubject: %s\n\n%s" % (self.recipient, self.subject, self.body)

    def mailto(self):
        return "mailto:%s?%s" % (quote(self.recipient, safe="@"), urlencode(
            {"subject": self.subject, "body": self.body.replace("\n", "\r\n")},
            quote_via=quote))


def compose(site, saved, store="", change=None):
    """Fill the matching template only from the order the shop now holds."""
    recipient = _recipient(saved)
    view, pay = customer_links(site, saved)
    original = None
    reference = number(saved)
    total = money(saved, _total(saved))
    first = _text(saved["billing"].get("first_name"))
    lines = ["Hi %s," % first if first else "Hello,", ""]
    if change:
        reference = number(change.order)
        subject = {PICKUP: "Shipping for order #%s", RATE: "Updated shipping rate for order #%s",
                   DISCOUNT: "Your discount on order #%s"}[change.kind] % reference
        lines += [change.description, ""]
    else:
        subject = "Your order #%s" % reference
        lines += ["Here are the current details for order #%s." % reference, ""]

    if change and change.mode == "balance":
        original = change.order
        view, _ = customer_links(site, original)
        lines += ["Your original payment of %s is unchanged. Only %s remains "
                  "for shipping%s." % (money(original, _total(original)), total,
                    " (including %s tax)" % money(saved, _tax(saved)) if _tax(saved) else ""),
                  "", "Review and pay shipping only (order #%s):" % number(saved),
                  pay,
                  "If the payment page says you cannot pay, log out of a "
                  "different store account or open the link in a private "
                  "browser window.",
                  "", "View your original order #%s:" % reference, view]
    else:
        if saved.get("refunds"):
            refund = sum(_refund_amount(r) for r in saved["refunds"])
            lines += ["Your order shows a refund of %s. No further payment is needed."
                      % money(saved, refund)]
        elif pay:
            if change:
                lines.append("Previous total: %s" % money(change.order, _total(change.order)))
            lines += ["Review and pay the full order total of %s:" % total, pay,
                      "If the payment page says you cannot pay, log out of a "
                      "different store account or open the link in a private "
                      "browser window."]
        else:
            lines += ["Order total: %s. No further payment is needed." % total]
        lines += ["", "View order #%s:" % reference, view]
    if change and change.kind == PICKUP:
        lines += ["", "Please reply if your delivery address needs correcting."]
    lines += ["", "Thank you,", _text(store) or urlsplit(site).hostname]
    return Email(recipient, subject, "\n".join(lines), view, pay, saved, original)


def notify(site, key, secret, email, opener=None):
    """Ask Woo to email the reviewed body as a customer note, once.

    Woo controls the subject and delivery. Acceptance of the note is not
    proof of delivery. A link must never go to a changed billing address.
    """
    site = _site(site)
    if email.original:
        refresh(site, key, secret, email.original, opener)
    order = refresh(site, key, secret, email.order, opener)
    if (_recipient(order) != email.recipient or
            customer_links(site, order)[1] != email.payment_url):
        raise OrderError("The email or payment link has changed. Reload the order.")
    _note(site, key, secret, order, email.body, True, opener)
