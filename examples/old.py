def eligible(subtotal: int, discount: int):
    return subtotal >= 10000 and subtotal - discount >= 8000
