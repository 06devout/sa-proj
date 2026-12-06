"""Sound deterministic abstractions, with exact ground refinement of candidate models.

UNSAT over an arbitrary pure function interpretation proves equivalence for Python's
interpretation too. SAT is never a difference until applications agree with Python
on the model's arguments and independent CPython replay succeeds.
"""
import sys
import z3

INT = z3.IntSort()
BIT_AND = z3.Function('__semdiff_integer_and', INT, INT, INT)
BIT_OR = z3.Function('__semdiff_integer_or', INT, INT, INT)
BIT_XOR = z3.Function('__semdiff_integer_xor', INT, INT, INT)
FLOAT_DIV = z3.Function('__semdiff_int_true_division', INT, INT, INT)
GCD = z3.Function('__semdiff_nonnegative_gcd', INT, INT, INT)
RECURSION_SAFE = z3.Function('__semdiff_binary_gcd_stack_safe', INT, INT, INT, z3.BoolSort())
FUNCTIONS = {f.get_id(): f for f in (BIT_AND, BIT_OR, BIT_XOR, FLOAT_DIV, GCD, RECURSION_SAFE)}
MAX_REFINEMENTS = 128
MAX_MODEL_BITS = 65536


def applications(formulas):
    pending = list(formulas)
    seen, result = set(), []
    while pending:
        node = pending.pop()
        if node.get_id() in seen:
            continue
        seen.add(node.get_id())
        if z3.is_app(node) and node.decl().get_id() in FUNCTIONS:
            result.append(node)
        pending.extend(node.children())
    return result


def overflow_limit(divisor):
    # Round-to-nearest/ties-to-even reaches 2**1024 at this positive rational.
    return divisor * ((1 << 1024) - (1 << 970))


def contracts(node):
    args = node.children()
    if node.decl() == FLOAT_DIV:
        numerator, divisor = args
        # Supported divisors are literal positive powers of two.
        if not z3.is_int_value(divisor):
            return []
        d = divisor.as_long()
        limit = overflow_limit(d)
        safe = z3.And(numerator > -limit, numerator < limit)
        exact = z3.If(numerator < 0, -((-numerator) / d), numerator / d)
        facts = [z3.Implies(z3.And(numerator >= -(2**53), numerator <= 2**53), node == exact)]
        if d >= 2:
            facts += [z3.Implies(z3.And(safe, numerator > 0), z3.And(node >= 0, node < numerator)),
                      z3.Implies(z3.And(safe, numerator < 0), z3.And(node > numerator, node <= 0))]
        return facts
    if node.decl() == GCD:
        a, b = args
        natural = z3.And(a >= 0, b >= 0)
        return [z3.Implies(z3.And(natural, a == 0), node == b),
                z3.Implies(z3.And(natural, b == 0), node == a),
                z3.Implies(z3.And(natural, a == b), node == a)]
    if node.decl() == RECURSION_SAFE:
        a, b, depth = args
        # Each binary recursive step decreases bit_length(a)+bit_length(b).
        # Keep ample headroom for replay/tracing frames; no claim near the boundary.
        bits = max(0, min(256, (sys.getrecursionlimit() - 64) // 2 - 8))
        return [z3.Implies(z3.And(depth <= 8, depth + 64 < sys.getrecursionlimit(), a >= 0, b >= 0,
                                 z3.Or(a == 0, b == 0, a == b,
                                       z3.And(a < 2**bits, b < 2**bits))), node)]
    return []


def binary_depth(a, b, cap=10000):
    count = 1
    while a != b and a != 0 and b != 0:
        if count >= cap:
            return count
        if a % 2 == 0:
            a //= 2
            if b % 2 == 0:
                b //= 2
        elif b % 2 == 0:
            b //= 2
        elif a > b:
            a = (a - b) // 2
        else:
            a, b = (b - a) // 2, a
        count += 1
    return count


def ground(node, model):
    args = [model.eval(a, model_completion=True).as_long() for a in node.children()]
    if any(abs(a).bit_length() > MAX_MODEL_BITS for a in args):
        return None
    function = node.decl()
    if function == BIT_AND:
        return args[0] & args[1]
    if function == BIT_OR:
        return args[0] | args[1]
    if function == BIT_XOR:
        return args[0] ^ args[1]
    if function == GCD:
        if min(args) < 0:
            return None
        a, b = args
        factor = 1
        while a != b and a and b:
            if a % 2 == 0:
                a //= 2
                if b % 2 == 0:
                    b //= 2
                    factor *= 2
            elif b % 2 == 0:
                b //= 2
            elif a > b:
                a = (a-b) // 2
            else:
                a, b = (b-a) // 2, a
        return factor * (a if a else b)
    if function == FLOAT_DIV:
        try:
            return int(args[0] / args[1])
        except (OverflowError, ZeroDivisionError):
            return None  # Undefined value on an already modeled exception path.
    if function == RECURSION_SAFE:
        a, b, depth = args
        if min(a, b) < 0:
            return None
        count = binary_depth(a, b)
        if count + depth + 64 < sys.getrecursionlimit():
            return True
        if count >= sys.getrecursionlimit():
            return False
        return None  # Do not guess CPython's exact remaining stack in the margin.
    return None


def check(solver, stats=None):
    from z3.z3util import get_vars
    nodes = applications(solver.assertions())
    for node in nodes:
        solver.add(*contracts(node))
    solver._semantic_reason = None
    refinements = 0
    unresolved = []

    def corrections(model):
        unresolved.clear()
        result = []
        for node in nodes:
            actual = ground(node, model)
            if actual is None:
                unresolved.append(node)
                continue
            expected = z3.BoolVal(actual) if type(actual) is bool else z3.IntVal(actual)
            evaluated = model.eval(node, model_completion=True)
            if not z3.is_true(z3.simplify(evaluated == expected)):
                values = [model.eval(a, model_completion=True) for a in node.children()]
                result.append(node.decl()(*values) == expected)
        return result

    while True:
        result = solver.check()
        if result != z3.sat or not nodes:
            return result
        model = solver.model()
        lemmas = corrections(model)
        if not lemmas:
            if unresolved:
                solver._semantic_reason = 'An abstract model exceeds the exact resource or numeric refinement boundary'
                return z3.unknown
            return result
        if refinements >= MAX_REFINEMENTS:
            break
        # Keep the candidate's scalar inputs stable while evaluating nested
        # applications. Otherwise the solver can evade every ground lemma by
        # choosing a fresh integer even when an actual counterexample is easy.
        variables = {v.get_id(): v for formula in solver.assertions() for v in get_vars(formula)}
        fixed = []
        for variable in variables.values():
            evaluated = model.eval(variable, model_completion=True)
            pending, has_function_array = [evaluated], False
            while pending:
                term = pending.pop()
                if z3.is_as_array(term):
                    has_function_array = True
                    break
                pending.extend(term.children())
            if not has_function_array and not get_vars(evaluated):
                fixed.append(variable == evaluated)
        all_lemmas = []
        local_result = z3.unknown
        local_reason = None
        solver.push()
        try:
            solver.add(*fixed)
            while lemmas and refinements < MAX_REFINEMENTS:
                solver.add(*lemmas)
                all_lemmas.extend(lemmas)
                refinements += 1
                if stats is not None:
                    stats['semantic_refinements'] = stats.get('semantic_refinements', 0) + len(lemmas)
                local_result = solver.check()
                if local_result != z3.sat:
                    if local_result == z3.unknown:
                        local_reason = solver.reason_unknown()
                    break
                lemmas = corrections(solver.model())
        finally:
            solver.pop()
        # These ground equations are valid for every input, unlike `fixed`.
        solver.add(*all_lemmas)
        if local_result == z3.sat and not lemmas:
            if unresolved:
                solver._semantic_reason = 'An abstract model exceeds the exact resource or numeric refinement boundary'
                return z3.unknown
            solver.add(*fixed)
            final_result = solver.check()
            final_corrections = corrections(solver.model()) if final_result == z3.sat else []
            if final_result == z3.sat and (final_corrections or unresolved):
                solver._semantic_reason = 'A candidate interpretation changed after semantic refinement'
                return z3.unknown
            return final_result
        if local_result == z3.unknown:
            solver._semantic_reason = local_reason or 'Semantic refinement did not complete'
            return z3.unknown
        # Local UNSAT rejects only this frozen candidate. Search the full domain
        # again; never report global UNSAT from a restricted candidate query.
        if refinements >= MAX_REFINEMENTS:
            break
    solver._semantic_reason = 'Semantic ground refinement budget exhausted'
    return z3.unknown


def reason_unknown(solver):
    return getattr(solver, '_semantic_reason', None) or solver.reason_unknown()
