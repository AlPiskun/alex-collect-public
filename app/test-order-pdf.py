#!/usr/bin/env python3
"""The order sheet: the quote's own paper, with a picture of every card.

    python test-order-pdf.py

No network and no Tk. The facts an order holds are checked against what the
sheet prints, the pictures are checked by their colour appearing (or not) on
the page, and the paper itself is compared with the quote's - same band, same
colour, same logo plate - because "the same settings as the quote PDF" is a
claim about pixels, not about intentions.
"""
import json
import os
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

import order_pdf
import pdf_writer
import quote as quote_model
import quote_pdf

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


# ------------------------------------------------------------------ fixtures
def card_picture(colour, size=(300, 420)):
    """A card-shaped block of one colour, so its pixels are unmistakable."""
    image = Image.new("RGB", size, colour)
    draw = ImageDraw.Draw(image)
    draw.rectangle([10, 10, size[0] - 10, size[1] - 10], outline=(255, 255, 255),
                   width=4)
    return image


GREEN = (0, 255, 0)
RED = (255, 0, 0)


def quote_with_cards():
    quote = quote_model.new_quote(number="Q-2026-0001", company="Piskun Cards",
                                  currency="C$", today=date(2026, 10, 30))
    quote["customer"].update({"name": "Dana Whitfield",
                              "email": "dana@example.com",
                              "phone": "(519) 555-0142",
                              "address": "18 Maple Row\nOrangeville, ON L9W 2C3"})
    quote["notes"] = "Prices in Canadian dollars."
    quote["look"]["color"] = "#1F4E79"
    for product_id, name, price in (
            (501, "1989 O-Pee-Chee Batman #1 NM 7", "4.00"),
            (502, "1989 O-Pee-Chee Batman #2 EX-MT 6", "5.50")):
        quote_model.add_item(quote, {
            "id": product_id, "name": name, "price": price,
            "sku": "BAT-%02d" % product_id,
            "images": [{"src": "https://shop.example/card-%d.jpg" % product_id}]})
    quote_model.set_quantity(quote, 1, 2)
    quote["discount"] = {"kind": "amount", "value": 2.0}
    return quote


def order_for(quote, **overrides):
    order = {
        "id": 4321, "number": "4321", "status": "processing",
        "currency": "CAD", "date_created": "2026-10-30T14:00:00",
        "date_paid": "2026-10-30T14:05:00",
        #  An order as the app's own writer builds one: the discount is a
        #  negative fee line ("Discount 10%", or the quote's "Deposit taken"),
        #  and Woo's "discount_total" - which only a coupon fills in - stays
        #  zero. 15.00 of cards less the 2.00 fee is the 13.00 charged.
        "total": "13.00", "discount_total": "0.00", "shipping_total": "0.00",
        "total_tax": "0.00", "prices_include_tax": True,
        "fee_lines": [{"name": "Deposit taken", "total": "-2.00"}],
        "billing": {"first_name": "Dana", "last_name": "Whitfield",
                    "email": "dana@example.com", "phone": "(519) 555-0142",
                    "address_1": "18 Maple Row", "city": "Orangeville",
                    "state": "ON", "postcode": "L9W 2C3", "country": "CA"},
        "shipping": {"first_name": "Dana", "last_name": "Whitfield",
                     "address_1": "18 Maple Row", "city": "Orangeville",
                     "state": "ON", "postcode": "L9W 2C3", "country": "CA"},
        "line_items": [
            {"name": "1989 O-Pee-Chee Batman #1 NM 7", "product_id": 501,
             "quantity": 1, "price": 4.0, "total": "4.00", "sku": "BAT-01",
             "image": {"src": "https://shop.example/card-501.jpg"}},
            {"name": "1989 O-Pee-Chee Batman #2 EX-MT 6", "product_id": 502,
             "quantity": 2, "price": 5.5, "total": "11.00", "sku": "BAT-02",
             "image": {"src": "https://shop.example/card-502.jpg"}}],
        "customer_note": "Please pack well.",
    }
    order.update(overrides)
    return order


# ------------------------------------------------------------------- 1. facts
def test_facts():
    print()
    print("== 1. what the order sheet says ==")
    quote = quote_with_cards()
    order = order_for(quote)
    sheet = order_pdf.document(quote=quote, order=order)
    check("the order's own number is the sheet's number",
          sheet["number"] == "4321", sheet["number"])
    check("and the quote it came from is named on it",
          sheet["quote_number"] == "Q-2026-0001", sheet["quote_number"])
    check("the state reads as words, not the shop's slug",
          sheet["status"] == "Processing - paid", sheet["status"])
    check("a paid order says when it was paid", sheet["paid"] == "2026-10-30",
          sheet["paid"])
    check("the cards come from the order, quantities and all",
          [(item["quantity"], item["total"]) for item in sheet["items"]] ==
          [(1, 4.0), (2, 11.0)], sheet["items"])
    check("a row's price is the order's own, not the quote's",
          [item["price"] for item in sheet["items"]] == [4.0, 5.5],
          sheet["items"])
    check("the delivery address is the shipping one, as lines",
          sheet["customer"]["address"] ==
          "18 Maple Row\nOrangeville, ON L9W 2C3",
          sheet["customer"]["address"])
    check("the customer keeps their name and contacts", sheet["customer"]
          ["name"] == "Dana Whitfield" and sheet["customer"]["email"] ==
          "dana@example.com", sheet["customer"])
    check("the picture travels with the card",
          [bool(item["image"]) for item in sheet["items"]] == [True, True],
          sheet["items"])
    check("the discount is named as the order named it",
          sheet["discount"] == 2.0 and sheet["discount_label"] ==
          "Deposit taken", (sheet["discount"], sheet["discount_label"]))
    check("and the row it used to leave behind is not on the sheet",
          sheet["other"] == 0.0, (sheet["subtotal"], sheet["discount"],
                                  sheet["other"], sheet["total"]))
    check("the discount is a line of its own, named as the order named it",
          sheet["discount_lines"] == [{"label": "Deposit taken",
                                       "amount": 2.0}],
          sheet["discount_lines"])
    check("the sheet's own figures add up to the order's total",
          round(sheet["subtotal"] - sheet["discount"] + sheet["shipping"]
                + sheet["tax"] + sheet["other"], 2) == sheet["total"],
          (sheet["subtotal"], sheet["discount"], sheet["other"],
           sheet["total"]))
    check("the currency signs the way the quote did", sheet["currency"] == "C$",
          sheet["currency"])
    check("the customer's note is carried over, not dropped",
          sheet["customer_note"] == "Please pack well.", sheet["customer_note"])

    #  An order on its own, with no quote to lean on.
    alone = order_pdf.document(order=order, look={"company": "Piskun Cards"})
    check("an order with no quote still prints its cards",
          len(alone["items"]) == 2, alone["items"])
    check("and takes the shop's own currency when nothing says otherwise",
          alone["currency"] == "C$", alone["currency"])
    check("it invents no quote number", alone["quote_number"] == "",
          alone["quote_number"])

    #  A quote with no order: what the no-keys path prints.
    draft = quote_model.new_quote(number="Q-2026-0009", currency="C$",
                                  today=date(2026, 10, 30))
    quote_model.add_item(draft, {"id": 7, "name": "A typed card",
                                 "price": "3.00"})
    solo = order_pdf.document(quote=draft, look={"color": "#C62828"})
    check("a quote that never became an order prints as a quote-shaped sheet",
          solo["number"] == "" or solo["number"] == "Q-2026-0009",
          solo["number"])
    check("with the quote's own total", solo["total"] == 3.0, solo["total"])
    check("and the look that was handed to it",
          solo["look"]["color"] == "#C62828", solo["look"])
    #  A quote printed as an order sheet with no website order to read from:
    #  its address used to be flattened by the single-line tidying, and the
    #  sheet went out reading "18 Maple Row Orangeville, ON L9W 2C3".
    saved = quote_model.new_quote(number="Q-2026-0010", currency="C$",
                                  today=date(2026, 10, 30))
    saved["customer"].update({"name": "Dana Whitfield",
                              "address": "18 Maple Row\nOrangeville, ON "
                                         "L9W 2C3"})
    quote_model.add_item(saved, {"id": 8, "name": "A typed card",
                                 "price": "3.00"})
    from_saved = order_pdf.document(quote=saved)
    check("a quote with no order keeps its address as the lines typed",
          from_saved["customer"]["address"] ==
          "18 Maple Row\nOrangeville, ON L9W 2C3", from_saved["customer"])
    #  A quote's shipping is the quote's own figure - there is no order to
    #  read a ``shipping_total`` from - so it has to come across with it, or
    #  the sheet totals the quote while printing no line that explains it.
    saved["shipping"] = 12.5
    shipped = order_pdf.document(quote=saved)
    check("a quote's shipping is carried onto the sheet it prints",
          shipped["shipping"] == 12.5, shipped.get("shipping"))
    check("and the sheet's own total still adds up",
          round(shipped["subtotal"] - shipped["discount"] + shipped["shipping"]
                + shipped["tax"] + shipped["other"], 2) == shipped["total"],
          (shipped["subtotal"], shipped["discount"], shipped["shipping"],
           shipped["total"]))
    saved_page = order_pdf.build_pages(from_saved, dpi=100)[0][0]
    saved_spans = _ink_spans(saved_page, quote_pdf.Page(100).margin,
                             quote_pdf.Page(100).right - 200, 0,
                             quote_pdf.Page(100).height)
    check("and those lines are drawn one above the other, not run together",
          len(saved_spans) >= 4, saved_spans)
    lined = order_pdf.document(quote=quote, order=order,
                               look={"contact": "18 Maple Row\npiskuncards.ca"})
    check("a two-line contact block is not run onto one line",
          lined["look"]["contact"] == "18 Maple Row\npiskuncards.ca",
          lined["look"]["contact"])

    #  Totals the order states but the rows do not add up to: named, not hidden.
    #  15.00 of cards less a 2.00 discount plus 1.50 of tax is 14.50.
    taxed = order_pdf.document(order=order_for(
        quote, total="14.50", total_tax="1.50", prices_include_tax=False))
    check("a tax line is printed when the shop charges tax apart",
          taxed["tax"] == 1.5 and taxed["other"] == 0.0
          and round(taxed["subtotal"] - taxed["discount"] + taxed["shipping"]
                    + taxed["tax"], 2) == taxed["total"],
          (taxed["subtotal"], taxed["tax"], taxed["total"]))
    included = order_pdf.document(order=order_for(
        quote, total="13.00", total_tax="1.50", prices_include_tax=True))
    check("and no tax line when the prices already hold it",
          included["tax"] == 0.0, (included["tax"], included["other"]))
    check("so the column adds up to the total the customer was charged",
          included["other"] == 0.0
          and round(included["subtotal"] - included["discount"]
                    + included["shipping"] + included["tax"], 2) ==
          included["total"], (included["subtotal"], included["total"]))
    #  A charge this sheet has no line for is named, never swallowed.
    odd = order_pdf.document(order=order_for(quote, total="16.00"))
    check("a charge nothing explains is named rather than hidden",
          odd["other"] == 3.0, odd["other"])

    #  ---- a coupon, as WooCommerce itself states one
    #  Woo states a line twice: "subtotal" before the coupon and "total" after
    #  it. Reading "total" as the row made the coupon print twice - once on the
    #  Discount line and once as an "Other" charge equal to it, which is the
    #  sheet this was written for.
    couponed = order_pdf.document(order={
        "number": "5001", "status": "processing", "currency": "CAD",
        "total": "48.50", "discount_total": "4.00", "shipping_total": "0.00",
        "total_tax": "0.00", "prices_include_tax": True,
        "fee_lines": [],
        "line_items": [
            {"name": "1989 O-Pee-Chee Batman #1 NM 7", "quantity": 1,
             "price": 40.0, "subtotal": "40.00", "total": "36.00"},
            {"name": "1989 O-Pee-Chee Batman #2 EX-MT 6", "quantity": 1,
             "price": 12.5, "subtotal": "12.50", "total": "12.50"}]})
    check("a coupon order's rows are printed at their price, before the "
          "coupon",
          [item["total"] for item in couponed["items"]] == [40.0, 12.5],
          couponed["items"])
    check("so the coupon is taken off once, on its own line",
          couponed["discount"] == 4.0 and
          couponed["discount_lines"] == [{"label": "Discount",
                                          "amount": 4.0}],
          (couponed["discount"], couponed["discount_lines"]))
    check("and no Other row is left to hold it a second time",
          couponed["other"] == 0.0,
          (couponed["subtotal"], couponed["discount"], couponed["other"],
           couponed["total"]))
    check("the column still adds up to what the customer was charged",
          round(couponed["subtotal"] - couponed["discount"]
                + couponed["shipping"] + couponed["tax"]
                + couponed["other"], 2) == couponed["total"],
          (couponed["subtotal"], couponed["discount"], couponed["other"],
           couponed["total"]))

    #  The same money recorded twice - a coupon and a fee line for it, as a
    #  plugin that writes its own discount can do - is named once, not twice
    #  and not as an "Other" charge.
    twice = order_pdf.document(order={
        "number": "5002", "currency": "CAD", "total": "48.50",
        "discount_total": "4.00", "shipping_total": "0.00",
        "prices_include_tax": True,
        "fee_lines": [{"name": "Discount 10%", "total": "-4.00"}],
        "line_items": [{"name": "A card", "quantity": 1, "price": 40.0,
                        "total": "40.00"},
                       {"name": "Another card", "quantity": 1, "price": 12.5,
                        "total": "12.50"}]})
    check("the same discount recorded twice is named once",
          twice["discount"] == 4.0 and len(twice["discount_lines"]) == 1,
          (twice["discount"], twice["discount_lines"]))
    check("and it is not left on the sheet as an Other charge either",
          twice["other"] == 0.0, twice["other"])

    #  Two genuinely different sums taken off stay two lines: a coupon and a
    #  deposit are not the same money.
    both = order_pdf.document(order={
        "number": "5003", "currency": "CAD", "total": "46.50",
        "discount_total": "4.00", "shipping_total": "0.00",
        "prices_include_tax": True,
        "fee_lines": [{"name": "Deposit taken", "total": "-2.00"}],
        "line_items": [{"name": "A card", "quantity": 1, "price": 40.0,
                        "total": "40.00"},
                       {"name": "Another card", "quantity": 1, "price": 12.5,
                        "total": "12.50"}]})
    check("a coupon and a deposit are two lines, not one",
          both["discount"] == 6.0 and
          [line["label"] for line in both["discount_lines"]] ==
          ["Discount", "Deposit taken"],
          (both["discount"], both["discount_lines"]))
    check("and both are off the total, with nothing left over",
          both["other"] == 0.0, both["other"])

    #  ---- what the totals block actually writes on the page
    def totals_rows(document):
        """The words the totals block draws, top to bottom."""
        drawn = []

        class Draw:
            def text(self, xy, text, font=None, fill=None):
                drawn.append(str(text))

            def rounded_rectangle(self, *args, **kwargs):
                pass

        class Scribe:
            margin, right = 40, 560
            colour, on_colour = (0, 0, 0), (255, 255, 255)
            draw = Draw()

            def pt(self, value):
                return int(value)

            def text_width(self, text, font=None):
                return len(str(text)) * 5

        fonts = {key: None for key in ("body", "body_bold", "label", "h2")}
        order_pdf._draw_totals(Scribe(), document, fonts, 0)
        return drawn

    printed = totals_rows(couponed)
    check("the printed block has the coupon and no Other row",
          "Discount" in printed and "Other" not in printed, printed)
    check("and the coupon is written as money off",
          "\u2212C$4.00" in printed, printed)
    printed_fee = totals_rows(sheet)
    check("the block prints the order's own name for its discount",
          printed_fee[:4] == ["Subtotal", "C$15.00", "Deposit taken",
                              "\u2212C$2.00"], printed_fee)
    check("and no Other row on it either", "Other" not in printed_fee,
          printed_fee)
    check("the charge the sheet cannot name is still printed",
          "Other" in totals_rows(odd), totals_rows(odd))
    check("and only when there is one",
          "Other" not in totals_rows(order_pdf.document(
              order=order_for(quote, total="13.00"))), "")

    unknown = order_pdf.document(order=order_for(quote, status="wc-custom"))
    check("a state this file has not met is printed rather than hidden",
          unknown["status"] == "Wc custom", unknown["status"])


# ---------------------------------------------------------------- 2. pictures
def test_pictures():
    print()
    print("== 2. the pictures on the sheet ==")
    folder = Path(tempfile.mkdtemp())
    served = {"https://shop.example/a.jpg": GREEN and
              _bytes(card_picture(GREEN)),
              "https://shop.example/b.jpg": _bytes(card_picture(RED))}
    asked = []

    def opener(url, timeout):
        asked.append(url)
        if url not in served:
            raise OSError("404")
        return served[url]

    urls = ["https://shop.example/a.jpg", "https://shop.example/b.jpg"]
    found = order_pdf.fetch_images(urls, folder, opener=opener)
    check("every picture that answered is kept", len(found) == 2, found)
    check("and kept in the documents folder", all(
        Path(path).parent == folder / order_pdf.CACHE_DIRNAME
        for path in found.values()), found)
    check("the file on disk is a real picture",
          Image.open(found[urls[0]]).size == (300, 420))

    again = order_pdf.fetch_images(urls, folder, opener=opener)
    check("a second print reads the kept copy instead of the shop",
          len(asked) == 2 and len(again) == 2, asked)

    nothing = order_pdf.fetch_images(["https://shop.example/gone.jpg"], folder,
                                     opener=opener)
    check("a picture the shop will not give costs that card its photo, "
          "nothing more", nothing == {}, nothing)

    progress = []
    order_pdf.fetch_images(["https://shop.example/gone.jpg"], folder,
                           opener=opener,
                           progress=lambda done, total: progress.append(
                               (done, total)))
    check("and it says how far along it is while it tries",
          progress == [(1, 1)], progress)


def _bytes(image):
    import io
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


# ------------------------------------------------------------------- 3. paper
def test_paper():
    print()
    print("== 3. the same paper as the quote ==")
    quote = quote_with_cards()
    order = order_for(quote)
    sheet = order_pdf.document(quote=quote, order=order)
    dpi = 100
    quote_page = quote_pdf.build_pages(quote, dpi=dpi)[0]
    pages, counts = order_pdf.build_pages(sheet, dpi=dpi)
    page = pages[0]
    check("a page is A4, exactly as the quote's is",
          page.size == quote_page.size == (827, 1169), page.size)
    band = int(round(0.05 * quote_pdf.PAGE_INCHES[1] * dpi))
    margin = int(round(quote_pdf.MARGIN * dpi))
    check("the band is the quote's own colour, not a second palette",
          page.getpixel((margin - 2, band)) ==
          quote_page.getpixel((margin - 2, band)) == (31, 78, 121),
          (page.getpixel((margin - 2, band)),
           quote_page.getpixel((margin - 2, band))))
    check("the sheet says ORDER where the quote says QUOTE",
          page.tobytes() != quote_page.tobytes())

    #  A logo, drawn on the same white plate the quote uses.
    logo = card_picture((10, 10, 10), size=(240, 120))
    logo_path = Path(tempfile.mkdtemp()) / "logo.png"
    logo.save(logo_path)
    sheet["look"]["logo"] = str(logo_path)
    quote["look"]["logo"] = str(logo_path)
    with_logo = order_pdf.build_pages(sheet, dpi=dpi)[0][0]
    quote_logo = quote_pdf.build_pages(quote, dpi=dpi)[0]
    box = [margin, int(0.02 * quote_pdf.PAGE_INCHES[1] * dpi)]
    strip = [with_logo.getpixel((x, box[1] + 8)) for x in range(box[0], 300)]
    quote_strip = [quote_logo.getpixel((x, box[1] + 8)) for x in range(box[0], 300)]
    check("a dark logo still gets its white plate on the order too",
          quote_pdf.WHITE in strip and quote_pdf.WHITE in quote_strip, strip[:6])
    check("and the plate is in the same place as the quote's",
          strip.index(quote_pdf.WHITE) == quote_strip.index(quote_pdf.WHITE),
          (strip.index(quote_pdf.WHITE), quote_strip.index(quote_pdf.WHITE)))

    #  The pictures are on the page: their exact colour is nowhere else.
    images = {"https://shop.example/card-501.jpg": card_picture(GREEN),
              "https://shop.example/card-502.jpg": card_picture(RED)}
    with_pictures, counts = order_pdf.build_pages(sheet, images=images, dpi=dpi)
    drawn = with_pictures[0].getcolors(maxcolors=1 << 24) or []
    colours = {colour for count, colour in drawn if count > 50}
    check("each card's picture is drawn on its row",
          GREEN in colours and RED in colours, sorted(colours)[:6])
    check("and the count says how many were found", counts == {"pictures": 2,
                                                              "missing": 0},
          counts)
    without, counts = order_pdf.build_pages(sheet, dpi=dpi)
    colours = {colour for count, colour in
               (without[0].getcolors(maxcolors=1 << 24) or []) if count > 50}
    check("a card with no picture gets a box that says so, not a blank",
          GREEN not in colours and RED not in colours and counts["missing"] == 2,
          counts)


# ------------------------------------------------- 3b. the letterhead and the #
def _ink_spans(image, x0, x1, y0, y1, background=(255, 255, 255), gap=2):
    """The rows of ``image`` that carry ink, as (first_row, last_row) pairs."""
    spans = []
    run = None
    for y in range(y0, y1):
        ink = any(image.getpixel((x, y)) != background for x in range(x0, x1))
        if ink:
            run = y if run is None else run
        elif run is not None:
            spans.append((run, y - 1))
            run = None
    if run is not None:
        spans.append((run, y1 - 1))
    #  A descender or a dotted i can break one line into two runs a row apart.
    merged = []
    for span in spans:
        if merged and span[0] - merged[-1][1] <= gap:
            merged[-1] = (merged[-1][0], span[1])
        else:
            merged.append(span)
    return merged


LETTERHEAD = ("18 Maple Row\nOrangeville, ON L9W 2C3\n(519) 555-0142\n"
              "https://www.piskuncards.ca/shop")


def test_letterhead_and_number():
    print()
    print("== 3b. the address, the URL and the order number can be read ==")
    quote = quote_with_cards()
    sheet = order_pdf.document(quote=quote, order=order_for(quote))
    sheet["look"]["contact"] = LETTERHEAD
    dpi = 100
    page = order_pdf.build_pages(sheet, dpi=dpi)[0][0]

    #  The shop's own four lines used to be cut to the band's two, and the
    #  website wrapped onto the third and was thrown away: the sheet went out
    #  with no address for the shop's web page on it.
    layout = quote_pdf.contact_layout(page_for := quote_pdf.Page(dpi),
                                      LETTERHEAD,
                                      quote_pdf.fonts_for(page_for),
                                      page_for.margin, page_for.pt(18),
                                      "ORDER")
    check("all four lines of the letterhead are drawn, not two",
          len(layout["lines"]) == 4, layout["lines"])
    check("the website is the last of them, whole",
          layout["lines"][-1] == "https://www.piskuncards.ca/shop",
          layout["lines"])
    band_bottom = quote_pdf.band_bottom(page, dpi)
    check("the band grew to hold them",
          band_bottom >= layout["top"] + layout["lines"].__len__()
          * layout["line_height"],
          (band_bottom, layout["top"] + len(layout["lines"])
           * layout["line_height"]))
    #  And the ink is really on the paper: the letterhead's column holds the
    #  shop's name and then one run of ink for each line typed under it, the
    #  last of which is still inside the colour.
    band_colour = (31, 78, 121)
    spans = _ink_spans(page, page_for.margin, page_for.right - 200,
                       page_for.pt(6), band_bottom, background=band_colour)
    check("the letterhead's column really holds five lines of ink",
          len(spans) == 5, spans)
    last_row = spans[-1][1] if spans else 0
    check("the last of them - the website - is on the colour, not under it",
          spans and spans[-1][1] <= band_bottom - 2, (spans[-1:], band_bottom))
    check("and no line of it hangs on the white page below the colour",
          {page.getpixel((x, band_bottom + 3))
           for x in range(30, 700)} == {quote_pdf.WHITE}, band_bottom)

    #  Read, not assumed: the two quiet colours clear a printed page's bar on
    #  every band colour, and the grey this sheet used to print was 2.5:1.
    check("the old letterhead grey was too faint to read (under 3:1)",
          quote_pdf.contrast(quote_pdf.tint(band_colour, 0.35), band_colour)
          < 3.0, "")
    check("the letterhead on the order now clears 4.5:1",
          quote_pdf.contrast(quote_pdf.quiet_on(band_colour, 5.5),
                             band_colour) >= 4.5, "")
    check("and so does the order number in the band",
          quote_pdf.contrast(quote_pdf.quiet_on(band_colour, 7.0),
                             band_colour) >= 4.5, "")

    #  The number is the one fact a packer matches the parcel to, so it is
    #  drawn larger than the letterhead's lines and larger than it used to be.
    fonts = quote_pdf.fonts_for(page_for)
    check("the band's number is set larger than a footnote",
          fonts["number"].size > fonts["small_bold"].size
          and fonts["number"].size >= 1.4 * fonts["small_bold"].size,
          (fonts["number"].size, fonts["small_bold"].size))
    check("and the letterhead is larger than it was as a footnote too",
          fonts["contact"].size > page_for.pt(8.4) - 1,
          (fonts["contact"].size, page_for.pt(8.4)))

    #  The number in the facts block, under the band: its ink is taller than
    #  the date's on the line below, and taller than the status's.
    plain = order_pdf.document(quote=quote, order=order_for(quote))
    plain["look"]["contact"] = LETTERHEAD
    facts = order_pdf.build_pages(plain, dpi=dpi)[0][0]
    value_x = page_for.margin + int((page_for.right - page_for.margin) * 0.64) \
        + page_for.pt(80)
    spans = _ink_spans(facts, value_x, min(facts.width, value_x + page_for.pt(150)),
                       quote_pdf.band_bottom(facts, dpi) + 8,
                       quote_pdf.band_bottom(facts, dpi) + page_for.pt(140))
    heights = [last - first + 1 for first, last in spans]
    #  The number against the date under it: both are figures with no
    #  descender, so the ink says how big the type is without a guess.
    check("the ORDER number in the facts block is set larger than the date",
          len(heights) >= 2 and heights[0] > heights[1], (heights, spans))


# ------------------------------------------------------------------ 4. pages
def test_pages():
    print()
    print("== 4. a long order, and the file itself ==")
    quote = quote_with_cards()
    order = order_for(quote)
    many = [{"name": "1989 O-Pee-Chee Batman #%d NM 7" % number,
             "product_id": 1000 + number, "quantity": 1, "price": 4.0,
             "total": "4.00", "sku": "BAT-%03d" % number,
             "image": ""} for number in range(1, 31)]
    long_sheet = order_pdf.document(order=dict(order, line_items=many,
                                               total="120.00"))
    pages, _counts = order_pdf.build_pages(long_sheet, dpi=100)
    check("thirty cards overrun one page", len(pages) > 1, len(pages))
    check("every page is A4", all(page.size == (827, 1169) for page in pages),
          [page.size for page in pages])

    root = Path(tempfile.mkdtemp())
    info = order_pdf.render(long_sheet, root / "order.pdf", dpi=100)
    check("the PDF is written where it was asked for",
          info["path"].is_file() and info["path"].stat().st_size > 5000, info)
    check("with every page of the sheet in it", info["pages"] == len(pages),
          info)
    raw = (root / "order.pdf").read_bytes()
    check("and the file really is a PDF",
          raw.startswith(b"%PDF-1.") and raw.rstrip().endswith(b"%%EOF"),
          raw[:8] + b" ... " + raw.rstrip()[-6:])
    check("with one page object per sheet page",
          raw.count(b"/Type /Page\n") + raw.count(b"/Type /Page ") ==
          info["pages"], raw.count(b"/Type /Page"))

    empty = order_pdf.document(order={"number": "1", "line_items": []})
    pages, _counts = order_pdf.build_pages(empty, dpi=100)
    check("an order with no cards still prints one page rather than nothing",
          len(pages) == 1, len(pages))


# ------------------------------------------------- 4b. tracking link data
def _wc_tracking(items):
    return [{"key": "_wc_shipment_tracking_items", "value": items}]


def test_tracking():
    print()
    print("== 4b. tracking links on the order ==")
    quote = quote_with_cards()

    plain = order_pdf.document(quote=quote, order=order_for(quote))
    check("an order with no tracking number has no tracking link to print",
          plain["tracking_items"] == [] and plain["tracking_url"] == ""
          and plain["tracking_number"] == "", plain["tracking_items"])
    q_sheet = order_pdf.document(quote=quote)
    check("and a quote printed on its own has none either",
          q_sheet["tracking_items"] == [] and q_sheet["tracking_url"] == "",
          q_sheet["tracking_items"])
    noise = order_for(quote, meta_data=[
        {"key": "shipping_label_url", "value": "https://shop.example/label-1.pdf"},
        {"key": "_order_notes", "value": "Tracking to follow when shipped"},
        {"key": "_wc_shipment_tracking_items", "value": [
            {"tracking_number": "", "tracking_provider": "canada-post"},
            {"tracking_number": "Pending", "tracking_provider": "ups"},
            {"tracking_number": None, "tracking_provider": "ups"},
        ]}])
    check("label PDFs, shipping notes and blank tracking numbers are not links",
          order_pdf.trackings_from_order(noise) == [],
          order_pdf.trackings_from_order(noise))

    cp_num = "1234 5678 9012 3456"
    cp_order = order_for(quote, meta_data=_wc_tracking([
        {"tracking_number": cp_num, "tracking_provider": "canada-post",
         "custom_tracking_provider": "", "custom_tracking_link": "",
         "date_shipped": 1760000000}]))
    cp_sheet = order_pdf.document(quote=quote, order=cp_order)
    cp_items = cp_sheet["tracking_items"]
    cp_url = ("https://www.canadapost-postescanada.ca/track-reperage/en"
              "#/search?searchFor=1234567890123456")
    check("a Canada Post tracking number makes a Canada Post tracking link",
          len(cp_items) == 1 and cp_items[0]["url"] == cp_url
          and cp_items[0]["number"] == cp_num, cp_items)
    check("its words name the carrier and the tracking number",
          cp_items[0]["label"] == "Track Canada Post shipment #" + cp_num,
          cp_items)
    check("and the document carries it where the sheet reads it",
          cp_sheet["tracking_url"] == cp_url
          and cp_sheet["tracking_number"] == cp_num, cp_sheet["tracking_url"])

    stale = order_pdf.trackings_from_order(order_for(quote, meta_data=_wc_tracking([
        {"tracking_number": "1234567890123456", "tracking_provider": "canada-post",
         "custom_tracking_link": "https://www.canadapost.ca/cpotools/apps/track?pin=1234567890123456"}])))
    check("a predefined carrier uses its current official tracking page even if "
          "an old link template was left in meta",
          len(stale) == 1 and stale[0]["url"] == cp_url, stale)

    ups_url = "https://www.ups.com/track?tracknum=1Z999AA10123456784"
    for label, meta_key, value in (
            ("an AST tracking slug", "_wc_shipment_tracking_items",
             [{"tracking_number": "1Z999AA10123456784",
               "tracking_provider": "ups"}]),
            ("Order Shipment Tracking's carrier_id", "_ost_tracking_items",
             [{"tracking_number": "1Z999AA10123456784", "carrier_id": "ups",
               "tracking_link": ""}]),
            ("a plain tracking_number meta field", "tracking_number",
             "1Z999AA10123456784")):
        found = order_pdf.trackings_from_order(
            order_for(quote, meta_data=[{"key": meta_key, "value": value}]))
        check("UPS is recognised from %s and links to UPS" % label,
              len(found) == 1 and found[0]["url"] == ups_url
              and "UPS" in found[0]["label"] and found[0]["url"].startswith("https://"),
              found)

    custom = order_for(quote, meta_data=_wc_tracking([
        {"tracking_number": "AB 1234/56", "tracking_provider": "custom",
         "custom_tracking_provider": "Maple Courier",
         "custom_tracking_link": "https://courier.example/track/%1$s"},
        {"tracking_number": "99887766", "tracking_provider": "custom",
         "custom_tracking_provider": "Zed Post",
         "custom_tracking_link":
             "https://zed.example/t?pin=%number%&pc=%postal_code%&c=%country_code%"},
    ]))
    found = order_pdf.trackings_from_order(custom)
    check("a custom carrier's own tracking link is used for its tracking number",
          len(found) == 2
          and found[0]["url"] == "https://courier.example/track/AB1234%2F56"
          and found[0]["label"] == "Track Maple Courier shipment #AB 1234/56",
          found)
    check("AST's %number%, %postal_code% and %country_code% are filled in",
          len(found) == 2
          and found[1]["url"] == ("https://zed.example/t?pin=99887766"
                                  "&pc=L9W2C3&c=CA"), found)

    ost = order_for(quote, meta_data=[{
        "key": "_ost_tracking_items",
        "value": [{"tracking_number": "RR123456789CA", "carrier_name": "Purolator",
                   "carrier_id": "purolator",
                   "tracking_link": "https://p.example/go/%s"}]}])
    found = order_pdf.trackings_from_order(ost)
    check("Order Shipment Tracking's %s link template is expanded",
          len(found) == 1 and found[0]["url"] == "https://p.example/go/RR123456789CA"
          and "Purolator" in found[0]["label"], found)

    missing_pc = order_for(quote, meta_data=_wc_tracking([
        {"tracking_number": "CC12345678", "custom_tracking_provider": "Local",
         "custom_tracking_link": "https://local.example/t?id=%1$s&zip=%2$s"}]),
        shipping={}, billing={})
    found = order_pdf.trackings_from_order(missing_pc)
    check("a link template missing the postcode it needs falls back to a clean "
          "tracking page for the number, never a half-filled URL",
          found[0]["url"] == "https://parcelsapp.com/en/tracking/CC12345678"
          and "%" not in found[0]["url"], found)

    js_meta = _wc_tracking([
        {"tracking_number": "77332211", "custom_tracking_provider": "Custom",
         "custom_tracking_link": "javascript:alert(1)"}])
    found = order_pdf.trackings_from_order(order_for(quote, meta_data=js_meta))
    check("a non-HTTP(S) link on an order is never put on the PDF as a link",
          len(found) == 1 and found[0]["url"].startswith("https://")
          and "javascript" not in found[0]["url"].lower(), found)

    unknown = order_pdf.trackings_from_order(order_for(quote, meta_data=[
        {"key": "tracking_number", "value": "XY987654321Z"}]))
    check("a tracking number from a shop key with no carrier still gets a "
          "working tracking link and says what it tracks",
          len(unknown) == 1
          and unknown[0]["url"] == "https://parcelsapp.com/en/tracking/XY987654321Z"
          and "XY987654321Z" in unknown[0]["label"], unknown)

    top_level = order_pdf.trackings_from_order(order_for(
        quote, tracking_number="TT11223344"))      # a top-level order field
    check("a tracking number stored on the order's own fields is read too",
          len(top_level) == 1 and "TT11223344" in top_level[0]["url"], top_level)

    #  Some meta rows are saved as JSON or PHP-serialized strings by plugins.
    #  Woo REST returns arrays decoded, or occasionally double-encoded JSON.
    for label, val in (
            ("JSON text", json.dumps([{"tracking_number": "99887766554",
                                       "tracking_provider": "ups"}])),):
        found = order_pdf.trackings_from_order(order_for(quote, meta_data=[
            {"key": "_wc_shipment_tracking_items", "value": val}]))
        check("tracking items saved as %s are read cleanly" % label,
              len(found) == 1 and found[0]["url"] == (
                  "https://www.ups.com/track?tracknum=99887766554"), found)

    #  The same parcel often appears in two plugins' meta: print it once.
    dup_order = order_for(quote, meta_data=(
        _wc_tracking([{"tracking_number": "1234567890123456",
                       "tracking_provider": "canada-post"}])
        + [{"key": "_tracking_number", "value": "1234567890123456"},
           {"key": "tracking_number", "value": "999888777"},
           {"key": "tracking_number", "value": "999888777"}]))
    found = order_pdf.trackings_from_order(dup_order)
    check("the same tracking number saved by two plugins is listed once, "
          "alongside the other distinct numbers",
          [item["number"] for item in found]
          == ["1234567890123456", "999888777"], found)

    #  Also meta on a shipping line rather than on the order itself.
    line_order = order_for(quote, shipping_lines=[
        {"method_title": "Canada Post Expedited Parcel",
         "method_id": "canada_post", "total": "12.00", "meta_data": [
             {"key": "tracking_number", "value": "9999888877776666"}]}])
    found = order_pdf.trackings_from_order(line_order)
    check("a tracking number on a shipping line uses that line's carrier name",
          len(found) == 1 and found[0]["carrier"] == "Canada Post"
          and "9999888877776666" in found[0]["url"], found)


# ---------------------------------------------- 4c. tracking links in the PDF
def _colour_pixels(page, colour):
    draw = page.load()
    width, height = page.size
    return {(x, y) for y in range(height) for x in range(width)
            if draw[x, y] == colour}


def _tail_geometry():
    """Wrap totals/notes/signoff so real drawing happens and its y's are kept."""
    real_totals, real_notes = order_pdf._draw_totals, order_pdf._draw_notes
    real_signoff = order_pdf._draw_signoff
    geo = {"totals": {}, "notes": {}, "signoff": {}}

    def totals(page, document, fonts, y):
        end = real_totals(page, document, fonts, y)
        geo["totals"][id(page.image)] = (y, end)
        return end

    def notes(page, document, fonts, y):
        end = real_notes(page, document, fonts, y)
        geo["notes"][id(page.image)] = (y, end)
        return end

    def signoff(page, fonts, y):
        geo["signoff"][id(page.image)] = y
        return real_signoff(page, fonts, y)

    return geo, (patch.object(order_pdf, "_draw_totals", totals),
                 patch.object(order_pdf, "_draw_notes", notes),
                 patch.object(order_pdf, "_draw_signoff", signoff))


def test_tracking_pdf():
    print()
    print("== 4c. tracking links in the printed PDF ==")
    import pdf_writer

    quote = quote_with_cards()
    order = order_for(quote, meta_data=_wc_tracking([
        {"tracking_number": "1234 5678 9012 3456",
         "tracking_provider": "canada-post"},
        {"tracking_number": "1Z999AA10123456784", "tracking_provider": "ups"},
    ]))
    sheet = order_pdf.document(quote=quote, order=order)
    want_urls = [item["url"] for item in sheet["tracking_items"]]
    dpi = 100
    page_for = quote_pdf.Page(dpi)
    footer_top = quote_pdf.reserve_footer(page_for)

    links = {}
    geo, patches = _tail_geometry()
    with patches[0], patches[1], patches[2]:
        pages, _counts = order_pdf.build_pages(sheet, dpi=dpi, links=links)
    rects = links.get(len(pages) - 1, [])
    last_id = id(pages[-1])
    check("link rectangles are recorded on the page that shows tracking",
          sorted(links) == [len(pages) - 1] and len(rects) == len(want_urls)
          and [r[4] for r in rects] == want_urls, links)
    check("each rectangle sits inside the page and above the footer",
          all(0 < r[2] - r[0] and r[0] >= page_for.margin - page_for.pt(2)
              and r[2] <= page_for.right and r[3] < footer_top for r in rects),
          rects)
    check("the two tracking links have separate rectangles that do not overlap",
          all(rects[a][3] < rects[b][1] for a in range(len(rects))
              for b in range(a + 1, len(rects))), rects)

    #  Geometry recorded from the real draw calls: totals, then notes, then
    #  tracking, then PACKED BY / DATE above the footer strip.
    totals_span = geo["totals"].get(last_id)
    notes_span = geo["notes"].get(last_id)
    signoff_y = geo["signoff"].get(last_id)
    check("tracking is drawn below the totals and notes, above sign-off and footer",
          bool(rects) and totals_span is not None and notes_span is not None
          and signoff_y is not None
          and totals_span[1] <= min(r[1] for r in rects)
          and notes_span[1] <= min(r[1] for r in rects)
          and max(r[3] for r in rects) < signoff_y
          and signoff_y + page_for.pt(46) <= footer_top,
          (totals_span, notes_span, signoff_y, rects, footer_top))

    #  Link-blue ink is only drawn inside a link's rectangle - and every link
    #  rectangle has link-blue text inside it, not an empty box.
    ink_by_page = [_colour_pixels(p, order_pdf.TRACKING_LINK_COLOUR) for p in pages]
    ink_last = ink_by_page[-1]
    check("every tracking link's words are drawn in link blue inside its box",
          len(rects) == len(want_urls) and bool(ink_last)
          and all(any(r[0] <= x <= r[2] and r[1] <= y <= r[3]
                      for (x, y) in ink_last) for r in rects),
          [len(ink) for ink in ink_by_page])
    check("no link-blue text is drawn on any page without a link over it",
          all(not ink for ink in ink_by_page[:-1]) and all(
              any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in rects)
              for (x, y) in ink_last), [len(ink) for ink in ink_by_page])

    root = Path(tempfile.mkdtemp())
    info = order_pdf.render(sheet, root / "tracked.pdf", dpi=dpi)
    check("the saved PDF really has clickable link annotations to those URLs",
          pdf_writer.read_links(info["path"]) == want_urls,
          pdf_writer.read_links(info["path"]))

    #  The panel's own writer path (fetch pictures, then render) writes them too.
    via_panel = order_pdf.render_with_pictures(
        sheet, root / "panel-order.pdf", root,
        fetch=lambda urls, folder, progress=None: {}, dpi=dpi)
    check("render_with_pictures - what Print an order calls - writes them too",
          pdf_writer.read_links(via_panel["path"]) == want_urls,
          pdf_writer.read_links(via_panel["path"]))

    #  Without a tracking number: no link rectangles, no blue ink, no annotations.
    method = "Oversized Letter Mail"
    bare = order_pdf.document(quote=quote, order=order_for(
        quote, total="16.50", shipping_total="3.50",
        shipping_lines=[{"method_title": method, "total": "3.50"}]))
    check("the untracked sheet keeps the custom shipping method and charge",
          method in bare["shipping_label"] and bare["shipping"] == 3.5,
          (bare["shipping_label"], bare["shipping"]))
    bare_links = {}
    bare_pages, _counts = order_pdf.build_pages(bare, dpi=dpi, links=bare_links)
    bare_info = order_pdf.render(bare, root / "untracked.pdf", dpi=dpi)
    check("an order with no tracking number gets no link box or PDF link at all",
          bare_links == {} and pdf_writer.read_links(bare_info["path"]) == []
          and not any(_colour_pixels(p, order_pdf.TRACKING_LINK_COLOUR)
                      for p in bare_pages),
          (bare_links, pdf_writer.read_links(bare_info["path"])))
    q_only = order_pdf.document(quote=quote)
    q_links = {}
    order_pdf.build_pages(q_only, dpi=dpi, links=q_links)
    q_info = order_pdf.render(q_only, root / "quote-sheet.pdf", dpi=dpi)
    check("nor does a quote printed without an order",
          q_links == {} and pdf_writer.read_links(q_info["path"]) == [])

    #  A long order still paginates, and tracking goes on the page with the totals.
    many = [{"name": "Card #%d from a long order" % i, "product_id": 2000 + i,
             "quantity": 1, "price": 4.0, "total": "4.00", "sku": "SKU-%d" % i,
             "image": ""} for i in range(28)]
    long_order = order_for(
        quote, line_items=many, total="112.00",
        customer_note="Please pack every card carefully. " * 12,
        notes="Signature required on delivery.",
        meta_data=_wc_tracking([
            {"tracking_number": "1234 5678 9012 3456",
             "tracking_provider": "canada-post"},
            {"tracking_number": "1Z999AA10123456784", "tracking_provider": "ups"},
            {"tracking_number": "LoremIpsumDolorSitAmetConsecteturLongTrackingCode1234567890",
             "custom_tracking_provider": "A Very Long International Parcel Carrier Name",
             "custom_tracking_link": "https://long.example/track/%s"},
        ]))
    long_sheet = order_pdf.document(quote=quote, order=long_order)
    long_links = {}
    long_geo, long_patches = _tail_geometry()
    with long_patches[0], long_patches[1], long_patches[2]:
        long_pages2, _counts = order_pdf.build_pages(
            long_sheet, dpi=dpi, links=long_links)
    long_last_id = id(long_pages2[-1])
    long_rects = long_links.get(len(long_pages2) - 1, [])
    long_totals = long_geo["totals"].get(long_last_id)
    long_notes = long_geo["notes"].get(long_last_id)
    long_signoff = long_geo["signoff"].get(long_last_id)
    long_info = order_pdf.render(long_sheet, root / "long-tracked.pdf", dpi=dpi)
    check("a long order with tracking still paginates and keeps every tracking link",
          len(long_pages2) > 1 and len(long_rects) == 3
          and pdf_writer.read_links(long_info["path"]) ==
          [item["url"] for item in long_sheet["tracking_items"]],
          (len(long_pages2), len(long_rects),
           pdf_writer.read_links(long_info["path"])))
    check("and tracking on the last page still clears totals, notes and footer",
          long_totals and long_notes and long_signoff
          and sorted(long_links) == [len(long_pages2) - 1]
          and max(long_totals[1], long_notes[1]) <= min(r[1] for r in long_rects)
          and max(r[3] for r in long_rects) < long_signoff
          and long_signoff + page_for.pt(46) <= footer_top,
          (long_totals, long_notes, long_signoff, long_rects))


def test_private_file():
    print()
    print("== 5. the sheet belongs to this account, not the whole PC ==")
    root = Path(tempfile.mkdtemp())
    sheet = order_pdf.document(order=order_for(quote_with_cards()))
    seen = []
    with patch.object(order_pdf, "restrict_file_permissions",
                      lambda path: seen.append(Path(path)) or True):
        info = order_pdf.render(sheet, root / "private-order.pdf", dpi=90)
    check("the order sheet is restricted as it is written",
          seen == [info["path"]], str(seen))
    check("after the file exists, not before",
          Path(info["path"]).is_file(), str(info["path"]))
    real = order_pdf.render(sheet, root / "private-order-2.pdf", dpi=90)
    if os.name == "posix":
        check("and it is readable by this account only",
              (Path(real["path"]).stat().st_mode & 0o777) == 0o600,
              oct(Path(real["path"]).stat().st_mode))
    else:
        #  Windows restricts with an ACL; its own check lives in
        #  test-user-settings.py, because mode bits mean nothing there.
        check("and it is on disk", Path(real["path"]).is_file(), str(real))


def main():
    print("Order sheet checks")
    print("=" * 60)
    test_facts()
    test_pictures()
    test_paper()
    test_letterhead_and_number()
    test_pages()
    test_tracking()
    test_tracking_pdf()
    test_private_file()
    print()
    print("=" * 60)
    if FAIL:
        print("FAILED %d   PASSED %d" % (FAIL, PASS))
        raise SystemExit(1)
    print("ALL ORDER SHEET CHECKS PASSED (%d)" % PASS)


if __name__ == "__main__":
    main()
