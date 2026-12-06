"""Typed symbolic execution with summaries, bounded loops and guarded state merging."""
import ast
import copy
import sys
from dataclasses import dataclass
from typing import Any, Dict, List

import z3
from z3.z3util import get_vars

from .inference import infer_parameters, annotation_kind
from .numeric import floor_divide, range_length
from .strings import string_value, subscript, method, literal
from . import sequences
from .constants import Mapping, IntegerSet
from .bitwise import XorValue
from . import file_model
from .dictionaries import DictionaryInput
from .objects import LengthObject, length_class, dictionary_class, normalize_metadata


class Unsupported(ValueError):
    """The source falls outside the documented subset."""


class LimitReached(RuntimeError):
    """A configured resource limit stopped analysis."""


@dataclass
class Options:
    timeout: int = 5000
    loop_bound: int = 16
    max_states: int = 20000
    max_pairs: int = 100000
    prune: bool = True
    merge: bool = True
    summaries: bool = True
    accelerate: bool = True
    call_bound: int = 8
    sequence_bound: int = 16

    def validate(self):
        if self.timeout <= 0 or self.loop_bound < 0 or self.max_states <= 0 or self.max_pairs <= 0 or self.call_bound < 1 or self.sequence_bound < 1:
            raise ValueError('Timeout and resource limits must be positive; loop bound must be nonnegative')


@dataclass
class State:
    env: Dict[str, Any]
    guard: Any


@dataclass
class Outcome:
    guard: Any
    value: Any
    kind: str
    line: int


@dataclass
class Summary:
    parameters: List[Any]
    outcomes: List[Outcome]
    truncated: List[Any]


def fail(node, message):
    raise Unsupported(f'Line {getattr(node, "lineno", "?")}: {message}')


def signature(fn, overrides=None, functions=None):
    args = fn.args
    if fn.decorator_list or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg or args.defaults:
        fail(fn, 'only plain positional parameters without decorators are supported')
    overrides = overrides or {}
    if set(overrides) - {arg.arg for arg in args.args}:
        fail(fn, 'type override names an unknown parameter')
    declared = {}
    for arg in args.args:
        if arg.annotation is not None:
            kind = annotation_kind(arg.annotation)
            if kind is None:
                fail(arg, 'supported parameter types are int, bool, str, list[int] and dict[int,int]')
            declared[arg.arg] = kind
        else:
            declared[arg.arg] = None
        if arg.arg in overrides:
            if overrides[arg.arg] not in ('int', 'bool', 'str', 'list[int]', 'dict[int,int]'):
                fail(arg, 'type overrides must be int, bool, str, list[int] or dict[int,int]')
            if declared[arg.arg] and declared[arg.arg] != overrides[arg.arg]:
                fail(arg, 'type override conflicts with an annotation')
            declared[arg.arg] = overrides[arg.arg]
    inferred = infer_parameters(fn, declared, functions or {})
    for arg in args.args:
        if arg.arg not in inferred:
            fail(arg, f'cannot infer the numeric domain of {arg.arg!r}; provide a type override')
    return [(arg.arg, inferred[arg.arg]) for arg in args.args]


# This validation also makes replay safe from arbitrary imports, attributes and calls.
# It validates whole function bodies, including branches that symbolic pruning skips.
ALLOWED_NODES = (
    ast.FunctionDef, ast.arguments, ast.arg, ast.Load, ast.Store, ast.Name, ast.Constant,
    ast.Assign, ast.AnnAssign, ast.AugAssign, ast.If, ast.While, ast.For, ast.Return,
    ast.Pass, ast.Break, ast.Continue, ast.Assert, ast.Raise, ast.Expr,
    ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Call, ast.Tuple, ast.Subscript, ast.Slice, ast.Attribute, ast.List, ast.ListComp, ast.GeneratorExp, ast.comprehension,
    ast.Add, ast.Sub, ast.Mult, ast.Pow, ast.FloorDiv, ast.Mod, ast.Div, ast.USub, ast.UAdd, ast.Not,
    ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift, ast.Invert, ast.Dict, ast.Set,
    ast.And, ast.Or, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
)
EXCEPTIONS = {'ValueError', 'TypeError', 'RuntimeError', 'AssertionError', 'ZeroDivisionError', 'IndexError', 'KeyError', 'OverflowError', 'FileNotFoundError', 'RecursionError'}
BUILTINS = {'abs', 'min', 'max', 'range', 'sum', 'reversed', 'len', 'all', 'any', 'ord', 'chr', 'str', 'int', 'hash', 'print', 'open'}


class Program:
    def __init__(self, source, entry=None, parameter_types=None, files=None):
        file_model.validate(files)
        self.files = None if files is None else dict(files)
        self.tree = ast.parse(source)
        self.os_imported = any(isinstance(n, ast.Import) and any(a.name == 'os' and a.asname is None for a in n.names) for n in self.tree.body)
        compile(self.tree, '<analysis>', 'exec')  # Check scoping and syntax without executing source.
        # Modeled module identities and builtin lookup must survive module setup.
        for statement in self.tree.body:
            if isinstance(statement, (ast.FunctionDef, ast.ClassDef)):
                bindings = {statement.name}
                nodes = []
            else:
                nodes = list(ast.walk(statement))
                bindings = {n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
            if '__builtins__' in bindings:
                fail(statement, 'module rebinds the builtin namespace')
            modeled_modules = {'sys', 'os'}
            if bindings & modeled_modules:
                fail(statement, 'module rebinds a modeled module name')
            for node in nodes:
                if isinstance(node, (ast.Attribute, ast.Subscript)) and isinstance(node.ctx, ast.Store):
                    root = node
                    while isinstance(root, (ast.Attribute, ast.Subscript)):
                        root = root.value
                    if isinstance(root, ast.Name) and root.id in modeled_modules | {'__builtins__'}:
                        fail(node, 'module mutates a modeled namespace')
        self.metadata_types = normalize_metadata(self.tree)
        self.classes = {n.name: n for n in self.tree.body if isinstance(n, ast.ClassDef) and (length_class(n) is not None or dictionary_class(n) is not None)}
        class_names = [n.name for n in self.tree.body if isinstance(n, ast.ClassDef)]
        if len(class_names) != len(set(class_names)):
            raise Unsupported('Duplicate class definitions are unsupported')
        self.sys_imports = {alias.name for n in self.tree.body if isinstance(n, ast.Import) for alias in n.names if alias.name == 'sys' and alias.asname is None}
        self.functions = {}
        for node in self.tree.body:
            if isinstance(node, ast.FunctionDef):
                if node.name in self.functions:
                    fail(node, 'duplicate function definition')
                if node.name in BUILTINS | EXCEPTIONS:
                    fail(node, 'function name shadows a modeled builtin')
                self.functions[node.name] = node
        self.constants = {}
        self.constant_nodes = []
        assigned = set()
        preceding_definitions = set()
        for node in self.tree.body:
            if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                preceding_definitions.add(node.name)
            if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
                key = node.targets[0].id
                self.sys_imports.discard(key)
                if key in assigned:
                    self.constants.pop(key, None)
                    continue
                assigned.add(key)
                try:
                    from .constants import read, allowed
                    if isinstance(node.value, ast.Call) and 'dict' in preceding_definitions:
                        continue
                    value = read(node.value)
                except (ValueError, TypeError, SyntaxError):
                    continue
                if allowed(value):
                    self.constants[key] = value
                    self.constant_nodes.append(node)
        if set(self.constants) & set(self.functions):
            raise Unsupported('Module assignment conflicts with a function definition')
        if any(not isinstance(n, (ast.FunctionDef, ast.Import, ast.ImportFrom, ast.Assign)) and not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)) for n in self.tree.body):
            self.constants = {}
        if any(isinstance(n, ast.Assign) and (len(n.targets) != 1 or not isinstance(n.targets[0], ast.Name)) for n in self.tree.body):
            self.constants = {}
        if set(self.classes) & (set(self.functions) | set(self.constants)):
            raise Unsupported('Modeled class name is reassigned')
        if set(self.classes) & (BUILTINS | EXCEPTIONS | {'dict'}):
            raise Unsupported('Modeled class name shadows a builtin')
        if any(dictionary_class(c) is not None for c in self.classes.values()) and 'dict' in set(self.functions) | set(self.constants):
            raise Unsupported('Modeled dictionary class requires the builtin dict')
        self.validated = set()
        self.overrides = {entry: parameter_types or {}}
        self.signatures = {}

    def signature(self, name):
        if name not in self.signatures:
            self.signatures[name] = signature(self.functions[name], {**self.metadata_types.get(name, {}), **self.overrides.get(name, {})}, self.functions)
        return self.signatures[name]

    def validate(self, name, stack=()):
        if name in stack:
            return
        if name in self.validated:
            return
        if name not in self.functions:
            raise Unsupported(f'Function {name!r} was not found')
        fn = self.functions[name]
        if self.os_imported and 'os' in set(self.functions) | set(self.constants) | set(self.classes):
            fail(fn, 'os module name is reassigned')
        if fn.decorator_list or fn.args.posonlyargs or fn.args.kwonlyargs or fn.args.vararg or fn.args.kwarg or fn.args.defaults:
            fail(fn, 'only plain positional parameters without decorators are supported')
        spec = self.signature(name) if name in self.overrides else [(arg.arg, None) for arg in fn.args.args]
        reserved = BUILTINS | EXCEPTIONS | set(self.functions) | self.sys_imports | {'__builtins__', file_model.STATE} | ({'os'} if self.os_imported else set())
        if any(name in reserved for name, _ in spec):
            fail(fn, 'parameter shadows a function or builtin')
        for node in ast.walk(fn):
            if isinstance(node, ast.Name) and node.id == file_model.STATE:
                fail(node, 'reserved internal file-state name')
            if not isinstance(node, ALLOWED_NODES):
                fail(node, f'{type(node).__name__} is unsupported')
            if isinstance(node, ast.FunctionDef) and node is not fn:
                fail(node, 'nested functions are unsupported')
            if isinstance(node, ast.Name) and node.id in EXCEPTIONS | set(self.functions) | self.sys_imports | ({'os'} if self.os_imported else set()):
                if isinstance(node.ctx, ast.Store):
                    fail(node, 'assignment shadows a function or builtin')
            if isinstance(node, ast.Constant) and type(node.value) not in (int, bool, str, type(None)):
                fail(node, 'only integer, boolean, None and literal messages are supported')
            if isinstance(node, ast.Assert) and node.msg is not None:
                if not isinstance(node.msg, ast.Constant) or not isinstance(node.msg.value, str):
                    fail(node, 'assert messages must be literal strings')
            if isinstance(node, ast.Call):
                if node.keywords:
                    fail(node, 'keyword calls are unsupported')
                if isinstance(node.func, ast.Attribute):
                    if file_model.exists_node(node.func):
                        if self.files is None:
                            fail(node, 'file operations require an explicit initial file environment')
                        continue
                    if node.func.attr not in ('keys', 'has_key', 'readline', 'write', 'close', 'startswith', 'endswith', 'find', 'replace', 'count', 'lower', 'upper', 'swapcase', 'strip', 'lstrip', 'rstrip', 'join', 'isdigit', 'isalpha', 'isalnum', 'isspace'):
                        fail(node, 'unsupported string method')
                    continue
                if not isinstance(node.func, ast.Name):
                    fail(node, 'only named calls and modeled string methods are supported')
                target = node.func.id
                if target in self.constants:
                    fail(node, 'calling a module constant is unsupported')
                if target in self.functions:
                    self.validate(target, stack + (name,))
                elif target not in BUILTINS | EXCEPTIONS | set(self.classes):
                    fail(node, f'call to {target!r} is unsupported')
        self.validated.add(name)

    def replay_source(self, name):
        self.validate(name)
        # Only validated reachable definitions are included. Module-level code is ignored.
        definitions = [copy.deepcopy(self.functions[n]) for n in sorted(self.validated)]
        for fn in definitions:
            fn.returns = None
            for arg in fn.args.args:
                arg.annotation = None
        assignments = []
        for key, value in self.constants.items():
            assignment = ast.parse(f'{key} = {value!r}').body[0]
            assignments.append(assignment)
        tree = ast.Module(body=[copy.deepcopy(c) for c in self.classes.values()] + assignments + definitions, type_ignores=[])
        class Constants(ast.NodeTransformer):
            def visit_Attribute(inner, node):
                if isinstance(node.value, ast.Name) and node.value.id == 'sys' and node.attr == 'maxsize' and 'sys' in self.sys_imports:
                    return ast.copy_location(ast.Constant(value=sys.maxsize), node)
                return inner.generic_visit(node)
        return ast.unparse(ast.fix_missing_locations(Constants().visit(tree)))


class Executor:
    def __init__(self, program, options, domain=True):
        self.program = program
        self.options = options
        self.domain = domain
        self.solver = z3.Solver()
        self.solver.set(timeout=options.timeout)
        self.solver.add(domain)
        self.stats = {'states': 0, 'solver_checks': 0, 'pruned': 0, 'merged': 0,
                      'summary_builds': 0, 'summary_hits': 0,
                      'loop_summaries': 0, 'loop_proof_checks': 0, 'call_cutoffs': 0, 'sequence_elements': 0}
        self.cache = {}
        self.call_stack = []
        self.loop_proofs = []
        self.kernel_proofs = []
        self.truncated = []
        self.pending_truncations = []
        self.pending_errors = []
        self.assumptions_only = False
        self.evaluation_guard = z3.BoolVal(True)
        self.summary_context = z3.BoolVal(True)
        self.implicit_frames = 0

    def feasible(self, guard):
        simplified = z3.simplify(guard)
        if z3.is_false(simplified):
            self.stats['pruned'] += 1
            return False
        if not self.options.prune:
            return True
        self.stats['solver_checks'] += 1
        self.solver.push()
        try:
            self.solver.add(guard)
            result = self.solver.check()
        finally:
            self.solver.pop()
        if result == z3.unsat:
            self.stats['pruned'] += 1
            return False
        return True  # Unknown cannot justify pruning.

    reject = staticmethod(fail)

    def sequence_element(self):
        self.stats['sequence_elements'] += 1
        if self.stats['sequence_elements'] > self.options.max_states:
            raise LimitReached('Sequence expansion budget exceeded')

    def integer(self, value, node):
        if z3.is_bool(value):
            return z3.If(value, 1, 0)
        if not z3.is_int(value):
            fail(node, 'an integer operand is required')
        return value

    def boolean(self, value, node):
        if not z3.is_bool(value):
            fail(node, 'a boolean operand is required')
        return value

    def truthy(self, value, node):
        if isinstance(value, (Mapping, IntegerSet, tuple)):
            return z3.BoolVal(bool(value if isinstance(value, tuple) else value.items))
        if isinstance(value, z3.SeqRef):
            return z3.Length(value) != 0
        if z3.is_int(value):
            return value != 0
        return self.boolean(value, node)

    def range_spec(self, node, env, path=True):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == 'reversed' and len(node.args) == 1 and not node.keywords):
            start, stop, step = self.range_spec(node.args[0], env, path)
            count = range_length(start, stop, step)
            return start + (count - 1) * step, start - step, -step
        if (not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name)
                or node.func.id != 'range' or node.keywords or not 1 <= len(node.args) <= 3):
            fail(node, 'expected range or reversed(range(...))')
        args = [self.integer(self.expression(arg, env, path), node) for arg in node.args]
        start, stop = (z3.IntVal(0), args[0]) if len(args) == 1 else args[:2]
        step = z3.simplify(args[2]) if len(args) == 3 else z3.IntVal(1)
        if not z3.is_int_value(step) or step.as_long() == 0:
            fail(node, 'range step must be a nonzero constant')
        return start, stop, step.as_long()

    def expression(self, node, env, path=True, defer_xor=False):
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == 'sys' and node.attr == 'maxsize' and 'sys' in self.program.sys_imports:
            return z3.IntVal(sys.maxsize)
        if isinstance(node, ast.Constant):
            if type(node.value) is bool:
                return z3.BoolVal(node.value)
            if type(node.value) is int:
                return z3.IntVal(node.value)
            if type(node.value) is str:
                if not node.value.isascii():
                    fail(node, 'string expressions currently require ASCII literals')
                return literal(node.value)
        if isinstance(node, ast.Name):
            if node.id in env:
                value = env[node.id]
                return value.force(self, ast.BinOp(op=ast.BitXor()), path) if isinstance(value, XorValue) and not defer_xor else value
            if node.id in self.program.constants:
                from .constants import symbolic
                return symbolic(self.program.constants[node.id])
        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.Not, ast.USub, ast.UAdd, ast.Invert)):
                fail(node, 'unsupported unary operator')
            value = self.expression(node.operand, env, path)
            if isinstance(node.op, ast.Not):
                return z3.Not(self.truthy(value, node))
            value = self.integer(value, node)
            if isinstance(node.op, ast.Invert):
                return -value - 1
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.Dict):
            items = []
            for key, val in zip(node.keys, node.values):
                if key is None:
                    fail(node, 'dictionary unpacking is unsupported')
                k = z3.simplify(self.expression(key, env, path))
                v = self.expression(val, env, path)
                if not z3.is_int_value(k) or not z3.is_int(v):
                    fail(node, 'local dictionaries require constant integer keys and integer values')
                for index, (a, _) in enumerate(items):
                    if a.as_long() == k.as_long():
                        items[index] = (k, v)
                        break
                else:
                    items.append((k, v))
            return Mapping(tuple(items), writable=True)
        if isinstance(node, ast.List):
            return sequences.literal(self, node.elts, env, path)
        if isinstance(node, ast.ListComp):
            return sequences.comprehension(self, node, env, path)
        if isinstance(node, ast.Subscript):
            container = self.expression(node.value, env, path)
            if isinstance(container, DictionaryInput):
                key = self.integer(self.expression(node.slice, env, path), node)
                self.pending_errors.append((z3.And(path, z3.Not(container.contains(key))), 'KeyError'))
                return container.lookup(key)
            if isinstance(container, Mapping):
                key = self.integer(self.expression(node.slice, env, path), node)
                found = z3.Or(*[key == k for k, _ in container.items])
                self.pending_errors.append((z3.And(path, z3.Not(found)), 'KeyError'))
                result = z3.IntVal(0)
                for k, v in reversed(container.items):
                    result = z3.If(key == k, v, result)
                return result
            if isinstance(container, IntegerSet):
                fail(node, 'sets do not support indexing')
            return subscript(self, node, env, path, container)
        if isinstance(node, ast.Tuple):
            return tuple(self.expression(element, env, path) for element in node.elts)
        if isinstance(node, ast.BoolOp):
            value = self.expression(node.values[0], env, path)
            for operand in node.values[1:]:
                truth = self.truthy(value, node)
                selected = truth if isinstance(node.op, ast.And) else z3.Not(truth)
                following = self.expression(operand, env, z3.And(path, selected))
                if not isinstance(following, z3.ExprRef) or following.sort() != value.sort():
                    fail(node, 'and/or operands must share one scalar type')
                value = z3.If(truth, following, value) if isinstance(node.op, ast.And) else z3.If(truth, value, following)
            return value
        if isinstance(node, ast.IfExp):
            guard = self.truthy(self.expression(node.test, env, path), node)
            yes = self.expression(node.body, env, z3.And(path, guard))
            no = self.expression(node.orelse, env, z3.And(path, z3.Not(guard)))
            if not isinstance(yes, z3.ExprRef) or not isinstance(no, z3.ExprRef) or yes.sort() != no.sort():
                fail(node, 'conditional expression branches must have the same scalar type')
            return z3.If(guard, yes, no)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitXor):
            left = self.expression(node.left, env, path, defer_xor=True)
            right = self.expression(node.right, env, path, defer_xor=True)
            if z3.is_bool(left) and z3.is_bool(right):
                return z3.Xor(left, right)
            left = left if isinstance(left, XorValue) else self.integer(left, node)
            right = right if isinstance(right, XorValue) else self.integer(right, node)
            from .bitwise import xor
            result = xor(left, right)
            return result if defer_xor else result.force(self, node, path)
        if isinstance(node, ast.BinOp):
            left = self.expression(node.left, env, path)
            right = self.expression(node.right, env, path)
            if isinstance(node.op, ast.Add) and isinstance(left, z3.SeqRef) and isinstance(right, z3.SeqRef) and left.sort() == right.sort():
                return z3.Concat(left, right)
            if isinstance(node.op, ast.Mult):
                if isinstance(left, z3.SeqRef) and z3.is_int(right):
                    return sequences.repeat(self, node, left, right, path)
                if z3.is_int(left) and isinstance(right, z3.SeqRef):
                    return sequences.repeat(self, node, right, left, path)
            if isinstance(node.op, (ast.BitAnd, ast.BitOr, ast.BitXor)) and z3.is_bool(left) and z3.is_bool(right):
                return z3.And(left, right) if isinstance(node.op, ast.BitAnd) else z3.Or(left, right) if isinstance(node.op, ast.BitOr) else z3.Xor(left, right)
            left = self.integer(left, node)
            right = self.integer(right, node)
            if isinstance(node.op, (ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift)):
                from .bitwise import operation
                return operation(self, node, left, right, path)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Pow):
                exponent = z3.simplify(right)
                if not z3.is_int_value(exponent) or not 0 <= exponent.as_long() <= 16:
                    fail(node, 'power requires a constant integer exponent between 0 and 16')
                value = z3.IntVal(1)
                for _ in range(exponent.as_long()):
                    value = value * left
                return value
            if isinstance(node.op, (ast.FloorDiv, ast.Mod)):
                self.pending_errors.append((z3.And(path, right == 0), 'ZeroDivisionError'))
                if isinstance(node.op, ast.FloorDiv):
                    return floor_divide(left, right)
                return z3.If(right > 0, left % right, -((-left) % (-right)))
            fail(node, 'unsupported arithmetic operator')
        if isinstance(node, ast.Compare):
            left = self.expression(node.left, env, path)
            results = []
            for op, operand in zip(node.ops, node.comparators):
                membership = isinstance(op, (ast.In, ast.NotIn))
                if membership and isinstance(operand, (ast.List, ast.Tuple)):
                    choices = [self.expression(element, env, z3.And(path, *results)) for element in operand.elts]
                    if not isinstance(left, z3.ExprRef) or any(not isinstance(value, z3.ExprRef) or value.sort() != left.sort() for value in choices):
                        fail(node, 'literal membership requires matching scalar types')
                    result = z3.Or(*[left == value for value in choices])
                    right = choices[-1] if choices else left
                else:
                    right = self.expression(operand, env, z3.And(path, *results))
                    if membership and isinstance(right, DictionaryInput):
                        result = right.contains(self.integer(left, node))
                        results.append(z3.Not(result) if isinstance(op, ast.NotIn) else result)
                        left = right
                        continue
                    if isinstance(left, DictionaryInput) or isinstance(right, DictionaryInput):
                        symbolic, finite = (left, right) if isinstance(left, DictionaryInput) else (right, left)
                        if not isinstance(finite, Mapping) or not isinstance(op, (ast.Eq, ast.NotEq)):
                            fail(node, 'dictionary comparison requires a finite integer dictionary and == or !=')
                        result = symbolic.equals(finite)
                        results.append(z3.Not(result) if isinstance(op, ast.NotEq) else result)
                        left = right
                        continue
                    if membership and isinstance(right, (Mapping, IntegerSet)):
                        keys = [k for k, _ in right.items] if isinstance(right, Mapping) else right.items
                        from .constants import sequence
                        right = sequence(keys)
                    if not isinstance(left, z3.ExprRef) or not isinstance(right, z3.ExprRef):
                        fail(node, 'comparison needs scalar operands')
                    if (z3.is_int(left) or z3.is_bool(left)) and (z3.is_int(right) or z3.is_bool(right)) and left.sort() != right.sort():
                        left, right = self.integer(left, node), self.integer(right, node)
                    if membership:
                        if string_value(left) and string_value(right):
                            result = z3.Contains(right, left)
                        elif z3.is_int(left) and sequences.integer_sequence(right):
                            result = z3.Contains(right, z3.Unit(left))
                        else:
                            fail(node, 'membership requires strings or integer lists')
                if membership:
                    if isinstance(op, ast.NotIn):
                        result = z3.Not(result)
                elif left.sort() != right.sort():
                    fail(node, 'comparison operands must have the same type')
                elif isinstance(op, ast.Eq):
                    result = left == right
                elif isinstance(op, ast.NotEq):
                    result = left != right
                else:
                    left, right = self.integer(left, node), self.integer(right, node)
                    operations = {ast.Lt: lambda: left < right, ast.LtE: lambda: left <= right,
                                  ast.Gt: lambda: left > right, ast.GtE: lambda: left >= right}
                    if type(op) not in operations:
                        fail(node, 'unsupported comparison operator')
                    result = operations[type(op)]()
                results.append(result)
                left = right
            return z3.And(*results)
        if isinstance(node, ast.Call) and node.keywords:
            fail(node, 'keyword calls are unsupported')
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if self.assumptions_only:
                fail(node, 'method calls are unsupported in input constraints')
            if file_model.exists_node(node.func):
                return file_model.exists(self, node, env)
            receiver = self.expression(node.func.value, env, path)
            if isinstance(receiver, file_model.FileHandle):
                return file_model.method(self, node, env, path, receiver)
            if isinstance(receiver, Mapping) and receiver.legacy_has_key and node.func.attr == 'has_key' and len(node.args) == 1:
                key = self.integer(self.expression(node.args[0], env, path), node)
                return z3.Or(*[key == k for k, _ in receiver.items])
            if isinstance(receiver, Mapping) and node.func.attr == 'keys' and not node.args:
                from .constants import sequence
                return sequence([k for k, _ in receiver.items])
            if sequences.integer_sequence(receiver) and node.func.attr == 'count' and len(node.args) == 1:
                needle = self.expression(node.args[0], env, path)
                return sequences.count(self, node, receiver, needle, path)
            return method(self, node, env, path, receiver)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if self.assumptions_only and node.func.id != 'len':
                fail(node, 'calls are unsupported in input constraints')
            target = node.func.id
            if target in env:
                fail(node, 'calling a local value is unsupported')
            if target == 'open':
                return file_model.open_file(self, node, env, path)
            if target in self.program.classes and len(node.args) == 1:
                if dictionary_class(self.program.classes[target]) is not None:
                    initial = self.expression(node.args[0], env, path)
                    if not isinstance(initial, Mapping):
                        fail(node, 'modeled dictionary constructor requires an integer dictionary')
                    return Mapping(initial.items, writable=True, legacy_has_key=True)
                return LengthObject(self.integer(self.expression(node.args[0], env, path), node))
            if target == 'len' and len(node.args) == 1:
                value = self.expression(node.args[0], env, path)
                if isinstance(value, LengthObject):
                    self.pending_errors.append((z3.And(path, value.value < 0), 'ValueError'))
                    self.pending_errors.append((z3.And(path, value.value > sys.maxsize), 'OverflowError'))
                    return value.value
                if isinstance(value, (Mapping, IntegerSet, tuple)):
                    return z3.IntVal(len(value if isinstance(value, tuple) else value.items))
                if not isinstance(value, z3.SeqRef):
                    fail(node, 'len requires a string or integer list')
                return z3.Length(value)
            if target in ('sum', 'all', 'any') and len(node.args) == 1 and isinstance(node.args[0], (ast.ListComp, ast.GeneratorExp)):
                return sequences.generator_fold(self, node.args[0], env, path, target)
            if target == 'sum' and node.args and len(node.args) <= 2 and isinstance(node.args[0], ast.Call) and isinstance(node.args[0].func, ast.Name) and node.args[0].func.id in ('range', 'reversed'):
                start, stop, step = self.range_spec(node.args[0], env, path)
                count = range_length(start, stop, step)
                initial = self.expression(node.args[1], env, path) if len(node.args) == 2 else z3.IntVal(0)
                if z3.is_bool(initial):
                    fail(node, 'sum with a bool initial value can preserve bool on empty input; use an explicit int conversion')
                initial = self.integer(initial, node)
                return initial + count * (2 * start + (count - 1) * step) / 2
            if target == 'int' and len(node.args) == 1:
                inner = node.args[0]
                if isinstance(inner, ast.BinOp) and isinstance(inner.op, ast.Div):
                    left = self.integer(self.expression(inner.left, env, path), node)
                    right = z3.simplify(self.integer(self.expression(inner.right, env, path), node))
                    if not z3.is_int_value(right) or right.as_long() <= 0 or right.as_long() > 2**52 or right.as_long() & (right.as_long() - 1):
                        fail(node, 'int(a / b) currently requires a positive constant power-of-two divisor')
                    from .semantics import FLOAT_DIV, overflow_limit
                    limit = overflow_limit(right.as_long())
                    self.pending_errors.append((z3.And(path, z3.Or(left <= -limit, left >= limit)), 'OverflowError'))
                    return FLOAT_DIV(left, right)
                if (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name) and inner.func.id == 'str'
                        and len(inner.args) == 1 and not inner.keywords and isinstance(inner.args[0], ast.Name)):
                    original = env.get(inner.args[0].id)
                    if z3.is_int(original):
                        return original
            args = [self.expression(arg, env, path) for arg in node.args]
            if target == 'hash' and len(args) == 1:
                value = self.integer(args[0], node)
                hashed = z3.If(value < 0, -((-value) % sys.hash_info.modulus), value % sys.hash_info.modulus)
                return z3.If(hashed == -1, -2, hashed)
            if target == 'ord' and len(args) == 1:
                if not string_value(args[0]):
                    fail(node, 'ord requires a string')
                self.pending_errors.append((z3.And(path, z3.Length(args[0]) != 1), 'TypeError'))
                return z3.StrToCode(args[0])
            if target == 'chr' and len(args) == 1:
                value = self.integer(args[0], node)
                self.pending_errors.append((z3.And(path, z3.Or(value < 0, value > 0x10ffff)), 'ValueError'))
                self.pending_truncations.append(z3.And(path, value >= 128, value <= 0x10ffff))
                return z3.StrFromCode(value)
            if target == 'str' and len(args) == 1:
                value = args[0]
                if string_value(value):
                    return value
                if z3.is_bool(value):
                    return z3.If(value, literal('True'), literal('False'))
                self.integer(value, node)
                return z3.If(value < 0, z3.Concat(literal('-'), z3.IntToStr(-value)), z3.IntToStr(value))
            if target == 'int' and len(args) == 1:
                value = args[0]
                if z3.is_int(value):
                    return value
                if z3.is_bool(value):
                    return z3.If(value, 1, 0)
                if not string_value(value):
                    fail(node, 'int supports numeric scalars or decimal strings')
                simplified = z3.simplify(value)
                if z3.is_string_value(simplified):
                    try:
                        return z3.IntVal(int(simplified.as_string()))
                    except ValueError:
                        self.pending_errors.append((path, 'ValueError'))
                        return z3.IntVal(0)
                negative = z3.PrefixOf(literal('-'), value)
                signed = z3.Or(negative, z3.PrefixOf(literal('+'), value))
                digits = z3.If(signed, z3.SubString(value, 1, z3.Length(value)), value)
                supported = z3.InRe(digits, z3.Plus(z3.Range('0', '9')))
                self.pending_truncations.append(z3.And(path, z3.Not(supported)))
                number = z3.StrToInt(digits)
                return z3.If(negative, -number, number)
            if target in ('sum', 'min', 'max', 'all', 'any') and args and sequences.integer_sequence(args[0]):
                if len(args) > (2 if target == 'sum' else 1):
                    fail(node, 'unsupported aggregate arity')
                if target == 'sum' and len(args) == 2 and z3.is_bool(args[1]):
                    fail(node, 'sum with a bool initial value can preserve bool on empty input; use an explicit int conversion')
                initial = self.integer(args[1], node) if len(args) == 2 else z3.BoolVal(target == 'all') if target in ('all', 'any') else z3.IntVal(0)
                return sequences.aggregate(self, node, args[0], target, path, initial)
            if target == 'abs' and len(args) == 1:
                value = self.integer(args[0], node)
                return z3.If(value >= 0, value, -value)
            if target in ('min', 'max') and len(args) == 2:
                if not all(isinstance(arg, z3.ExprRef) for arg in args) or args[0].sort() != args[1].sort():
                    fail(node, 'min/max with mixed operand types is unsupported; selected operand types must be preserved')
                left, right = [self.integer(arg, node) for arg in args]
                return z3.If(left <= right if target == 'min' else left >= right, args[0], args[1])
            return self.call(target, args, node, path)
        fail(node, 'unsupported expression or undefined variable')

    def call(self, name, args, node, path=True):
        if name not in self.program.functions:
            fail(node, f'call to {name!r} is unsupported here')
        fn = self.program.functions[name]
        spec = []
        def kind(value):
            if isinstance(value, DictionaryInput):
                fail(node, 'passing an arbitrary input dictionary to helpers is unsupported')
            if isinstance(value, tuple):
                return tuple(kind(v) for v in value)
            if sequences.integer_sequence(value):
                return 'list[int]'
            if string_value(value):
                return 'str'
            return 'bool' if z3.is_bool(value) else 'int'
        for formal, actual in zip(fn.args.args, args):
            if formal.annotation is not None and annotation_kind(formal.annotation) is None:
                fail(formal, 'unsupported helper parameter annotation')
            declared = annotation_kind(formal.annotation) or self.program.overrides.get(name, {}).get(formal.arg)
            spec.append((formal.arg, declared or kind(actual)))
        if len(args) != len(fn.args.args):
            fail(node, 'wrong number of call arguments')
        for index, (arg, (_, kind)) in enumerate(zip(args, spec)):
            if isinstance(kind, tuple):
                if not isinstance(arg, tuple):
                    fail(node, 'a tuple argument is required')
            elif kind == 'list[int]':
                if not sequences.integer_sequence(arg):
                    fail(node, 'an integer list argument is required')
            elif kind == 'str':
                if not string_value(arg):
                    fail(node, 'a string argument is required')
            else:
                if kind == 'int' and z3.is_bool(arg):
                    fail(node, 'bool arguments to integer-typed helpers require an explicit int conversion')
                args[index] = (self.integer if kind == 'int' else self.boolean)(arg, node)
        if self.options.accelerate:
            from .kernels import summarize as summarize_kernel
            result = summarize_kernel(self, fn, args, path)
            if result is not None:
                return result
        if len(self.call_stack) >= self.options.call_bound:
            self.stats['call_cutoffs'] += 1
            self.pending_truncations.append(path)
            return self.placeholder(fn, dict(spec))
        specialize = any(isinstance(n, (ast.While, ast.For, ast.BitAnd, ast.BitOr, ast.BitXor, ast.LShift, ast.RShift)) for n in ast.walk(fn))
        def shape_key(value):
            return tuple(shape_key(v) for v in value) if isinstance(value, tuple) else value.sexpr()
        context = z3.simplify(z3.And(self.summary_context, self.evaluation_guard, path)) if specialize else z3.BoolVal(True)
        if specialize and not self.feasible(context):
            return self.placeholder(fn, dict(spec))
        specialized_arguments = tuple(shape_key(a) for a in args) if specialize else ()
        constant_sequences = {i: arg for i, arg in enumerate(args) if isinstance(arg, z3.SeqRef) and not get_vars(arg)}
        cache_key = (name, self.options.call_bound - len(self.call_stack), tuple(t for _, t in spec), tuple((i, arg.sexpr()) for i, arg in constant_sequences.items()), specialized_arguments, context.sexpr() if specialize else None, self.implicit_frames)
        if self.options.summaries and cache_key in self.cache:
            self.stats['summary_hits'] += 1
            summary = self.cache[cache_key]
        else:
            self.stats['summary_builds'] += 1
            def fresh(t, n):
                if isinstance(t, tuple):
                    return tuple(fresh(part, n) for part in t)
                return z3.FreshConst({'int': z3.IntSort(), 'bool': z3.BoolSort(), 'str': z3.StringSort(), 'list[int]': sequences.INT_SEQUENCE}[t], prefix=n)
            formal = [args[i] if specialize else constant_sequences[i] if i in constant_sequences else fresh(t, n) for i, (n, t) in enumerate(spec)]
            previous = self.truncated
            previous_pending = self.pending_truncations
            previous_errors = self.pending_errors
            self.truncated = []
            previous_context = self.summary_context
            if specialize:
                self.solver.push()
                self.solver.add(context)
                self.summary_context = context
            try:
                outcomes = self.function(fn, dict(zip([n for n, _ in spec], formal)))
                uncovered = z3.simplify(z3.Or(*self.truncated))
                regions = [] if z3.is_false(uncovered) else [uncovered]
                summary = Summary(formal, outcomes, regions)
            finally:
                if specialize:
                    self.solver.pop()
                    self.summary_context = previous_context
                self.truncated = previous
                self.pending_truncations = previous_pending
                self.pending_errors = previous_errors
            if self.options.summaries:
                self.cache[cache_key] = summary
        if not summary.outcomes and summary.truncated:
            raise LimitReached('Helper has no completed return within the loop bound')
        if not summary.outcomes or any(out.kind != 'return' and not (out.kind == 'exception' and out.value in EXCEPTIONS) for out in summary.outcomes):
            fail(node, 'helpers require one scalar return type or modeled exceptions')
        normal = [out for out in summary.outcomes if out.kind == 'return']
        if any(not isinstance(out.value, z3.ExprRef) for out in normal):
            fail(node, 'tuple-returning helpers are not yet supported')
        sorts = {out.value.sort().sexpr() for out in normal}
        if len(sorts) > 1:
            fail(node, 'helper returns must share one type')
        def flatten_pair(formal, actual):
            if isinstance(formal, tuple):
                return [pair for a, b in zip(formal, actual) for pair in flatten_pair(a, b)]
            return [(formal, actual)]
        substitutions = [pair for a, b in zip(summary.parameters, args) for pair in flatten_pair(a, b)]
        def substitute(value):
            return z3.simplify(z3.substitute(value, *substitutions)) if substitutions else value
        # Guard helper coverage with the actual evaluation context of this call.
        self.pending_truncations.extend(z3.And(path, substitute(guard)) for guard in summary.truncated)
        self.pending_errors.extend((z3.And(path, substitute(out.guard)), out.value) for out in summary.outcomes if out.kind == 'exception')
        if not normal:
            return self.placeholder(fn, dict(spec))  # Every completed call raises; this value is unreachable.
        value = substitute(normal[-1].value)
        for outcome in reversed(normal[:-1]):
            value = z3.If(substitute(outcome.guard), substitute(outcome.value), value)
        return value

    def placeholder(self, fn, parameters=None):
        kinds = set()
        annotated = annotation_kind(fn.returns)
        if annotated:
            kinds.add(annotated)
        parameters = dict(self.program.signature(fn.name)) if parameters is None else parameters
        for node in ast.walk(fn):
            if isinstance(node, ast.Return):
                if isinstance(node.value, ast.Constant):
                    kinds.add(type(node.value.value).__name__)
                elif isinstance(node.value, ast.Name) and node.value.id in parameters:
                    kinds.add(parameters[node.value.id])
                elif isinstance(node.value, ast.List):
                    kinds.add('list[int]')
                elif isinstance(node.value, ast.Compare):
                    kinds.add('bool')
        if kinds == {'list[int]'}:
            return sequences.empty()
        if kinds == {'str'}:
            return z3.StringVal('')
        if kinds == {'bool'}:
            return z3.BoolVal(False)
        return z3.IntVal(0)

    def flush_errors(self, node, state, outcomes):
        for guard, kind in self.pending_errors:
            guard = z3.simplify(z3.And(guard))
            if z3.is_false(guard):
                continue
            outcomes.append(Outcome(z3.And(state.guard, guard), kind, 'exception', node.lineno))
            state.guard = z3.And(state.guard, z3.Not(guard))

    def evaluate(self, node, state, outcomes, defer_xor=False):
        self.pending_truncations = []
        self.pending_errors = []
        previous_guard = self.evaluation_guard
        self.evaluation_guard = state.guard
        try:
            value = self.expression(node, state.env, defer_xor=defer_xor)
        finally:
            self.evaluation_guard = previous_guard
        for guard in self.pending_truncations:
            self.truncated.append(z3.And(state.guard, guard))
        self.flush_errors(node, state, outcomes)
        return value

    def bind(self, target, value, env):
        if isinstance(target, ast.Tuple):
            if not isinstance(value, tuple) or len(target.elts) != len(value):
                fail(target, 'tuple unpacking requires matching lengths')
            for element, item in zip(target.elts, value):
                self.bind(element, item, env)
        elif isinstance(target, ast.Name) and isinstance(value, Mapping):
            if value.writable and any(v is value and key != target.id for key, v in env.items()):
                fail(target, 'mutable dictionary aliases are unsupported')
            env[target.id] = value
        elif isinstance(target, ast.Subscript) and isinstance(target.value, ast.Name):
            container = env.get(target.value.id)
            if not isinstance(container, Mapping) or not container.writable:
                fail(target, 'mutation requires a fresh local dictionary')
            try:
                literal_key = ast.literal_eval(target.slice)
            except (ValueError, TypeError):
                fail(target, 'dictionary update keys must be integer literals')
            if type(literal_key) is not int:
                fail(target, 'dictionary update keys must be integer literals')
            key = z3.IntVal(literal_key)
            if not z3.is_int_value(key) or not z3.is_int(value):
                fail(target, 'dictionary updates require constant integer keys and integer values')
            entries = list(container.items)
            for index, (k, _) in enumerate(entries):
                if k.as_long() == key.as_long():
                    entries[index] = (key, value)
                    break
            else:
                entries.append((key, value))
            env[target.value.id] = Mapping(tuple(entries), writable=True, legacy_has_key=container.legacy_has_key)
        elif isinstance(target, ast.Name) and isinstance(value, (z3.ExprRef, tuple, LengthObject, file_model.FileHandle, XorValue)):
            env[target.id] = value
        else:
            fail(target, 'only scalar locals and tuple unpacking are supported')

    def merge_states(self, states):
        if not self.options.merge or len(states) < 2:
            return states
        groups = {}
        for state in states:
            if any(not isinstance(v, z3.ExprRef) for v in state.env.values()):
                return states
            key = tuple(sorted((name, value.sort().sexpr()) for name, value in state.env.items()))
            groups.setdefault(key, []).append(state)
        result = []
        for group in groups.values():
            if len(group) == 1:
                result.extend(group)
                continue
            env = dict(group[-1].env)
            for state in reversed(group[:-1]):
                env = {name: z3.simplify(z3.If(state.guard, state.env[name], value)) for name, value in env.items()}
            result.append(State(env, z3.Or(*[state.guard for state in group])))
            self.stats['merged'] += len(group) - 1
        return result

    def block(self, statements, states, outcomes, in_loop=False):
        breaks, continues = [], []
        for node in statements:
            following = []
            for state in states:
                self.stats['states'] += 1
                if self.stats['states'] > self.options.max_states:
                    raise LimitReached('Symbolic state budget exceeded')
                if not self.feasible(state.guard):
                    continue
                state = State(dict(state.env), state.guard)
                if isinstance(node, ast.Return):
                    if node.value is None or (isinstance(node.value, ast.Constant) and node.value.value is None):
                        outcomes.append(Outcome(state.guard, None, 'none', node.lineno))
                    else:
                        value = self.evaluate(node.value, state, outcomes)
                        def supported_return(item):
                            return all(supported_return(part) for part in item) if isinstance(item, tuple) else isinstance(item, z3.ExprRef)
                        if not supported_return(value):
                            fail(node, 'unsupported nested return structure')
                        if not z3.is_false(z3.simplify(state.guard)):
                            outcomes.append(Outcome(state.guard, value, 'return', node.lineno))
                elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if not targets:
                        fail(node, 'assignment requires a target')
                    if node.value is None:
                        fail(node, 'annotation-only assignments are unsupported')
                    value_node = node.value
                    if isinstance(node, ast.AugAssign):
                        if not isinstance(node.target, ast.Name):
                            fail(node, 'in-place updates require a scalar local name')
                        if sequences.integer_sequence(state.env.get(node.target.id)):
                            fail(node, 'in-place list mutation is unsupported')
                        value_node = ast.copy_location(ast.BinOp(left=ast.Name(id=node.target.id, ctx=ast.Load()), op=node.op, right=node.value), node)
                    value = self.evaluate(value_node, state, outcomes, defer_xor=True)
                    for target in targets:
                        self.bind(target, value, state.env)
                    following.append(state)
                elif isinstance(node, ast.If):
                    guard = self.truthy(self.evaluate(node.test, state, outcomes), node)
                    branches = []
                    for body, condition in ((node.body, guard), (node.orelse, z3.Not(guard))):
                        live, escaped, repeated = self.block(body, [State(dict(state.env), z3.And(state.guard, condition))], outcomes, in_loop)
                        branches.extend(live)
                        breaks.extend(escaped)
                        continues.extend(repeated)
                    following.extend(self.merge_states(branches))
                elif isinstance(node, (ast.While, ast.For)):
                    following.extend(self.loop(node, state, outcomes))
                elif isinstance(node, (ast.Break, ast.Continue)):
                    if not in_loop:
                        fail(node, 'break/continue outside a loop')
                    (breaks if isinstance(node, ast.Break) else continues).append(state)
                elif isinstance(node, ast.Assert):
                    guard = self.truthy(self.evaluate(node.test, state, outcomes), node)
                    outcomes.append(Outcome(z3.And(state.guard, z3.Not(guard)), 'AssertionError', 'exception', node.lineno))
                    state.guard = z3.And(state.guard, guard)
                    following.append(state)
                elif isinstance(node, ast.Raise):
                    exception = node.exc
                    target = exception.func if isinstance(exception, ast.Call) else exception
                    if node.cause is not None or not isinstance(target, ast.Name) or target.id not in EXCEPTIONS:
                        fail(node, 'raise requires a modeled builtin exception')
                    if isinstance(exception, ast.Call) and (exception.keywords or len(exception.args) > 1 or any(not isinstance(a, ast.Constant) or not isinstance(a.value, str) for a in exception.args)):
                        fail(node, 'exception messages must be literal strings')
                    outcomes.append(Outcome(state.guard, target.id, 'exception', node.lineno))
                elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Attribute) and node.value.func.attr in ('readline', 'write', 'close'):
                    self.evaluate(node.value, state, outcomes)
                    following.append(state)
                elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call) and isinstance(node.value.func, ast.Name) and node.value.func.id == 'print':
                    if node.value.keywords:
                        fail(node, 'print keyword arguments are unsupported')
                    for argument in node.value.args:
                        value = self.evaluate(argument, state, outcomes)
                        if not isinstance(value, z3.ExprRef):
                            fail(node, 'print supports scalar arguments only')
                    following.append(state)
                elif isinstance(node, ast.Pass) or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str)):
                    following.append(state)
                else:
                    fail(node, 'unsupported statement')
            states = self.merge_states(following)
        return states, breaks, continues

    def loop(self, node, initial, outcomes):
        if node.orelse:
            fail(node, 'loop else clauses are unsupported')
        if self.options.accelerate:
            from .loops import summarize
            summary = summarize(self, node, initial)
            if summary is not None:
                self.stats['loop_summaries'] += 1
                self.loop_proofs.append(summary.certificate)
                return summary.states
        range_values = None
        sequence = None
        if isinstance(node, ast.For):
            if not isinstance(node.target, ast.Name):
                fail(node, 'range loop target must be a scalar local')
            self.pending_errors = []
            self.pending_truncations = []
            if isinstance(node.iter, ast.Call) and isinstance(node.iter.func, ast.Name) and node.iter.func.id in ('range', 'reversed'):
                start, stop, step = self.range_spec(node.iter, initial.env)
            else:
                sequence = self.expression(node.iter, initial.env)
                if not isinstance(sequence, z3.SeqRef):
                    fail(node, 'for requires range, string or integer list')
                start, stop, step = z3.IntVal(0), z3.Length(sequence), 1
            for guard in self.pending_truncations:
                self.truncated.append(z3.And(initial.guard, guard))
            self.flush_errors(node, initial, outcomes)
            step = z3.IntVal(step)
            range_values = (start, stop, step)
        active, exited = [initial], []
        for iteration in range(self.options.loop_bound + 1):
            next_active = []
            for state in active:
                if range_values is None:
                    guard = self.truthy(self.evaluate(node.test, state, outcomes), node)
                else:
                    start, stop, step = range_values
                    current = start + iteration * step
                    guard = current < stop if step.as_long() > 0 else current > stop
                leaving = State(dict(state.env), z3.And(state.guard, z3.Not(guard)))
                if self.feasible(leaving.guard):
                    exited.append(leaving)
                entering = State(dict(state.env), z3.And(state.guard, guard))
                if not self.feasible(entering.guard):
                    continue
                if iteration == self.options.loop_bound:
                    self.truncated.append(entering.guard)
                    continue
                if range_values is not None:
                    entering.env[node.target.id] = (z3.SubString(sequence, current, 1) if string_value(sequence) else sequence[current]) if sequence is not None else current
                live, breaks, continues = self.block(node.body, [entering], outcomes, True)
                exited.extend(breaks)
                next_active.extend(live + continues)
            active = self.merge_states(next_active)
            if not active:
                break
        return self.merge_states(exited)

    def function(self, fn, env):
        if not self.call_stack and self.program.files is not None:
            env[file_model.STATE] = file_model.initial(self.program.files)
        self.call_stack.append(fn.name)
        try:
            outcomes = []
            states, _, _ = self.block(fn.body, [State(env, z3.BoolVal(True))], outcomes)
            for state in states:
                if self.feasible(state.guard):
                    outcomes.append(Outcome(state.guard, None, 'none', fn.end_lineno))
            return outcomes
        finally:
            self.call_stack.pop()
