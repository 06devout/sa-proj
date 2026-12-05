"""Public comparison API. A conclusive difference always includes CPython replay."""
import ast
import subprocess
import time
from pathlib import Path

import z3

from .engine import Executor, LimitReached, Options, Program, Unsupported
from .replay import export_test, replay_source


def concrete(model, value):
    if value is None or isinstance(value, str):
        return value
    evaluated = model.eval(value, model_completion=True)
    return z3.is_true(evaluated) if z3.is_bool(evaluated) else evaluated.as_long()


def outcome_type(outcome):
    if outcome.kind == 'return':
        return 'bool' if z3.is_bool(outcome.value) else 'int'
    return 'NoneType' if outcome.kind == 'none' else 'exception'


def differs(left, right):
    if left.kind != right.kind or outcome_type(left) != outcome_type(right):
        return z3.BoolVal(True)
    if left.kind == 'none':
        return z3.BoolVal(False)
    if left.kind == 'exception':
        return z3.BoolVal(left.value != right.value)
    return left.value != right.value


def compare(old, new, function, assume='True', timeout=5000, *, loop_bound=16,
            max_states=20000, max_pairs=100000, prune=True, merge=True, summaries=True,
            export=None, accelerate=True, parameter_types=None):
    started = time.perf_counter()
    stats = {'pair_checks': 0, 'pairs_considered': 0}
    executors = []
    input_types = {}
    options = Options(timeout, loop_bound, max_states, max_pairs, prune, merge, summaries, accelerate)
    def finish(status, **details):
        stats['versions'] = [executor.stats for executor in executors]
        stats['loop_proofs'] = [executor.loop_proofs for executor in executors]
        stats['elapsed_seconds'] = round(time.perf_counter() - started, 6)
        return {'status': status, **details, 'input_types': input_types, 'stats': stats}
    try:
        options.validate()
        programs = [Program(Path(path).read_text(encoding='utf-8'), function, parameter_types) for path in (old, new)]
        for program in programs:
            program.validate(function)
        specs = [p.signature(function) for p in programs]
        input_types.update(dict(specs[0]))
        if specs[0] != specs[1]:
            raise Unsupported('Parameter names, order and types must match')
        env = {name: (z3.Int(name) if kind == 'int' else z3.Bool(name)) for name, kind in specs[0]}
        constraint_executor = Executor(programs[0], options)
        constraint_executor.assumptions_only = True
        domain = constraint_executor.expression(ast.parse(assume, mode='eval').body, env)
        constraint_executor.boolean(domain, ast.Constant(value=True))
        domain = z3.And(domain, z3.Not(z3.Or(*constraint_executor.pending_errors)))
        solver = z3.Solver()
        solver.set(timeout=timeout)
        solver.add(domain)
        domain_result = solver.check()
        if domain_result == z3.unsat:
            return finish('empty_domain')
        if domain_result == z3.unknown:
            return finish('unknown', reason=solver.reason_unknown())
        groups = []
        for program in programs:
            executor = Executor(program, options, domain)
            executors.append(executor)
            groups.append(executor.function(program.functions[function], dict(env)))
        truncated = [guard for executor in executors for guard in executor.truncated]
        # A helper's partial expression is only valid outside every truncation guard.
        completed_domain = z3.And(domain, z3.Not(z3.Or(*truncated)))
        solver = z3.Solver()
        solver.set(timeout=timeout)
        solver.add(completed_domain)
        unknown_reasons = []
        for left in groups[0]:
            for right in groups[1]:
                stats['pairs_considered'] += 1
                if stats['pairs_considered'] > max_pairs:
                    raise LimitReached('Path-pair budget exceeded')
                different = z3.simplify(differs(left, right))
                if z3.is_false(different):
                    continue
                stats['pair_checks'] += 1
                solver.push()
                solver.add(left.guard, right.guard, different)
                result = solver.check()
                if result == z3.sat:
                    model = solver.model()
                    inputs = {name: concrete(model, value) for name, value in env.items()}
                    symbolic = [{'kind': outcome.kind, 'value': concrete(model, outcome.value),
                                 'type': outcome_type(outcome), 'line': outcome.line}
                                for outcome in (left, right)]
                    sources = [program.replay_source(function) for program in programs]
                    replayed = [replay_source(source, function, inputs) for source in sources]
                    keys = ('kind', 'type', 'value')
                    if any(any(expected[key] != actual[key] for key in keys)
                           for expected, actual in zip(symbolic, replayed)):
                        return finish('validation_failed', inputs=inputs, symbolic=symbolic, replay=replayed)
                    if export:
                        export_test(export, sources, function, inputs, replayed)
                    return finish('different', inputs=inputs, old=symbolic[0], new=symbolic[1],
                                  replay={'verified': True, 'old': replayed[0], 'new': replayed[1]},
                                  scope='completed paths', paths=[len(group) for group in groups])
                if result == z3.unknown:
                    unknown_reasons.append(solver.reason_unknown())
                solver.pop()
        coverage = z3.Solver()
        coverage.set(timeout=timeout)
        coverage.add(domain, z3.Or(*truncated))
        coverage_result = coverage.check()
        if coverage_result != z3.unsat:
            return finish('incomplete', reason='Loop bound reached or helper coverage unresolved',
                          loop_bound=loop_bound, paths=[len(group) for group in groups])
        if unknown_reasons:
            return finish('unknown', reason='; '.join(sorted(set(unknown_reasons))))
        return finish('equivalent', scope='all inputs satisfying the constraint',
                      paths=[len(group) for group in groups])
    except LimitReached as error:
        return finish('incomplete', reason=str(error))
    except RecursionError:
        return finish('incomplete', reason='Python recursion limit reached')
    except (Unsupported, SyntaxError, OSError, ValueError, z3.Z3Exception) as error:
        return finish('unsupported', reason=str(error))
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        return finish('validation_failed', reason=str(error))
