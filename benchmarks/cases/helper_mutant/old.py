def helper(x: int):
    if x < 0:
        return -x
    return x

def f(x: int):
    return helper(x) + helper(x + 1)
