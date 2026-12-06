class Inventory:
    def __init__(self):
        self._stock = {}

    def set_stock(self, sku, quantity):
        if not isinstance(sku, str) or not sku.strip():
            raise ValueError("SKU must be a non-empty string")
        if not isinstance(quantity, int) or isinstance(quantity, bool):
            raise TypeError("Quantity must be an integer")
        if quantity < 0:
            raise ValueError("Quantity cannot be negative")
        self._stock[sku] = quantity

    def add_stock(self, sku, quantity):
        if not isinstance(quantity, int) or isinstance(quantity, bool):
            raise TypeError("Quantity must be an integer")
        if quantity < 0:
            raise ValueError("Quantity cannot be negative")
        current = self._stock.get(sku, 0)
        self.set_stock(sku, current + quantity)

    def remove_stock(self, sku, quantity):
        if not isinstance(quantity, int) or isinstance(quantity, bool):
            raise TypeError("Quantity must be an integer")
        if quantity < 0:
            raise ValueError("Quantity cannot be negative")
        current = self._stock.get(sku, 0)
        if quantity > current:
            raise ValueError("Cannot remove more stock than exists")
        self.set_stock(sku, current - quantity)

    def current_stock(self, sku):
        return self._stock.get(sku, 0)
