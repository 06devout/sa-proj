"""Read-only module literals. No imports or initializer code are executed."""
import ast
from dataclasses import dataclass
import z3


@dataclass(frozen=True)
class Mapping:
    items: tuple
    writable: bool = False
    legacy_has_key: bool = False


@dataclass(frozen=True)
class IntegerSet:
    items: tuple


def read(node):
    if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == 'dict'
            and len(node.args) == 1 and not node.keywords):
        return dict(ast.literal_eval(node.args[0]))
    return ast.literal_eval(node)


def allowed(value):
    if type(value) is str:
        return value.isascii()
    if type(value) in (int, bool):
        return True
    if type(value) in (list, tuple, set):
        return all(type(v) is int for v in value)
    if type(value) is dict:
        return all(type(k) is int and type(v) is int for k, v in value.items())
    return False


def symbolic(value):
    from .strings import literal
    from .sequences import empty
    if type(value) is bool:
        return z3.BoolVal(value)
    if type(value) is int:
        return z3.IntVal(value)
    if type(value) is str:
        return literal(value)
    if type(value) is dict:
        return Mapping(tuple((z3.IntVal(k), z3.IntVal(v)) for k, v in value.items()))
    if type(value) is set:
        return IntegerSet(tuple(z3.IntVal(v) for v in value))
    if type(value) is tuple:
        return tuple(z3.IntVal(v) for v in value)
    return z3.Concat(empty(), *[z3.Unit(z3.IntVal(v)) for v in value])


def sequence(items):
    from .sequences import empty
    return z3.Concat(empty(), *[z3.Unit(v) for v in items])
