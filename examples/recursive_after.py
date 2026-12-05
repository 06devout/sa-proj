def fib(n: int):
    previous, current = 0, 1
    for index in range(n):
        previous, current = current, previous + current
    return previous
