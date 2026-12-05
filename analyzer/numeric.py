"""Exact integer arithmetic shared by range aggregates and loop execution."""
import z3


def range_length(start, stop, step):
    if step > 0:
        return z3.simplify(z3.If(start < stop, (stop - start + step - 1) / step, 0))
    magnitude = -step
    return z3.simplify(z3.If(start > stop, (start - stop + magnitude - 1) / magnitude, 0))


def floor_divide(left, right):
    # Z3 division has Euclidean remainder. Negating both operands handles Python's negative divisors.
    return z3.If(right > 0, left / right, (-left) / (-right))
