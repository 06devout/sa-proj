def eligible(subtotal: int, discount: int):
    if subtotal < 10000:
        return False
    return subtotal - discount > 8000
