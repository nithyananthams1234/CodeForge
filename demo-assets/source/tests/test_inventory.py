import unittest

from inventory import Inventory


class InventoryRegressionTests(unittest.TestCase):
    def test_add_and_remove_stock(self):
        inventory = Inventory()
        inventory.add_stock("WIDGET", 5)
        inventory.remove_stock("WIDGET", 2)
        self.assertEqual(inventory.current_stock("WIDGET"), 3)

    def test_negative_quantity_is_rejected(self):
        inventory = Inventory()
        with self.assertRaises(ValueError):
            inventory.set_stock("WIDGET", -1)
