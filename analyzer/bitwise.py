"""Python integer shifts and guarded finite-width encodings of bitwise operations."""
import ast
import z3

WIDTH = 64


def operation(executor, node, left, right, path):
    op = node.op
    if isinstance(op, (ast.LShift, ast.RShift)):
        count = z3.simplify(right)
        executor.pending_errors.append((z3.And(path, right < 0), 'ValueError'))
        if z3.is_int_value(count) and 0 <= count.as_long() <= 4096:
            scale = 2 ** count.as_long()
        else:
            # Python has arbitrary shifts. Values outside this expansion are uncovered.
            executor.pending_truncations.append(z3.And(path, right > 63))
            scale = z3.Sum(*[z3.If(right == n, 2**n, 0) for n in range(64)])
        return left * scale if isinstance(op, ast.LShift) else left / scale
    # A nonnegative literal mask can be modeled exactly for arbitrary Python ints.
    if isinstance(op, ast.BitAnd):
        mask = z3.simplify(right)
        other = left
        if not z3.is_int_value(mask):
            mask, other = z3.simplify(left), right
        if z3.is_int_value(mask) and 0 <= mask.as_long() < 2**64:
            return z3.Sum(z3.IntVal(0), *[(other / (2**i) % 2) * (2**i)
                                        for i in range(64) if mask.as_long() & (1 << i)])
    # If the current domain proves the operands fit, keep the exact BV fast path.
    # Otherwise a deterministic UF is a sound overapproximation on all Python ints.
    limit = 2 ** (WIDTH - 1)
    executor.solver.push()
    try:
        executor.solver.add(executor.evaluation_guard, path,
                            z3.Or(left < -limit, left >= limit, right < -limit, right >= limit))
        bounded = executor.solver.check() == z3.unsat
    finally:
        executor.solver.pop()
    if bounded:
        a, b = z3.simplify(z3.Int2BV(left, WIDTH)), z3.simplify(z3.Int2BV(right, WIDTH))
        value = a & b if isinstance(op, ast.BitAnd) else a | b if isinstance(op, ast.BitOr) else a ^ b
        return z3.simplify(z3.BV2Int(z3.simplify(value), is_signed=True))
    from .semantics import BIT_AND, BIT_OR, BIT_XOR
    function = BIT_AND if isinstance(op, ast.BitAnd) else BIT_OR if isinstance(op, ast.BitOr) else BIT_XOR
    # Canonical commutative operands preserve correlations between implementations.
    a, b = sorted((left, right), key=lambda value: value.sexpr())
    executor.stats['abstract_operations'] = executor.stats.get('abstract_operations', 0) + 1
    return function(a, b)


class XorValue:
    """Delay encoding an integer XOR so exact associative cancellations stay unbounded."""
    def __init__(self, terms):
        self.terms = terms

    def force(self, executor, node, path):
        if not self.terms:
            return z3.IntVal(0)
        value = self.terms[0]
        for following in self.terms[1:]:
            value = operation(executor, node, value, following, path)
        return value


def xor(left, right):
    terms, constant = {}, 0
    for value in (left, right):
        for term in value.terms if isinstance(value, XorValue) else (value,):
            term = z3.simplify(term)
            if z3.is_int_value(term):
                constant ^= term.as_long()
            else:
                key = term.sexpr()
                if key in terms:
                    del terms[key]
                else:
                    terms[key] = term
    values = tuple(terms[key] for key in sorted(terms))
    if constant:
        values += (z3.IntVal(constant),)
    return XorValue(values)
