"""ASCII string operations with explicit coverage guards for bounded operations."""
import ast

import z3


def literal(text):
    # Z3 4.13 parses backslash-u sequences in StringVal, even when Python intended literal text.
    if '\\' in text:
        return z3.Concat(z3.StringVal(''), *[z3.StringVal(character) for character in text])
    return z3.StringVal(text)


def string_value(value):
    return isinstance(value, z3.SeqRef) and value.sort() == z3.StringSort()


def clamp(value, lower, upper):
    return z3.If(value < lower, lower, z3.If(value > upper, upper, value))


def subscript(executor, node, env, path, text=None):
    if text is None:
        text = executor.expression(node.value, env, path)
    if not isinstance(text, z3.SeqRef):
        executor.reject(node, 'subscript requires a string or integer list')
    length = z3.Length(text)
    if not isinstance(node.slice, ast.Slice):
        index = executor.integer(executor.expression(node.slice, env, path), node)
        index = z3.If(index < 0, length + index, index)
        executor.pending_errors.append((z3.And(path, z3.Or(index < 0, index >= length)), 'IndexError'))
        return z3.SubString(text, index, 1) if string_value(text) else text[index]
    part = node.slice
    step = z3.simplify(executor.expression(part.step, env, path)) if part.step else z3.IntVal(1)
    if not z3.is_int_value(step):
        executor.reject(node, 'slice step must be a constant integer')
    stride = step.as_long()
    if stride == 0:
        executor.pending_errors.append((path, 'ValueError'))
        return z3.StringVal('')
    if stride == 1:
        def endpoint(bound, default):
            if bound is None:
                return default
            index = executor.integer(executor.expression(bound, env, path), node)
            return clamp(z3.If(index < 0, length + index, index), 0, length)
        start = endpoint(part.lower, z3.IntVal(0))
        stop = endpoint(part.upper, length)
        return z3.SubString(text, start, z3.If(stop > start, stop - start, 0))
    if part.lower is not None or part.upper is not None:
        executor.reject(node, 'non-unit slices currently require omitted endpoints')
    executor.pending_truncations.append(z3.And(path, length > executor.options.sequence_bound))
    empty = z3.Empty(text.sort())
    pieces = []
    for position in range(executor.options.sequence_bound):
        executor.sequence_element()
        index = position * stride if stride > 0 else length - 1 + position * stride
        available = position * abs(stride) < length
        pieces.append(z3.If(available, z3.SubString(text, index, 1), empty))
    return z3.Concat(empty, *pieces)


def method(executor, node, env, path, text=None):
    if text is None:
        text = executor.expression(node.func.value, env, path)
    if not string_value(text):
        executor.reject(node, 'string method requires a string receiver')
    name = node.func.attr
    if name == 'join' and len(node.args) == 1:
        from .sequences import elements
        argument = node.args[0]
        if isinstance(argument, (ast.ListComp, ast.GeneratorExp)):
            parts = elements(executor, argument, env, path)
        elif isinstance(argument, (ast.List, ast.Tuple)):
            parts = [(path, executor.expression(element, env, path)) for element in argument.elts]
        else:
            sequence = executor.expression(argument, env, path)
            if not string_value(sequence):
                executor.reject(node, 'join supports strings and string comprehensions')
            executor.pending_truncations.append(z3.And(path, z3.Length(sequence) > executor.options.sequence_bound))
            parts = [(z3.And(path, index < z3.Length(sequence)), z3.SubString(sequence, index, 1))
                     for index in range(executor.options.sequence_bound)]
        result, seen = z3.StringVal(''), z3.BoolVal(False)
        for selected, value in parts:
            if not string_value(value):
                executor.reject(node, 'join elements must be strings')
            result = z3.Concat(result, z3.If(selected, z3.Concat(z3.If(seen, text, z3.StringVal('')), value), z3.StringVal('')))
            seen = z3.Or(seen, selected)
        return result
    args = [executor.expression(arg, env, path) for arg in node.args]
    if name in ('lower', 'upper', 'swapcase') and not args:
        executor.pending_truncations.append(z3.And(path, z3.Length(text) > executor.options.sequence_bound))
        parts = []
        for index in range(executor.options.sequence_bound):
            executor.sequence_element()
            code = z3.StrToCode(z3.SubString(text, index, 1))
            upper = z3.And(code >= 65, code <= 90)
            lower = z3.And(code >= 97, code <= 122)
            mapped = code
            if name in ('lower', 'swapcase'):
                mapped = z3.If(upper, code + 32, mapped)
            if name in ('upper', 'swapcase'):
                mapped = z3.If(lower, code - 32, mapped)
            parts.append(z3.If(index < z3.Length(text), z3.StrFromCode(mapped), z3.StringVal('')))
        return z3.Concat(z3.StringVal(''), *parts)
    if name in ('isdigit', 'isalpha', 'isalnum', 'isspace') and not args:
        digit = z3.Range('0', '9')
        alpha = z3.Union(z3.Range('a', 'z'), z3.Range('A', 'Z'))
        pattern = digit if name == 'isdigit' else alpha if name == 'isalpha' else z3.Union(digit, alpha)
        if name == 'isspace':
            pattern = z3.Union(*[z3.Re(literal(character)) for character in ' \t\n\r\v\f\x1c\x1d\x1e\x1f'])
        return z3.InRe(text, z3.Plus(pattern))
    if name in ('strip', 'lstrip', 'rstrip') and len(args) <= 1:
        characters = args[0] if args else literal(' \t\n\r\v\f\x1c\x1d\x1e\x1f')
        if not string_value(characters):
            executor.reject(node, 'strip characters must be a string')
        executor.pending_truncations.append(z3.And(path, z3.Length(text) > executor.options.sequence_bound))
        left, right = z3.IntVal(0), z3.Length(text)
        leading, trailing = z3.BoolVal(True), z3.BoolVal(True)
        for index in range(executor.options.sequence_bound):
            executor.sequence_element()
            active = index < z3.Length(text)
            leading = z3.And(leading, active, z3.Contains(characters, z3.SubString(text, index, 1)))
            trailing = z3.And(trailing, active, z3.Contains(characters, z3.SubString(text, z3.Length(text) - 1 - index, 1)))
            if name != 'rstrip':
                left = z3.If(leading, index + 1, left)
            if name != 'lstrip':
                right = z3.If(trailing, z3.Length(text) - 1 - index, right)
        return z3.SubString(text, left, z3.If(right > left, right - left, 0))
    if not args or not all(string_value(arg) for arg in args):
        executor.reject(node, 'string methods require string arguments')
    if name in ('startswith', 'endswith', 'find') and len(args) == 1:
        if name == 'startswith':
            return z3.PrefixOf(args[0], text)
        if name == 'endswith':
            return z3.SuffixOf(args[0], text)
        return z3.IndexOf(text, args[0], 0)
    if name not in ('count', 'replace') or len(args) != (2 if name == 'replace' else 1):
        executor.reject(node, 'unsupported string method or arity')
    needle = args[0]
    rest, count, result = text, z3.IntVal(0), z3.StringVal('')
    for _ in range(executor.options.sequence_bound):
        executor.sequence_element()
        index = z3.IndexOf(rest, needle, 0)
        found = z3.And(z3.Length(needle) > 0, index >= 0)
        if name == 'replace':
            result = z3.Concat(result, z3.If(found, z3.Concat(z3.SubString(rest, 0, index), args[1]), rest))
        count = count + z3.If(found, 1, 0)
        rest = z3.If(found, z3.SubString(rest, index + z3.Length(needle), z3.Length(rest)), z3.StringVal(''))
    nonempty = z3.Length(needle) > 0
    remaining = z3.And(nonempty, z3.IndexOf(rest, needle, 0) >= 0)
    executor.pending_truncations.append(z3.And(path, remaining))
    if name == 'count':
        return z3.If(nonempty, count, z3.Length(text) + 1)
    result = z3.Concat(result, rest)
    # Empty-needle replacement inserts at every character boundary.
    executor.pending_truncations.append(z3.And(path, z3.Not(nonempty), z3.Length(text) > executor.options.sequence_bound))
    empty_pieces = [args[1]]
    for index in range(executor.options.sequence_bound):
        executor.sequence_element()
        empty_pieces.append(z3.If(index < z3.Length(text), z3.Concat(z3.SubString(text, index, 1), args[1]), z3.StringVal('')))
    return z3.If(nonempty, result, z3.Concat(*empty_pieces))
