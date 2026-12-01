"""Prepare a manual eBay multi-variation listing; never publishes or syncs stock."""
import html
import json
import queue
import threading
from decimal import Decimal, InvalidOperation
from pathlib import Path

import ebay_fill
from sale_inputs import woo_get
from user_settings import normalize_web_url, read_woo_credentials


def card(product):
    return {"id": product.get("id"), "label": ebay_fill.title_of(product),
            "sku": str(product.get("sku") or ""),
            "price": str(product.get("price") or ""),
            "quantity": ebay_fill.stock_left(product),
            "images": ebay_fill.images_of(product, 0),
            "facts": {name: ebay_fill.attribute(product, name) for name in
                      ("Player", "Card number", "Year", "Set", "Brand",
                       "Condition", "Grade")},
            "product_url": str(product.get("permalink") or "")}


def in_stock(product):
    """Only explicitly in-stock products; unknown unmanaged quantity is OK."""
    quantity = ebay_fill.stock_left(product)
    return (str(product.get("stock_status") or "").lower() == "instock"
            and (quantity is None or quantity > 0))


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


def validate(title, rows):
    if not title.strip() or len(title.strip()) > 80:
        raise ValueError("Enter a listing title of 1–80 characters.")
    if not 2 <= len(rows) <= 250:
        raise ValueError("Choose between 2 and 250 cards.")
    labels = set()
    for row in rows:
        label = str(row.get("label") or "").strip()
        if not label or label.casefold() in labels:
            raise ValueError("Every variation needs a unique, non-empty card choice.")
        labels.add(label.casefold())
        try:
            price = Decimal(str(row.get("price", "")))
            qty = int(str(row.get("quantity", "")))
            if not price.is_finite() or price <= 0 or qty <= 0:
                raise ValueError()
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Each card needs a positive price and whole-number quantity. Check unknown stock.")


def description(text):
    # User text is plain text, not executable HTML.
    content = html.escape(text.strip()).replace('\n', '<br>')
    return '''<!-- Start Alex Collect eBay Description -->
<div style="max-width:820px;margin:10px auto;padding:8px;border:1px solid #ddd;border-radius:8px;background:#fdfdfd;font-family:Arial,Helvetica,sans-serif;color:#222;line-height:1.5">
<div style="padding:14px 16px;border-bottom:3px solid #cd5241;background:#fff"><img src="https://i.ebayimg.com/images/g/ZTgAAeSweTxox-gr/s-l140.webp" alt="Alex Collect Logo" style="width:64px;height:64px;border-radius:8px"><div style="font-size:18px;font-weight:700;color:#4f969b">Alex Collect</div><div>Trading Cards · Sports Cards · Specializing in 1960-70's Vintage</div><div>Trusted Canadian Seller · eBay Member since 2021</div></div>
<div style="padding:10px;background:#f8f8f8"><a href="https://www.ebay.ca/sch/alex.collect/m.html">All Listings</a> · <a href="https://feedback.ebay.ca/fdbk/feedback_profile/alex.collect">Feedback</a> · <a href="https://www.ebay.ca/cnt/intermediatedFAQ?requested=alex.collect">Contact Seller</a> · <a href="https://www.ebay.ca/usr/alex.collect">Profile</a></div>
<div style="padding:16px;background:#fff"><strong style="color:#4f969b">Item Description</strong><p>%s</p><p><strong>Condition:</strong> See photos for each card. <strong>Payment:</strong> Managed through eBay.</p><p>Please check the listing's shipping and return details before purchasing.</p></div>
<div style="padding:14px 16px;background:#f8f8f8"><p><strong>Packaging:</strong> Cards are securely packed in a sleeve and top loader, protected with cardboard, and placed in a bubble mailer. Combined shipping options are available.</p><p><strong>Questions?</strong> Contact the seller through eBay.</p></div>
<div style="padding:10px;text-align:center;color:#777">© Alex Collect | <a href="https://www.ebay.ca/usr/alex.collect">Visit My eBay Profile</a></div></div>
<!-- End Alex Collect eBay Description -->''' % content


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
        sections.append('<article><h2>%d. %s</h2><div class="snippets">%s</div>'
                        '<div class="images">%s</div></article>' %
                        (number, esc(row.get('label')), ''.join(snippets),
                         ''.join(pictures) or '<p>No website photos available.</p>'))
    template = template_url(settings)
    link = ('<a class="template" href="%s" target="_blank" rel="noopener">Open variations template</a>' % esc(template)
            if template else '<p>No variations template URL is set in User Settings.</p>')
    desc = description(text)
    return """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Card set handoff</title>
<style>body{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:24px auto;padding:0 16px;color:#172033;background:#eef2f7}article{background:white;border:1px solid #d7dfeb;border-radius:12px;padding:20px;margin:18px 0}.note{background:#fff3d5;padding:14px}.snippets,.images{display:flex;flex-wrap:wrap;gap:10px;margin:12px 0}.snippet{font:13px/1.4 monospace;text-align:left;background:#f5f8fc;border:1px solid #cdd8e6;border-radius:8px;padding:9px;cursor:grab;max-width:100%%;overflow-wrap:anywhere}.image{display:flex;flex-direction:column;max-width:280px;gap:5px}.image img{max-width:260px;max-height:190px;object-fit:contain}.template{display:inline-block;background:#e53238;color:white;padding:10px;border-radius:8px}textarea{width:100%%;box-sizing:border-box}a{color:#176b70}</style></head><body>
<h1>eBay card set handoff</h1><p class="note">Nothing is published or synced. In eBay, choose an eligible fixed-price category and create a Card choice for each row. Confirm stock, prices, photos, shipping and returns before publishing. The template link may open the template editor, not a new listing.</p>
<p>Click a field to copy it or drag it to an eBay field. Images can be dragged where supported; some eBay upload controls require a local file. If so, open the photo and save it to your computer, then upload it. Image URL buttons copy links, not image files.</p>%s
<h2>Listing title</h2>%s<h2>Description HTML</h2><p>Copy into eBay's HTML description editor and review it. These cards are not buyer-selectable until you create variations in eBay.</p>%s<textarea rows="8" readonly aria-label="Description HTML">%s</textarea>
<h2>Card choices</h2><p>The table of cards is not a buyer-selectable variation; create each variation in eBay.</p>%s
<script>document.querySelectorAll('.snippet').forEach(function(btn){btn.addEventListener('dragstart',function(e){e.dataTransfer.setData('text/plain',btn.dataset.value||'');e.dataTransfer.effectAllowed='copy'});btn.addEventListener('click',async function(){var value=btn.dataset.value||'';try{if(!navigator.clipboard)throw Error('clipboard unavailable');await navigator.clipboard.writeText(value)}catch(_){var box=document.createElement('textarea');box.value=value;document.body.appendChild(box);box.select();document.execCommand('copy');box.remove()}var old=btn.innerHTML;btn.textContent='Copied';setTimeout(function(){btn.innerHTML=old},900)})});</script></body></html>""" % (link, _snippet("Listing title", title.strip()), _snippet("Description HTML", desc), esc(desc), ''.join(sections))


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
    results = ttk.Treeview(result_frame, columns=('name', 'sku', 'price', 'stock', 'check'),
                           show='headings', height=6, selectmode='extended')
    result_scroll = ttk.Scrollbar(result_frame, orient='vertical', command=results.yview)
    results.configure(yscrollcommand=result_scroll.set)
    results.pack(side='left', fill='x', expand=True); result_scroll.pack(side='right', fill='y')
    state = {'results': [], 'rows': [], 'busy': False, 'sort_column': 'name', 'reverse': False}
    def sort_results(column):
        if state['sort_column'] == column:
            state['reverse'] = not state['reverse']
        else:
            state['sort_column'] = column; state['reverse'] = False
        for position, index in enumerate(sort_result_indices(state['results'], column, state['reverse'])):
            results.move(str(index), '', position)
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
        if not term:
            messagebox.showerror('Search', 'Enter a search term.', parent=win); return
        site, key, secret = read_woo_credentials(Path(base) / 'woo-keys.txt')
        if not (site and key and secret):
            messagebox.showerror('Search', 'Add WooCommerce read keys in woo-keys.txt first.', parent=win); return
        state['busy'] = True; status.set('Searching website…')
        def work():
            try:
                code, data = woo_get(site, '/wp-json/wc/v3/products', {'search': term, 'per_page': 100, 'status': 'publish', 'stock_status': 'instock'}, key, secret)
                if code != 200 or not isinstance(data, list): raise ValueError('Website search failed (HTTP %s).' % code)
                messages.put((data, None))
            except Exception as exc: messages.put((None, str(exc)))
        threading.Thread(target=work, daemon=True).start()
        def poll():
            try: data, error = messages.get_nowait()
            except queue.Empty:
                if win.winfo_exists(): win.after(150, poll)
                return
            state['busy'] = False
            if error: status.set(error); return
            state['results'] = [product for product in data if in_stock(product)]
            results.delete(*results.get_children())
            for index, product in enumerate(state['results']):
                ok, why = ebay_fill.listable(product)
                stock = ebay_fill.stock_left(product)
                results.insert('', 'end', iid=str(index), values=(
                    ebay_fill.title_of(product), product.get('sku') or '—',
                    product.get('price') or '—', stock if stock is not None else 'Unknown',
                    '' if ok else why))
            # Restore the current sort without toggling its direction.
            for position, index in enumerate(sort_result_indices(state['results'], state['sort_column'], state['reverse'])):
                results.move(str(index), '', position)
            status.set('%d in-stock results (up to 100; refine search if needed). Click a column heading to sort.' % len(state['results']))
        win.after(150, poll)
    ttk.Button(bar, text='Search', command=search).pack(side='left')
    ttk.Label(win, textvariable=status).pack(anchor='w', padx=10)
    tree = ttk.Treeview(win, columns=('sku', 'price', 'qty'), show='tree headings', height=7, selectmode='extended')
    tree.heading('#0', text='Card choice'); tree.heading('sku', text='SKU'); tree.heading('price', text='Price CAD'); tree.heading('qty', text='Quantity')
    tree.column('#0', width=420); tree.column('sku', width=170); tree.column('price', width=90); tree.column('qty', width=80)
    def redraw():
        tree.delete(*tree.get_children())
        for i, row in enumerate(state['rows']): tree.insert('', 'end', iid=str(i), text=row['label'], values=(row.get('sku',''), row.get('price',''), row.get('quantity') if row.get('quantity') is not None else ''))
    def add():
        for index in results.selection():
            product = state['results'][int(index)]
            if any(r.get('id') == product.get('id') for r in state['rows']): continue
            state['rows'].append(card(product))
        redraw()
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
        for key, prompt in [('label','Card choice'), ('price','Price in CAD'), ('quantity','Quantity')]:
            value = simpledialog.askstring('Edit card', prompt, initialvalue=str(row.get(key) if row.get(key) is not None else ''), parent=win)
            if value is None: break
            row[key] = value
        redraw()
    ttk.Button(actions, text='Edit selected', command=edit).pack(side='left')
    ttk.Button(actions, text='Remove selected', command=remove).pack(side='left', padx=5)
    fields = ttk.Frame(win); fields.pack(fill='x', padx=10)
    ttk.Label(fields, text='Listing title (max 80):').pack(anchor='w')
    title = tk.StringVar(); ttk.Entry(fields, textvariable=title).pack(fill='x')
    ttk.Label(fields, text='Shared description (plain text):').pack(anchor='w')
    text = tk.Text(fields, height=4, wrap='word'); text.pack(fill='x')
    def save():
        path = filedialog.asksaveasfilename(parent=win, defaultextension='.json', filetypes=[('Card set draft','*.json')])
        if path:
            try: Path(path).write_text(json.dumps({'title': title.get(), 'description': text.get('1.0','end-1c'), 'cards': state['rows']}, indent=2, ensure_ascii=False), encoding='utf-8')
            except OSError as exc: messagebox.showerror('Save draft', str(exc), parent=win)
    def load():
        path = filedialog.askopenfilename(parent=win, filetypes=[('Card set draft','*.json')])
        if not path: return
        try:
            data = json.loads(Path(path).read_text(encoding='utf-8'))
            if not isinstance(data, dict) or not isinstance(data.get('cards'), list) or any(not isinstance(r, dict) or 'label' not in r for r in data['cards']): raise ValueError('Invalid card set draft')
            title.set(str(data.get('title',''))); text.delete('1.0','end'); text.insert('1.0', str(data.get('description',''))); state['rows'] = data['cards']; redraw()
            status.set('Draft loaded. Recheck current website stock and prices before listing.')
        except (OSError, ValueError, TypeError) as exc: messagebox.showerror('Open draft', str(exc), parent=win)
    def export():
        try: page = render(title.get(), text.get('1.0','end-1c'), state['rows'], app.settings)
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

    buttons = ttk.Frame(win); buttons.pack(anchor='w', padx=10, pady=8)
    ttk.Button(buttons, text='Save draft…', command=save).pack(side='left')
    ttk.Button(buttons, text='Open draft…', command=load).pack(side='left', padx=5)
    ttk.Button(buttons, text='Create handoff page…', command=export).pack(side='left')
