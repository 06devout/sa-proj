"""A deliberately small immutable class model for constructor-backed __len__."""
import ast
from dataclasses import dataclass


@dataclass(frozen=True)
class LengthObject:
    value: object


def length_class(node):
    if node.bases or node.keywords or node.decorator_list:
        return None
    methods = [n for n in node.body if isinstance(n, ast.FunctionDef)]
    if len(methods) != 2 or len(node.body) != 2:
        return None
    by_name = {n.name: n for n in methods}
    if set(by_name) != {'__init__', '__len__'}:
        return None
    init, length = by_name['__init__'], by_name['__len__']
    for fn, count in ((init, 2), (length, 1)):
        args = fn.args
        if (fn.decorator_list or fn.returns is not None or any(a.annotation is not None for a in args.args) or len(args.args) != count or args.posonlyargs or args.kwonlyargs
                or args.vararg or args.kwarg or args.defaults or len(fn.body) != 1):
            return None
    assignment, returned = init.body[0], length.body[0]
    if not isinstance(assignment, ast.Assign) or len(assignment.targets) != 1 or not isinstance(returned, ast.Return):
        return None
    target, value = assignment.targets[0], assignment.value
    if not (isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name)
            and target.value.id == init.args.args[0].arg and isinstance(value, ast.Name)
            and value.id == init.args.args[1].arg):
        return None
    result = returned.value
    if not (isinstance(result, ast.Attribute) and isinstance(result.value, ast.Name)
            and result.value.id == length.args.args[0].arg and result.attr == target.attr):
        return None
    return node


def normalize_metadata(tree):
    imported = any(isinstance(n, ast.ImportFrom) and n.module == 'symbolic.args' and not n.level
                   and all(a.asname is None and a.name in ('*', 'symbolic', 'concrete') for a in n.names) for n in tree.body)
    if not imported:
        return {}
    # Decorators with these exact forms only attach metadata in PyExZ3. They do not wrap calls.
    names = {a.name for n in tree.body if isinstance(n, ast.ImportFrom) and n.module == 'symbolic.args' and not n.level for a in n.names if a.asname is None}
    if '*' in names:
        names.update(('symbolic', 'concrete'))
    shadowed = {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))}
    shadowed.update(t.id for n in tree.body if isinstance(n, ast.Assign) for t in n.targets if isinstance(t, ast.Name))
    hints = {}
    for fn in (n for n in tree.body if isinstance(n, ast.FunctionDef)):
        types = {}
        for deco in fn.decorator_list:
            if not (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Name)
                    and deco.func.id in names and deco.func.id in ('symbolic', 'concrete') and deco.func.id not in shadowed and not deco.args):
                break
            for kw in deco.keywords:
                if kw.arg is None:
                    break
                if isinstance(kw.value, ast.Constant) and type(kw.value.value) in (int, bool, str):
                    types[kw.arg] = type(kw.value.value).__name__
                else:
                    try:
                        from .constants import read, allowed
                        value = read(kw.value)
                    except (ValueError, TypeError, SyntaxError):
                        break
                    if type(value) is not dict or not allowed(value):
                        break
                    types[kw.arg] = 'dict[int,int]'
            else:
                continue
            break
        else:
            if set(types) <= {a.arg for a in fn.args.args}:
                hints[fn.name] = types
                fn.decorator_list = []
    return hints


def dictionary_class(node):
    """Recognize a dict subclass exposing the legacy has_key API with an identity initializer."""
    template = ast.parse('''class Model(dict):
 def __init__(self, *args, **kwargs):
  dict.__init__(self)
  self.update(*args, **kwargs)
 def has_key(self, key):
  for k in self.keys():
   if k == key:
    return True
  return False
''').body[0]
    import copy
    actual = copy.deepcopy(node)
    actual.name = 'Model'
    return node if ast.dump(actual, include_attributes=False) == ast.dump(template, include_attributes=False) else None
