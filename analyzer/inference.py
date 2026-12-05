"""Infer an explicit integer/boolean input domain from numeric uses."""
import ast


def infer_parameters(fn, declared, functions):
    evidence = {name: set() for name in declared}
    weak_boolean = set()
    aliases = []

    def mark(node, kind):
        if isinstance(node, ast.Name):
            evidence.setdefault(node.id, set()).add(kind)
        elif isinstance(node, ast.Tuple):
            for element in node.elts:
                mark(element, kind)
        elif isinstance(node, (ast.BinOp, ast.UnaryOp)):
            for child in ast.iter_child_nodes(node):
                if isinstance(child, ast.expr):
                    mark(child, kind)

    for node in ast.walk(fn):
        if isinstance(node, ast.BinOp):
            mark(node.left, 'int')
            mark(node.right, 'int')
        elif isinstance(node, ast.Compare):
            operands = [node.left] + node.comparators
            constants = [value.value for value in operands if isinstance(value, ast.Constant)]
            kind = 'bool' if constants and all(type(value) is bool for value in constants) else 'int'
            for operand in operands:
                mark(operand, kind)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in ('abs', 'min', 'max', 'range'):
                for arg in node.args:
                    mark(arg, 'int')
            elif node.func.id in functions:
                for actual, formal in zip(node.args, functions[node.func.id].args.args):
                    if isinstance(formal.annotation, ast.Name) and formal.annotation.id in ('int', 'bool'):
                        mark(actual, formal.annotation.id)
        elif isinstance(node, (ast.If, ast.While, ast.Assert)):
            test = node.test
            if isinstance(test, ast.Name):
                weak_boolean.add(test.id)
        elif isinstance(node, ast.UnaryOp):
            if isinstance(node.op, ast.Not) and isinstance(node.operand, ast.Name):
                weak_boolean.add(node.operand.id)
            elif isinstance(node.op, (ast.UAdd, ast.USub)):
                mark(node.operand, 'int')
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
            if isinstance(target, ast.Name) and isinstance(value, ast.Name):
                aliases.append((target.id, value.id))
            elif isinstance(value, ast.Constant) and type(value.value) in (int, bool):
                mark(target, type(value.value).__name__)
    for name, kind in declared.items():
        if kind:
            evidence[name].add(kind)
    for _ in range(len(aliases) + 1):
        for left, right in aliases:
            combined = evidence.get(left, set()) | evidence.get(right, set())
            evidence.setdefault(left, set()).update(combined)
            evidence.setdefault(right, set()).update(combined)
    result = {}
    for name, kind in declared.items():
        if kind:
            result[name] = kind
        elif evidence[name] == {'int'} or evidence[name] == {'bool'}:
            result[name] = next(iter(evidence[name]))
        elif not evidence[name] and name in weak_boolean:
            result[name] = 'bool'
    return result
