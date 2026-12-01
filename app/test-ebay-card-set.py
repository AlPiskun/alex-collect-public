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
