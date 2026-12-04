"""Typed symbolic execution with summaries, bounded loops and guarded state merging."""
import ast
import copy
from dataclasses import dataclass
from typing import Any, Dict, List

import z3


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

    def validate(self):
        if self.timeout <= 0 or self.loop_bound < 0 or self.max_states <= 0 or self.max_pairs <= 0:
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


def signature(fn):
    args = fn.args
    if fn.decorator_list or args.posonlyargs or args.kwonlyargs or args.vararg or args.kwarg or args.defaults:
        fail(fn, 'only plain positional parameters without decorators are supported')
    result = []
    for arg in args.args:
        if not isinstance(arg.annotation, ast.Name) or arg.annotation.id not in ('int', 'bool'):
            fail(arg, 'parameters require int or bool annotations')
        result.append((arg.arg, arg.annotation.id))
    return result


# This validation also makes replay safe from arbitrary imports, attributes and calls.
# It validates whole function bodies, including branches that symbolic pruning skips.
ALLOWED_NODES = (
    ast.FunctionDef, ast.arguments, ast.arg, ast.Load, ast.Store, ast.Name, ast.Constant,
    ast.Assign, ast.AnnAssign, ast.AugAssign, ast.If, ast.While, ast.For, ast.Return,
    ast.Pass, ast.Break, ast.Continue, ast.Assert, ast.Raise, ast.Expr,
    ast.BinOp, ast.UnaryOp, ast.BoolOp, ast.Compare, ast.IfExp, ast.Call,
    ast.Add, ast.Sub, ast.Mult, ast.FloorDiv, ast.Mod, ast.USub, ast.UAdd, ast.Not,
    ast.And, ast.Or, ast.Eq, ast.NotEq, ast.Lt, ast.LtE, ast.Gt, ast.GtE,
)
EXCEPTIONS = {'ValueError', 'TypeError', 'RuntimeError', 'AssertionError'}
BUILTINS = {'abs', 'min', 'max', 'range'}


class Program:
    def __init__(self, source):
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

    def validate(self, name, stack=()):
        if name in stack:
            raise Unsupported('Recursive calls are unsupported')
        if name in self.validated:
            return
        if name not in self.functions:
            raise Unsupported(f'Function {name!r} was not found')
        fn = self.functions[name]
        spec = signature(fn)
        reserved = BUILTINS | EXCEPTIONS | set(self.functions) | {'__builtins__'}
        if any(name in reserved for name, _ in spec):
            fail(fn, 'parameter shadows a function or builtin')
        for node in ast.walk(fn):
            if not isinstance(node, ALLOWED_NODES):
                fail(node, f'{type(node).__name__} is unsupported')
            if isinstance(node, ast.FunctionDef) and node is not fn:
                fail(node, 'nested functions are unsupported')
            if isinstance(node, ast.Name) and node.id in {'abs', 'min', 'max', 'range'} | EXCEPTIONS | set(self.functions):
                if isinstance(node.ctx, ast.Store):
                    fail(node, 'assignment shadows a function or builtin')
            if isinstance(node, ast.Constant) and type(node.value) not in (int, bool, str, type(None)):
                fail(node, 'only integer, boolean, None and literal messages are supported')
            if isinstance(node, ast.Assert) and node.msg is not None:
                if not isinstance(node.msg, ast.Constant) or not isinstance(node.msg.value, str):
                    fail(node, 'assert messages must be literal strings')
            if isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name) or node.keywords:
                    fail(node, 'only direct positional calls are supported')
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
                      'loop_summaries': 0, 'loop_proof_checks': 0}
        self.cache = {}
        self.loop_proofs = []
        self.truncated = []
        self.pending_truncations = []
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

    def integer(self, value, node):
        if not z3.is_int(value):
            fail(node, 'an integer operand is required')
        return value

    def boolean(self, value, node):
        if not z3.is_bool(value):
            fail(node, 'a boolean operand is required')
        return value

    def expression(self, node, env):
        if isinstance(node, ast.Constant):
            if type(node.value) is bool:
                return z3.BoolVal(node.value)
            if type(node.value) is int:
                return z3.IntVal(node.value)
        if isinstance(node, ast.Name) and node.id in env:
            return env[node.id]
        if isinstance(node, ast.UnaryOp):
            if not isinstance(node.op, (ast.Not, ast.USub, ast.UAdd)):
                fail(node, 'unsupported unary operator')
            value = self.expression(node.operand, env)
            if isinstance(node.op, ast.Not):
                return z3.Not(self.boolean(value, node))
            self.integer(value, node)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BoolOp):
            values = [self.boolean(self.expression(v, env), node) for v in node.values]
            return (z3.And if isinstance(node.op, ast.And) else z3.Or)(*values)
        if isinstance(node, ast.IfExp):
            guard = self.boolean(self.expression(node.test, env), node)
            yes, no = self.expression(node.body, env), self.expression(node.orelse, env)
            if yes.sort() != no.sort():
                fail(node, 'conditional expression branches must have the same type')
            return z3.If(guard, yes, no)
        if isinstance(node, ast.BinOp):
            left = self.integer(self.expression(node.left, env), node)
            right = self.integer(self.expression(node.right, env), node)
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult) and (z3.is_int_value(z3.simplify(left)) or z3.is_int_value(z3.simplify(right))):
                return left * right
            divisor = z3.simplify(right)
            if isinstance(node.op, (ast.FloorDiv, ast.Mod)) and z3.is_int_value(divisor) and divisor.as_long() > 0:
                return left / divisor if isinstance(node.op, ast.FloorDiv) else left % divisor
            fail(node, 'multiplication needs a constant operand; division/modulo needs a positive constant divisor')
        if isinstance(node, ast.Compare):
            values = [self.expression(v, env) for v in [node.left] + node.comparators]
            results = []
            for left, op, right in zip(values, node.ops, values[1:]):
                if left.sort() != right.sort():
                    fail(node, 'comparison operands must have the same type')
                if isinstance(op, ast.Eq):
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
            return z3.And(*results)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if self.assumptions_only:
                fail(node, 'calls are unsupported in input constraints')
            args = [self.expression(arg, env) for arg in node.args]
            target = node.func.id
            if target == 'abs' and len(args) == 1:
                value = self.integer(args[0], node)
                return z3.If(value >= 0, value, -value)
            if target in ('min', 'max') and len(args) == 2:
                left, right = [self.integer(arg, node) for arg in args]
                return z3.If(left <= right if target == 'min' else left >= right, left, right)
            return self.call(target, args, node)
        fail(node, 'unsupported expression or undefined variable')

    def call(self, name, args, node):
        if name not in self.program.functions:
            fail(node, f'call to {name!r} is unsupported here')
        fn = self.program.functions[name]
        spec = signature(fn)
        if len(args) != len(spec):
            fail(node, 'wrong number of call arguments')
        for arg, (_, kind) in zip(args, spec):
            (self.integer if kind == 'int' else self.boolean)(arg, node)
        if self.options.summaries and name in self.cache:
            self.stats['summary_hits'] += 1
            summary = self.cache[name]
        else:
            self.stats['summary_builds'] += 1
            formal = [z3.FreshInt(n) if t == 'int' else z3.FreshBool(n) for n, t in spec]
            previous = self.truncated
            previous_pending = self.pending_truncations
            self.truncated = []
            try:
                outcomes = self.function(fn, dict(zip([n for n, _ in spec], formal)))
                summary = Summary(formal, outcomes, self.truncated)
            finally:
                self.truncated = previous
                self.pending_truncations = previous_pending
            if self.options.summaries:
                self.cache[name] = summary
        if not summary.outcomes and summary.truncated:
            raise LimitReached('Helper has no completed return within the loop bound')
        if not summary.outcomes or any(out.kind != 'return' for out in summary.outcomes):
            fail(node, 'helpers must return int/bool on all completed paths and cannot raise')
        sorts = {out.value.sort().sexpr() for out in summary.outcomes}
        if len(sorts) != 1:
            fail(node, 'helper returns must share one type')
        substitutions = list(zip(summary.parameters, args))
        def substitute(value):
            return z3.substitute(value, *substitutions) if substitutions else value
        # Conservatively retain truncations even when the call is in a short-circuited expression.
        self.pending_truncations.extend(substitute(guard) for guard in summary.truncated)
        value = substitute(summary.outcomes[-1].value)
        for outcome in reversed(summary.outcomes[:-1]):
            value = z3.If(substitute(outcome.guard), substitute(outcome.value), value)
        return value

    def evaluate(self, node, state):
        self.pending_truncations = []
        value = self.expression(node, state.env)
        for guard in self.pending_truncations:
            self.truncated.append(z3.And(state.guard, guard))
        return value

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
                        value = self.evaluate(node.value, state)
                        outcomes.append(Outcome(state.guard, value, 'return', node.lineno))
                elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    if len(targets) != 1 or not isinstance(targets[0], ast.Name):
                        fail(node, 'assignment needs one local variable target')
                    if node.value is None:
                        fail(node, 'annotation-only assignments are unsupported')
                    value_node = node.value
                    if isinstance(node, ast.AugAssign):
                        value_node = ast.copy_location(ast.BinOp(left=ast.Name(id=node.target.id, ctx=ast.Load()), op=node.op, right=node.value), node)
                    state.env[targets[0].id] = self.evaluate(value_node, state)
                    following.append(state)
                elif isinstance(node, ast.If):
                    guard = self.boolean(self.evaluate(node.test, state), node)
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
                    guard = self.boolean(self.evaluate(node.test, state), node)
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
        if isinstance(node, ast.For):
            call = node.iter
            if not isinstance(node.target, ast.Name) or not isinstance(call, ast.Call) or not isinstance(call.func, ast.Name) or call.func.id != 'range' or call.keywords or not 1 <= len(call.args) <= 3:
                fail(node, 'for loops require a local target and range(start, stop, step)')
            values = [self.integer(self.evaluate(arg, initial), node) for arg in call.args]
            start, stop, step = (z3.IntVal(0), values[0], z3.IntVal(1)) if len(values) == 1 else (values[0], values[1], values[2] if len(values) == 3 else z3.IntVal(1))
            step = z3.simplify(step)
            if not z3.is_int_value(step) or step.as_long() == 0:
                fail(node, 'range step must be a nonzero constant')
            range_values = (start, stop, step)
        active, exited = [initial], []
        for iteration in range(self.options.loop_bound + 1):
            next_active = []
            for state in active:
                if range_values is None:
                    guard = self.boolean(self.evaluate(node.test, state), node)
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
                    entering.env[node.target.id] = current
                live, breaks, continues = self.block(node.body, [entering], outcomes, True)
                exited.extend(breaks)
                next_active.extend(live + continues)
            active = self.merge_states(next_active)
            if not active:
                break
        return self.merge_states(exited)

    def function(self, fn, env):
        outcomes = []
        states, _, _ = self.block(fn.body, [State(env, z3.BoolVal(True))], outcomes)
        for state in states:
            if self.feasible(state.guard):
                outcomes.append(Outcome(state.guard, None, 'none', fn.end_lineno))
        return outcomes
