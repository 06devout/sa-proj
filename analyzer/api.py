"""Public comparison API. A conclusive difference always includes CPython replay."""
import ast
import subprocess
import time
from pathlib import Path

import z3

from .semantics import check as semantic_check, reason_unknown
from .modules import load_source
from .dictionaries import DictionaryInput, symbolic as dictionary_input
from .engine import Executor, LimitReached, Options, Program, Unsupported
from .replay import export_test, replay_source
from .sequences import INT_SEQUENCE, integer_sequence


def concrete(model, value):
    if isinstance(value, DictionaryInput):
        return value.concrete(model)
    if value is None or isinstance(value, str):
        return value
    if isinstance(value, tuple):
        return [concrete(model, element) for element in value]
    evaluated = model.eval(value, model_completion=True)
    if isinstance(evaluated, z3.SeqRef):
        length = model.eval(z3.Length(evaluated), model_completion=True).as_long()
        if integer_sequence(evaluated):
            return [model.eval(evaluated[index], model_completion=True).as_long() for index in range(length)]
        return ''.join(chr(model.eval(z3.StrToCode(z3.SubString(evaluated, index, 1))).as_long()) for index in range(length))
    return z3.is_true(evaluated) if z3.is_bool(evaluated) else evaluated.as_long()


def outcome_type(outcome):
    if outcome.kind == 'return':
        if isinstance(outcome.value, tuple):
            return 'tuple'
        if integer_sequence(outcome.value):
            return 'list'
        if isinstance(outcome.value, z3.SeqRef):
            return 'str'
        return 'bool' if z3.is_bool(outcome.value) else 'int'
    return 'NoneType' if outcome.kind == 'none' else 'exception'


def symbolic_schema(value):
    if isinstance(value, tuple):
        return ['tuple', [symbolic_schema(item) for item in value]]
    if integer_sequence(value):
        return ['list', 'int']
    if isinstance(value, z3.SeqRef):
        return 'str'
    if z3.is_bool(value):
        return 'bool'
    if z3.is_int(value):
        return 'int'
    raise Unsupported('Unsupported nested return value structure')


def different_values(left, right):
    if isinstance(left, tuple) or isinstance(right, tuple):
        if not isinstance(left, tuple) or not isinstance(right, tuple) or len(left) != len(right):
            return z3.BoolVal(True)
        return z3.Or(*[different_values(a, b) for a, b in zip(left, right)])
    if left.sort() != right.sort():
        return z3.BoolVal(True)
    return left != right


def differs(left, right):
    if left.kind != right.kind or outcome_type(left) != outcome_type(right):
        return z3.BoolVal(True)
    if left.kind == 'none':
        return z3.BoolVal(False)
    if left.kind == 'exception':
        return z3.BoolVal(left.value != right.value)
    return different_values(left.value, right.value)


def compare(old, new, function, assume='True', timeout=5000, *, loop_bound=16,
            max_states=20000, max_pairs=100000, prune=True, merge=True, summaries=True,
            export=None, accelerate=True, parameter_types=None, call_bound=8, sequence_bound=16,
            adaptive=False, total_timeout=30.0, max_attempts=4, max_call_bound=None,
            max_loop_bound=None, max_sequence_bound=None, max_query_timeout=None, files=None):
    if adaptive:
        from .budgets import compare_adaptive
        arguments = dict(old=str(old), new=str(new), function=function, assume=assume, timeout=timeout,
                         loop_bound=loop_bound, max_states=max_states, max_pairs=max_pairs, prune=prune,
                         merge=merge, summaries=summaries, export=str(export) if export else None,
                         accelerate=accelerate, parameter_types=parameter_types, call_bound=call_bound,
                         sequence_bound=sequence_bound, files=files)
        return compare_adaptive(arguments, total_timeout=total_timeout, max_attempts=max_attempts,
                                max_call_bound=max_call_bound, max_loop_bound=max_loop_bound,
                                max_sequence_bound=max_sequence_bound, max_query_timeout=max_query_timeout)
    started = time.perf_counter()
    stats = {'pair_checks': 0, 'pairs_considered': 0}
    executors = []
    input_types = {}
    options = Options(timeout, loop_bound, max_states, max_pairs, prune, merge, summaries, accelerate, call_bound, sequence_bound)
    def finish(status, **details):
        stats['versions'] = [executor.stats for executor in executors]
        stats['kernel_proofs'] = [executor.kernel_proofs for executor in executors]
        stats['loop_proofs'] = [executor.loop_proofs for executor in executors]
        stats['elapsed_seconds'] = round(time.perf_counter() - started, 6)
        return {'status': status, 'observation': 'return type/value or exception class; stdout and final file contents are not compared', 'file_environment': files, **details, 'input_types': input_types, 'string_domain': 'ASCII' if 'str' in input_types.values() else None, 'stats': stats}
    try:
        options.validate()
        programs = [Program(load_source(path), function, parameter_types, files=files) for path in (old, new)]
        for program in programs:
            program.validate(function)
        specs = [p.signature(function) for p in programs]
        input_types.update(dict(specs[0]))
        if specs[0] != specs[1]:
            raise Unsupported('Parameter names, order and types must match')
        env = {name: dictionary_input(name) if kind == 'dict[int,int]' else z3.Const(name, {'int': z3.IntSort(), 'bool': z3.BoolSort(), 'str': z3.StringSort(), 'list[int]': INT_SEQUENCE}[kind]) for name, kind in specs[0]}
        constraint_executor = Executor(programs[0], options)
        constraint_executor.assumptions_only = True
        domain = constraint_executor.expression(ast.parse(assume, mode='eval').body, env)
        constraint_executor.boolean(domain, ast.Constant(value=True))
        pending = z3.simplify(z3.Or(*constraint_executor.pending_truncations))
        if not z3.is_false(pending):
            raise Unsupported('Bounded sequence or recursive operations are unsupported in input constraints')
        domain = z3.And(domain, z3.Not(z3.Or(*[guard for guard, _ in constraint_executor.pending_errors])))
        ascii_pattern = z3.Star(z3.Range(chr(0), chr(127)))
        domain = z3.And(domain, *[z3.InRe(value, ascii_pattern) for value in env.values() if isinstance(value, z3.SeqRef) and not integer_sequence(value)])
        solver = z3.Solver()
        solver.set(timeout=timeout)
        solver.add(domain)
        domain_result = semantic_check(solver, stats)
        if domain_result == z3.unsat:
            return finish('empty_domain')
        if domain_result == z3.unknown:
            return finish('unknown', reason=reason_unknown(solver))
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
                result = semantic_check(solver, stats)
                if result == z3.sat:
                    model = solver.model()
                    inputs = {name: concrete(model, value) for name, value in env.items()}
                    symbolic = [{'kind': outcome.kind, 'value': concrete(model, outcome.value),
                                 'type': outcome_type(outcome),
                                 'value_schema': symbolic_schema(outcome.value) if outcome.kind == 'return' else outcome_type(outcome),
                                 'line': outcome.line}
                                for outcome in (left, right)]
                    sources = [program.replay_source(function) for program in programs]
                    replayed = [replay_source(sources[0], function, inputs, files=files, assume=assume, input_types=input_types)]
                    if not replayed[0].get('constraint_verified', False):
                        return finish('validation_failed', reason='Materialized input does not satisfy the original input constraint',
                                      inputs=inputs, symbolic=symbolic, replay=replayed)
                    replayed.append(replay_source(sources[1], function, inputs, files=files, input_types=input_types))
                    keys = ('kind', 'type', 'value', 'value_schema')
                    if any(any(expected[key] != actual.get(key) for key in keys)
                           for expected, actual in zip(symbolic, replayed)):
                        return finish('validation_failed', inputs=inputs, symbolic=symbolic, replay=replayed)
                    if all(replayed[0][key] == replayed[1][key] for key in keys):
                        return finish('validation_failed', reason='Replayed observations are equal despite symbolic difference',
                                      inputs=inputs, symbolic=symbolic, replay=replayed)
                    if export:
                        export_test(export, sources, function, inputs, replayed, files=files, assume=assume, input_types=input_types)
                    return finish('different', inputs=inputs, old=symbolic[0], new=symbolic[1],
                                  replay={'verified': True, 'old': replayed[0], 'new': replayed[1]},
                                  scope='completed paths', paths=[len(group) for group in groups])
                if result == z3.unknown:
                    unknown_reasons.append(reason_unknown(solver))
                solver.pop()
        coverage = z3.Solver()
        coverage.set(timeout=timeout)
        coverage.add(domain, z3.Or(*truncated))
        coverage_result = semantic_check(coverage, stats)
        if coverage_result != z3.unsat:
            details = {'loop_bound': loop_bound, 'call_bound': call_bound, 'sequence_bound': sequence_bound,
                       'paths': [len(group) for group in groups]}
            if coverage_result == z3.sat:
                model = coverage.model()
                details['uncovered_inputs'] = {name: concrete(model, value) for name, value in env.items()}
                reason = 'Execution coverage remains incomplete under the configured bounds'
            else:
                details['solver_reason'] = reason_unknown(coverage)
                reason = 'SMT could not establish complete execution coverage'
            return finish('incomplete', reason=reason, **details)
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
