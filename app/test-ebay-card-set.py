#!/usr/bin/env python3
"""Offline checks for the manual card-set handoff."""
import unittest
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

    def test_validation(self):
        for title, rows in [('', self.rows), ('x' * 81, self.rows), ('title', self.rows[:1]),
                            ('title', [self.rows[0], dict(self.rows[0])]),
                            ('title', [self.rows[0], dict(self.rows[1], quantity=None)]),
                            ('title', [self.rows[0], dict(self.rows[1], price='NaN')])]:
            with self.assertRaises(ValueError): sets.render(title, '', rows)

    def test_unknown_stock_is_not_invented(self):
        self.assertIsNone(sets.card({'name': 'X'})['quantity'])

if __name__ == '__main__': unittest.main()
