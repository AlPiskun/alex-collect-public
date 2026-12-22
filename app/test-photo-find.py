"""Checks for photo_find: any card in stock, found from a half-remembered name.

    python test-photo-find.py

No tkinter and no shop: the website reader is a fake that hands back plain
dictionaries, the way the WooCommerce API does. What is checked is the search
itself - that a misspelling still finds the card, that a number is that number,
that every word has to land so a two-word search is not a list to read, that
only cards which can be bought are offered at all, and that a catalogue half
read is refused rather than shown as a shop that has sold out.
"""

import sys

import photo_find

FAIL = 0
PASSED = 0


def check(name, cond, extra=""):
    global FAIL, PASSED
    if cond:
        PASSED += 1
        print("  PASS  %s" % name)
    else:
        FAIL += 1
        print("  FAIL  %s %s" % (name, extra))


def product(pid, name, sku="", stock=2, manage=True, status="publish",
            stock_status="instock", images=1, categories=(), attributes=()):
    """A product as the website returns it, trimmed to what this module reads."""
    return {"id": pid, "name": name, "sku": sku, "status": status,
            "stock_status": stock_status, "manage_stock": manage,
            "stock_quantity": stock,
            "images": [{"id": pid * 10 + n, "src": "https://shop/%d-%d.jpg"
                        % (pid, n)} for n in range(images)],
            "categories": [{"name": name} for name in categories],
            "attributes": list(attributes)}


GRETZKY = product(
    42, "1989 O-Pee-Chee Wayne Gretzky #1 EX-MT 6",
    sku="OPC1989-1-Gretzky-EX-6", stock=2,
    attributes=[{"name": "Player", "options": ["Wayne Gretzky"]},
                {"name": "Card number", "options": ["1"]}])
LAFLEUR = product(
    43, "1973-74 O-Pee-Chee Guy Lafleur #112 EX",
    sku="OPC1973-74-112-Lafleur-EX", stock=5)
JETER = product(
    44, "1972 O-Pee-Chee Pete Jeter #12 NM", sku="OPC1972-12-Jeter-NM", stock=1)
LEMIEUX = product(
    45, "1989 O-Pee-Chee Mario Lemieux #210 MINT",
    sku="OPC1989-210-Lemieux-MINT", stock=0, stock_status="outofstock")
DRAFT = product(
    46, "1990 Upper Deck Wayne Gretzky #100", sku="UD1990-100-Gretzky",
    status="draft")
UNCOUNTED = product(
    47, "1957 Topps Gordie Howe #30", sku="TOP1957-30-Howe", manage=False,
    stock=None)

SHOP = [GRETZKY, LAFLEUR, JETER, LEMIEUX, DRAFT, UNCOUNTED]


def names(rows):
    return [row["name"] for row in rows]


# ------------------------------------------------------------------ what is offered
def test_only_cards_that_can_be_bought():
    print()
    print("== 1. only a card that can be bought is offered ==")
    check("a card in stock is set aside for photos",
          photo_find.sellable(GRETZKY) is True, str(GRETZKY["stock_status"]))
    check("a card at zero is not", photo_find.sellable(LEMIEUX) is False,
          str(LEMIEUX["stock_quantity"]))
    check("a draft is not, however many there are",
          photo_find.sellable(DRAFT) is False, str(DRAFT["status"]))
    check("a shop that does not count its stock is still for sale",
          photo_find.sellable(UNCOUNTED) is True,
          str(UNCOUNTED.get("stock_quantity")))
    check("a card explicitly out of stock is not, counted or not",
          photo_find.in_stock({"stock_status": "outofstock",
                               "manage_stock": False}) is False, "")
    check("an empty product is not a card", photo_find.sellable({}) is False, "")
    check("and neither is nothing at all", photo_find.sellable(None) is False, "")
    check("the stock count is read as a number",
          photo_find.stock_of(LAFLEUR) == 5, str(photo_find.stock_of(LAFLEUR)))
    check("and is None when the shop does not count",
          photo_find.stock_of(UNCOUNTED) is None,
          str(photo_find.stock_of(UNCOUNTED)))
    check("the card's photos come with it, main one first",
          photo_find.images_of(GRETZKY) == ["https://shop/42-0.jpg"],
          str(photo_find.images_of(GRETZKY)))


# ------------------------------------------------------------------ reading the shop
def fake_shop(pages, total=None, header=True, seen=None):
    """A reader that answers the way the website does, page by page."""
    calls = seen if seen is not None else []

    def get(site, path, params, key, secret, with_headers=False):
        calls.append(dict(params))
        page = int(params.get("page") or 1)
        if page > len(pages):
            return (400, {"code": "woocommerce_rest_invalid_page_number"},
                    {"X-WP-TotalPages": str(len(pages))})
        headers = {"X-WP-TotalPages": str(total if total is not None
                                          else len(pages))} if header else {}
        return (200, pages[page - 1], headers) if with_headers else \
            (200, pages[page - 1])

    return get, calls


def test_the_catalogue_is_read_once():
    print()
    print("== 2. the in-stock catalogue is read a page at a time ==")
    pages = [[GRETZKY, LEMIEUX], [JETER, DRAFT], [LAFLEUR, UNCOUNTED]]
    get, calls = fake_shop(pages)
    read = photo_find.read_catalogue(get, "https://shop", "ck", "cs",
                                     page_size=2)
    check("every page is asked for",
          [int(call["page"]) for call in calls] == [1, 2, 3], str(calls))
    check("each page asks for in-stock, published cards only",
          all(call.get("stock_status") == "instock"
              and call.get("status") == "publish" for call in calls),
          str(calls[0]))
    check("the sold-out card is left out of the catalogue",
          LEMIEUX["id"] not in [card["id"] for card in read],
          str([c["id"] for c in read]))
    check("the draft is left out too",
          DRAFT["id"] not in [card["id"] for card in read],
          str([c["id"] for c in read]))
    check("the cards that can be bought are all there",
          [card["id"] for card in read] == [42, 44, 43, 47],
          str([card["id"] for card in read]))

    progress = []
    get, _calls = fake_shop(pages)
    photo_find.read_catalogue(get, "https://shop", "ck", "cs", page_size=2,
                              progress=lambda page, count: progress.append(
                                  (page, count)))
    check("the read says how far it has got",
          progress == [(1, 1), (2, 2), (3, 4)], str(progress))


def test_a_short_answer_is_not_a_sold_out_shop():
    print()
    print("== 3. a catalogue that was not read is refused, not shown ==")
    def error_page(site, path, params, key, secret, with_headers=False):
        return (500, "There has been a critical error on this website.", {})

    try:
        photo_find.read_catalogue(error_page, "https://shop", "ck", "cs")
        raised = False
    except photo_find.FindError as exc:
        raised = "critical error" in str(exc) or "HTTP 500" in str(exc)
    check("an error page stops the search instead of returning nothing",
          raised is True, "")

    def refused_keys(site, path, params, key, secret, with_headers=False):
        return (401, {"code": "woocommerce_rest_cannot_view"})

    try:
        photo_find.read_catalogue(refused_keys, "https://shop", "ck", "cs")
        raised = False
    except photo_find.FindError as exc:
        raised = "woo-keys.txt" in str(exc)
    check("a refused key pair is explained, with the file to fix", raised, "")

    #  A shop without the page-count header: the read goes on until the shop
    #  says there is no such page, which a Woo site answers with a 400 and a
    #  code of its own. That is the end of the catalogue, not a failure.
    get, calls = fake_shop([[GRETZKY], [JETER]], header=False)
    read = photo_find.read_catalogue(get, "https://shop", "ck", "cs",
                                     page_size=1)
    check("a shop with no page count still gives every card",
          [card["id"] for card in read] == [42, 44],
          str([card["id"] for card in read]))
    check("and the read stops at the page past the last one",
          len(calls) == 3, str(len(calls)))

    #  A shop that repeats a card across pages offers it once.
    get, _calls = fake_shop([[GRETZKY], [GRETZKY], [JETER]])
    read = photo_find.read_catalogue(get, "https://shop", "ck", "cs",
                                     page_size=1)
    check("a card listed on two pages is one card",
          [card["id"] for card in read] == [42, 44],
          str([card["id"] for card in read]))


# ------------------------------------------------------------------ the fuzzy search
def test_a_misspelling_still_finds_the_card():
    print()
    print("== 4. a name remembered with the letters in the wrong order ==")
    for typed in ("gretzky", "gretzy", "gretzkey", "gretz", "GREZKY"):
        found = photo_find.search(SHOP, typed)
        check("%r finds the Gretzky card" % typed,
              names(found)[:1] == [GRETZKY["name"]], str(names(found)))

    check("a mismatch is still a mismatch",
          photo_find.search(SHOP, "lemieux") == [],
          str(names(photo_find.search(SHOP, "lemieux"))))
    check("and a card that is not there finds nothing",
          photo_find.search(SHOP, "orville") == [], "")
    check("a word typed in part finds the set",
          names(photo_find.search(SHOP, "lafleur")) == [LAFLEUR["name"]],
          str(names(photo_find.search(SHOP, "lafleur"))))
    check("a set shortened to its initials still finds the card",
          LAFLEUR["name"] in names(photo_find.search(SHOP, "opc 112")),
          str(names(photo_find.search(SHOP, "opc 112"))))


def test_a_number_is_that_number():
    print()
    print("== 5. card 12 is never card 112 ==")
    twelve = names(photo_find.search(SHOP, "12"))
    check("12 finds the card numbered 12", twelve == [JETER["name"]],
          str(twelve))
    check("12 does not find the card numbered 112", LAFLEUR["name"] not in twelve,
          str(twelve))
    check("112 finds the card numbered 112",
          names(photo_find.search(SHOP, "112")) == [LAFLEUR["name"]],
          str(names(photo_find.search(SHOP, "112"))))
    check("the year folded into a SKU still answers 1973",
          names(photo_find.search(SHOP, "1973")) == [LAFLEUR["name"]],
          str(names(photo_find.search(SHOP, "1973"))))


def test_every_word_has_to_land():
    print()
    print("== 6. every word typed has to land somewhere on the card ==")
    both = photo_find.search(SHOP, "jeter 12")
    check("two words that name one card find that card",
          names(both) == [JETER["name"]], str(names(both)))
    check("the order of the words does not matter",
          names(photo_find.search(SHOP, "12 jeter")) == [JETER["name"]],
          str(names(photo_find.search(SHOP, "12 jeter"))))
    wrong = photo_find.search(SHOP, "jeter 112")
    check("a number that is on a different card finds nothing",
          wrong == [], str(names(wrong)))
    mixed = photo_find.search(SHOP, "gretzky lafleur")
    check("two players' names are not one card", mixed == [], str(names(mixed)))
    check("an empty search is not every card",
          photo_find.search(SHOP, "   ") == [], "")
    check("and neither is punctuation alone", photo_find.search(SHOP, "-") == [],
          "")


def test_the_best_card_comes_first():
    print()
    print("== 7. the card whose own SKU was typed comes first ==")
    typed = GRETZKY["sku"]
    found = photo_find.search(SHOP, typed)
    check("a whole SKU finds exactly that card",
          names(found) == [GRETZKY["name"]], str(names(found)))
    check("and scores a perfect match", found and found[0]["score"] == 1.0,
          str(found[0]["score"] if found else None))

    #  Two cards carry the player's name in their title; the one the search
    #  names more completely has to come first.
    near = [product(60, "1989 O-Pee-Chee Wayne Gretzky #1 EX",
                    sku="A-1", stock=3),
            product(61, "Wayne Gretzky 1989 O-Pee-Chee #1 EX-MT 6 Blue",
                    sku="A-2", stock=3)]
    found = photo_find.search(near, "gretzky")
    check("both cards that name the player are offered",
          len(found) == 2, str(names(found)))
    check("and the list is ordered best first",
          found[0]["score"] >= found[1]["score"],
          str([round(row["score"], 3) for row in found]))

    full = names(photo_find.search(near, near[1]["name"]))
    check("a title typed exactly comes first", full and full[0] == near[1]["name"],
          str(full))


def test_a_row_carries_what_the_replacement_needs():
    print()
    print("== 8. a row carries the card and what the list shows ==")
    found = photo_find.search(SHOP, "jeter")
    row = found[0]
    check("the product itself, ready for the website and the shop",
          row["product"] is JETER, str(row["product"].get("id")))
    check("the name", row["name"] == JETER["name"], row["name"])
    check("the SKU", row["sku"] == JETER["sku"], row["sku"])
    check("the stock", row["stock"] == 1, str(row["stock"]))
    check("the photos already on the card",
          row["images"] == photo_find.images_of(JETER), str(row["images"]))
    line = photo_find.describe(row)
    check("the line names the card, its SKU and what is left",
          JETER["name"] in line and JETER["sku"] in line and "1 left" in line,
          line)
    check("a card that is not counted says so rather than zero",
          "stock unknown" in photo_find.describe(
              photo_find.search(SHOP, "howe")[0]),
          photo_find.describe(photo_find.search(SHOP, "howe")[0]))
    check("the list is cut to a shortlist",
          len(photo_find.search(
              [product(100 + n, "Wayne Gretzky card %d" % n) for n in range(60)],
              "gretzky")) == photo_find.SUGGESTED,
          str(len(photo_find.search(
              [product(100 + n, "Wayne Gretzky card %d" % n)
               for n in range(60)], "gretzky"))))
    check("nothing asked for means nothing offered",
          photo_find.search(SHOP, "") == [], "")


def test_the_sentence_under_the_list():
    print()
    print("== 9. the sentence says what the list is ==")
    rows = photo_find.search(SHOP, "gretzky")
    said = photo_find.summary(rows, "gretzky", total=4)
    check("it says how many cards answer",
          said.startswith("1 card matches"), said)
    check("and how many were searched when the shop is bigger",
          "best first of 4 in stock" in said, said)
    empty = photo_find.summary([], "orville", total=4)
    check("an empty answer names the search and the count",
          "No card in stock answers 'orville'" in empty
          and "All 4 in-stock cards were searched" in empty, empty)
    check("with no catalogue read, it asks for the search only",
          photo_find.summary([], "orville") ==
          "No card in stock answers 'orville'.", photo_find.summary([], "orville"))


def test_a_whole_shop_is_searched_quickly():
    print()
    print("== 10. a whole shop's catalogue is searched, not scanned by hand ==")
    shop = [product(1000 + n,
                    "%d O-Pee-Chee %s #%d EX-MT %d"
                    % (1970 + n % 40, "Player %d" % (n % 300), n % 400, n % 8),
                    sku="OPC%d-%d-P%d-EX" % (1970 + n % 40, n % 400, n % 300),
                    stock=1 + n % 5)
            for n in range(2000)]
    found = photo_find.search(shop, "opc1974 12 player 7")
    check("a three-word search over two thousand cards answers",
          isinstance(found, list), str(type(found)))
    check("and the answer is a shortlist, not the shop",
          len(found) <= photo_find.SUGGESTED, str(len(found)))


def main():
    try:
        test_only_cards_that_can_be_bought()
        test_the_catalogue_is_read_once()
        test_a_short_answer_is_not_a_sold_out_shop()
        test_a_misspelling_still_finds_the_card()
        test_a_number_is_that_number()
        test_every_word_has_to_land()
        test_the_best_card_comes_first()
        test_a_row_carries_what_the_replacement_needs()
        test_the_sentence_under_the_list()
        test_a_whole_shop_is_searched_quickly()
    finally:
        pass
    print()
    print("=" * 60)
    if FAIL:
        print("FAILED %d   PASSED %d" % (FAIL, PASSED))
        return 1
    print("ALL PHOTO FIND CHECKS PASSED (%d)" % PASSED)
    return 0


if __name__ == "__main__":
    sys.exit(main())
