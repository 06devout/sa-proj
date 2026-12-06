"""Infer explicit scalar or read-only integer-list domains from source uses."""
import ast

SUPPORTED_TYPES = {'int', 'bool', 'str', 'list[int]', 'dict[int,int]'}


def annotation_kind(annotation):
    if (isinstance(annotation, ast.Subscript) and isinstance(annotation.value, ast.Name)
            and annotation.value.id in ('dict', 'Dict') and isinstance(annotation.slice, ast.Tuple)
            and len(annotation.slice.elts) == 2 and all(isinstance(n, ast.Name) and n.id == 'int' for n in annotation.slice.elts)):
        return 'dict[int,int]'
    if isinstance(annotation, ast.Name) and annotation.id in ('list', 'List'):
        return 'list[int]'
    if isinstance(annotation, ast.Name) and annotation.id in ('int', 'bool', 'str'):
        return annotation.id
    if (isinstance(annotation, ast.Subscript) and isinstance(annotation.value, ast.Name)
            and annotation.value.id in ('List', 'list') and isinstance(annotation.slice, ast.Name)
            and annotation.slice.id == 'int'):
        return 'list[int]'
    return None


def infer_parameters(fn, declared, functions):
    evidence = {name: set() for name in declared}
    hints = dict(declared)
    weak_boolean, weak_sequence = set(), set()
    aliases, iterations = [], []
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            if isinstance(node.value, ast.Constant) and type(node.value.value) in (int, bool, str):
                hints[node.targets[0].id] = type(node.value.value).__name__
            elif isinstance(node.value, ast.List):
                hints[node.targets[0].id] = 'list[int]'

    def mark(node, kind):
        if isinstance(node, ast.Name):
            evidence.setdefault(node.id, set()).add(kind)
        elif isinstance(node, ast.Tuple):
            for element in node.elts:
                mark(element, kind)
        elif isinstance(node, ast.Subscript) and not isinstance(node.slice, ast.Slice):
            mark(node.value, 'list[int]' if kind == 'int' else 'str')
        elif isinstance(node, (ast.BinOp, ast.UnaryOp)):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.expr):
                    mark(child, kind)

    for node in ast.walk(fn):
        if isinstance(node, ast.BinOp):
            kind = 'int'
            if isinstance(node.op, ast.Add):
                for value in (node.left, node.right):
                    known = hints.get(value.id) if isinstance(value, ast.Name) else None
                    if isinstance(value, ast.Constant) and isinstance(value.value, str):
                        known = 'str'
                    if isinstance(value, ast.List):
                        known = 'list[int]'
                    if known in ('str', 'list[int]'):
                        kind = known
            mark(node.left, kind)
            mark(node.right, kind)
        elif isinstance(node, ast.Compare):
            values = [node.left] + node.comparators
            constants = [v.value for v in values if isinstance(v, ast.Constant)]
            if any(isinstance(op, (ast.In, ast.NotIn)) for op in node.ops):
                integer = any(type(v) is int for v in constants) or hints.get(getattr(node.left, 'id', None)) == 'int'
                mark(node.left, 'int' if integer else 'str')
                for container in node.comparators:
                    mark(container, 'list[int]' if integer else 'str')
            else:
                if not constants and all(isinstance(op, (ast.Eq, ast.NotEq)) for op in node.ops):
                    continue  # Equality alone does not distinguish string characters from list integers.
                kind = 'int'
                if any(type(v) is str for v in constants):
                    kind = 'str'
                elif constants and all(type(v) is bool for v in constants):
                    kind = 'bool'
                for value in values:
                    mark(value, kind)
        elif isinstance(node, ast.Subscript):
            if isinstance(node.value, ast.Name):
                weak_sequence.add(node.value.id)
            bounds = (node.slice.lower, node.slice.upper, node.slice.step) if isinstance(node.slice, ast.Slice) else (node.slice,)
            for bound in bounds:
                if bound is not None:
                    mark(bound, 'int')
        elif isinstance(node, (ast.For, ast.comprehension)) and isinstance(node.iter, ast.Name) and isinstance(node.target, ast.Name):
            iterations.append((node.target.id, node.iter.id))
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            receiver = hints.get(getattr(node.func.value, 'id', None))
            integer_count = node.func.attr == 'count' and (receiver == 'list[int]' or any(isinstance(a, ast.Constant) and type(a.value) is int for a in node.args))
            mark(node.func.value, 'list[int]' if integer_count else 'str')
            for arg in node.args:
                mark(arg, 'int' if integer_count else 'str')
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            target = node.func.id
            if target in ('abs', 'range') or target in ('min', 'max') and len(node.args) == 2:
                for arg in node.args:
                    mark(arg, 'int')
            elif target in ('ord', 'int') and node.args:
                mark(node.args[0], 'str')
            elif target in ('chr', 'str') and node.args:
                mark(node.args[0], hints.get(getattr(node.args[0], 'id', None)) or 'int')
            elif target in ('sum', 'min', 'max', 'all', 'any') and node.args and isinstance(node.args[0], ast.Name):
                mark(node.args[0], 'list[int]')
            elif target == 'len' and node.args and isinstance(node.args[0], ast.Name):
                weak_sequence.add(node.args[0].id)
            elif target in functions:
                for actual, formal in zip(node.args, functions[target].args.args):
                    kind = annotation_kind(formal.annotation)
                    if kind:
                        mark(actual, kind)
        elif isinstance(node, (ast.If, ast.While, ast.Assert)) and isinstance(node.test, ast.Name):
            weak_boolean.add(node.test.id)
        elif isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not) and isinstance(node.operand, ast.Name):
                weak_boolean.add(node.operand.id)
            elif isinstance(node.op, (ast.UAdd, ast.USub)):
                mark(node.operand, 'int')
        elif isinstance(node, ast.AugAssign):
            kind = hints.get(getattr(node.target, 'id', None)) or 'int'
            mark(node.target, kind)
            mark(node.value, kind)
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
            if isinstance(target, ast.Name) and isinstance(value, ast.Name):
                aliases.append((target.id, value.id))
            elif isinstance(value, ast.Constant) and type(value.value) in (int, bool, str):
                mark(target, type(value.value).__name__)
    for name, kind in declared.items():
        if kind:
            evidence[name].add(kind)
    for _ in range(len(aliases) + len(iterations) + 1):
        for left, right in aliases:
            combined = evidence.get(left, set()) | evidence.get(right, set())
            evidence.setdefault(left, set()).update(combined)
            evidence.setdefault(right, set()).update(combined)
        for element, container in iterations:
            kinds = evidence.get(element, set())
            if kinds == {'int'}:
                evidence.setdefault(container, set()).add('list[int]')
            elif kinds == {'str'}:
                evidence.setdefault(container, set()).add('str')
    result = {}
    for name, kind in declared.items():
        if kind:
            result[name] = kind
        elif len(evidence[name]) == 1 and evidence[name].issubset(SUPPORTED_TYPES):
            result[name] = next(iter(evidence[name]))
        elif not evidence[name] and name in weak_sequence:
            result[name] = 'str'
        elif not evidence[name] and name in weak_boolean:
            result[name] = 'bool'
    return result
