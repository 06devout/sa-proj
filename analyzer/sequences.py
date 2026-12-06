"""Read-only integer sequences, comprehensions and bounded aggregations."""
import ast

import z3

from .numeric import range_length

INT_SEQUENCE = z3.SeqSort(z3.IntSort())


def integer_sequence(value):
    return isinstance(value, z3.SeqRef) and value.sort() == INT_SEQUENCE


def empty():
    return z3.Empty(INT_SEQUENCE)


def literal(executor, elements, env, path):
    values = [executor.expression(element, env, path) for element in elements]
    if any(not z3.is_int(value) for value in values):
        executor.reject(elements[0] if elements else ast.List(), 'integer list elements must be int; bool values require an explicit int conversion')
    if not values:
        return empty()
    return z3.Concat(empty(), *[z3.Unit(value) for value in values])


def elements(executor, node, env, path, short_circuit=None):
    if len(node.generators) != 1 or node.generators[0].is_async:
        executor.reject(node, 'only single synchronous comprehensions are supported')
    generator = node.generators[0]
    if not isinstance(generator.target, ast.Name):
        executor.reject(node, 'comprehension target must be a local name')
    iterable = generator.iter
    if (isinstance(iterable, ast.Call) and isinstance(iterable.func, ast.Name)
            and iterable.func.id in ('range', 'reversed')):
        start, stop, step = executor.range_spec(iterable, env, path)
        length = range_length(start, stop, step)
        value_at = lambda index: start + index * step
    else:
        sequence = executor.expression(iterable, env, path)
        from .constants import IntegerSet, Mapping, sequence as make_sequence
        if isinstance(sequence, IntegerSet):
            sequence = make_sequence(sequence.items)
        elif isinstance(sequence, Mapping):
            sequence = make_sequence([k for k, _ in sequence.items])
        if not isinstance(sequence, z3.SeqRef):
            executor.reject(node, 'comprehensions require sequences or range')
        length = z3.Length(sequence)
        value_at = lambda index: z3.SubString(sequence, index, 1) if sequence.sort() == z3.StringSort() else sequence[index]
    previous_frames = executor.implicit_frames
    executor.implicit_frames += 1
    try:
        running = z3.BoolVal(True)
        result = []
        for index in range(executor.options.sequence_bound):
            executor.sequence_element()
            local = dict(env)
            local[generator.target.id] = value_at(index)
            selected = z3.And(path, running, index < length)
            for condition in generator.ifs:
                selected = z3.And(selected, executor.truthy(executor.expression(condition, local, selected), condition))
            value = executor.expression(node.elt, local, selected)
            result.append((selected, value))
            if short_circuit:
                truth = executor.truthy(value, node)
                decisive = z3.Not(truth) if short_circuit == 'all' else truth
                running = z3.And(running, z3.Not(z3.And(selected, decisive)))
        executor.pending_truncations.append(z3.And(path, running, length > executor.options.sequence_bound))
        return result
    finally:
        executor.implicit_frames = previous_frames


def comprehension(executor, node, env, path):
    pieces = []
    for selected, value in elements(executor, node, env, path):
        if not z3.is_int(value):
            executor.reject(node, 'integer comprehensions must preserve int element types; bool is unsupported')
        pieces.append(z3.If(selected, z3.Unit(value), empty()))
    return z3.Concat(empty(), *pieces)


def generator_fold(executor, node, env, path, mode):
    short_circuit = mode if mode in ('all', 'any') and isinstance(node, ast.GeneratorExp) else None
    terms = elements(executor, node, env, path, short_circuit)
    if mode == 'sum':
        return z3.Sum(*[z3.If(selected, executor.integer(value, node), 0) for selected, value in terms])
    if mode == 'all':
        return z3.And(*[z3.Implies(selected, executor.truthy(value, node)) for selected, value in terms])
    return z3.Or(*[z3.And(selected, executor.truthy(value, node)) for selected, value in terms])


def aggregate(executor, node, value, mode, path, initial=None):
    if not integer_sequence(value):
        executor.reject(node, 'aggregate requires an integer list')
    length = z3.Length(value)
    executor.pending_truncations.append(z3.And(path, length > executor.options.sequence_bound))
    if mode in ('min', 'max'):
        executor.pending_errors.append((z3.And(path, length == 0), 'ValueError'))
        result = value[0]
    else:
        result = initial if initial is not None else z3.IntVal(0)
    for index in range(executor.options.sequence_bound):
        executor.sequence_element()
        current = value[index]
        if mode == 'sum':
            result += z3.If(index < length, current, 0)
        elif mode in ('all', 'any'):
            truth = current != 0
            result = z3.And(result, z3.Implies(index < length, truth)) if mode == 'all' else z3.Or(result, z3.And(index < length, truth))
        else:
            selected = current < result if mode == 'min' else current > result
            result = z3.If(z3.And(index < length, selected), current, result)
    return result


def count(executor, node, value, needle, path):
    executor.integer(needle, node)
    length = z3.Length(value)
    executor.pending_truncations.append(z3.And(path, length > executor.options.sequence_bound))
    terms = []
    for index in range(executor.options.sequence_bound):
        executor.sequence_element()
        terms.append(z3.If(z3.And(index < length, value[index] == needle), 1, 0))
    return z3.Sum(*terms)


def repeat(executor, node, value, count, path):
    simplified = z3.simplify(count)
    limit = executor.options.sequence_bound
    if z3.is_int_value(simplified) and 0 <= simplified.as_long() <= executor.options.max_states:
        limit = simplified.as_long()
    else:
        executor.pending_truncations.append(z3.And(path, count > limit, z3.Length(value) > 0))
    pieces = [z3.Empty(value.sort())]
    for index in range(limit):
        executor.sequence_element()
        pieces.append(z3.If(index < count, value, z3.Empty(value.sort())))
    if len(pieces) == 1:
        return pieces[0]
    return z3.Concat(*pieces)
