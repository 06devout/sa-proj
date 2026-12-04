import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import z3
from analyzer import compare


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def pair(self, before, after=None, **kwargs):
        a, b = self.root / 'old.py', self.root / 'new.py'
        a.write_text(before)
        b.write_text(before if after is None else after)
        kwargs.setdefault('accelerate', False)
        return compare(a, b, 'f', **kwargs)

    def test_helpers_and_cache(self):
        source = '''def helper(x: int):
    if x < 0:
        return -x
    return x

def f(x: int):
    return helper(x) + helper(x + 1)
'''
        result = self.pair(source, 'def f(x: int):\n return abs(x) + abs(x + 1)')
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(result['stats']['versions'][0]['summary_builds'], 1)
        self.assertEqual(result['stats']['versions'][0]['summary_hits'], 1)
        uncached = self.pair(source, summaries=False)
        self.assertEqual(uncached['status'], 'equivalent', uncached)
        self.assertEqual(uncached['stats']['versions'][0]['summary_builds'], 2)

    def test_nested_helpers(self):
        source = '''def h(x: int):
    return x + 1

def g(x: int):
    return h(x) + 1

def f(x: int):
    return g(x) - h(x)
'''
        self.assertEqual(self.pair(source, 'def f(x: int):\n return 1')['status'], 'equivalent')

    def test_bounded_while(self):
        source = '''def f(n: int):
    i = 0
    total = 0
    while i < n:
        total += 2
        i += 1
    return total
'''
        result = self.pair(source, 'def f(n: int):\n return n * 2', assume='0 <= n <= 8', loop_bound=8)
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(self.pair(source, assume='0 <= n <= 8', loop_bound=7)['status'], 'incomplete')
        self.assertEqual(self.pair(source, loop_bound=0)['status'], 'incomplete')

    def test_infinite_loop_is_incomplete(self):
        self.assertEqual(self.pair('def f(x: int):\n while True:\n  pass')['status'], 'incomplete')

    def test_loop_difference_on_completed_paths(self):
        a = 'def f(n: int):\n i = 0\n while i < n:\n  i += 1\n return i'
        b = a.replace('return i', 'return i + 1')
        result = self.pair(a, b)
        self.assertEqual(result['status'], 'different', result)
        self.assertTrue(result['replay']['verified'])

    def test_for_range_step_and_empty(self):
        source = '''def f(n: int):
    total = 0
    for i in range(5, n, -2):
        total += i
    return total
'''
        for n in range(-2, 8):
            expected = sum(range(5, n, -2))
            self.assertEqual(self.pair(source, f'def f(n: int):\n return {expected}', assume=f'n == {n}')['status'], 'equivalent')

    def test_break_continue_and_nested_loops(self):
        source = '''def f(n: int):
    total = 0
    for i in range(n):
        if i == 1:
            continue
        if i == 4:
            break
        for j in range(2):
            total += i + j
    return total
'''
        for n in range(7):
            namespace = {}
            exec(source, namespace)
            expected = namespace['f'](n)
            result = self.pair(source, f'def f(n: int):\n return {expected}', assume=f'n == {n}')
            self.assertEqual(result['status'], 'equivalent', result)

    def test_helper_loop_coverage(self):
        source = '''def helper(n: int):
    i = 0
    while i < n:
        i += 1
    return i

def f(n: int):
    return helper(n)
'''
        self.assertEqual(self.pair(source, assume='0 <= n <= 4', loop_bound=4)['status'], 'equivalent')
        self.assertEqual(self.pair(source, assume='n >= 0', loop_bound=4)['status'], 'incomplete')
        # Partial helper expressions must never yield an invalid conclusive result.
        self.assertEqual(self.pair(source, source.replace('return helper(n)', 'return helper(n) + 1'),
                                   assume='n > 4', loop_bound=4)['status'], 'incomplete')

    def test_zero_iteration_target_is_undefined(self):
        source = 'def f(n: int):\n for i in range(n):\n  pass\n return i'
        self.assertEqual(self.pair(source, assume='n == 0')['status'], 'unsupported')

    def test_none_and_type_sensitive_returns(self):
        result = self.pair('def f(x: int):\n if x > 0:\n  return x', 'def f(x: int):\n return x')
        self.assertEqual(result['status'], 'different', result)
        self.assertEqual(self.pair('def f(x: int):\n return True', 'def f(x: int):\n return 1')['status'], 'different')

    def test_explicit_exceptions(self):
        a = 'def f(x: int):\n if x < 0:\n  raise ValueError("negative")\n return x'
        b = 'def f(x: int):\n assert x >= 0, "negative"\n return x'
        self.assertEqual(self.pair(a, b)['status'], 'different')
        self.assertEqual(self.pair(a, a.replace('negative', 'invalid'))['status'], 'equivalent')
        self.assertEqual(self.pair(a, b, assume='x >= 0')['status'], 'equivalent')

    def test_merge_and_prune_preserve_behavior(self):
        source = '''def f(x: int):
    y = 0
    if x > 0:
        y = 1
    else:
        y = -1
    if x > 0 and x < 0:
        y = 100
    return y
'''
        baseline = self.pair(source, merge=False, prune=False)
        optimized = self.pair(source)
        self.assertEqual(baseline['status'], 'equivalent')
        self.assertEqual(optimized['status'], 'equivalent')
        self.assertGreater(optimized['stats']['versions'][0]['merged'], 0)
        self.assertGreater(optimized['stats']['versions'][0]['pruned'], 0)
        self.assertLess(optimized['stats']['versions'][0]['states'], baseline['stats']['versions'][0]['states'])

    def test_signed_floor_and_modulo(self):
        for x in range(-8, 9):
            for divisor in (1, 2, 3):
                a = f'def f(x: int):\n return x // {divisor} + x % {divisor}'
                b = f'def f(x: int):\n return {x // divisor + x % divisor}'
                result = self.pair(a, b, assume=f'x == {x}')
                self.assertEqual(result['status'], 'equivalent', result)

    def test_expression_variants(self):
        a = 'def f(x: int, y: int):\n z: int = min(x, y)\n return max(z, -3) if x != y else abs(y)'
        self.assertEqual(self.pair(a)['status'], 'equivalent')

    def test_strict_types_and_rejections(self):
        invalid = [
            'def f(x: int):\n return x and True',
            'def f(x: int):\n return x % -2',
            'def f(x: int):\n return x // 0',
            'def f(x: int):\n return x / 2',
            'def f(x: int):\n return x * x',
            'def f(x: int):\n return x.real',
            'def f(x: int):\n return [x]',
            'def f(x: int):\n return f(x)',
            'def f(x: int):\n return missing(x)',
            'def f(x: int):\n for i in range(x, 0, x):\n  pass\n return 1',
            'def f(x: int):\n while x > 0:\n  x -= 1\n else:\n  return 0',
            'def f(x: int):\n assert x > 0, abs(x)\n return x',
            'def f(x: int):\n def g(y: int):\n  return y\n return x',
            'def f(x: int = 1):\n return x',
            'def f(x):\n return x',
            'def f(abs: int):\n return abs',
        ]
        for source in invalid:
            with self.subTest(source=source):
                self.assertEqual(self.pair(source)['status'], 'unsupported')

    def test_input_constraint_calls_rejected(self):
        self.assertEqual(self.pair('def f(x: int):\n return x', assume='abs(x) > 0')['status'], 'unsupported')

    def test_budgets_and_invalid_options(self):
        a = 'def f(x: int):\n y = x + 1\n return y'
        self.assertEqual(self.pair(a, max_states=1)['status'], 'incomplete')
        self.assertEqual(self.pair(a, timeout=0)['status'], 'unsupported')
        self.assertEqual(self.pair(a, loop_bound=-1)['status'], 'unsupported')

    def test_unsupported_in_dead_branch(self):
        source = 'def f(x: int):\n if False:\n  return __import__("os")\n return x'
        self.assertEqual(self.pair(source)['status'], 'unsupported')

    def test_replay_excludes_module_side_effects(self):
        sentinel = self.root / 'should-not-exist'
        a = f'open({str(sentinel)!r}, "w").write("bad")\ndef f(x: int):\n return x'
        result = self.pair(a, 'def f(x: int):\n return x + 1')
        self.assertEqual(result['status'], 'different', result)
        self.assertFalse(sentinel.exists())

    def test_replay_mismatch_fails_closed(self):
        fake = {'kind': 'return', 'type': 'int', 'value': 999, 'trace': []}
        with patch('analyzer.api.replay_source', return_value=fake):
            self.assertEqual(self.pair('def f(x: int):\n return 1', 'def f(x: int):\n return 2')['status'], 'validation_failed')

    def test_generated_standalone_test(self):
        destination = self.root / 'reproduce.py'
        result = self.pair('def f(x: int):\n return x >= 10', 'def f(x: int):\n return x > 10', export=destination)
        self.assertEqual(result['status'], 'different')
        completed = subprocess.run([sys.executable, str(destination)], capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(self.pair('def f(x: int):\n return 1', 'def f(x: int):\n return 2', export=destination)['status'], 'unsupported')

    def test_cli_exit_codes(self):
        self.pair('def f(x: int):\n return x', 'def f(x: int):\n return x + 1')
        command = [sys.executable, 'semdiff.py', str(self.root / 'old.py'), str(self.root / 'new.py'), '--function', 'f']
        result = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertTrue(json.loads(result.stdout)['replay']['verified'])
        result = subprocess.run(command + ['--assume', 'False'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(json.loads(result.stdout)['status'], 'empty_domain')
        result = subprocess.run(command + ['--loop-bound', '-1'], capture_output=True, text=True)
        self.assertEqual(result.returncode, 2)

    def test_pair_budget_includes_trivially_equal_pairs(self):
        source = 'def f(x: int):\n if x < 0:\n  return 0\n return 0'
        self.assertEqual(self.pair(source, max_pairs=1)['status'], 'incomplete')

    def test_solver_unknown_fails_closed(self):
        with patch('analyzer.api.z3.Solver.check', return_value=z3.unknown):
            result = self.pair('def f(x: int):\n return x')
            self.assertEqual(result['status'], 'unknown')

    def test_replay_timeout_fails_closed(self):
        with patch('analyzer.api.replay_source', side_effect=subprocess.TimeoutExpired('worker', 3)):
            self.assertEqual(self.pair('def f(x: int):\n return 0', 'def f(x: int):\n return 1')['status'], 'validation_failed')

    def test_multiple_and_nested_partial_calls(self):
        source = '''def helper(n: int):
    i = 0
    while i < n:
        i += 1
    return i

def wrapper(n: int):
    return helper(n)

def f(x: int, y: int):
    return wrapper(x) + helper(y)
'''
        result = self.pair(source, source.replace('return wrapper(x) + helper(y)', 'return wrapper(x) + helper(y) + 1'),
                           assume='x == 0 and y == 10', loop_bound=2)
        self.assertEqual(result['status'], 'incomplete', result)

    def test_zero_argument_helper(self):
        source = 'def helper():\n return 10\n\ndef f(x: int):\n return x + helper()'
        self.assertEqual(self.pair(source, 'def f(x: int):\n return x + 10')['status'], 'equivalent')

    def test_empty_function_and_boolean_path(self):
        self.assertEqual(self.pair('def f(x: bool):\n pass', 'def f(x: bool):\n return None')['status'], 'equivalent')
        self.assertEqual(self.pair('def f(x: bool):\n return not x', 'def f(x: bool):\n return x')['status'], 'different')

    def test_duplicate_and_missing_functions(self):
        self.assertEqual(self.pair('def f(x: int):\n return x\ndef f(x: int):\n return 0')['status'], 'unsupported')
        self.assertEqual(self.pair('def g(x: int):\n return x')['status'], 'unsupported')

    def test_helpers_reject_raising_and_mixed_types(self):
        for body in ['raise ValueError("bad")', 'if x > 0:\n  return 1\n return False']:
            source = 'def helper(x: int):\n ' + body + '\n\ndef f(x: int):\n return helper(x)'
            self.assertEqual(self.pair(source)['status'], 'unsupported')

    def test_unknown_during_difference_search(self):
        original = z3.Solver.check
        calls = [0]
        def check(solver, *args):
            calls[0] += 1
            return z3.unknown if calls[0] == 2 else original(solver, *args)
        with patch('analyzer.api.z3.Solver.check', new=check):
            result = self.pair('def f(x: int):\n return 0', 'def f(x: int):\n return 1', prune=False)
            self.assertEqual(result['status'], 'unknown', result)

    def test_unknown_during_coverage_check(self):
        original = z3.Solver.check
        calls = [0]
        def check(solver, *args):
            calls[0] += 1
            return z3.unknown if calls[0] == 2 else original(solver, *args)
        with patch('analyzer.api.z3.Solver.check', new=check):
            result = self.pair('def f(x: int):\n return 0', prune=False)
            self.assertEqual(result['status'], 'incomplete', result)

    def test_helper_without_completed_return(self):
        source = 'def helper(x: int):\n while True:\n  pass\n\ndef f(x: int):\n return helper(x)'
        self.assertEqual(self.pair(source)['status'], 'incomplete')

    def test_constraint_operators_are_validated(self):
        for constraint in ('~x == 0', 'x is 1', 'x in (1, 2)', 'x << 1 == 2'):
            with self.subTest(constraint=constraint):
                result = self.pair('def f(x: int):\n return x', assume=constraint)
                self.assertEqual(result['status'], 'unsupported', result)

    def test_compile_validation_checks_unreachable_scoping_errors(self):
        for source in ('def f(x: int, x: int):\n return x',
                       'def f(x: int):\n if False:\n  break\n return x'):
            self.assertEqual(self.pair(source)['status'], 'unsupported')
