"""Prepare a manual eBay multi-variation listing; never publishes or syncs stock."""
import html
import json
import queue
import re
import unicodedata
import threading
from decimal import Decimal, InvalidOperation
from pathlib import Path

import card_words
import ebay_autofill
import ebay_fill
from sale_inputs import woo_get
from user_settings import normalize_web_url, read_woo_credentials


def card(product):
    """One chosen card, with the card choice eBay's variations editor gets.

    The choice is not the website's title: eBay cuts a variation value at
    fifty characters, and a title cut there loses the team it named. It is
    built from the card's own pieces - number, player, grade, team - and the
    whole title travels beside it, so the handoff page can show the seller
    which card a short choice stands for.
    """
    sport = ebay_fill.sport_of(product)
    title = ebay_fill.title_of(product)
    return {"id": product.get("id"), "title": title,
            "label": card_words.variation_label(title),
            "sku": str(product.get("sku") or ""),
            "price": str(product.get("price") or ""),
            "quantity": ebay_fill.stock_left(product),
            "images": ebay_fill.images_of(product, 0),
            "facts": dict(
                {name: ebay_fill.attribute(product, name) for name in
                 ("Player", "Card number", "Year", "Set", "Brand",
                  "Condition", "Grade")},
                #  The sport the shop files this product under - read
                #  once, here, where the whole product is in hand (3.90).
                Sport=sport.title() if sport else ""),
            "product_url": str(product.get("permalink") or "")}


def in_stock(product):
    """Only explicitly in-stock products; unknown unmanaged quantity is OK."""
    quantity = ebay_fill.stock_left(product)
    return (str(product.get("stock_status") or "").lower() == "instock"
            and (quantity is None or quantity > 0))


def _tokens(value):
    """Match case and punctuation consistently, including accents and SKU separators."""
    text = unicodedata.normalize('NFKD', html.unescape(str(value or '')).casefold())
    text = ''.join(ch for ch in text if not unicodedata.combining(ch))
    return re.findall(r'[^\W_]+', text, flags=re.UNICODE)


def matches_search(product, query):
    """Every term must match a title, SKU, category, tag or attribute word.

    Alphabetic prefixes allow abbreviated names; numbers match whole tokens so
    card 12 does not match card 112. Descriptions are intentionally excluded.
    """
    wanted = _tokens(query)
    if not wanted:
        return False
    fields = [product.get('name'), product.get('sku')]
    for key in ('categories', 'tags'):
        fields.extend(item.get('name', '') for item in (product.get(key) or [])
                      if isinstance(item, dict))
    for attr in product.get('attributes') or []:
        if isinstance(attr, dict):
            options = attr.get('options') or []
            fields.extend(options if isinstance(options, list) else [options])
    words = _tokens(' '.join(str(field or '') for field in fields))
    return all(any(word == term or (len(term) >= 3 and term.isalpha()
                                   and word.startswith(term)) for word in words)
               for term in wanted)


def search_catalogue(site, key, secret, query, get=woo_get, progress=None):
    """Read every published in-stock page; filter locally instead of Woo's broad search."""
    found, page = [], 1
    while True:
        response = get(site, '/wp-json/wc/v3/products',
                       {'per_page': 100, 'page': page, 'status': 'publish',
                        'stock_status': 'instock'}, key, secret, with_headers=True)
        code, data = response[:2]
        headers = response[2] if len(response) > 2 else {}
        if (page > 1 and code == 400 and isinstance(data, dict)
                and data.get('code') == 'woocommerce_rest_invalid_page_number'):
            break
        if code != 200 or not isinstance(data, list):
            raise ValueError('Website search failed on page %d (HTTP %s); no partial results shown.' % (page, code))
        found.extend(p for p in data if isinstance(p, dict) and in_stock(p)
                     and str(p.get('status') or 'publish') == 'publish'
                     and matches_search(p, query))
        if progress:
            progress(page, len(found))
        header = next((v for k, v in headers.items() if k.lower() == 'x-wp-totalpages'), None)
        try:
            total = int(header) if header is not None else None
        except (TypeError, ValueError):
            total = None
        if (total is not None and page >= total) or (total is None and len(data) < 100):
            break
        page += 1
    return found


def sort_result_indices(products, column, reverse=False):
    """Sort result indices without changing the identity of selected cards."""
    def value(product):
        if column == "name":
            return ebay_fill.title_of(product).casefold() or None
        if column == "sku":
            return str(product.get("sku") or "").strip().casefold() or None
        if column == "price":
            raw = product.get("price")
            try:
                number = Decimal(str(raw))
                return number if number.is_finite() else None
            except (InvalidOperation, ValueError, TypeError):
                return None
        if column == "stock":
            return ebay_fill.stock_left(product)
        raise ValueError("Unknown result column")

    known, unknown = [], []
    for index, product in enumerate(products):
        item = value(product)
        (unknown if item is None else known).append((index, item))
    known.sort(key=lambda pair: pair[1], reverse=reverse)
    return [index for index, _ in known + unknown]


def _one_line(value):
    """One line of text, whatever whitespace was handed in."""
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()


def _says_printing(row, label):
    """Whether ``label`` names every printing the row's own title names.

    A title that says "Dark Back" is a different card from the light back of
    the same number, and a choice that does not say so merges two cards into
    one value - so a label saved before choices carried the printing is rebuilt
    rather than trusted. A title naming no printing has nothing to keep, and a
    label that does is left alone.
    """
    title = _one_line(row.get("title"))
    if not title:
        return True
    said = label.casefold()
    return all(name.casefold() in said
               for name in card_words.variety_names(title))


def normalize(rows):
    """Give every row the card choice eBay keeps: short enough, and unique.

    A draft saved before card choices were built from a card's own pieces
    holds the website's whole title as each choice, which eBay cuts at fifty
    characters - and two of those titles can be cut to the same words, which
    eBay merges into one value. Every choice in such a draft (a row with no
    ``title`` beside it) is rebuilt from that label, and a choice in a current
    draft is rebuilt only when it breaks the rule: too long, empty, the same as
    another card's, or silent about a printing its title names - a dark back
    is a different card, and a draft saved before a choice said so would list
    the light back and the dark back as one card. A choice a person typed and
    that already says everything the title does is left exactly as it is.
    Returns how many were rebuilt.

    The rows that are rebuilt are read together, because which of two cards
    gets the words in its brackets is not the order they were added in.
    """
    kept, broken, seen = [], [], {}
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        label = _one_line(row.get("label"))
        if label and len(label) <= card_words.VARIATION_LIMIT:
            seen[label.casefold()] = seen.get(label.casefold(), 0) + 1
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        label = _one_line(row.get("label"))
        #  An old draft's label is the whole title and always goes; a current
        #  draft's is kept unless it is too long, empty, shared, or quiet about
        #  the printing its own title names.
        if (label and len(label) <= card_words.VARIATION_LIMIT
                and "title" in row and seen.get(label.casefold()) == 1
                and _says_printing(row, label)):
            kept.append(label)
            continue
        broken.append(row)
    changed = 0
    if broken:
        sources = [_one_line(row.get("title")) or _one_line(row.get("label"))
                   for row in broken]
        labels = card_words.variation_labels(sources, kept)
        for row, label in zip(broken, labels):
            if row.get("label") != label:
                changed += 1
            row["label"] = label
    return changed


def _sku_choices(row):
    """The custom labels eBay could be given for one card, best first.

    The website's own SKU is the seller's address for the card, so it comes
    first. What follows is for a card whose SKU another card in the set already
    holds - a shop that lists two copies of one card, or a SKU template that
    leaves the grade out, hands two cards the same one: the SKU this app's own
    batch would have built from the card's facts, then the card's choice as a
    SKU ("175-Noel-Picard-VG", which no other card in the set can have), and
    last the product's id, which is what is left when a title says nothing.
    Every one is held inside eBay's own ceiling, so two labels that differ only
    past it are not one label by the time the page reads them.
    """
    own = _one_line(row.get("sku"))[:card_words.SKU_LIMIT]
    title = _one_line(row.get("title")) or _one_line(row.get("label"))
    batch = card_words.facts(title)["sku"] if title else ""
    slug = card_words.sku_component(_one_line(row.get("label")) or title)
    ident = _one_line(row.get("id"))
    return [value[:card_words.SKU_LIMIT]
            for value in (own, batch, slug, ("AC" + ident) if ident else "")
            if value][:4]


def _free_sku(base, taken):
    """``base`` if nobody holds it, else the same with "-2", "-3" ... on it."""
    base = (_one_line(base) or "AC")[:card_words.SKU_LIMIT]
    if base.casefold() not in taken:
        return base
    for number in range(2, 1000):
        suffix = "-%d" % number
        head = base[:max(1, card_words.SKU_LIMIT - len(suffix))].rstrip("-_ ")
        candidate = head + suffix
        if candidate.casefold() not in taken:
            return candidate
    return base


def unique_skus(rows):
    """Give every card a custom label of its own: one per card, and never blank.

    eBay refuses a whole listing whose variations share a custom label - its
    own words are "Duplicate custom variation label." - and a website that
    lists two copies of one card, or whose SKU template leaves the grade out,
    hands two cards the same SKU. So each card keeps the website's SKU when
    nothing else in the set holds it, and otherwise takes the next of its own
    (see :func:`_sku_choices`). What the website said is remembered on the row,
    so the handoff page can say which card stopped using it. Returns how many
    were given one of their own.
    """
    taken, changed = set(), 0
    for row in rows or ():
        if not isinstance(row, dict):
            continue
        choices = _sku_choices(row)
        label = next((value for value in choices
                      if value.casefold() not in taken), "")
        if not label:
            label = _free_sku(choices[0] if choices else "AC", taken)
        taken.add(label.casefold())
        own = _one_line(row.get("sku"))
        if label != own:
            changed += 1
            row["sku_was"] = own
            row["sku"] = label
    return changed


def prepare(rows):
    """Make a set ready to be typed: one card choice and one custom label each.

    Returns ``(choices_rebuilt, skus_given_their_own)``, which is what the
    builder says on its status line - a card choice the seller should know was
    shortened, and a SKU that is no longer the website's own.
    """
    return normalize(rows), unique_skus(rows)


def prepare_note(labels, skus):
    """The sentence the builder shows after a set is made ready for eBay."""
    parts = []
    if labels:
        parts.append("%d card choice%s rebuilt to fit eBay's %d-character "
                     "variation value"
                     % (labels, "" if labels == 1 else "s",
                        card_words.VARIATION_LIMIT))
    if skus:
        parts.append("%d SKU%s given a custom label of its own, because eBay "
                     "refuses two variations that share one"
                     % (skus, "" if skus == 1 else "s"))
    return "; ".join(parts)


def validate(title, rows):
    if not title.strip() or len(title.strip()) > 80:
        raise ValueError("Enter a listing title of 1–80 characters.")
    if not 2 <= len(rows) <= 250:
        raise ValueError("Choose between 2 and 250 cards.")
    labels, skus = set(), set()
    for row in rows:
        label = str(row.get("label") or "").strip()
        if not label or label.casefold() in labels:
            raise ValueError("Every variation needs a unique, non-empty card choice.")
        if len(label) > card_words.VARIATION_LIMIT:
            raise ValueError(
                "Every card choice must be %d characters or fewer - eBay cuts "
                "a longer one mid-word, and two cards cut alike become one "
                "value. \"%s\" is %d characters."
                % (card_words.VARIATION_LIMIT, label, len(label)))
        labels.add(label.casefold())
        sku = _one_line(row.get("sku"))[:card_words.SKU_LIMIT]
        if sku:
            if sku.casefold() in skus:
                raise ValueError(
                    "Two cards would be given the same eBay custom label (SKU) "
                    "\"%s\" - eBay answers \"Duplicate custom variation label.\" "
                    "and refuses the whole set. Open the draft again to give "
                    "each card its own, or type a different SKU on the website."
                    % sku)
            skus.add(sku.casefold())
        try:
            price = Decimal(str(row.get("price", "")))
            qty = int(str(row.get("quantity", "")))
            if not price.is_finite() or price <= 0 or qty <= 0:
                raise ValueError()
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Each card needs a positive price and whole-number quantity. Check unknown stock.")


def template_url(settings):
    """A configured HTTP(S) template URL, or empty if disabled/invalid."""
    return normalize_web_url(str((settings or {}).get("ebay_variations_template_url") or ""))


def _snippet(label, value):
    """A draggable/copyable plain-text value, safe inside HTML attributes."""
    value = str(value if value is not None else "")
    attr = html.escape(value, quote=True).replace("\n", "&#10;").replace("\r", "&#13;")
    return ('<button type="button" class="snippet" draggable="true" data-value="%s" '
            'title="Drag to eBay or click to copy"><b>%s</b><br>%s</button>' %
            (attr, html.escape(label), html.escape(value) or "(blank)"))


def render(title, text, rows, settings=None):
    validate(title, rows)
    esc = lambda value: html.escape(str(value or ""), quote=True)
    sections = []
    for number, row in enumerate(rows, 1):
        snippets = [_snippet(label, row.get(key)) for label, key in
                    (("Card choice", "label"), ("SKU", "sku"),
                     ("Price (CAD)", "price"), ("Quantity", "quantity"))]
        facts = row.get("facts") if isinstance(row.get("facts"), dict) else {}
        snippets += [_snippet(label, facts[label]) for label in
                     ("Player", "Card number", "Year", "Set", "Brand", "Condition", "Grade")
                     if facts.get(label)]
        pictures = []
        images = row.get("images") if isinstance(row.get("images"), list) else []
        for index, url in enumerate(images, 1):
            if not isinstance(url, str) or not url.lower().startswith(('https://', 'http://')):
                continue
            pictures.append('<div class="image"><a href="%s" target="_blank" rel="noopener">'
                            '<img src="%s" alt="Photo %d for %s" draggable="true"></a>%s</div>' %
                            (esc(url), esc(url), index, esc(row.get("label")),
                             _snippet("Photo %d URL" % index, url)))
        #  The choice is what eBay is given; the card's own title sits under
        #  it so a seller reading the page knows which card a short choice -
        #  "#9 Bobby Rousseau Montreal Canadiens" - stands for.
        full = str(row.get("title") or "").strip()
        subtitle = ('<p class="full">%s</p>' % esc(full)
                    if full and full != str(row.get("label") or "").strip() else "")
        #  eBay refuses a set whose variations share a custom label, so a card
        #  whose website SKU another card already holds was given one of its
        #  own. The page says so, beside the SKU, because that SKU is no longer
        #  the one the website knows the card by.
        was = row.get("sku_was")
        sku_note = ""
        if was is not None:
            why = ("the website's SKU %s is another card's in this set" % esc(was)
                   if _one_line(was) else "the website has no SKU for this card")
            sku_note = ('<p class="full">eBay\'s custom label: %s - %s.</p>'
                        % (esc(row.get("sku")), why))
        sections.append('<article><h2>%d. %s</h2>%s%s<div class="snippets">%s</div>'
                        '<div class="images">%s</div></article>' %
                        (number, esc(row.get('label')), subtitle, sku_note,
                         ''.join(snippets),
                         ''.join(pictures) or '<p>No website photos available.</p>'))
    #  What every choice is made of, said on the page that hands the set over,
    #  because a short choice - "#9 Bobby Rousseau Montreal Canadiens" - is not
    #  the website's title and the seller should know why.
    choice_note = ("<h2>Card choices</h2><p>A card choice says only what the "
                   "title says about the card - its number, the player, the "
                   "grade, the printing (Dark Back, Light Back, Corrected Bio) "
                   "and the team - so every choice fits eBay's "
                   "%d-character variation value and no two choices in this set "
                   "are the same. What a title puts in brackets is left out "
                   "unless two cards would otherwise read the same, and then it "
                   "is what tells them apart. A card whose title names its "
                   "printing keeps it, because the dark back and the light "
                   "back of one number are two cards a buyer must be able to "
                   "pick between. Each card also carries a custom "
                   "label (SKU) of its own, because eBay refuses a set whose "
                   "variations share one - where the website gives two cards "
                   "the same SKU, the second takes one built from the card. The "
                   "table of cards is not a buyer-selectable variation; create "
                   "each variation in eBay.</p>" % card_words.VARIATION_LIMIT)
    template = template_url(settings)
    link = ('<a class="template" href="%s" target="_blank" rel="noopener">Open variations template</a>' % esc(template)
            if template else '<p>No variations template URL is set in User Settings.</p>')
    return """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Card set handoff</title>
<style>body{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;color:#172033;background:#eef2f7}article{background:white;border:1px solid #d7dfeb;border-radius:12px;padding:20px;margin:18px 0}.note{background:#fff3d5;padding:14px}.snippets,.images{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}.snippet{font:13px/1.4 monospace;text-align:left;background:#f5f8fc;border:1px solid #cdd8e6;border-radius:8px;padding:9px;cursor:grab;max-width:100%%;overflow-wrap:anywhere}.full{color:#52627a;margin:2px 0 0;overflow-wrap:anywhere}.image{display:flex;flex-direction:column;max-width:280px;gap:5px}.image img{max-width:260px;max-height:190px;object-fit:contain}.template{display:inline-block;background:#e53238;color:white;padding:10px;border-radius:8px}textarea{width:100%%;box-sizing:border-box}a{color:#176b70}</style></head><body>
<h1>eBay card set handoff</h1><p class="note">Nothing is published or synced. In eBay, choose an eligible fixed-price category and create a Card choice for each row - or use <b>Fill the eBay form for me…</b> in the builder, which types these card choices, SKUs, prices, quantities and photos into the Edit variations form itself and still publishes nothing. Confirm stock, prices, photos, shipping and returns before publishing. The template link may open the template editor, not a new listing.</p>
<p>Click a field to copy it or drag it to an eBay field. Images can be dragged where supported; some eBay upload controls require a local file. If so, open the photo and save it to your computer, then upload it. Image URL buttons copy links, not image files.</p>%s
<h2>Listing title</h2>%s
%s%s
<script>document.querySelectorAll('.snippet').forEach(function(btn){btn.addEventListener('dragstart',function(e){e.dataTransfer.setData('text/plain',btn.dataset.value||'');e.dataTransfer.effectAllowed='copy'});btn.addEventListener('click',async function(){var value=btn.dataset.value||'';try{if(!navigator.clipboard)throw Error('clipboard unavailable');await navigator.clipboard.writeText(value)}catch(_){var box=document.createElement('textarea');box.value=value;document.body.appendChild(box);box.select();document.execCommand('copy');box.remove()}var old=btn.innerHTML;btn.textContent='Copied';setTimeout(function(){btn.innerHTML=old},900)})});</script></body></html>""" % (link, _snippet("Listing title", title.strip()),
               choice_note, ''.join(sections))


def open_handoff(path, app, open_path):
    """Open the saved handoff and configured template independently.

    Return errors rather than losing the saved handoff if either browser fails.
    """
    errors = []
    try:
        if not open_path(path):
            errors.append("Could not open the saved handoff page.")
    except Exception as exc:
        errors.append("Could not open the saved handoff page: %s" % exc)
    url = template_url(app.settings)
    if url:
        try:
            app.open_webpages([url])
        except Exception as exc:
            errors.append("Could not open the eBay template: %s" % exc)
    return errors


def redraw_selected(tree, rows):
    """Number the visible rows without changing their list indices or labels."""
    tree.delete(*tree.get_children())
    for index, row in enumerate(rows):
        tree.insert('', 'end', iid=str(index), text=row['label'], values=(
            index + 1, row.get('sku', ''), row.get('price', ''),
            row.get('quantity') if row.get('quantity') is not None else ''))


def set_search_busy(progress, button, busy):
    """Show activity during network reads, including between page responses."""
    if busy:
        button.configure(state='disabled')
        progress.start(12)
    else:
        progress.stop()
        button.configure(state='normal')


def open_builder(parent, app, base, open_path):
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, simpledialog
    win = tk.Toplevel(parent)
    win.title('Create an eBay card set')
    win.geometry('900x720')
    ttk.Label(win, text='Prepare a card-choice listing (manual eBay handoff)', font=('', 14, 'bold')).pack(anchor='w', padx=10, pady=6)
    ttk.Label(win, text='Search your website, add cards, and check each choice. eBay category eligibility, fees and account limits must be confirmed on eBay. No stock sync or publishing.', wraplength=850).pack(anchor='w', padx=10)
    bar = ttk.Frame(win); bar.pack(fill='x', padx=10, pady=5)
    ttk.Label(bar, text='Website search:').pack(side='left')
    query = tk.StringVar(); ttk.Entry(bar, textvariable=query, width=35).pack(side='left', padx=5)
    status = tk.StringVar(value='Search for cards to begin.')
    result_frame = ttk.Frame(win); result_frame.pack(fill='x', padx=10)
    results = ttk.Treeview(result_frame, columns=('number', 'name', 'sku', 'price', 'stock', 'check'),
                           show='headings', height=6, selectmode='extended')
    result_scroll = ttk.Scrollbar(result_frame, orient='vertical', command=results.yview)
    results.configure(yscrollcommand=result_scroll.set)
    results.pack(side='left', fill='x', expand=True); result_scroll.pack(side='right', fill='y')
    state = {'results': [], 'rows': [], 'busy': False, 'sort_column': 'name', 'reverse': False}
    results.heading('number', text='#'); results.column('number', width=45, stretch=False)
    def arrange_results():
        for position, index in enumerate(sort_result_indices(state['results'], state['sort_column'], state['reverse']), 1):
            results.move(str(index), '', position - 1)
            results.set(str(index), 'number', str(position))

    def sort_results(column):
        if state['sort_column'] == column:
            state['reverse'] = not state['reverse']
        else:
            state['sort_column'] = column; state['reverse'] = False
        arrange_results()
        for key, label in [('name', 'Card'), ('sku', 'SKU'), ('price', 'Price CAD'), ('stock', 'Stock')]:
            arrow = (' ▼' if state['reverse'] else ' ▲') if key == column else ''
            results.heading(key, text=label + arrow)
    for key, label, width in [('name', 'Card', 370), ('sku', 'SKU', 150), ('price', 'Price CAD', 90), ('stock', 'Stock', 80)]:
        results.heading(key, text=label, command=lambda col=key: sort_results(col))
        results.column(key, width=width)
    results.heading('check', text='Check'); results.column('check', width=180)
    messages = queue.Queue()

    def search():
        if state['busy']: return
        term = query.get().strip()
        if not _tokens(term):
            messagebox.showerror('Search', 'Enter a search term.', parent=win); return
        site, key, secret = read_woo_credentials(Path(base) / 'woo-keys.txt')
        if not (site and key and secret):
            messagebox.showerror('Search', 'Add WooCommerce read keys in woo-keys.txt first.', parent=win); return
        state['busy'] = True; state['results'] = []
        results.delete(*results.get_children())
        status.set('Searching all in-stock cards; this may take a while…')
        set_search_busy(progress, search_button, True)
        def work():
            try:
                data = search_catalogue(site, key, secret, term,
                                        progress=lambda page, count: messages.put(('progress', page, count)))
                messages.put(('done', data, None))
            except Exception as exc: messages.put(('done', None, str(exc)))
        threading.Thread(target=work, daemon=True).start()
        def poll():
            try: kind, data, error = messages.get_nowait()
            except queue.Empty:
                if win.winfo_exists(): win.after(150, poll)
                return
            if kind == 'progress':
                status.set('Reading in-stock catalogue: page %s, %s matching cards…' % (data, error))
                win.after(1, poll); return
            state['busy'] = False
            set_search_busy(progress, search_button, False)
            if error: status.set(error); return
            state['results'] = data
            results.delete(*results.get_children())
            for index, product in enumerate(state['results']):
                ok, why = ebay_fill.listable(product)
                stock = ebay_fill.stock_left(product)
                results.insert('', 'end', iid=str(index), values=(
                    '', ebay_fill.title_of(product), product.get('sku') or '—',
                    product.get('price') or '—', stock if stock is not None else 'Unknown',
                    '' if ok else why))
            arrange_results()
            status.set('%d matching in-stock cards. Click a column heading to sort.' % len(data))
        win.after(150, poll)
    search_button = ttk.Button(bar, text='Search', command=search)
    search_button.pack(side='left')
    progress = ttk.Progressbar(win, mode='indeterminate', length=240)
    progress.pack(anchor='w', padx=10, pady=(2, 0))
    ttk.Label(win, textvariable=status, wraplength=850).pack(anchor='w', padx=10)
    tree = ttk.Treeview(win, columns=('number', 'sku', 'price', 'qty'), show='tree headings', height=7, selectmode='extended')
    tree.heading('#0', text='Card choice (max %d)' % card_words.VARIATION_LIMIT)
    tree.heading('number', text='#'); tree.heading('sku', text='SKU'); tree.heading('price', text='Price CAD'); tree.heading('qty', text='Quantity')
    tree.column('#0', width=420); tree.column('number', width=45, stretch=False); tree.column('sku', width=170); tree.column('price', width=90); tree.column('qty', width=80)
    def redraw():
        redraw_selected(tree, state['rows'])
    def add():
        for index in results.selection():
            product = state['results'][int(index)]
            if any(r.get('id') == product.get('id') for r in state['rows']): continue
            state['rows'].append(card(product))
        #  Two cards the same in every piece their titles state would share one
        #  card choice, and eBay merges two values with one name: the set is
        #  numbered again as a whole, so each choice stays its own. The same
        #  pass gives each card a custom label of its own, because eBay refuses
        #  a set whose variations share a SKU.
        note = prepare_note(*prepare(state['rows']))
        redraw()
        if note:
            status.set(note + '.')
    ttk.Button(win, text='Add selected cards ↓', command=add).pack(anchor='w', padx=10, pady=4)
    tree.pack(fill='x', padx=10)
    actions = ttk.Frame(win); actions.pack(fill='x', padx=10, pady=4)
    def remove():
        for i in sorted((int(x) for x in tree.selection()), reverse=True): del state['rows'][i]
        redraw()
    def edit():
        selected = tree.selection()
        if len(selected) != 1: return
        row = state['rows'][int(selected[0])]
        for key, prompt in [('label', 'Card choice (max %d characters)'
                                     % card_words.VARIATION_LIMIT),
                            ('price', 'Price in CAD'), ('quantity', 'Quantity')]:
            value = simpledialog.askstring('Edit card', prompt, initialvalue=str(row.get(key) if row.get(key) is not None else ''), parent=win)
            if value is None: break
            row[key] = value
        redraw()
    ttk.Button(actions, text='Edit selected', command=edit).pack(side='left')
    ttk.Button(actions, text='Remove selected', command=remove).pack(side='left', padx=5)
    fields = ttk.Frame(win); fields.pack(fill='x', padx=10)
    ttk.Label(fields, text='Listing title (max 80):').pack(anchor='w')
    title = tk.StringVar(); ttk.Entry(fields, textvariable=title).pack(fill='x')
    def save():
        path = filedialog.asksaveasfilename(parent=win, defaultextension='.json', filetypes=[('Card set draft','*.json')])
        if path:
            try: Path(path).write_text(json.dumps({'title': title.get(), 'description': state.get('legacy_description', ''), 'cards': state['rows']}, indent=2, ensure_ascii=False), encoding='utf-8')
            except OSError as exc: messagebox.showerror('Save draft', str(exc), parent=win)
    def load():
        path = filedialog.askopenfilename(parent=win, filetypes=[('Card set draft','*.json')])
        if not path: return
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
            if not isinstance(data, dict) or not isinstance(data.get('cards'), list) or any(not isinstance(r, dict) or 'label' not in r for r in data['cards']): raise ValueError('Invalid card set draft')
            title.set(str(data.get('title',''))); state['legacy_description'] = data.get('description', ''); state['rows'] = data['cards']
            #  A draft saved before card choices were built from a card's own
            #  pieces holds whole website titles, which eBay cuts at fifty
            #  characters. Those are rebuilt here, from the title the draft
            #  carries; a choice that already fits is left alone. Every card is
            #  given its own custom label in the same pass.
            note = prepare_note(*prepare(state['rows']))
            redraw()
            status.set('Draft loaded. Recheck current website stock and prices '
                       'before listing.' if not note else 'Draft loaded. %s. '
                       'Recheck current website stock and prices before listing.'
                       % note)
        except (OSError, ValueError, TypeError) as exc: messagebox.showerror('Open draft', str(exc), parent=win)
    def export():
        #  The last pass before a page is written: every card choice inside
        #  eBay's limit, every custom label its own.
        note = prepare_note(*prepare(state['rows']))
        if note: status.set(note + '.')
        redraw()
        try: page = render(title.get(), '', state['rows'], app.settings)
        except ValueError as exc: messagebox.showerror('Check card set', str(exc), parent=win); return
        path = filedialog.asksaveasfilename(parent=win, defaultextension='.html', filetypes=[('HTML handoff','*.html')])
        if path:
            try:
                Path(path).write_text(page, encoding='utf-8')
            except OSError as exc:
                messagebox.showerror('Export', str(exc), parent=win); return
            errors = open_handoff(path, app, open_path)
            if errors:
                messagebox.showwarning('Handoff saved',
                    'Saved to %s.\n\n%s' % (path, '\n'.join(errors)), parent=win)

    def autofill():
        """Type this card set into the template's Edit variations form.

        The rows are copied before the thread starts, so removing a card
        while the browser is typing cannot change what is being typed, and
        the button stays down until the run reports back.
        """
        #  The same last pass the handoff page gets, so what is typed is what
        #  the page showed: every choice inside eBay's limit, every custom
        #  label its own.
        note = prepare_note(*prepare(state['rows']))
        if note: status.set(note + '.')
        redraw()
        try:
            validate(title.get(), state['rows'])
        except ValueError as exc:
            messagebox.showerror('Fill the eBay form', str(exc), parent=win); return
        if not template_url(app.settings):
            messagebox.showwarning('Fill the eBay form',
                'Set the Variations template URL in User Settings (eBay card set '
                'handoff) first - that is the page these card choices are typed into.',
                parent=win); return
        rows = [dict(row) for row in state['rows']]
        if not messagebox.askokcancel(
                'Fill the eBay form',
                ebay_autofill.describe(rows, title=title.get()), parent=win):
            return
        fill_button.configure(state='disabled')
        progress.start(12)
        messages = queue.Queue()
        def work():
            try:
                report = ebay_autofill.fill(
                    rows, base, settings=app.settings, title=title.get(),
                    progress=lambda line: messages.put(('progress', line)))
                messages.put(('done', report, ''))
            except Exception as exc:      # fill() promises not to raise; belt and braces
                messages.put(('done', None, str(exc)))
        threading.Thread(target=work, daemon=True).start()
        def poll():
            if not win.winfo_exists(): return
            try: kind, payload, error = messages.get_nowait()
            except queue.Empty:
                win.after(150, poll); return
            if kind == 'progress':
                status.set(str(payload)); win.after(1, poll); return
            progress.stop()
            fill_button.configure(state='normal')
            if error:
                messagebox.showerror('Fill the eBay form', error, parent=win); return
            report = payload or {}
            text = ebay_autofill.summary(report)
            if report.get('ok'):
                messagebox.showinfo('Fill the eBay form', text, parent=win)
                status.set('The form is filled. Check it in eBay, then publish it yourself.')
            else:
                messagebox.showwarning('Fill the eBay form', text, parent=win)
                status.set('Partly filled - the left-for-you list says what remains.')
        win.after(150, poll)

    buttons = ttk.Frame(win); buttons.pack(anchor='w', padx=10, pady=8)
    ttk.Button(buttons, text='Save draft…', command=save).pack(side='left')
    ttk.Button(buttons, text='Open draft…', command=load).pack(side='left', padx=5)
    ttk.Button(buttons, text='Create handoff page…', command=export).pack(side='left')
    fill_button = ttk.Button(buttons, text='Fill the eBay form for me…', command=autofill)
    fill_button.pack(side='left', padx=5)
