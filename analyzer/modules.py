"""Snapshot local pure helper modules without importing or executing them."""
import ast
from pathlib import Path


def load_source(path):
    path = Path(path)
    source = path.read_text(encoding='utf-8')
    tree = ast.parse(source)
    from .objects import length_class, dictionary_class
    additions = []
    seen = set()
    for node in tree.body:
        if not isinstance(node, ast.ImportFrom) or node.level or not node.module:
            continue
        relative = Path(*node.module.split('.')).with_suffix('.py')
        candidate = path.parent / relative
        if not candidate.is_file():
            continue
        if not candidate.resolve().is_relative_to(path.parent.resolve()):
            raise ValueError('Local helper modules must stay inside the source directory')
        if any(a.asname for a in node.names):
            raise ValueError('Local helper import aliases are unsupported')
        module = ast.parse(candidate.read_text(encoding='utf-8'))
        if any(not isinstance(n, ast.FunctionDef) and not (isinstance(n, ast.ClassDef) and (length_class(n) is not None or dictionary_class(n) is not None)) and not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)) for n in module.body):
            raise ValueError('Local helper modules must contain only pure function definitions, modeled classes and docstrings')
        definitions = [n for n in module.body if isinstance(n, (ast.FunctionDef, ast.ClassDef))]
        if any(a.name == '*' for a in node.names):
            chosen = definitions
        else:
            # Keep local helper dependencies too. They are all validated if reachable.
            names = {n.name for n in definitions}
            if any(a.name not in names for a in node.names):
                raise ValueError('Local import names a missing helper')
            chosen = definitions
        for fn in chosen:
            if (str(candidate), fn.name) not in seen:
                additions.append(fn)
                seen.add((str(candidate), fn.name))
    if not additions:
        return source
    return ast.unparse(ast.Module(body=additions + tree.body, type_ignores=[])) + '\n'
