#!/usr/bin/env python3
"""Offline checks for the manual card-set handoff."""
import unittest
from html.parser import HTMLParser
from types import SimpleNamespace
from unittest.mock import Mock
from tempfile import TemporaryDirectory
from pathlib import Path
from user_settings import load_user_settings, save_user_settings
import ebay_card_set as sets

class CardSetTests(unittest.TestCase):
    def setUp(self):
        self.rows = [sets.card({'id': 1, 'name': 'Card <One>', 'sku': 'A', 'price': '12.50', 'stock_quantity': 1, 'images': [{'src': 'https://example.com/a.jpg'}]}),
                     sets.card({'id': 2, 'name': 'Card Two', 'price': '2', 'stock_quantity': 3})]

    def test_handoff_and_escape(self):
        page = sets.render('My set', '<script>alert(1)</script>', self.rows)
        self.assertIn('Card &lt;One&gt;', page)
        self.assertNotIn('<script>alert(1)</script>', page)
        self.assertIn('https://example.com/a.jpg', page)
        self.assertIn('not a buyer-selectable variation', page)
        self.assertNotIn('Description HTML', page)
        self.assertNotIn('alert(1)', page)

    def test_template_setting_and_handoff(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'settings.json'
            settings = load_user_settings(path)
            url = 'https://www.ebay.ca/lstng/template?mode=edit&templateId=6765153012'
            self.assertEqual(settings['ebay_variations_template_url'], url)
            settings['ebay_variations_template_url'] = 'https://example.com/template?a=1&b=2'
            self.assertTrue(save_user_settings(settings, path))
            settings = load_user_settings(path)
            page = sets.render('My set', 'Line 1\nLine 2', self.rows, settings)
            self.assertIn('https://example.com/template?a=1&amp;b=2', page)
            self.assertIn('<img src="https://example.com/a.jpg"', page)
            self.assertIn('draggable="true"', page)
            self.assertIn('Photo 1 URL', page)
            self.assertIn('navigator.clipboard.writeText', page)
            self.assertIn('dataTransfer.setData', page)
            self.assertNotIn('Description HTML', page)
            events = []
            app = SimpleNamespace(settings=settings,
                                  open_webpages=lambda urls: events.append(('template', urls)))
            self.assertEqual(sets.open_handoff('handoff.html', app,
                             lambda path: events.append(('page', path)) or True), [])
            self.assertEqual(events, [('page', 'handoff.html'),
                                     ('template', ['https://example.com/template?a=1&b=2'])])
            app.settings['ebay_variations_template_url'] = ''
            events.clear()
            sets.open_handoff('handoff.html', app, lambda path: True)
            self.assertEqual(events, [])
            self.assertIn('No variations template URL is set', sets.render('My set', '', self.rows, app.settings))

    def test_snippet_preserves_text_and_escapes_html(self):
        class Parser(HTMLParser):
            def __init__(self):
                super().__init__(); self.values = []
            def handle_starttag(self, tag, attrs):
                if tag == 'button': self.values.append(dict(attrs).get('data-value'))
        value = '"<&\nsecond line'
        parser = Parser(); parser.feed(sets._snippet('test', value))
        self.assertEqual(parser.values, [value])
        self.assertNotIn('<script>', sets._snippet('test', '<script>'))

    def test_open_failures_do_not_prevent_template(self):
        app = SimpleNamespace(settings={'ebay_variations_template_url': 'https://example.com'},
                              open_webpages=Mock())
        errors = sets.open_handoff('file.html', app, lambda path: False)
        self.assertEqual(len(errors), 1)
        app.open_webpages.assert_called_once_with(['https://example.com'])
        app.open_webpages.side_effect = RuntimeError('failed')
        self.assertIn('failed', sets.open_handoff('file.html', app, lambda path: True)[0])

    def test_validation(self):
        for title, rows in [('', self.rows), ('x' * 81, self.rows), ('title', self.rows[:1]),
                            ('title', [self.rows[0], dict(self.rows[0])]),
                            ('title', [self.rows[0], dict(self.rows[1], quantity=None)]),
                            ('title', [self.rows[0], dict(self.rows[1], price='NaN')])]:
            with self.assertRaises(ValueError): sets.render(title, '', rows)

    def test_in_stock_filter(self):
        self.assertTrue(sets.in_stock({'stock_status': 'instock', 'stock_quantity': 2}))
        self.assertTrue(sets.in_stock({'stock_status': 'instock', 'stock_quantity': None}))
        for product in ({'stock_status': 'outofstock', 'stock_quantity': 4},
                        {'stock_status': 'onbackorder'}, {'stock_status': 'instock', 'stock_quantity': 0},
                        {'stock_status': 'instock', 'stock_quantity': -1}, {}):
            self.assertFalse(sets.in_stock(product))

    def test_search_matches_all_terms_across_card_fields(self):
        product = {'name': "1971-72 O-Pee-Chee Bobby Orr #12", 'sku': 'OPC-12-ORR',
                   'attributes': [{'name': 'Team', 'options': ['Boston Bruins']}],
                   'categories': [{'name': 'Ice Hockey'}],
                   'description': 'Gordie Howe baseball'}
        for query in ('bobby 12', 'O-PEE-chee bruins', '1971-72 orr', 'hock BOS', 'opc-12'):
            self.assertTrue(sets.matches_search(product, query), query)
        for query in ('bobby 112', 'gordie', 'orr baseball', '!!!'):
            self.assertFalse(sets.matches_search(product, query), query)

    def test_search_reads_all_pages_and_filters_locally(self):
        calls = []
        def get(site, path, params, key, secret, with_headers=False):
            calls.append(dict(params))
            if params['page'] == 1:
                return 200, [{'id': i, 'name': 'Unrelated', 'stock_status': 'instock'} for i in range(100)], {'X-WP-TotalPages': '2'}
            return 200, [{'id': 101, 'name': 'Bobby Orr 12', 'stock_status': 'instock'},
                         {'id': 102, 'name': 'Bobby Orr 12', 'stock_status': 'outofstock'},
                         {'id': 103, 'name': 'Bobby Hull 12', 'stock_status': 'instock'}], {'x-wp-totalpages': '2'}
        result = sets.search_catalogue('site', 'key', 'secret', 'orr 12', get=get)
        self.assertEqual([p['id'] for p in result], [101])
        self.assertEqual([c['page'] for c in calls], [1, 2])
        self.assertNotIn('search', calls[0])
        self.assertEqual(calls[0]['stock_status'], 'instock')

    def test_search_errors_and_missing_headers(self):
        def failed(site, path, params, key, secret, with_headers=False):
            if params['page'] == 1:
                return 200, [{'name': 'Orr', 'stock_status': 'instock'}] * 100, {}
            return 500, 'failure', {}
        with self.assertRaisesRegex(ValueError, 'no partial results'):
            sets.search_catalogue('site', 'key', 'secret', 'Orr', get=failed)
        def last_page(site, path, params, key, secret, with_headers=False):
            if params['page'] == 1:
                return 200, [{'name': 'Orr', 'stock_status': 'instock'}] * 100, {}
            return 400, {'code': 'woocommerce_rest_invalid_page_number'}, {}
        self.assertEqual(len(sets.search_catalogue('site', 'key', 'secret', 'Orr', get=last_page)), 100)

    def test_sort_results(self):
        products = [{'name': 'Z', 'price': '2', 'sku': 'b', 'stock_quantity': 10},
                    {'name': 'a', 'price': '10', 'sku': 'A', 'stock_quantity': 2},
                    {'name': 'B', 'price': '', 'stock_quantity': None}]
        self.assertEqual(sets.sort_result_indices(products, 'name'), [1, 2, 0])
        self.assertEqual(sets.sort_result_indices(products, 'price'), [0, 1, 2])
        self.assertEqual(sets.sort_result_indices(products, 'price', True), [1, 0, 2])
        self.assertEqual(sets.sort_result_indices(products, 'stock'), [1, 0, 2])
        self.assertEqual(sets.sort_result_indices(products, 'sku'), [1, 0, 2])

    def test_selected_rows_renumber_after_remove_and_load(self):
        tree = Mock()
        tree.get_children.return_value = ('old',)
        rows = [dict(label='First', sku='A', price='1', quantity=1),
                dict(label='Second', sku='B', price='2', quantity=2),
                dict(label='Third', sku='C', price='3', quantity=None)]
        sets.redraw_selected(tree, rows)
        self.assertEqual([call.kwargs['values'][0] for call in tree.insert.call_args_list], [1, 2, 3])
        del rows[1]
        tree.insert.reset_mock()
        sets.redraw_selected(tree, rows)
        inserted = tree.insert.call_args_list
        self.assertEqual([call.kwargs['values'][0] for call in inserted], [1, 2])
        self.assertEqual([(call.kwargs['iid'], call.kwargs['text']) for call in inserted], [('0', 'First'), ('1', 'Third')])
        self.assertEqual(inserted[1].kwargs['values'][-1], '')

    def test_busy_indicator_starts_and_stops(self):
        progress, button = Mock(), Mock()
        sets.set_search_busy(progress, button, True)
        progress.start.assert_called_once_with(12)
        button.configure.assert_called_with(state='disabled')
        sets.set_search_busy(progress, button, False)
        progress.stop.assert_called_once_with()
        button.configure.assert_called_with(state='normal')

    #  The value a buyer picks from eBay's variation menu. eBay cuts one at
    #  fifty characters rather than refusing it, so the choices are built to
    #  fit, from the card's own pieces, and no two are the same.
    LONG_TITLE = '1969-70 O-Pee-Chee Bobby Rousseau #9 Montreal Canadiens'

    def test_a_card_choice_is_the_number_player_grade_and_team(self):
        row = sets.card({'id': 3, 'name': self.LONG_TITLE, 'price': '9',
                         'stock_quantity': 1})
        self.assertEqual(row['label'], '#9 Bobby Rousseau Montreal Canadiens')
        self.assertEqual(row['title'], self.LONG_TITLE)
        self.assertLessEqual(len(row['label']), sets.card_words.VARIATION_LIMIT)

    def test_normalize_shortens_a_choice_ebay_would_cut(self):
        row = {'label': self.LONG_TITLE, 'price': '2', 'quantity': 1}
        self.assertEqual(sets.normalize([row]), 1)
        self.assertEqual(row['label'], '#9 Bobby Rousseau Montreal Canadiens')

    def test_normalize_leaves_a_choice_that_already_fits(self):
        row = {'label': 'My own choice', 'title': self.LONG_TITLE,
               'price': '2', 'quantity': 1}
        self.assertEqual(sets.normalize([row]), 0)
        self.assertEqual(row['label'], 'My own choice')

    def test_normalize_numbers_two_choices_that_would_be_one(self):
        rows = [{'label': self.LONG_TITLE, 'price': '1', 'quantity': 1},
                {'label': self.LONG_TITLE, 'price': '1', 'quantity': 1}]
        self.assertEqual(sets.normalize(rows), 2)
        self.assertEqual([row['label'] for row in rows],
                         ['#9 Bobby Rousseau Montreal Canadiens',
                          '#9 Bobby Rousseau Montreal Canadiens (2)'])
        self.assertEqual(len({row['label'] for row in rows}), 2)

    #  The seller's own set: two cards whose titles differ only by what is in
    #  brackets. The bracket is what tells a buyer which card is which, so it
    #  goes to the card that has one - whichever was added first - and the card
    #  without one keeps the plain choice.
    MISCUT = '#43 Walter Tkaczuk Rookie Card (Miscut) 1969-70 O-Pee-Chee'
    PLAIN = '#43 Walter Tkaczuk Rookie Card 1969-70 O-Pee-Chee'

    def test_normalize_gives_the_bracket_to_the_card_that_has_one(self):
        for order in ([self.PLAIN, self.MISCUT], [self.MISCUT, self.PLAIN]):
            rows = [{'name': title} for title in order]
            rows = [sets.card(dict(row, id=index, price='9', stock_quantity=1))
                    for index, row in enumerate(rows)]
            sets.normalize(rows)
            self.assertEqual(sorted(row['label'] for row in rows),
                             ['#43 Walter Tkaczuk Rookie Card',
                              '#43 Walter Tkaczuk Rookie Card (Miscut)'],
                             order)

    def test_normalize_reads_an_old_drafts_whole_titles_again(self):
        rows = [{'label': self.PLAIN, 'price': '9', 'quantity': 1},
                {'label': self.MISCUT, 'price': '9', 'quantity': 1}]
        self.assertEqual(sets.normalize(rows), 2)
        self.assertEqual(sorted(row['label'] for row in rows),
                         ['#43 Walter Tkaczuk Rookie Card',
                          '#43 Walter Tkaczuk Rookie Card (Miscut)'])

    def test_a_choice_leaves_brackets_out_when_nothing_collides(self):
        row = sets.card({'id': 9, 'price': '9', 'stock_quantity': 1,
                         'name': '1969-70 O-Pee-Chee Bobby Rousseau #9 Montreal '
                                 'Canadiens (see photos)'})
        self.assertEqual(row['label'], '#9 Bobby Rousseau Montreal Canadiens')

    def test_validate_refuses_a_choice_ebay_would_cut(self):
        rows = [dict(self.rows[0]), dict(self.rows[1], label='x' * 51)]
        with self.assertRaisesRegex(ValueError, '50 characters or fewer'):
            sets.render('title', '', rows)

    def test_the_handoff_page_shows_the_title_beside_a_short_choice(self):
        row = sets.card({'id': 4, 'name': self.LONG_TITLE, 'price': '9',
                         'stock_quantity': 1})
        page = sets.render('My set', '', [row, self.rows[1]])
        self.assertIn('#9 Bobby Rousseau Montreal Canadiens', page)
        self.assertIn(self.LONG_TITLE, page)     # the card it stands for

    def test_unknown_stock_is_not_invented(self):
        self.assertIsNone(sets.card({'name': 'X'})['quantity'])

    #  A printing is a card of its own. The seller's vintage sets hold a dark
    #  back and a light back of the same number, and a choice that does not say
    #  which one it is merges them into one value a buyer cannot pick.
    DARK = ('1973-74 O-Pee-Chee Tom Komadoski #16 EX 5 Dark Back '
            'Vancouver Canucks')
    LIGHT = DARK.replace('Dark Back', 'Light Back')

    def test_a_choice_says_which_printing_the_card_is(self):
        row = sets.card({'id': 21, 'name': self.DARK, 'price': '9',
                         'stock_quantity': 1})
        self.assertIn('Dark Back', row['label'])
        self.assertEqual(row['label'],
                         '#16 Tom Komadoski EX 5 Dark Back Vancouver Canucks')
        self.assertLessEqual(len(row['label']), sets.card_words.VARIATION_LIMIT)

    def test_the_two_printings_of_one_card_are_two_choices(self):
        for order in ([self.DARK, self.LIGHT], [self.LIGHT, self.DARK]):
            rows = [sets.card({'id': index, 'name': title, 'price': '9',
                               'stock_quantity': 1})
                    for index, title in enumerate(order)]
            sets.normalize(rows)
            labels = sorted(row['label'] for row in rows)
            self.assertEqual(labels, ['#16 Tom Komadoski EX 5 Dark Back '
                                      'Vancouver Canucks',
                                      '#16 Tom Komadoski EX 5 Light Back'],
                             order)

    def test_a_draft_saved_before_the_printing_is_read_again(self):
        #  3.95 read the printing as part of the team, where a long title gave
        #  it up: this choice fits and is unique, but it names the wrong card.
        row = {'label': '#12 Jean-Claude Bergeron-Vaillancourt EX 5',
               'title': '1973-74 O-Pee-Chee Jean-Claude Bergeron-Vaillancourt '
                        '#12 EX 5 Dark Back Montreal Canadiens',
               'price': '9', 'quantity': 1}
        self.assertEqual(sets.normalize([row]), 1)
        self.assertEqual(row['label'],
                         '#12 Jean-Claude Bergeron-Vaillancourt Dark Back')

    def test_a_choice_that_already_says_the_printing_is_left_alone(self):
        row = {'label': '#9 Rod Seiling Dark Back NY Rangers NHL',
               'title': '1973-74 O-Pee-Chee Rod Seiling #9 Dark Back NY Rangers',
               'price': '9', 'quantity': 1}
        self.assertEqual(sets.normalize([row]), 0)
        self.assertEqual(row['label'], '#9 Rod Seiling Dark Back NY Rangers NHL')

    def test_a_choice_without_a_printing_is_not_rebuilt_for_nothing(self):
        row = {'label': '#9 Bobby Rousseau Montreal Canadiens',
               'title': self.LONG_TITLE, 'price': '9', 'quantity': 1}
        self.assertEqual(sets.normalize([row]), 0)

class CustomLabelTests(unittest.TestCase):
    """eBay refuses a set whose variations share a custom label (its SKU).

    Its words are "Duplicate custom variation label." - error 21916585 - and
    the card choices have nothing to do with it: a website that lists two
    copies of one card, or whose SKU template leaves the grade out, hands two
    cards the same SKU, and the whole listing is refused.
    """

    def product(self, ident, name, sku=''):
        return {'id': ident, 'name': name, 'sku': sku, 'price': '9.99',
                'stock_quantity': 1, 'permalink': 'https://example.com/%d' % ident,
                'images': [{'src': 'https://example.com/%d.jpg' % ident}]}

    def rows(self, *skus):
        """Two copies of one card in a 1972-73 set, as the seller's shop has."""
        names = ['1972-73 O-Pee-Chee #175 Noel Picard VG St. Louis Blues',
                 '1972-73 O-Pee-Chee #175 Noel Picard EX St. Louis Blues']
        return [sets.card(self.product(700 + index, name, sku))
                for index, (name, sku) in enumerate(zip(names, skus))]

    def test_a_website_sku_nobody_else_holds_is_left_alone(self):
        rows = self.rows('OPC72-175-VG', 'OPC72-175')
        self.assertEqual(sets.unique_skus(rows), 0)
        self.assertEqual([row['sku'] for row in rows], ['OPC72-175-VG', 'OPC72-175'])
        self.assertNotIn('sku_was', rows[0])

    def test_two_cards_that_share_one_are_given_a_label_each(self):
        rows = self.rows('OPC72-175', 'OPC72-175')
        self.assertEqual(sets.unique_skus(rows), 1)
        self.assertEqual(rows[0]['sku'], 'OPC72-175')          # the first keeps it
        self.assertEqual(rows[1]['sku'], '175-EX-Noel-Picard-St-Louis-Blues')
        self.assertEqual(rows[1]['sku_was'], 'OPC72-175')
        self.assertEqual(len({row['sku'].casefold() for row in rows}), 2)

    def test_a_card_the_website_gave_no_sku_gets_one(self):
        rows = self.rows('', '')
        sets.unique_skus(rows)
        self.assertEqual([row['sku'] for row in rows],
                         ['175-VG-Noel-Picard-St-Louis-Blues',
                          '175-EX-Noel-Picard-St-Louis-Blues'])
        self.assertEqual([row['sku_was'] for row in rows], ['', ''])

    def test_the_same_set_is_only_made_ready_once(self):
        rows = self.rows('OPC72-175', 'OPC72-175')
        self.assertEqual(sets.prepare(rows), (0, 1))
        self.assertEqual(sets.prepare(rows), (0, 0))
        self.assertEqual(sets.prepare_note(*sets.prepare(rows)), '')

    def test_every_label_fits_inside_ebay_ceiling_and_is_unique(self):
        long_sku = 'OPC' + 'x' * 90
        rows = self.rows(long_sku, 'OPC' + 'x' * 89 + 'y')
        sets.unique_skus(rows)
        for row in rows:
            self.assertLessEqual(len(row['sku']), sets.card_words.SKU_LIMIT)
        self.assertEqual(len({row['sku'].casefold() for row in rows}), 2)

    def test_a_shared_label_is_refused_before_a_page_is_written(self):
        rows = self.rows('OPC72-175', 'OPC72-175')
        with self.assertRaisesRegex(ValueError, 'Duplicate custom variation label'):
            sets.render('1972-73 O-Pee-Chee', '', rows)

    def test_the_page_names_the_card_and_the_sku_it_left_behind(self):
        rows = self.rows('OPC72-175', 'OPC72-175')
        sets.prepare(rows)
        page = sets.render('1972-73 O-Pee-Chee', '', rows)
        self.assertIn("eBay's custom label: 175-EX-Noel-Picard-St-Louis-Blues", page)
        self.assertIn("the website's SKU OPC72-175 is another card's in this set",
                      page)
        self.assertIn('Each card also carries a custom label (SKU) of its own', page)
        self.assertNotIn('custom label:', page.split('article')[0])   # only that card

    def test_the_builder_says_what_it_changed(self):
        self.assertEqual(
            sets.prepare_note(2, 1),
            "2 card choices rebuilt to fit eBay's 50-character variation value; "
            "1 SKU given a custom label of its own, because eBay refuses two "
            "variations that share one")


if __name__ == '__main__': unittest.main()
