def count(y: int):
    return y // 4 - y // 100 + y // 400

def leapdays(y1: int, y2: int):
    return count(y2 - 1) - count(y1 - 1)
