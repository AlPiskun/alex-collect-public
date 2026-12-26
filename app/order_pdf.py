"""The printed order: the quote's own paper, with a picture of every card.

A quote is what the customer is asked to agree to; an order is what gets
packed. The two documents are deliberately the same sheet - same logo, same
colour, same type, same margins - because they come from the same shop, and
building the order page out of :mod:`quote_pdf` is how "the same settings"
stays true instead of being a promise to keep two drawings in step.

What is different is the card table: every row carries the card's photograph,
so the person packing the box can hold a card against the sheet and see it is
the right one. That picture is a URL on the order (or on the quote row), and
this module downloads it once, caches it beside the documents, and draws a
"no photo" box rather than failing when a shop will not hand it over.

When the order already carries tracking numbers (tracking-plugin meta, custom
tracking meta, shipping-line tracking, or top-level order fields), a TRACKING
box below the notes prints one descriptive, clickable link per tracking number.
An order with no tracking number gets no tracking box and no link.

Nothing here talks to the website except :func:`fetch_images`, which only ever
fetches pictures: the facts of an order come from the caller, so the sheet can
be drawn from an order the website just returned, an order read back by its
number, or a quote that has one - with no network at all in a test.
"""
from __future__ import annotations

from datetime import date
import html
import json
from pathlib import Path
import re
import urllib.parse

import doc_images
import pdf_writer
import quote as quote_model
import quote_pdf
from user_settings import restrict_file_permissions

#: What the shop asks when we fetch a picture, and where the pictures are kept
#: between prints. Both live in :mod:`doc_images` now, so a picture downloaded
#: for a quote is found again by the order sheet.
USER_AGENT = doc_images.USER_AGENT
CACHE_DIRNAME = doc_images.CACHE_DIRNAME

#: The shop's order states in words a packer can read. A status this file has
#: not met is printed as it came, capitalised, rather than being hidden.
STATUS_WORDS = {
    "pending": "Pending - not paid yet",
    "processing": "Processing - paid",
    "on-hold": "On hold",
    "completed": "Completed",
    "cancelled": "Cancelled",
    "refunded": "Refunded",
    "failed": "Failed",
    "draft": "Not an order yet",
    "ordered": "Ordered",
}

#: A shop returns ``CAD`` where the quote prints ``C$``. When there is a quote
#: its own symbol is used, so both documents agree; an order on its own gets
#: the sign the shop's currency is normally written with.
CURRENCY_SIGNS = {"CAD": "C$", "USD": "$", "EUR": "\u20ac", "GBP": "\u00a3",
                  "AUD": "A$", "NZD": "NZ$", "JPY": "\u00a5"}

#: The picture column, in inches. A trading card is 2.5 by 3.5, so the box is
#: drawn at that shape and the image is fitted inside it.
PICTURE_WIDTH = 0.60
PICTURE_RATIO = doc_images.CARD_RATIO


# ------------------------------------------------------------------- facts
def _text(value):
    """One line of text, with the runs of whitespace a shop sends flattened."""
    return " ".join(str(value or "").split())


def _number(value):
    """A price the shop sent, as a float - or ``None`` when it is not one."""
    try:
        return float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _block(value):
    """Several lines of a quote's own, kept as lines.

    The address box in the quote panel is four lines, and a quote printed as
    an order sheet with no website order to read from used to have its
    address flattened into one line by the whitespace-flattening used for a
    single field: "18 Maple Row Orangeville, ON L9W 2C3" on one line, which
    is not an address anybody can pack against. Each line is tidied; the
    breaks are kept.
    """
    lines = [_text(line) for line in str(value or "").splitlines()]
    return "\n".join(line for line in lines if line)


def _address_lines(fields):
    """Woo's address fields as the lines that go on an envelope."""
    lines = []
    for key in ("address_1", "address_2"):
        text = _text(fields.get(key))
        if text:
            lines.append(text)
    locality = " ".join(part for part in (_text(fields.get("state")),
                                          _text(fields.get("postcode"))) if part)
    town = ", ".join(part for part in (_text(fields.get("city")), locality)
                     if part)
    if town:
        lines.append(town)
    country = _text(fields.get("country")).upper()
    if country and country not in ("CA", "CAN", "CANADA"):
        #  The shop is Canadian, so "CA" on every sheet would be noise; an
        #  order going anywhere else says where it is going.
        lines.append(country)
    return "\n".join(lines)


def _customer_from_order(order):
    """Who the order is for: the shipping address if there is one."""
    billing = order.get("billing") or {}
    shipping = order.get("shipping") or {}
    has_shipping = any(_text(shipping.get(key))
                       for key in ("address_1", "address_2", "city"))
    fields = shipping if has_shipping else billing
    first = _text(fields.get("first_name")) or _text(billing.get("first_name"))
    last = _text(fields.get("last_name")) or _text(billing.get("last_name"))
    return {"name": ("%s %s" % (first, last)).strip(),
            "address": _address_lines(fields) if fields else "",
            "email": _text(billing.get("email")),
            "phone": _text(billing.get("phone"))}


def _picture_of_order_row(row, quote_images):
    image = row.get("image")
    if isinstance(image, dict) and _text(image.get("src")):
        return _text(image.get("src"))
    if isinstance(image, str) and image.strip():
        return image.strip()
    try:
        product_id = int(row.get("product_id") or 0)
    except (TypeError, ValueError):
        product_id = 0
    return quote_images.get(product_id, "")


def _items_from_order(order, quote_images):
    items = []
    for row in order.get("line_items") or []:
        if not isinstance(row, dict):
            continue
        quantity = max(1, int(row.get("quantity") or 1))
        price = _number(row.get("price"))
        #  Woo states a line twice - "subtotal" before any discount and
        #  "total" after it. The sheet takes the discount off once, on its own
        #  line, so a row is printed at the before-discount amount: reading
        #  "total" here is what made a coupon appear twice, once as the
        #  Discount line and again as an "Other" charge equal to it.
        total = _number(row.get("subtotal"))
        if total is None:
            total = _number(row.get("total"))
        if total is None and price is not None:
            total = price * quantity
        items.append({"name": _text(row.get("name")) or "Card",
                      "sku": _text(row.get("sku")),
                      "quantity": quantity,
                      "price": price,
                      "total": total,
                      "image": _picture_of_order_row(row, quote_images)})
    return items


def _items_from_quote(quote):
    items = []
    for row in quote_model.items_of(quote):
        items.append({"name": _text(row.get("name")) or "Card",
                      "sku": _text(row.get("sku")),
                      "quantity": quote_model.item_quantity(row),
                      "price": quote_model.item_price(row),
                      "total": quote_model.line_total(row),
                      "image": quote_model.item_image(row)})
    return items


def _off_lines(order):
    """The money an order took off, as the lines the sheet prints for it.

    Woo records money off in two places: a coupon arrives as ``discount_total``,
    and a fee line with a negative total - which is how the order this app
    builds from a quote or from the order writer carries its discount. Only the
    coupon was read before, so a negative fee was left over as an "Other"
    charge equal to the discount it already was.
    """
    lines = []
    coupon = _number((order or {}).get("discount_total")) or 0.0
    if abs(coupon) >= 0.01:
        lines.append({"label": "Discount", "amount": round(abs(coupon), 2)})
    for fee in (order or {}).get("fee_lines") or []:
        if not isinstance(fee, dict):
            continue
        amount = _number(fee.get("total"))
        if amount is None or amount > -0.01:
            continue
        lines.append({"label": _text(fee.get("name")) or "Fee",
                      "amount": round(-amount, 2)})
    return lines


def _totals_from_order(order, items):
    """Subtotal, discount, shipping and total, as the order states them.

    The subtotal is added up from the rows that are printed rather than read
    from the order, so the sheet always adds up to its own figures; the total
    is the order's own, because that is what the customer is charged.
    """
    known = [item["total"] for item in items if item["total"] is not None]
    subtotal = round(sum(known), 2) if known else None
    off = _off_lines(order)
    shipping = _number(order.get("shipping_total")) if order else None
    total = _number(order.get("total")) if order else None
    #  A shop that prices its products with the tax already in them has no
    #  tax line of its own, and printing one would read as a second charge.
    tax = 0.0 if (not order or order.get("prices_include_tax")) else \
        (_number(order.get("total_tax")) or 0.0)

    def remainder(lines):
        """What the total holds after these lines - the sheet's "Other"."""
        amount = round(sum(line["amount"] for line in lines), 2)
        return round(total - (subtotal - amount + (shipping or 0) + tax), 2)

    #  A shop can record the same money twice - a coupon and a fee line for it,
    #  which is what a plugin that writes its own discount alongside Woo's does.
    #  When counting both leaves a remainder and dropping exactly one line
    #  clears it, that line was the same money: the sheet names it once.
    if subtotal is not None and total is not None and abs(remainder(off)) >= 0.01 \
            and len(off) > 1:
        for dropped in off:
            rest = [line for line in off if line is not dropped]
            if rest and abs(remainder(rest)) < 0.01:
                off = rest
                break
    discount = round(sum(line["amount"] for line in off), 2)
    if total is None and subtotal is not None:
        total = round(subtotal - discount + (shipping or 0) + tax, 2)
    if subtotal is None and total is not None:
        subtotal = round(total + discount - (shipping or 0) - tax, 2)
    #  Anything left over is a charge this sheet has no line for - a handling
    #  fee from another plugin, a deposit already taken. It is named rather
    #  than hidden, so the column always adds up to the total the customer was
    #  charged - and a discount, which this sheet does have lines for, is never
    #  left in here.
    other = 0.0
    if subtotal is not None and total is not None:
        other = remainder(off)
        if abs(other) < 0.01:
            other = 0.0
    label = ""
    for line in off:
        if line["label"] != "Discount":
            label = line["label"]
            break
    ship_label = "Shipping"
    for line in order.get("shipping_lines") or []:
        if isinstance(line, dict) and _text(line.get("method_title")):
            ship_label = _text(line.get("method_title"))
            break
    return {"subtotal": subtotal, "discount": discount,
            "discount_label": label or (off[0]["label"] if off else "Discount"),
            "discount_lines": off,
            "shipping": shipping or 0.0, "shipping_label": ship_label,
            "tax": tax, "other": other, "total": total}


def document(quote=None, order=None, look=None, currency="", today=None):
    """Everything the order sheet prints, from a quote, an order, or both.

    ``order`` wins wherever it has an answer - it is what the website actually
    holds - and the quote fills the rest, so the sheet can be printed from the
    order that was just returned, from an order read back by its number, or
    from a quote alone when the website cannot be reached at all.
    """
    quote = dict(quote or {})
    order = dict(order or {})
    currency = (_text(currency) or _text(quote.get("currency"))
                or CURRENCY_SIGNS.get(_text(order.get("currency")).upper(),
                                      _text(order.get("currency"))).strip())
    merged = {key: value for key, value in (quote.get("look") or {}).items()}
    for key in ("company", "contact", "color", "logo"):
        if key == "contact":
            #  The contact block is several lines under the shop's name, so
            #  flattening it the way a single line is flattened would run the
            #  address into the website.
            value = str((look or {}).get(key) or "").strip()
        else:
            value = _text((look or {}).get(key))
        if value:
            merged[key] = value
    if not _text(merged.get("color")):
        merged["color"] = quote_model.DEFAULT_COLOR

    quote_images = {int(item.get("product_id") or 0): quote_model.item_image(item)
                    for item in quote_model.items_of(quote)}
    quote_images.pop(0, None)
    items = _items_from_order(order, quote_images) if order.get("line_items") \
        else _items_from_quote(quote)

    customer = _customer_from_order(order) if order else {}
    quote_customer = quote.get("customer") or {}
    for key in ("name", "address", "email", "phone"):
        if not _text(customer.get(key)):
            #  The address is a block, not a field: its own line breaks are
            #  what makes it an address. The rest are single lines.
            customer[key] = (_block(quote_customer.get(key)) if key == "address"
                             else _text(quote_customer.get(key)))

    sums = _totals_from_order(order, items) if order else {}
    if not sums:
        totals = quote_model.totals(quote) if quote else {}
        sums = {"subtotal": totals.get("subtotal"),
                "discount": totals.get("discount") or 0.0,
                "discount_label": totals.get("discount_label") or "Discount",
                "discount_lines": [], "shipping": totals.get("shipping") or 0.0,
                "shipping_label": "Shipping",
                "tax": 0.0, "other": 0.0, "total": totals.get("total")}

    number = (_text(order.get("number")) or _text(order.get("id"))
              or _text(quote.get("order_number")))
    created = _text(order.get("date_created")) or _text(order.get("date_created_gmt"))
    issued = _text(quote.get("issued"))
    stamp = (created or issued
             or (today or date.today()).isoformat())
    state = (_text(order.get("status")).lower()
             or ("ordered" if _text(quote.get("order_number"))
                 else _text(quote.get("status")).lower())
             or "draft")
    paid = _text(order.get("date_paid")) or _text(order.get("date_paid_gmt"))
    notes = _text(quote.get("notes"))
    customer_note = _text(order.get("customer_note"))
    units = sum(item["quantity"] for item in items)
    trackings = trackings_from_order(order) if order else []
    first_tracking = trackings[0] if trackings else {}
    return {
        "kind": "order",
        "number": number,
        "quote_number": _text(quote.get("number")),
        "date": stamp[:10],
        "state": state,
        "status": STATUS_WORDS.get(state, state.replace("-", " ").capitalize()),
        "paid": paid[:10] if paid else "",
        "customer": customer,
        "items": items,
        "lines": len(items),
        "units": units,
        "currency": currency,
        "subtotal": sums.get("subtotal"),
        "discount": sums.get("discount") or 0.0,
        "discount_label": sums.get("discount_label") or "Discount",
        "discount_lines": sums.get("discount_lines") or [],
        "shipping": sums.get("shipping") or 0.0,
        "shipping_label": sums.get("shipping_label") or "Shipping",
        "tax": sums.get("tax") or 0.0,
        "other": sums.get("other") or 0.0,
        "total": sums.get("total"),
        "notes": notes,
        "customer_note": customer_note,
        "tracking_items": trackings,
        "tracking_number": first_tracking.get("number", ""),
        "tracking_url": first_tracking.get("url", ""),
        "tracking_label": first_tracking.get("label", ""),
        "look": merged,
    }


# ---------------------------------------------------------- tracking links
#: Link blue that clears 4.5:1 on the pale tracking box tint for every band
#: colour. ``pdf_writer`` draws link frames without borders, so the words and
#: their underline are drawn on the page itself.
TRACKING_LINK_COLOUR = (24, 90, 170)

#: A tracking number whose carrier is not named anywhere on the order gets a
#: carrier-neutral tracking page for that number rather than being guessed at.
TRACKING_FALLBACK_URL = "https://parcelsapp.com/en/tracking/{tracking}"

#: Official tracking pages of common carriers (the same URLs WooCommerce
#: core's own shipping providers use). ``{tracking}`` is URL-encoded.
_TRACKING_CARRIERS = (
    {"name": "Canada Post",
     "url": ("https://www.canadapost-postescanada.ca/track-reperage/en"
             "#/search?searchFor={tracking}"),
     "aliases": ("canada post", "canadapost", "postes canada", "xpresspost",
                 "expedited parcel", "regular parcel", "tracked packet")},
    {"name": "UPS", "url": "https://www.ups.com/track?tracknum={tracking}",
     "aliases": ("ups", "united parcel service")},
    {"name": "FedEx",
     "url": "https://www.fedex.com/fedextrack/?tracknumbers={tracking}",
     "aliases": ("fedex", "fed ex", "federal express")},
    {"name": "Purolator",
     "url": "https://www.purolator.com/en/shipping/tracking/{tracking}",
     "aliases": ("purolator",)},
    {"name": "USPS",
     "url": "https://tools.usps.com/go/TrackConfirmAction?tLabels={tracking}",
     "aliases": ("usps", "united states postal service", "us postal service")},
    {"name": "DHL", "url": "https://www.dhl.com/en/express/tracking.html?AWB={tracking}",
     "aliases": ("dhl", "dhl express")},
    {"name": "Royal Mail",
     "url": "https://www.royalmail.com/track-your-item#/tracking-results/{tracking}",
     "aliases": ("royal mail",)},
    {"name": "Australia Post",
     "url": "https://auspost.com.au/mypost/track/details/{tracking}",
     "aliases": ("australia post", "auspost")},
    {"name": "New Zealand Post",
     "url": "https://www.nzpost.co.nz/tools/tracking?track={tracking}",
     "aliases": ("new zealand post", "nz post", "nzpost")},
)

#: Meta keys holding a list (or array-encoded list) of tracking item dicts:
#: WooCommerce Shipment Tracking and Advanced Shipment Tracking share
#: ``_wc_shipment_tracking_items``; Order Shipment Tracking uses
#: ``_ost_tracking_items``. Keys are matched case/separator-insensitively.
_TRACKING_LIST_KEYS = {
    "wcshipmenttrackingitems", "osttrackingitems", "trackingitems",
    "shipmenttrackingitems",
}

_ITEM_NUMBER_KEYS = ("trackingnumber", "trackingno", "tracknumber", "trackno",
                     "trackingcode", "tracking")
_ITEM_URL_KEYS = ("trackinglink", "trackingurl", "customtrackinglink",
                  "trackinguri")
_ITEM_PROVIDER_KEYS = (
    "customtrackingprovider", "trackingprovider", "carriername",
    "shipmentprovider", "shippingprovider", "carrier", "carrierid",
)
_PLACEHOLDER_TOKENS = (
    "%s", "%1$s", "%2$s", "%3$s", "%number", "%tracking_number%",
    "%postal_code%", "%country_code%", "%phone_number%", "{tracking", "{number}",
)


def _key_compact(key):
    return re.sub(r"[^a-z0-9]+", "", str(key or "").lower())


def _meta_rows(meta):
    """``(key, value)`` pairs from a ``meta_data`` list or a plain mapping."""
    if isinstance(meta, dict):
        return [(str(key), value) for key, value in meta.items()]
    rows = []
    if isinstance(meta, (list, tuple)):
        for entry in meta:
            if isinstance(entry, dict) and "key" in entry:
                rows.append((str(entry.get("key") or ""), entry.get("value")))
    return rows


def _is_tracking_list_key(key):
    return _key_compact(key) in _TRACKING_LIST_KEYS


def _is_tracking_number_key(key):
    compact = _key_compact(key)
    return compact in {
        "tracking", "trackingnumber", "trackingno", "tracknumber", "trackno",
        "trackingcode", "trackcode", "trackingpin", "shipmenttracking",
        "shippingtracking", "ordertracking",
    } or compact.endswith(("trackingnumber", "trackingno", "tracknumber",
                            "trackingcode"))


def _is_tracking_url_key(key):
    compact = _key_compact(key)
    return compact in {
        "trackingurl", "trackinglink", "customtrackinglink", "trackinguri",
        "trackurl", "tracklink",
    } or compact.endswith(("trackingurl", "trackinglink"))


def _is_tracking_provider_key(key):
    compact = _key_compact(key)
    return compact in {
        "trackingprovider", "trackingcarrier", "trackingcompany",
        "customtrackingprovider", "shipmentprovider", "shippingprovider",
        "shipmentcompany", "shippingcompany", "shipmentcarrier",
        "shippingcarrier", "carrier", "carriername", "carrierid", "courier",
        "couriername",
    }


def _match_carrier(text):
    """A ``_TRACKING_CARRIERS`` entry for a carrier name or slug, or ``None``."""
    raw = str(text or "").strip().lower()
    if not raw:
        return None
    spaced = " %s " % re.sub(r"[^a-z0-9]+", " ", raw).strip()
    compact = _key_compact(raw)
    for carrier in _TRACKING_CARRIERS:
        for alias in carrier["aliases"]:
            phrase = re.sub(r"[^a-z0-9]+", " ", alias.lower()).strip()
            tight = _key_compact(alias)
            if (" %s " % phrase in spaced
                    or (len(tight) >= 5 and tight in compact)):
                return carrier
    return None


def _carrier_from_number(number):
    """Carrier only for unmistakable tracking number shapes, else ``None``."""
    compact = re.sub(r"[\s-]+", "", str(number or "")).upper()
    if re.fullmatch(r"1Z[A-Z0-9]{16}", compact):
        return _match_carrier("UPS")
    if re.fullmatch(r"\d{16}", compact) or re.fullmatch(r"[A-Z]{2}\d{9}CA", compact):
        return _match_carrier("Canada Post")
    if re.fullmatch(r"(?:92|93|94|95)\d{18,28}", compact):
        return _match_carrier("USPS")
    return None


def _clean_number(value):
    """A short tracking code on one line, or ``""`` for blanks and labels."""
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, float):
        if not value.is_integer():
            return ""
        value = int(value)
    if not isinstance(value, (str, int)):
        return ""
    text = _text(html.unescape(str(value)))
    compact = re.sub(r"\s+", "", text)
    bad_chars = ("<", ">", "{", "}", ";", '"', "\\", "[", "]", ":")
    if (len(text) > 90 or len(compact) < 3 or not text
            or any(ch in text for ch in bad_chars)
            or "://" in text or len(text.split()) > 6
            or not any(ch.isdigit() for ch in text)):
        return ""
    if text.casefold() in {
            "0", "none", "null", "n/a", "na", "-", "--", "false", "true",
            "pending", "tbd", "unknown", "not shipped", "not available"}:
        return ""
    return text


def _looks_like_link(url):
    if not isinstance(url, str) or " " in url.strip():
        return False
    try:
        parts = urllib.parse.urlsplit(url.strip())
    except ValueError:
        return False
    return (parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
            and parts.hostname.lower() != "localhost")


def _candidate_link(value):
    if not isinstance(value, str):
        return ""
    text = html.unescape(value).strip()
    return text if _looks_like_link(text) else ""


_URL_NUMBER_PARAMS = (
    "trackingnumber", "trackingno", "tracknumber", "tracknum", "tracking",
    "trackingcode", "tlabels1", "tlabels", "trknbr", "awb", "searchfor",
    "barcode", "nums", "pin", "piececode", "number",
)
_URL_PLAIN_SEGMENTS = {
    "track", "tracking", "trace", "search", "details", "track-confirmaction",
    "trackconfirmaction", "results", "track-reperage",
}


def _number_from_url(url):
    """The tracking number a direct tracking URL carries, or ``""``."""
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    queries = [parts.query]
    if "?" in parts.fragment:
        queries.append(parts.fragment.split("?", 1)[1])
    params = {}
    for query in queries:
        for key, values in urllib.parse.parse_qs(
                query, keep_blank_values=True).items():
            params.setdefault(_key_compact(key), []).extend(values)
    for wanted in _URL_NUMBER_PARAMS:
        for value in params.get(wanted, []):
            number = _clean_number(str(value))
            if number:
                return re.sub(r"\s+", "", number)
    for segment in reversed([s for s in parts.path.split("/") if s]):
        decoded = urllib.parse.unquote(segment)
        if decoded.lower() in _URL_PLAIN_SEGMENTS or re.search(
                r"\.[a-z]{2,4}$", decoded, re.I):
            continue
        number = _clean_number(decoded)
        if number:
            return number
    return ""


def _scalar_numbers(value):
    """``[(number, inline_url)]`` from one meta field's scalar value."""
    if value is None or isinstance(value, bool) or isinstance(value, dict):
        return []
    if isinstance(value, (list, tuple)):
        out = []
        for part in value:
            if not isinstance(part, dict):
                out.extend(_scalar_numbers(part))
        return out
    if isinstance(value, str):
        text = value.strip()
        link = _candidate_link(text)
        if link:
            number = _number_from_url(link)
            return [(number, link)] if number else []
        pieces = [p for p in re.split(r"[,\r\n;|]+", text) if p.strip()]
    else:
        pieces = [value]
    out = []
    for piece in pieces:
        number = _clean_number(piece)
        if number:
            out.append((number, ""))
    return out


def _provider_word(value):
    if value is None or isinstance(value, bool) or isinstance(value, (dict, list)):
        return ""
    text = _text(html.unescape(str(value)))
    if not text or len(text) > 60 or "://" in text or text.casefold() in {
            "custom", "other", "default", "none", "unknown"}:
        return ""
    if re.fullmatch(r"[0-9a-f]{8}-[0-9a-f-]{27,}", text, re.IGNORECASE):
        return ""       # a plugin's internal UUID for a carrier is not a name
    return text


def _provider_label(text):
    text = _provider_word(text)
    if not text:
        return ""
    if "_" in text or ("-" in text and " " not in text):
        text = _text(text.replace("_", " ").replace("-", " "))
    if text.islower() and len(text) < 30:
        text = text.title()
    return text[:1].upper() + text[1:]


def _first_values(item, priorities, extra_key=None):
    """Values in ``item`` ordered by ``priorities`` (compact keys) first."""
    pairs = [(str(k), v) for k, v in item.items()]
    used, out = set(), []
    for wanted in priorities:
        for index, (key, value) in enumerate(pairs):
            if index not in used and _key_compact(key) == wanted:
                used.add(index)
                out.append((index, key, value))
    if extra_key is not None:
        for index, (key, value) in enumerate(pairs):
            if index not in used and extra_key(key):
                used.add(index)
                out.append((index, key, value))
    return out


def _items_from_value(value, depth=0):
    """Normalize a tracking list meta value to a list of item dicts."""
    if depth > 8 or value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("[", "{"):
            try:
                return _items_from_value(json.loads(text), depth + 1)
            except ValueError:
                return []
        return []
    if isinstance(value, dict):
        if _item_number_pairs(value):
            return [value]
        out = []
        for child in value.values():
            if isinstance(child, dict):
                out.extend(_items_from_value(child, depth + 1))
        return out
    if isinstance(value, (list, tuple)):
        out = []
        for child in value:
            if isinstance(child, dict) or isinstance(child, (list, tuple)):
                out.extend(_items_from_value(child, depth + 1))
            elif _clean_number(child):
                out.append({"tracking_number": child})
        return out
    return []


def _item_number_pairs(item):
    """``[(number, inline_url, meta_key)]`` from a tracking item's dict.

    Stops at the first priority key that holds a real tracking number, so an
    item's secondary number fields are not mistaken for separate parcels.
    """
    ordered = _first_values(item, _ITEM_NUMBER_KEYS, _is_tracking_number_key)
    #  Inside a tracking item dict, a plain "number" or "pin" is its number too.
    used_keys = {_key_compact(k) for _i, k, _v in ordered}
    for index, key, value in _first_values(item, ("number", "pin")):
        if index not in used_keys:
            ordered.append((index, key, value))
            used_keys.add(_key_compact(key))
    for _index, key, value in ordered:
        pairs = []
        if isinstance(value, (dict, list, tuple)):
            for sub in _items_from_value(value):
                for num, _inline in _scalar_numbers(_item_value(sub, _ITEM_NUMBER_KEYS)):
                    pairs.append((num, "", key))
        else:
            for num, inline in _scalar_numbers(value):
                pairs.append((num, inline, key))
        if pairs:
            return pairs
    return []


def _item_value(item, priorities):
    found = _first_values(item, priorities)
    return found[0][2] if found else None


def _item_url(item):
    """The best URL saved on one tracking item (custom or carrier template)."""
    for _i, _key, value in _first_values(item, _ITEM_URL_KEYS):
        link = _candidate_link(value)
        if link:
            return link
    return ""


def _records_from_items(items, context_hint="", key_hint=""):
    records = []
    for item in items:
        numbers = _item_number_pairs(item)
        if not numbers:
            continue
        link = _item_url(item)
        providers = []
        provider_label = ""
        for _i, _k, value in _first_values(item, _ITEM_PROVIDER_KEYS):
            word = _provider_word(value)
            if not word:
                continue
            if not provider_label and _provider_label(word):
                provider_label = word
            if word not in providers:
                providers.append(word)
        slug = _provider_word(_item_value(item, ("trackingprovider",)))
        prefer = bool(slug and slug.lower() != "custom")
        for number, inline_url, meta_key in numbers:
            records.append({
                "number": number, "url": inline_url or link,
                "providers": providers, "provider": provider_label,
                "prefer_carrier_url": prefer,
                "key_hint": key_hint or meta_key, "context": context_hint,
            })
    return records


def _meta_tracking_records(rows, context_hint=""):
    """Tracking records from one ``meta_data`` table (order, line, etc.)."""
    rows = list(rows or [])
    records, numbers, links, providers = [], [], [], []

    for key, value in rows:
        if _is_tracking_list_key(key):
            records.extend(_records_from_items(
                _items_from_value(value), context_hint=context_hint,
                key_hint=key))

    for key, value in rows:
        if _is_tracking_list_key(key) or _is_tracking_provider_key(key):
            continue
        if _is_tracking_url_key(key):
            for part in (value if isinstance(value, list) else [value]):
                link = _candidate_link(part)
                if link and link not in links:
                    links.append(link)
        elif _is_tracking_number_key(key):
            if isinstance(value, (dict, list, tuple)):
                records.extend(_records_from_items(
                    _items_from_value(value), context_hint=context_hint,
                    key_hint=key))
            else:
                for number, inline in _scalar_numbers(value):
                    numbers.append((number, inline, key))

    for key, value in rows:
        if _is_tracking_provider_key(key) and not _is_tracking_list_key(key):
            for part in (value if isinstance(value, list) else [value]):
                word = _provider_word(part)
                if word and word not in providers:
                    providers.append(word)

    for index, (number, inline, key) in enumerate(numbers):
        url = inline
        if not url and len(links) == len(numbers):
            url = links[index]
        elif not url and len(numbers) == 1 and links:
            url = links[0]
        provider = providers[index] if index < len(providers) else (
            providers[0] if len(providers) == 1 else "")
        records.append({
            "number": number, "url": url,
            "providers": [provider] if provider else [], "provider": provider,
            "prefer_carrier_url": False, "key_hint": key,
            "context": context_hint,
        })
    return records


def _expand_link(template, number, postcode="", country=""):
    """Fill a tracking link template, or return ``""`` when not usable.

    Handles ``%1$s`` / ``%2$s`` / ``%3$s`` (Woo Shipment Tracking), ``%number%``
    / ``%postal_code%`` / ``%country_code%`` (AST) and ``%s`` (Order Shipment
    Tracking). A template needing a postcode or country the order does not
    have, or still holding placeholders afterwards, is refused so the caller
    falls back to a real tracking page instead of a broken link.
    """
    text = _candidate_link(template)
    if not text:
        return ""
    compact = re.sub(r"\s+", "", number)
    quoted = urllib.parse.quote(compact, safe="")
    postcode_q = urllib.parse.quote(
        re.sub(r"\s+", "", str(postcode or "")), safe="")
    country_q = urllib.parse.quote(str(country or "").strip().upper(), safe="")

    for marker in ("%tracking_number%", "%number%", "{tracking_number}",
                   "{tracking}", "{number}"):
        text = text.replace(marker, quoted)
    if postcode_q:
        for marker in ("%postal_code%", "%2$s"):
            text = text.replace(marker, postcode_q)
    if country_q:
        for marker in ("%country_code%", "%3$s"):
            text = text.replace(marker, country_q)
    text = text.replace("%1$s", quoted).replace("%s", quoted)

    if any(token in text.lower() for token in _PLACEHOLDER_TOKENS):
        return ""
    squashed = re.sub(r"[\s+]+", "", urllib.parse.unquote(text).lower())
    if compact.lower() not in squashed:
        return ""
    return text if _looks_like_link(text) else ""


def _make_tracking_entry(record, postcode="", country=""):
    number = _clean_number(record.get("number"))
    if not number:
        return None
    known = None
    for provider in record.get("providers") or []:
        known = _match_carrier(provider)
        if known:
            break
    hint_carrier = (known or _match_carrier(record.get("key_hint"))
                    or _match_carrier(record.get("context")))
    use_stored_link = not (record.get("prefer_carrier_url") and hint_carrier)
    url = (_expand_link(record.get("url"), number, postcode, country)
           if use_stored_link else "")
    if not url:
        carrier = hint_carrier or _carrier_from_number(number)
    else:
        #  When a custom link was chosen, only name a carrier the order (or
        #  the link's own domain) named - not one guessed from digits.
        try:
            host = urllib.parse.urlsplit(url).hostname or ""
        except ValueError:
            host = ""
        carrier = hint_carrier or _match_carrier(host)
    label_carrier = (carrier["name"] if carrier else
                     _provider_label(record.get("provider")))
    if not url:
        compact = urllib.parse.quote(re.sub(r"\s+", "", number), safe="")
        url = ((carrier["url"] if carrier else TRACKING_FALLBACK_URL)
               .format(tracking=compact))
    label = ("Track %s shipment #%s" % (label_carrier, number)
             if label_carrier else "Track shipment #%s" % number)
    return {"number": number, "carrier": label_carrier, "url": url,
            "label": label}


def trackings_from_order(order):
    """Descriptive tracking links on an order, from the fields already loaded.

    Reads ``_wc_shipment_tracking_items`` (WooCommerce Shipment Tracking and
    Advanced Shipment Tracking), ``_ost_tracking_items`` (Order Shipment
    Tracking), simple ``tracking_number`` / ``tracking_url`` meta, tracking
    meta on shipping lines, Woo's fulfillment fields and top-level order
    fields - with no network request of its own. Repeats of a tracking number
    are merged into one entry, in the order they first appeared.
    """
    if not isinstance(order, dict):
        return []
    shipping_lines = [line for line in order.get("shipping_lines") or []
                      if isinstance(line, dict)]
    line_contexts = ["%s %s" % (line.get("method_title") or "",
                                line.get("method_id") or "")
                     for line in shipping_lines]
    line_carriers = [c for c in (_match_carrier(text) for text in line_contexts)
                     if c is not None]
    order_context = (line_carriers[0]["name"] if len(line_carriers) == 1
                     else line_contexts[0] if len(line_contexts) == 1 else "")

    shipping = order.get("shipping") or {}
    billing = order.get("billing") or {}
    postcode = shipping.get("postcode") or billing.get("postcode") or ""
    country = shipping.get("country") or billing.get("country") or ""

    pools = [_meta_tracking_records(
        _meta_rows(order) + _meta_rows(order.get("meta_data")), order_context)]
    for line, context in zip(shipping_lines, line_contexts):
        rows = (_meta_rows(line.get("meta_data"))
                + [(k, v) for k, v in line.items() if k != "meta_data"])
        pools.append(_meta_tracking_records(rows, context))

    fulfillments = order.get("fulfillments") or []
    if isinstance(fulfillments, (list, tuple)):
        for fulfillment in fulfillments:
            if not isinstance(fulfillment, dict) or \
                    fulfillment.get("date_deleted"):
                continue
            rows = ([(k, v) for k, v in fulfillment.items()
                     if k != "meta_data"]
                    + _meta_rows(fulfillment.get("meta_data")))
            pools.append(_meta_tracking_records(rows, order_context))

    merged, order_keys = {}, []
    for pool in pools:
        for record in pool:
            number = _clean_number(record.get("number"))
            if not number:
                continue
            dedupe = re.sub(r"[\s-]+", "", number).upper()
            if dedupe not in merged:
                merged[dedupe] = dict(record, number=number)
                order_keys.append(dedupe)
                continue
            target = merged[dedupe]
            if not target.get("url") and record.get("url"):
                target["url"] = record["url"]
            if not target.get("provider") and record.get("provider"):
                target["provider"] = record["provider"]
            for provider in record.get("providers") or []:
                if provider not in target["providers"]:
                    target["providers"].append(provider)

    entries = []
    for key in order_keys:
        entry = _make_tracking_entry(merged[key], postcode, country)
        if entry:
            entries.append(entry)
    return entries


def _tracking_for_document(document):
    """Tracking entries for the layout; ``document()`` already computed them."""
    stored = document.get("tracking_items")
    # An empty list means no tracking; sheet shipping is a charge, not an address.
    if isinstance(stored, list):
        records = []
        for item in stored:
            if not isinstance(item, dict):
                continue
            number = item.get("number") or item.get("tracking_number")
            carrier = item.get("carrier") or item.get("provider") or ""
            records.append({
                "number": number, "url": item.get("url"), "label": item.get("label"),
                "provider": carrier, "providers": [carrier] if carrier else [],
                "prefer_carrier_url": False, "key_hint": "", "context": "",
            })
        #  Keep the already-worded label for clean entries when it matches.
        return _keep_document_labels(document, records)
    return trackings_from_order(document)


def _keep_document_labels(document, records):
    labels = {}
    for item in document.get("tracking_items") or []:
        if isinstance(item, dict) and item.get("label"):
            labels[_clean_number(item.get("number"))] = _text(item.get("label"))
    out = []
    for record in records:
        entry = _make_tracking_entry(record)
        if entry:
            custom_label = labels.get(entry["number"])
            if custom_label and entry["number"] in custom_label:
                entry["label"] = custom_label
            out.append(entry)
    return out


def _wrap_tracking_lines(page, text, font, width):
    """Wrap label words to ``width`` px, hard-splitting an over-long code."""
    lines, current = [], ""
    for word in str(text or "").split():
        while page.text_width(word, font) > width and len(word) > 1:
            cut = len(word) - 1
            while cut > 1 and page.text_width(word[:cut], font) > width:
                cut -= 1
            if current:
                lines.append(current)
                current = ""
            lines.append(word[:cut])
            word = word[cut:]
        trial = (current + " " + word).strip()
        if current and page.text_width(trial, font) > width:
            lines.append(current)
            current = word
        else:
            current = trial
    if current or not lines:
        lines.append(current)
    return lines


def _tracking_layout(page, document, fonts):
    """``(box_height, placements)`` measured from the box's top (or None)."""
    items = [item for item in _tracking_for_document(document)
             if _looks_like_link(item.get("url"))]
    if not items:
        return None
    font = fonts["body_bold"]
    link_x = page.margin + page.pt(80)
    text_width = page.right - page.pt(12) - link_x
    line_pitch = page.pt(18)
    top_pad, item_gap, bottom_pad = page.pt(8), page.pt(3), page.pt(9)
    placements, cursor = [], top_pad
    for item in items:
        lines = _wrap_tracking_lines(page, item["label"], font, text_width)
        placements.append((cursor, lines, item))
        cursor += len(lines) * line_pitch + item_gap
    return cursor - item_gap + bottom_pad, placements


def _draw_tracking(page, document, fonts, y, links=None):
    """Draw the tracking box at ``y`` and return the next ``y`` below it.

    An order with no tracking draws nothing and returns ``y`` unchanged.
    """
    layout = _tracking_layout(page, document, fonts)
    if layout is None:
        return y
    box_height, placements = layout
    bottom = y + box_height
    font = fonts["body_bold"]
    link_x = page.margin + page.pt(80)
    page.draw.rounded_rectangle(
        [page.margin, y, page.right, bottom], radius=page.pt(4),
        fill=quote_pdf.tint(page.colour, 0.93))
    page.draw.text((page.margin + page.pt(10), y + placements[0][0]), "TRACKING",
                   font=fonts["label"], fill=quote_pdf.INK)
    for offset, lines, item in placements:
        text_y = y + offset
        start_y, widest, last_bottom = text_y, 0, text_y
        for line in lines:
            page.draw.text((link_x, text_y), line, font=font,
                           fill=TRACKING_LINK_COLOUR)
            line_w = page.text_width(line, font)
            try:
                glyph_bottom = text_y + font.getbbox(line)[3]
            except AttributeError:
                glyph_bottom = text_y + page.pt(12)
            widest = max(widest, line_w)
            last_bottom = max(last_bottom, glyph_bottom)
            page.line(link_x, last_bottom + page.pt(2),
                      link_x + line_w, TRACKING_LINK_COLOUR)
            text_y += page.pt(18)
        if links is not None:
            links.append((link_x - page.pt(1), start_y - page.pt(1),
                          min(page.right - page.pt(6),
                              link_x + widest + page.pt(2)),
                          last_bottom + page.pt(5), item["url"]))
    return bottom + page.pt(12)


# ---------------------------------------------------------------- pictures
def picture_urls(document):
    """Every picture the sheet needs, once each and in card order."""
    return doc_images.picture_urls((document or {}).get("items") or [])


def _cache_name(url):
    return doc_images.cache_name(url)


def fetch_images(urls, folder, timeout=20, progress=None, opener=None):
    """Download the cards' pictures into the cache; returns ``{url: path}``.

    A picture that cannot be fetched is simply not in the answer: one broken
    image must not stop a forty-card order from printing, and the sheet draws
    a "no photo" box in its place. The cache is keyed by the URL, so printing
    the same order again - or an order holding the same card - reads the file
    instead of the shop.
    """
    return doc_images.fetch_images(urls, folder, timeout=timeout,
                                   progress=progress, opener=opener)


def _load_picture(value):
    """A picture file, or an already-open image, as an image or ``None``."""
    return doc_images.load_picture(value)


# ------------------------------------------------------------------ layout
def _picture_box(page):
    width = page.pt(PICTURE_WIDTH * 72)
    return width, int(round(width * PICTURE_RATIO))


def _card_column(page):
    """Where the card's name starts - to the right of the picture column."""
    width, _height = _picture_box(page)
    return page.margin + width + page.pt(8)


def _columns(page):
    right = page.right
    return {"quantity": right - int((right - page.margin) * 0.36),
            "price": right - int((right - page.margin) * 0.18),
            "amount": right}


def _table_rows(page, document, fonts):
    """Every row, wrapped to fit beside its picture, with the height it needs."""
    currency = document.get("currency") or ""
    body = fonts["body"]
    width = _columns(page)["quantity"] - _card_column(page) - page.pt(8)
    _pic_w, pic_h = _picture_box(page)
    rows = []
    for index, item in enumerate(document.get("items") or [], 1):
        lines = page.wrap(item.get("name"), body, width)
        price = item.get("price")
        total = item.get("total")
        text_height = (page.pt(6) + len(lines) * page.pt(13)
                       + (page.pt(11) if item.get("sku") else 0))
        rows.append({
            "index": index,
            "lines": lines,
            "sku": item.get("sku") or "",
            "quantity": item.get("quantity") or 1,
            "price": quote_model.money(price, currency) if price is not None
                     else "-",
            "amount": quote_model.money(total, currency) if total is not None
                      else "-",
            "image": item.get("image") or "",
            "height": max(pic_h + page.pt(8), text_height + page.pt(10)),
        })
    return rows


def _party_block(page, document, fonts, y):
    """Who it is going to, and the order's own facts, under the band."""
    left_width = int((page.right - page.margin) * 0.58)
    customer = document.get("customer") or {}
    label = fonts["label"]
    page.draw.text((page.margin, y), "DELIVER TO", font=label,
                   fill=page.colour)
    y_text = y + page.pt(15)
    name = _text(customer.get("name"))
    page.draw.text((page.margin, y_text), name or "No customer name",
                   font=fonts["h2"], fill=quote_pdf.INK)
    y_text += page.pt(17)
    body = fonts["body"]
    address = str(customer.get("address") or "").strip()
    if not address:
        page.draw.text((page.margin, y_text), "No address on this order",
                       font=fonts["small"], fill=quote_pdf.SOFT)
        y_text += page.pt(13)
    for line in page.wrap(address, body, left_width) if address else []:
        page.draw.text((page.margin, y_text), line, font=body,
                       fill=quote_pdf.INK)
        y_text += page.pt(13)
    for key in ("email", "phone"):
        text = _text(customer.get(key))
        if not text:
            continue
        page.draw.text((page.margin, y_text), text, font=body,
                       fill=quote_pdf.SOFT)
        y_text += page.pt(13)

    x = page.margin + int((page.right - page.margin) * 0.64)
    #  The order's own number is the one fact a packer matches the parcel to,
    #  so it is set larger than the rows under it and given room of its own.
    rows = [("ORDER", "#%s" % (document.get("number") or "-"),
             fonts["h2"], page.pt(22)),
            ("DATE", document.get("date") or "-", fonts["body_bold"],
             page.pt(15)),
            ("STATUS", document.get("status") or "-", fonts["body_bold"],
             page.pt(15)),
            ("CARDS", "%d (%d item%s)" % (document.get("lines") or 0,
                                          document.get("units") or 0,
                                          "" if (document.get("units") or 0) == 1
                                          else "s"), fonts["body_bold"],
             page.pt(15))]
    if document.get("paid"):
        #  Only when money actually arrived: "Not paid yet" would just repeat
        #  the status line a row above it.
        rows.append(("PAID", document["paid"], fonts["body_bold"],
                     page.pt(15)))
    if document.get("quote_number"):
        rows.append(("FROM QUOTE", document["quote_number"],
                     fonts["body_bold"], page.pt(15)))
    y_row = y
    for heading, value_text, value, pitch in rows:
        page.draw.text((x, y_row), heading, font=label, fill=page.colour)
        page.draw.text((x + page.pt(80), y_row), str(value_text), font=value,
                       fill=quote_pdf.INK)
        y_row += pitch
    return max(y_text, y_row) + page.pt(10)


def _table_header(page, y, fonts):
    height = page.pt(22)
    page.draw.rectangle([page.margin, y, page.right, y + height],
                        fill=quote_pdf.tint(page.colour, 0.86))
    label = fonts["label"]
    colour = quote_pdf.shade(page.colour, 0.35)
    columns = _columns(page)
    page.draw.text((_card_column(page), y + page.pt(7)), "CARD", font=label,
                   fill=colour)
    for key, heading in (("quantity", "QTY"), ("price", "EACH"),
                         ("amount", "AMOUNT")):
        width = page.text_width(heading, label)
        page.draw.text((columns[key] - width, y + page.pt(7)), heading,
                       font=label, fill=colour)
    return y + height


def _draw_picture(page, x, y, picture):
    """The card's photograph in its box; ``False`` when there is none."""
    width, height = _picture_box(page)
    return doc_images.draw_picture(
        page, x, y, width, height, picture,
        background=quote_pdf.tint(page.colour, 0.95), border=quote_pdf.RULE,
        note_colour=quote_pdf.SOFT)


def _draw_row(page, y, row, fonts, zebra, images):
    columns = _columns(page)
    height = row["height"]
    if zebra:
        page.draw.rectangle([page.margin, y, page.right, y + height],
                            fill=quote_pdf.tint(page.colour, 0.965))
    picture = _load_picture((images or {}).get(row["image"]))
    drawn = _draw_picture(page, page.margin, y + page.pt(4), picture)
    body = fonts["body"]
    right = fonts["body"]
    x = _card_column(page)
    text_y = y + page.pt(7)
    for line in row["lines"]:
        page.draw.text((x, text_y), line, font=body, fill=quote_pdf.INK)
        text_y += page.pt(13)
    if row["sku"]:
        page.draw.text((x, text_y), row["sku"], font=fonts["small"],
                       fill=quote_pdf.SOFT)
    quantity = str(row["quantity"])
    page.draw.text((columns["quantity"] - page.text_width(quantity, right),
                    y + page.pt(7)), quantity, font=right, fill=quote_pdf.INK)
    for key in ("price", "amount"):
        value = row[key]
        page.draw.text((columns[key] - page.text_width(value, right),
                        y + page.pt(7)), value, font=right, fill=quote_pdf.INK)
    page.line(page.margin, y + height, page.right, quote_pdf.RULE)
    return y + height, drawn


def _total_lines(document, currency):
    """The label/amount pairs the totals column prints, in order."""
    lines = [("Subtotal", quote_model.money(document.get("subtotal"), currency))]
    #  One line per thing that was taken off, so an order holding a coupon and
    #  a fee line for it - or a quote's discount, which arrives as a fee - reads
    #  as the money it is rather than a single soup of a discount.
    off = list(document.get("discount_lines") or [])
    if not off and (document.get("discount") or 0) > 0:
        off = [{"label": document.get("discount_label") or "Discount",
                "amount": document.get("discount")}]
    for line in off:
        amount = _number(line.get("amount")) or 0.0
        if amount <= 0:
            continue
        lines.append((_text(line.get("label")) or "Discount",
                      "\u2212" + quote_model.money(amount, currency)))
    if (document.get("shipping") or 0) > 0:
        lines.append((document.get("shipping_label") or "Shipping",
                      quote_model.money(document["shipping"], currency)))
    if (document.get("tax") or 0) > 0:
        lines.append(("Tax", quote_model.money(document["tax"], currency)))
    if (document.get("other") or 0) != 0:
        lines.append(("Other", quote_model.money(document["other"], currency)))
    return lines


def _notes_text(document):
    blocks = []
    if document.get("customer_note"):
        blocks.append("Customer's note: %s" % document["customer_note"])
    if document.get("notes"):
        blocks.append(document["notes"])
    return "\n".join(blocks)


def _tail_height(page, document, fonts):
    """Room the totals, notes, tracking box and sign-off need under the rows.

    Measured with the same wrapping and row counts the draw calls use, so a
    long tracking list or a long note moves onto its own page instead of
    colliding with the TOTAL bar, the sign-off or the footer.
    """
    height = page.pt(14) + page.pt(3) + page.pt(30)
    height += page.pt(17) * len(_total_lines(
        document, document.get("currency") or ""))
    notes = _notes_text(document)
    if notes:
        height += page.pt(16) + page.pt(12)
        lines = page.wrap(notes, fonts["body"],
                          page.right - page.margin - page.pt(24))
        height += page.pt(13) * len(lines)
    layout = _tracking_layout(page, document, fonts)
    if layout:
        height += page.pt(8) + layout[0] + page.pt(12)
    height += page.pt(72)       # sign-off lines and air above the footer
    return height


def _draw_totals(page, document, fonts, y):
    currency = document.get("currency") or ""
    right = page.right
    box_left = right - int((right - page.margin) * 0.42)
    body = fonts["body"]
    amount_font = fonts["body_bold"]
    lines = _total_lines(document, currency)
    for label, value in lines:
        page.draw.text((box_left, y), label, font=body, fill=quote_pdf.SOFT)
        page.draw.text((right - page.text_width(value, amount_font), y), value,
                       font=amount_font, fill=quote_pdf.INK)
        y += page.pt(17)
    y += page.pt(3)
    height = page.pt(30)
    page.draw.rounded_rectangle([box_left - page.pt(10), y, right + 2,
                                 y + height], radius=page.pt(4),
                                fill=page.colour)
    total = quote_model.money(document.get("total"), currency)
    page.draw.text((box_left, y + page.pt(10)), "TOTAL",
                   font=fonts["label"], fill=page.on_colour)
    page.draw.text((right - page.text_width(total, fonts["h2"]) - page.pt(2),
                    y + page.pt(5)), total, font=fonts["h2"],
                   fill=page.on_colour)
    return y + height


def _draw_notes(page, document, fonts, y):
    text = _notes_text(document)
    if not text:
        return y
    available = quote_pdf.reserve_footer(page) - y
    if available < page.pt(30):
        return y
    body = fonts["body"]
    lines = page.wrap(text, body, page.right - page.margin - page.pt(24))
    height = page.pt(12) + len(lines) * page.pt(13)
    if height > available:
        lines = lines[:max(1, (available - page.pt(12)) // page.pt(13))]
        height = page.pt(12) + len(lines) * page.pt(13)
    page.draw.rounded_rectangle([page.margin, y, page.right, y + height],
                                radius=page.pt(4),
                                fill=quote_pdf.tint(page.colour, 0.93))
    text_y = y + page.pt(7)
    for line in lines:
        page.draw.text((page.margin + page.pt(10), text_y), line, font=body,
                       fill=quote_pdf.INK)
        text_y += page.pt(13)
    return y + height


def _draw_signoff(page, fonts, y):
    """Two lines to write on when the box is closed, not a signature block."""
    bottom = quote_pdf.reserve_footer(page)
    if y + page.pt(46) > bottom:
        return y
    y += page.pt(10)
    left, right = page.margin, page.right
    width = int((right - left) * 0.36)
    label = fonts["label"]
    page.draw.text((left, y), "PACKED BY", font=label, fill=page.colour)
    page.draw.text((left + int((right - left) * 0.52), y), "DATE",
                   font=label, fill=page.colour)
    line_y = y + page.pt(20)
    page.line(left, line_y, left + width, quote_pdf.shade(page.colour, 0.6))
    page.line(left + int((right - left) * 0.52), line_y,
              right - int((right - left) * 0.28),
              quote_pdf.shade(page.colour, 0.6))
    return line_y + page.pt(8)


def build_pages(document, images=None, dpi=quote_pdf.PRINT_DPI, links=None):
    """Every page of the order sheet, as images - the PDF is these in order.

    With ``links`` (a dict) given, it is filled as page index -> list of
    ``(x0, y0, x1, y1, url)`` rectangles in page pixels for the tracking
    links drawn on that page, for ``pdf_writer.write`` to make clickable.
    """
    colour = quote_pdf.parse_colour((document.get("look") or {}).get("color"))
    rows = None
    index = 0
    pages = []
    drawn = [0, 0]
    while True:
        page = quote_pdf.Page(dpi)
        page_links = []
        page.colour = colour
        page.on_colour = quote_pdf.text_on(colour)
        page.logo = quote_pdf.load_logo((document.get("look") or {}).get("logo"))
        fonts = quote_pdf.fonts_for(page)
        if not pages:
            y = quote_pdf.draw_band(page, document.get("look"), "ORDER",
                                    document.get("number"), fonts,
                                    first_page=True)
            y = _party_block(page, document, fonts, y + page.pt(16))
        else:
            y = quote_pdf.draw_band(page, document.get("look"), "ORDER",
                                    document.get("number"), fonts,
                                    first_page=False)
            y += page.pt(12)
        if rows is None:
            rows = _table_rows(page, document, fonts)
        if rows:
            y = _table_header(page, y, fonts)
        #  Same rule as the quote: a page either holds its cards *and* the
        #  totals beneath them, or it is filled edge to edge with cards and
        #  the totals wait for the page that ends the order.
        full = quote_pdf.reserve_footer(page) - page.pt(10)
        tail = _tail_height(page, document, fonts)
        fits_full, cursor = 0, y
        while index + fits_full < len(rows) and \
                cursor + rows[index + fits_full]["height"] <= full:
            cursor += rows[index + fits_full]["height"]
            fits_full += 1
        roomy, cursor = 0, y
        while index + roomy < len(rows) and \
                cursor + rows[index + roomy]["height"] <= full - tail:
            cursor += rows[index + roomy]["height"]
            roomy += 1
        remaining = len(rows) - index
        take = remaining if remaining <= roomy else max(1, fits_full)
        placed = 0
        while placed < take and index < len(rows):
            y, was_drawn = _draw_row(page, y, rows[index], fonts,
                                     zebra=index % 2 == 1, images=images)
            drawn[0 if was_drawn else 1] += 1
            index += 1
            placed += 1
        more = index < len(rows) and placed > 0
        if not more:
            if placed and y + tail > quote_pdf.reserve_footer(page):
                #  Cards filled this page to the bottom: totals, notes,
                #  tracking and sign-off get the next page rather than being
                #  squeezed into the footer's band.
                pages.append(page.image)
                continue
            if not rows:
                page.draw.text((page.margin, y + page.pt(12)),
                               "No cards on this order yet.",
                               font=fonts["body"], fill=quote_pdf.SOFT)
                y += page.pt(30)
            y += page.pt(14)
            y = _draw_totals(page, document, fonts, y)
            y = _draw_notes(page, document, fonts, y + page.pt(16))
            y = _draw_tracking(page, document, fonts, y + page.pt(8),
                               links=page_links)
            _draw_signoff(page, fonts, y + page.pt(6))
        pages.append(page.image)
        if links is not None and page_links:
            links[len(pages) - 1] = page_links
        if index >= len(rows):
            break
    left = "Order #%s - %s - %s" % (document.get("number") or "-",
                                   document.get("date") or "-",
                                   document.get("status") or "")
    if document.get("quote_number"):
        left += " (from quote %s)" % document["quote_number"]
    pages = quote_pdf.draw_footers(pages, left, dpi)
    return pages, {"pictures": drawn[0], "missing": drawn[1]}


def render(document, path, images=None, dpi=quote_pdf.PRINT_DPI):
    """Write the order sheet as a PDF; returns ``{path, pages, pictures}``."""
    links = {}
    pages, counts = build_pages(document, images=images, dpi=dpi, links=links)
    target = Path(str(path))
    try:
        pdf_writer.write(pages, target, links=links, dpi=dpi, title="Order sheet")
    except (OSError, ValueError) as exc:
        raise quote_model.QuoteError(
            "The PDF could not be written to %s (%s)." % (target, exc),
            "Close the file if it is open in a viewer, then print it again.")
    #  A packed order's sheet names the customer and their delivery address,
    #  so it belongs to this Windows account only.
    restrict_file_permissions(target)
    return {"path": target, "pages": len(pages),
            "pictures": counts["pictures"], "missing": counts["missing"]}


def render_with_pictures(document, path, folder, fetch=None, progress=None,
                         dpi=quote_pdf.PRINT_DPI):
    """Fetch the cards' pictures, then draw the sheet - one call for the panel.

    ``folder`` is where the pictures are cached, which is the documents folder
    the sheet itself is written to. A shop that will not give up a picture
    costs that row its photograph and nothing else.
    """
    urls = picture_urls(document)
    images = {}
    if urls:
        images = (fetch or fetch_images)(urls, folder, progress=progress)
    return render(document, path, images=images, dpi=dpi)
