"""Typed symbolic execution with summaries, bounded loops and guarded state merging."""
import ast
import copy
from dataclasses import dataclass
from typing import Any, Dict, List

import z3

from .inference import infer_parameters, annotation_kind
from .numeric import floor_divide, range_length
from .strings import string_value, subscript, method, literal
from . import sequences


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
                fail(arg, 'supported parameter types are int, bool, str and list[int]')
            declared[arg.arg] = kind
        else:
            declared[arg.arg] = None
        if arg.arg in overrides:
            if overrides[arg.arg] not in ('int', 'bool', 'str', 'list[int]'):
                fail(arg, 'type overrides must be int, bool or str')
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
    ast.Add, ast.Sub, ast.Mult, ast.Pow, ast.FloorDiv, ast.Mod, ast.USub, ast.UAdd, ast.Not,
    ast.And, ast.Or, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE, ast.In, ast.NotIn,
)
EXCEPTIONS = {'ValueError', 'TypeError', 'RuntimeError', 'AssertionError', 'ZeroDivisionError', 'IndexError'}
BUILTINS = {'abs', 'min', 'max', 'range', 'sum', 'reversed', 'len', 'all', 'any', 'ord', 'chr', 'str', 'int'}


class Program:
    def __init__(self, source, entry=None, parameter_types=None):
        self.tree = ast.parse(source)
        compile(self.tree, '<analysis>', 'exec')  # Check scoping and syntax without executing source.
        self.functions = {}
        for node in self.tree.body:
            if isinstance(node, ast.FunctionDef):
                if node.name in self.functions:
                    fail(node, 'duplicate function definition')
                if node.name in BUILTINS | EXCEPTIONS:
                    fail(node, 'function name shadows a modeled builtin')
                self.functions[node.name] = node
        self.validated = set()
        self.overrides = {entry: parameter_types or {}}
        self.signatures = {}

    def signature(self, name):
        if name not in self.signatures:
            self.signatures[name] = signature(self.functions[name], self.overrides.get(name), self.functions)
        return self.signatures[name]

    def validate(self, name, stack=()):
        if name in stack:
            return
        if name in self.validated:
            return
        if name not in self.functions:
            raise Unsupported(f'Function {name!r} was not found')
        fn = self.functions[name]
        spec = self.signature(name)
        reserved = BUILTINS | EXCEPTIONS | set(self.functions) | {'__builtins__'}
        if any(name in reserved for name, _ in spec):
            fail(fn, 'parameter shadows a function or builtin')
        for node in ast.walk(fn):
            if not isinstance(node, ALLOWED_NODES):
                fail(node, f'{type(node).__name__} is unsupported')
            if isinstance(node, ast.FunctionDef) and node is not fn:
                fail(node, 'nested functions are unsupported')
            if isinstance(node, ast.Name) and node.id in BUILTINS | EXCEPTIONS | set(self.functions):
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
                    if node.func.attr not in ('startswith', 'endswith', 'find', 'replace', 'count', 'lower', 'upper', 'swapcase', 'strip', 'lstrip', 'rstrip', 'join', 'isdigit', 'isalpha', 'isalnum', 'isspace'):
                        fail(node, 'unsupported string method')
                    continue
                if not isinstance(node.func, ast.Name):
                    fail(node, 'only named calls and modeled string methods are supported')
                target = node.func.id
                if target in self.functions:
                    self.validate(target, stack + (name,))
                elif target not in BUILTINS | EXCEPTIONS:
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
        tree = ast.Module(body=definitions, type_ignores=[])
        return ast.unparse(tree)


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
        self.truncated = []
        self.pending_truncations = []
        self.pending_errors = []
        self.assumptions_only = False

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
        if not z3.is_int(value):
            fail(node, 'an integer operand is required')
        return value

    def boolean(self, value, node):
        if not z3.is_bool(value):
            fail(node, 'a boolean operand is required')
        return value

    def truthy(self, value, node):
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

    def expression(self, node, env, path=True):
        if isinstance(node, ast.Constant):
            if type(node.value) is bool:
                return z3.BoolVal(node.value)
            if type(node.value) is int:
                return z3.IntVal(node.value)
            if type(node.value) is str:
                if not node.value.isascii():
                    fail(node, 'string expressions currently require ASCII literals')
                return literal(node.value)
        if isinstance(node, ast.Name) and node.id in env:
            return env[node.id]
        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)):
                fail(node, 'unsupported unary operator')
            value = self.expression(node.operand, env, path)
            if isinstance(node.op, ast.Not):
                return z3.Not(self.truthy(value, node))
            self.integer(value, node)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.List):
            return sequences.literal(self, node.elts, env, path)
        if isinstance(node, ast.ListComp):
            return sequences.comprehension(self, node, env, path)
        if isinstance(node, ast.Subscript):
            return subscript(self, node, env, path)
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
            self.integer(left, node)
            self.integer(right, node)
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
                    if not isinstance(left, z3.ExprRef) or not isinstance(right, z3.ExprRef):
                        fail(node, 'comparison needs scalar operands')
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
                    self.integer(left, node)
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
            receiver = self.expression(node.func.value, env, path)
            if sequences.integer_sequence(receiver) and node.func.attr == 'count' and len(node.args) == 1:
                needle = self.expression(node.args[0], env, path)
                return sequences.count(self, node, receiver, needle, path)
            return method(self, node, env, path, receiver)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if self.assumptions_only and node.func.id != 'len':
                fail(node, 'calls are unsupported in input constraints')
            target = node.func.id
            if target == 'len' and len(node.args) == 1:
                value = self.expression(node.args[0], env, path)
                if not isinstance(value, z3.SeqRef):
                    fail(node, 'len requires a string or integer list')
                return z3.Length(value)
            if target in ('sum', 'all', 'any') and len(node.args) == 1 and isinstance(node.args[0], (ast.ListComp, ast.GeneratorExp)):
                return sequences.generator_fold(self, node.args[0], env, path, target)
            if target == 'sum' and node.args and len(node.args) <= 2 and isinstance(node.args[0], ast.Call) and isinstance(node.args[0].func, ast.Name) and node.args[0].func.id in ('range', 'reversed'):
                start, stop, step = self.range_spec(node.args[0], env, path)
                count = range_length(start, stop, step)
                initial = self.integer(self.expression(node.args[1], env, path), node) if len(node.args) == 2 else z3.IntVal(0)
                return initial + count * (2 * start + (count - 1) * step) / 2
            if target == 'int' and len(node.args) == 1:
                inner = node.args[0]
                if (isinstance(inner, ast.Call) and isinstance(inner.func, ast.Name) and inner.func.id == 'str'
                        and len(inner.args) == 1 and not inner.keywords and isinstance(inner.args[0], ast.Name)):
                    original = env.get(inner.args[0].id)
                    if z3.is_int(original):
                        return original
            args = [self.expression(arg, env, path) for arg in node.args]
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
                initial = self.integer(args[1], node) if len(args) == 2 else z3.BoolVal(target == 'all') if target in ('all', 'any') else z3.IntVal(0)
                return sequences.aggregate(self, node, args[0], target, path, initial)
            if target == 'abs' and len(args) == 1:
                value = self.integer(args[0], node)
                return z3.If(value >= 0, value, -value)
            if target in ('min', 'max') and len(args) == 2:
                left, right = [self.integer(arg, node) for arg in args]
                return z3.If(left <= right if target == 'min' else left >= right, left, right)
            return self.call(target, args, node, path)
        fail(node, 'unsupported expression or undefined variable')

    def call(self, name, args, node, path=True):
        if name not in self.program.functions:
            fail(node, f'call to {name!r} is unsupported here')
        fn = self.program.functions[name]
        spec = self.program.signature(name)
        if len(args) != len(spec):
            fail(node, 'wrong number of call arguments')
        for arg, (_, kind) in zip(args, spec):
            if kind == 'list[int]':
                if not sequences.integer_sequence(arg):
                    fail(node, 'an integer list argument is required')
            elif kind == 'str':
                if not string_value(arg):
                    fail(node, 'a string argument is required')
            else:
                (self.integer if kind == 'int' else self.boolean)(arg, node)
        if len(self.call_stack) >= self.options.call_bound:
            self.stats['call_cutoffs'] += 1
            self.pending_truncations.append(path)
            return self.placeholder(fn)
        cache_key = (name, self.options.call_bound - len(self.call_stack))
        if self.options.summaries and cache_key in self.cache:
            self.stats['summary_hits'] += 1
            summary = self.cache[cache_key]
        else:
            self.stats['summary_builds'] += 1
            formal = [z3.FreshConst({'int': z3.IntSort(), 'bool': z3.BoolSort(), 'str': z3.StringSort(), 'list[int]': sequences.INT_SEQUENCE}[t], prefix=n) for n, t in spec]
            previous = self.truncated
            previous_pending = self.pending_truncations
            previous_errors = self.pending_errors
            self.truncated = []
            try:
                outcomes = self.function(fn, dict(zip([n for n, _ in spec], formal)))
                uncovered = z3.simplify(z3.Or(*self.truncated))
                regions = [] if z3.is_false(uncovered) else [uncovered]
                summary = Summary(formal, outcomes, regions)
            finally:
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
        substitutions = list(zip(summary.parameters, args))
        def substitute(value):
            return z3.simplify(z3.substitute(value, *substitutions)) if substitutions else value
        # Guard helper coverage with the actual evaluation context of this call.
        self.pending_truncations.extend(z3.And(path, substitute(guard)) for guard in summary.truncated)
        self.pending_errors.extend((z3.And(path, substitute(out.guard)), out.value) for out in summary.outcomes if out.kind == 'exception')
        if not normal:
            return self.placeholder(fn)  # Every completed call raises; this value is unreachable.
        value = substitute(normal[-1].value)
        for outcome in reversed(normal[:-1]):
            value = z3.If(substitute(outcome.guard), substitute(outcome.value), value)
        return value

    def placeholder(self, fn):
        kinds = set()
        annotated = annotation_kind(fn.returns)
        if annotated:
            kinds.add(annotated)
        parameters = dict(self.program.signature(fn.name))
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

    def evaluate(self, node, state, outcomes):
        self.pending_truncations = []
        self.pending_errors = []
        value = self.expression(node, state.env)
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
        elif isinstance(target, ast.Name) and isinstance(value, z3.ExprRef):
            env[target.id] = value
        else:
            fail(target, 'only scalar locals and tuple unpacking are supported')

    def merge_states(self, states):
        if not self.options.merge or len(states) < 2:
            return states
        groups = {}
        for state in states:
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
                        if not isinstance(value, (z3.ExprRef, tuple)):
                            fail(node, 'unsupported return structure')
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
                    value = self.evaluate(value_node, state, outcomes)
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
