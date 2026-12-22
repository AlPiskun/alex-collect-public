"""Any card in stock, found from a half-remembered name, for new photos.

Replacing a card's photos starts with knowing *which* card. An order number
answers that for the nine a sale took, but the rest of the time the card is
remembered - "that gretzky with the bent corner", "the 1972 opc", "SKU-41" -
and the shop's own product search only finds what is spelled the way the title
is spelled. Typing ``gretzy`` there finds nothing at all, which reads as a card
that is not in stock rather than a word spelled with the letters in the wrong
order.

So this module does the search on the computer that asked the question: read
the in-stock catalogue once, then score every card against the words that were
typed and keep the ones that are close. It is meant to be generous - the
answer is never confirmed by the search list alone. The card is confirmed by
looking at the photograph the list shows beside it, which is the rule the rest
of the photo work already follows.

Two rules decide what comes back:

* **only cards that can be bought** - a card that is sold out, or a draft, is
  not a card whose photos anyone needs to replace today;
* **every word has to land somewhere** - a two-word search must explain both
  words, so "jeter 92" does not return every Jeter card in the shop. Numbers
  are compared whole, so card 12 is never card 112, and the number in
  ``OPC1973-74`` still answers ``1973``.

Nothing here talks to Tk or opens a socket: the caller hands in the reader
(``woo_get``, or a fake in a test) and the products it returned, so the whole
search can be checked without a window and without a shop.
"""

from __future__ import annotations

import difflib
import html
import re
import unicodedata

#: How many products the website gives back per page.
PAGE = 100
#: How many cards the panel lists. A person picks from a shortlist by looking
#: at pictures; forty rows is not a shortlist.
SUGGESTED = 30
#: How close a typed word has to be to a word in a title before it counts as
#: the same word, by how long the typed word is. A short word has to be almost
#: the same word - "jeter" is not "Peter" - while a long one can carry the
#: letters in the wrong order ("komadski" for Komadoski).
NEAR = 0.74


def _need(term):
    """The closeness a word of this length has to reach."""
    if len(term) >= 9:
        return NEAR
    if len(term) >= 6:
        return 0.80
    return 0.85


class FindError(Exception):
    """A catalogue that could not be read, in words the person can act on."""


def fold(value):
    """Text compared by meaning rather than by keyboard: ``Béliveau`` = BELIVEAU."""
    text = unicodedata.normalize("NFKD", html.unescape(str(value or "")))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.casefold()


def words(value):
    """The words in a name or SKU, accent-folded and punctuation dropped.

    ``1973-74 O-Pee-Chee`` is four words; the hyphens and the punctuation are
    the shop's spelling, not something anybody types.
    """
    return re.findall(r"[^\W_]+", fold(value), flags=re.UNICODE)


def _is_number(term):
    return term.isdigit()


def in_stock(product):
    """A card the shop says can be bought, whatever the stock count says.

    A product that does not count its stock is still for sale - ``None`` is
    not zero - so only an explicit ``outofstock``, or a count that has run
    out, keeps a card out of the list.
    """
    product = product or {}
    if str(product.get("stock_status") or "").strip().lower() != "instock":
        return False
    quantity = product.get("stock_quantity")
    if product.get("manage_stock") and quantity is not None:
        try:
            return int(str(quantity).strip()) > 0
        except (TypeError, ValueError):
            return True
    return True


def sellable(product):
    """In stock *and* on sale: a draft is not a card the shop offers."""
    return (in_stock(product)
            and str((product or {}).get("status") or "publish") == "publish")


def name_of(product):
    """The product's name on one line, however the title was typed."""
    return re.sub(r"\s+", " ", str((product or {}).get("name") or "")).strip()


def sku_of(product):
    return str((product or {}).get("sku") or "").strip()


def stock_of(product):
    """How many can still be bought; ``None`` when the shop does not count."""
    product = product or {}
    quantity = product.get("stock_quantity")
    if quantity is None:
        return None
    try:
        return int(str(quantity).strip())
    except (TypeError, ValueError):
        return None


def images_of(product):
    """The product's photo addresses, the main one first."""
    found = []
    for image in (product or {}).get("images") or []:
        source = image.get("src") if isinstance(image, dict) else image
        source = str(source or "").strip()
        if source and source not in found:
            found.append(source)
    return found


# --------------------------------------------------------------- the catalogue
def read_catalogue(get, site, key, secret, page_size=PAGE, progress=None):
    """Every in-stock card the shop holds, read page by page.

    ``get`` is the app's WooCommerce reader (``woo_get``); it is handed in so
    this can be checked against a fake shop. ``progress(page, count)`` is told
    how far the read has got, because a shop with a few thousand cards answers
    this in tens of requests and a silent window reads as a hung one.

    A website that answers anything but a list of products - an error page, a
    refused key pair, a half-finished page - raises instead of returning what
    it had. A short catalogue looks exactly like a shop that has sold out of
    everything, and the person would go looking for the cards instead of the
    connection.
    """
    found, seen, page = [], set(), 1
    while True:
        response = get(site, "/wp-json/wc/v3/products",
                       {"per_page": int(page_size), "page": page,
                        "status": "publish", "stock_status": "instock"},
                       key, secret, with_headers=True)
        code, data = (list(response) + [None, None])[:2]
        headers = response[2] if len(response) > 2 else {}
        if (page > 1 and code == 400 and isinstance(data, dict)
                and data.get("code") == "woocommerce_rest_invalid_page_number"):
            #  Past the last page: the shop says so rather than pretending.
            break
        if code != 200 or not isinstance(data, list):
            raise FindError(
                "The website would not hand over its cards (HTTP %s on page "
                "%d). Nothing is shown from a half-read catalogue; check the "
                "keys in woo-keys.txt and search again." % (code, page))
        for product in data:
            if not isinstance(product, dict) or not product.get("id"):
                continue
            if not sellable(product) or product.get("id") in seen:
                continue
            seen.add(product.get("id"))
            found.append(product)
        if progress:
            progress(page, len(found))
        header = next((value for name, value in (headers or {}).items()
                       if str(name).lower() == "x-wp-totalpages"), None)
        try:
            total = int(str(header).strip()) if header is not None else None
        except (TypeError, ValueError):
            total = None
        if (total is not None and page >= total) or \
                (total is None and len(data) < int(page_size)):
            break
        page += 1
    return found


# ------------------------------------------------------------------- the search
def _ratio(left, right):
    return difflib.SequenceMatcher(None, left, right, autojunk=False).ratio()


def _number_score(term, word):
    """A number is that number: ``12`` is not ``112``, but is the 12 in 1973-12."""
    if word == term:
        return 1.0
    if re.search(r"(?<!\d)%s(?!\d)" % re.escape(term), word):
        return 0.9
    return 0.0


def _word_score(term, word):
    """How much a word in a title looks like the word that was typed."""
    if not term or not word:
        return 0.0
    if _is_number(term):
        return _number_score(term, word)
    if word == term:
        return 1.0
    if word.startswith(term):
        #  Typing stops early, which is not a mistake: "gretz" is Gretzky.
        return 0.97
    if len(term) >= 3 and term in word:
        #  Part of a name or a set: "pee" finds O-Pee-Chee, "jeter" the card.
        return 0.9
    return _best_ratio(term, word)


def _best_ratio(term, word):
    """The closest match between a typed word and any same-length piece.

    A misspelled word is compared to the word as a whole and to every window of
    the same length inside it, so ``gretzy`` is still close to ``gretzky`` when
    the title also carries a set and a year.
    """
    best = _ratio(term, word)
    if len(word) > len(term) + 1:
        for start in range(1, len(word) - len(term) + 1):
            best = max(best, _ratio(term, word[start:start + len(term)]))
    return best


def _fields(product):
    """The words a card can be found by, with the ones that name it doubled.

    The name and the SKU are what a person says; categories and attributes are
    what the shop filed the card under, which is how "opc" or "1973" is found
    on a title that does not spell them out. They are worth less than the
    title, so a card whose name really is the search comes first.
    """
    title = words(name_of(product))
    sku = words(sku_of(product))
    filed = []
    for key in ("categories", "tags"):
        for item in product.get(key) or []:
            if isinstance(item, dict):
                filed.extend(words(item.get("name")))
    for attribute in product.get("attributes") or []:
        if isinstance(attribute, dict):
            options = attribute.get("options")
            for option in options if isinstance(options, list) else [options]:
                filed.extend(words(option))
    return title, sku, filed


def score(product, query):
    """How well a card answers the words typed, 0.0 to 1.0; 0.0 is no answer.

    Every word has to land, or the card is not an answer at all: a search for
    "jeter 92" that returned every Jeter card would be a list to read rather
    than a list to pick from. The score is the average of the words, so a card
    matching both words well comes before one matching one of them perfectly
    and the other barely.
    """
    wanted = words(query)
    if not wanted:
        return 0.0
    title, sku, filed = _fields(product)
    if not title and not sku and not filed:
        return 0.0
    total = 0.0
    for term in wanted:
        best = 0.0
        for word in title:
            best = max(best, _word_score(term, word))
        for word in sku:
            best = max(best, _word_score(term, word) * 0.99)
        for word in filed:
            best = max(best, _word_score(term, word) * 0.94)
        if best < _need(term):
            return 0.0
        total += best
    found = total / len(wanted)
    #  A whole SKU typed, or exactly the title: nothing outranks that.
    folded = " ".join(wanted)
    if folded == " ".join(title) or (sku and folded == " ".join(sku)):
        return 1.0
    return found


def search(products, query, limit=SUGGESTED):
    """The cards that answer the search, best first.

    Each row carries what the list shows and what the replacement needs:
    ``name``, ``sku``, ``stock``, ``images`` and the ``product`` itself, which
    is exactly what the photo panel hands to the website upload and to the
    CanadianShopper plugin. Nothing here decides what to replace - it only says
    which cards are worth looking at.
    """
    rows = []
    for product in products or []:
        if not isinstance(product, dict) or not product.get("id"):
            continue
        if not sellable(product):
            continue
        found = score(product, query)
        if found <= 0.0:
            continue
        rows.append({"product": product, "name": name_of(product),
                     "sku": sku_of(product), "stock": stock_of(product),
                     "images": images_of(product), "score": found})
    rows.sort(key=lambda row: (-row["score"], len(row["name"]),
                               row["name"].casefold(), row["sku"]))
    return rows[:int(limit)] if limit else rows


def describe(row):
    """One line for the picker: the name, the SKU, and what is left of it."""
    stock = row.get("stock")
    sitting = "stock unknown" if stock is None else (
        "1 left" if stock == 1 else "%d left" % stock)
    parts = [row.get("name") or "(untitled)"]
    if row.get("sku"):
        parts.append("SKU %s" % row["sku"])
    parts.append(sitting)
    return "   |   ".join(parts)


def summary(rows, query, total=None):
    """The sentence under the list, so an empty answer is explained."""
    if not rows:
        if total:
            return ("No card in stock answers %r. All %d in-stock cards were "
                    "searched; try the player, the set or the card number."
                    % (query, total))
        return "No card in stock answers %r." % query
    one = len(rows) == 1
    said = "%d card%s %s %r" % (len(rows), "" if one else "s",
                                "matches" if one else "match", query)
    if total and total > len(rows):
        return said + ", best first of %d in stock." % total
    return said + ", best first."
