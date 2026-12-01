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
        self.assertIn('Alex Collect', page)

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
            self.assertIn('&#10;', page)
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

    def test_sort_results(self):
        products = [{'name': 'Z', 'price': '2', 'sku': 'b', 'stock_quantity': 10},
                    {'name': 'a', 'price': '10', 'sku': 'A', 'stock_quantity': 2},
                    {'name': 'B', 'price': '', 'stock_quantity': None}]
        self.assertEqual(sets.sort_result_indices(products, 'name'), [1, 2, 0])
        self.assertEqual(sets.sort_result_indices(products, 'price'), [0, 1, 2])
        self.assertEqual(sets.sort_result_indices(products, 'price', True), [1, 0, 2])
        self.assertEqual(sets.sort_result_indices(products, 'stock'), [1, 0, 2])
        self.assertEqual(sets.sort_result_indices(products, 'sku'), [1, 0, 2])

    def test_unknown_stock_is_not_invented(self):
        self.assertIsNone(sets.card({'name': 'X'})['quantity'])

if __name__ == '__main__': unittest.main()
