"""Exact summaries for monotone integer counters, checked by induction with SMT."""
import ast
from dataclasses import dataclass

import z3
from z3.z3util import get_vars


@dataclass
class LoopSummary:
    states: list
    certificate: dict


def _variables(expression):
    return {variable.get_id() for variable in get_vars(expression)}


def _assignments(body):
    """Recognize a straight-line integer update block before trying to summarize it."""
    names = set()
    for statement in body:
        if isinstance(statement, ast.Pass):
            continue
        if not isinstance(statement, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            return None
        targets = statement.targets if isinstance(statement, ast.Assign) else [statement.target]
        if len(targets) != 1 or not isinstance(targets[0], ast.Name) or statement.value is None:
            return None
        if any(isinstance(node, (ast.Call, ast.BitXor)) for node in ast.walk(statement.value)):
            return None
        names.add(targets[0].id)
    return names


def _guard_parts(node, changed):
    if not isinstance(node, ast.Compare) or len(node.ops) != 1:
        return None
    left, right, operator = node.left, node.comparators[0], type(node.ops[0])
    reverse = {ast.Lt: ast.Gt, ast.LtE: ast.GtE, ast.Gt: ast.Lt, ast.GtE: ast.LtE}
    if operator not in reverse:
        return None
    if isinstance(left, ast.Name) and left.id in changed:
        return left.id, right, operator
    if isinstance(right, ast.Name) and right.id in changed:
        return right.id, left, reverse[operator]
    return None


def _trip_count(start, stop, step, operator):
    magnitude = abs(step)
    distance = stop - start if step > 0 else start - stop
    inclusive = operator in (ast.LtE, ast.GtE)
    count = distance / magnitude + 1 if inclusive else (distance + magnitude - 1) / magnitude
    entering = distance >= 0 if inclusive else distance > 0
    return z3.simplify(z3.If(entering, count, 0))


def summarize(executor, node, initial):
    """Return an exact summary only after all induction obligations are UNSAT."""
    if any(not isinstance(value, z3.ExprRef) for value in initial.env.values()):
        return None
    changed = _assignments(node.body)
    if changed is None:
        return None
    allowed_missing = {node.target.id} if isinstance(node, ast.For) and isinstance(node.target, ast.Name) else set()
    if not (changed - allowed_missing).issubset(initial.env):
        return None
    probe = {name: z3.FreshConst(value.sort(), prefix=name)
             for name, value in initial.env.items()}
    entry_symbols = dict(probe)
    range_target = None
    if isinstance(node, ast.For):
        call = node.iter
        if (not isinstance(node.target, ast.Name) or not isinstance(call, ast.Call)
                or not isinstance(call.func, ast.Name) or call.func.id != 'range'
                or call.keywords or not 1 <= len(call.args) <= 3):
            return None
        if any(isinstance(child, (ast.Call, ast.FloorDiv, ast.Mod)) for arg in call.args for child in ast.walk(arg)):
            return None
        range_target = node.target.id
        values = [executor.integer(executor.expression(arg, probe), node) for arg in call.args]
        start, stop = (z3.IntVal(0), values[0]) if len(values) == 1 else values[:2]
        step_expr = values[2] if len(values) == 3 else z3.IntVal(1)
        step_expr = z3.simplify(step_expr)
        if not z3.is_int_value(step_expr) or step_expr.as_long() == 0:
            return None
        step = step_expr.as_long()
        operator = ast.Lt if step > 0 else ast.Gt
        probe[range_target] = z3.FreshInt(range_target)
        counter = range_target
    else:
        if any(isinstance(child, (ast.Call, ast.FloorDiv, ast.Mod)) for child in ast.walk(node.test)):
            return None
        parts = _guard_parts(node.test, changed)
        if parts is None:
            return None
        counter, bound, operator = parts
        start, stop = probe[counter], executor.expression(bound, probe)
        step = None
    if not z3.is_int(start) or not z3.is_int(stop):
        return None
    # A one-step symbolic transformer is extracted without assumptions about iteration count.
    state_type = type(initial)
    probe_outcomes = []
    live, breaks, continues = executor.block(node.body, [state_type(dict(probe), z3.BoolVal(True))], probe_outcomes)
    if len(live) != 1 or probe_outcomes or breaks or continues:
        return None
    updated = live[0].env
    if any(name not in updated or not z3.is_int(probe[name]) or not z3.is_int(updated[name]) for name in changed):
        return None
    dependent = changed | ({range_target} if range_target else set())
    modified_symbols = {probe[name].get_id() for name in dependent}
    deltas = {name: z3.simplify(updated[name] - probe[name]) for name in changed if name != range_target}
    if range_target is None:
        counter_delta = z3.simplify(deltas[counter])
        if not z3.is_int_value(counter_delta):
            return None
        step = counter_delta.as_long()
        if step == 0 or (operator in (ast.Lt, ast.LtE)) != (step > 0):
            return None
    # Infer delta = coefficient * counter + offset, with an invariant offset.
    # This includes translation loops and sums of arithmetic progressions.
    updates = {}
    counter_symbol = probe[counter]
    for name, delta in deltas.items():
        offset = z3.simplify(z3.substitute(delta, (counter_symbol, z3.IntVal(0))))
        one = z3.simplify(z3.substitute(delta, (counter_symbol, z3.IntVal(1))))
        coefficient = z3.simplify(one - offset)
        residual = z3.simplify(delta - coefficient * counter_symbol - offset)
        if (not z3.is_int_value(coefficient) or not z3.is_int_value(residual)
                or residual.as_long() != 0 or _variables(offset) & modified_symbols):
            return None
        updates[name] = (coefficient.as_long(), offset)
    # range endpoints are evaluated once, so they may mention variables modified by the body.
    if range_target is None and _variables(stop) & modified_symbols:
        return None
    substitutions = [(symbol, initial.env[name]) for name, symbol in entry_symbols.items()]
    def entry(expression):
        return z3.simplify(z3.substitute(expression, *substitutions))
    start, stop = entry(start), entry(stop)
    increments = {name: (coefficient, entry(offset)) for name, (coefficient, offset) in updates.items()}
    trips = _trip_count(start, stop, step, operator)
    iteration = z3.FreshInt('iteration')
    def at(index):
        env = dict(initial.env)
        for name, (coefficient, offset) in increments.items():
            value = initial.env[name] + index * offset
            if coefficient:
                triangular = index * (index - 1) / 2
                value += coefficient * (index * start + step * triangular)
            env[name] = z3.simplify(value)
        if range_target is not None:
            env[range_target] = start + index * step
        return env
    def guard(env):
        if range_target is not None:
            return env[range_target] < stop if step > 0 else env[range_target] > stop
        return executor.expression(node.test, env)
    candidate = at(iteration)
    actual, _, _ = executor.block(node.body, [state_type(candidate, z3.BoolVal(True))], [])
    if len(actual) != 1:
        return None
    expected = at(iteration + 1)
    state_equal = z3.And(*[actual[0].env[name] == expected[name] for name in increments])
    # The for iterator overwrites its target at the next header, so target is excluded above.
    base_equal = z3.And(*[at(z3.IntVal(0))[name] == initial.env[name] for name in increments])
    obligations = {
        'initialization': base_equal,
        'preservation': z3.Implies(z3.And(iteration >= 0, iteration < trips), state_equal),
        'guard_before_exit': z3.Implies(z3.And(iteration >= 0, iteration < trips), guard(candidate)),
        'exit': z3.Not(guard(at(trips))),
        'termination': trips >= 0,
    }
    solver = z3.Solver()
    solver.set(timeout=executor.options.timeout)
    solver.add(executor.domain, initial.guard)
    queries = {}
    for name, formula in obligations.items():
        executor.stats['loop_proof_checks'] += 1
        solver.push()
        solver.add(z3.Not(formula))
        result = solver.check()
        queries[name] = solver.to_smt2()
        solver.pop()
        if result != z3.unsat:
            return None
    final = at(trips)
    states = []
    if range_target is not None:
        # On the final body execution the target can itself be overwritten by user code.
        last, _, _ = executor.block(node.body, [state_type(at(trips - 1), z3.BoolVal(True))], [])
        final[range_target] = last[0].env[range_target]
        states.append(state_type(final, z3.And(initial.guard, trips > 0)))
        states.append(state_type(dict(initial.env), z3.And(initial.guard, trips == 0)))
    else:
        states.append(state_type(final, initial.guard))
    return LoopSummary(states, {
        'line': node.lineno, 'kind': type(node).__name__, 'method': 'inductive_affine',
        'counter': counter, 'step': step, 'iterations': str(trips),
        'invariant': {name: str(value) for name, value in candidate.items() if name in increments},
        'obligations': {name: 'proved' for name in obligations},
        'ranking_function': 'iterations - iteration',
        'smt2': queries,
    })
