"""Unbounded loop summaries are checked against induction failures and concrete Python."""
import itertools
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import z3
from analyzer import compare


class LoopSummaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def pair(self, old, new=None, **options):
        a, b = self.root / 'a.py', self.root / 'b.py'
        a.write_text(old)
        b.write_text(old if new is None else new)
        options.setdefault('loop_bound', 0)
        return compare(a, b, 'f', **options)

    def assert_proved(self, result):
        self.assertEqual(result['status'], 'equivalent', result)
        proofs = [proof for version in result['stats']['loop_proofs'] for proof in version]
        self.assertTrue(proofs, result)
        self.assertTrue(all(set(proof['obligations'].values()) == {'proved'} for proof in proofs))

    def test_unbounded_while_translation(self):
        old = 'def f(n: int):\n i = 0\n total = 0\n while i < n:\n  total += 3\n  i += 1\n return total'
        self.assert_proved(self.pair(old, 'def f(n: int):\n return max(n, 0) * 3'))
        self.assertEqual(self.pair(old, accelerate=False)['status'], 'incomplete')

    def test_unbounded_for_translation(self):
        old = 'def f(n: int):\n total = 0\n for i in range(n):\n  total += 3\n return total'
        self.assert_proved(self.pair(old, 'def f(n: int):\n return max(n, 0) * 3'))

    def test_inclusive_and_reverse_guards(self):
        for guard, increment, formula in [
            ('i <= n', 'i += 2', 'max(0, n // 2 + 1) * 2'),
            ('n > i', 'i += 2', 'max(0, (n + 1) // 2) * 2'),
            ('i >= n', 'i -= 2', '-max(0, (-n) // 2 + 1) * 2'),
            ('n < i', 'i -= 2', '-max(0, (-n + 1) // 2) * 2'),
        ]:
            source = f'def f(n: int):\n i = 0\n while {guard}:\n  {increment}\n return i'
            self.assert_proved(self.pair(source, f'def f(n: int):\n return {formula}'))

    def test_negative_range_and_target_overwrite(self):
        old = 'def f(n: int):\n i = 77\n total = 0\n for i in range(8, n, -3):\n  total += 2\n  i += 100\n return i + total'
        namespace = {}
        exec(old, namespace)
        for n in range(-8, 14):
            expected = namespace['f'](n)
            result = self.pair(old, f'def f(n: int):\n return {expected}', assume=f'n == {n}')
            self.assert_proved(result)

    def test_range_endpoints_are_snapshots(self):
        old = 'def f(n: int):\n total = 0\n for i in range(n):\n  n += 2\n  total += 3\n return n + total'
        new = 'def f(n: int):\n return n + max(0, n) * 5'
        self.assert_proved(self.pair(old, new))

    def test_invariant_symbolic_increment(self):
        old = 'def f(n: int, rate: int):\n i = 0\n total = 0\n while i < n:\n  total += rate\n  i += 1\n return total'
        new = 'def f(n: int, rate: int):\n total = 0\n for j in range(n):\n  total += rate\n return total'
        self.assert_proved(self.pair(old, new))

    def test_helper_summary_includes_loop_proof(self):
        old = 'def helper(n: int):\n i = 0\n while i < n:\n  i += 1\n return i\n\ndef f(n: int):\n return helper(n) + helper(n + 1)'
        new = 'def f(n: int):\n return max(n, 0) + max(n + 1, 0)'
        self.assert_proved(self.pair(old, new))

    def test_difference_is_replayed(self):
        old = 'def f(n: int):\n total = 0\n for i in range(n):\n  total += 3\n return total'
        result = self.pair(old, old.replace('total += 3', 'total += 4'), assume='n >= 1')
        self.assertEqual(result['status'], 'different', result)
        self.assertTrue(result['replay']['verified'])

    def test_bad_inferred_trip_count_is_rejected(self):
        source = 'def f(n: int):\n i = 0\n while i < n:\n  i += 1\n return i'
        for invalid in (0, -1, 100):
            with patch('analyzer.loops._trip_count', return_value=z3.IntVal(invalid)):
                result = self.pair(source, assume='n >= 1')
                self.assertEqual(result['status'], 'incomplete', result)
                self.assertEqual(result['stats']['versions'][0]['loop_summaries'], 0)

    def test_nontranslation_and_nonterminating_fall_back(self):
        sources = [
            'def f(n: int):\n i = 0\n total = 0\n while i < n:\n  total += total + i\n  i += 1\n return total',
            'def f(n: int):\n i = 0\n while i < n:\n  i -= 1\n return i',
            'def f(n: int):\n i = 0\n while i < n:\n  n += 1\n  i += 1\n return i',
        ]
        for source in sources:
            self.assertEqual(self.pair(source, assume='n > 0')['status'], 'incomplete')

    def test_uninitialized_range_target_is_preserved(self):
        source = 'def f(n: int):\n for i in range(n):\n  pass\n return i'
        self.assertEqual(self.pair(source, assume='n == 0')['status'], 'unsupported')
        self.assert_proved(self.pair(source, 'def f(n: int):\n return n - 1', assume='n > 0'))

    def test_small_domain_independent_oracle(self):
        # No SMT-generated expected values: evaluate the actual source with CPython.
        for start, step, inclusive in itertools.product((-3, 0, 2), (-3, -1, 1, 2), (False, True)):
            op = ('<=' if inclusive else '<') if step > 0 else ('>=' if inclusive else '>')
            source = f'def f(n: int):\n i = {start}\n total = 7\n while i {op} n:\n  total += -2\n  i += {step}\n return total + i'
            namespace = {}
            exec(source, namespace)
            for n in range(-5, 6):
                expected = namespace['f'](n)
                result = self.pair(source, f'def f(n: int):\n return {expected}', assume=f'n == {n}')
                self.assert_proved(result)

    def test_range_target_type_is_overwritten_before_body(self):
        source = 'def f(n: int):\n i = True\n for i in range(n):\n  i += 1\n return i'
        expected = 'def f(n: int):\n if n <= 0:\n  return True\n return n'
        self.assert_proved(self.pair(source, expected))

    def test_arithmetic_progression_sum_is_unbounded(self):
        old = 'def f(n: int):\n total = 0\n for i in range(n):\n  total += i\n return total'
        new = 'def f(n: int):\n i = 0\n total = 0\n while i < n:\n  total += i\n  i += 1\n return total'
        self.assert_proved(self.pair(old, new))
        self.assertEqual(self.pair(old, new.replace('total += i', 'total += i + 1'), assume='1 <= n <= 100')['status'], 'different')

    def test_progression_sums_against_python(self):
        for start, step in itertools.product((-2, 1), (-3, -1, 1, 2)):
            source = f'def f(n: int):\n total = 5\n for i in range({start}, n, {step}):\n  total += 2 * i + 3\n return total'
            namespace = {}
            exec(source, namespace)
            for n in range(-5, 6):
                expected = namespace['f'](n)
                self.assert_proved(self.pair(source, f'def f(n: int):\n return {expected}', assume=f'n == {n}'))

    def test_proof_queries_are_independently_replayable(self):
        source = 'def f(n: int):\n total = 0\n for i in range(n):\n  total += i\n return total'
        result = self.pair(source)
        self.assert_proved(result)
        for version in result['stats']['loop_proofs']:
            for proof in version:
                self.assertEqual(set(proof['smt2']), set(proof['obligations']))
                for query in proof['smt2'].values():
                    solver = z3.Solver()
                    solver.set(timeout=5000)
                    solver.add(z3.parse_smt2_string(query))
                    self.assertEqual(solver.check(), z3.unsat)

    def test_partial_helpers_in_loop_headers_use_coverage_fallback(self):
        helper = 'def helper(n: int):\n i = 0\n while i < n:\n  i += 1\n  if i == 1:\n   pass\n return i\n\n'
        # The branch prevents the helper from obtaining an inductive summary.
        for loop in ('while i < helper(n):\n  i += 1', 'for i in range(helper(n)):\n  pass'):
            source = helper + 'def f(n: int):\n i = 0\n ' + loop + '\n return i'
            result = self.pair(source, assume='n > 1')
            self.assertEqual(result['status'], 'incomplete', result)

    def test_total_builtin_in_header_preserves_bounded_semantics(self):
        source = 'def f(n: int):\n i = 0\n while i < abs(n):\n  i += 1\n return i'
        result = self.pair(source, 'def f(n: int):\n return abs(n)', assume='-3 <= n <= 3')
        self.assertEqual(result['status'], 'incomplete')

        result = self.pair(source, 'def f(n: int):\n return abs(n)', assume='-3 <= n <= 3', loop_bound=3)
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(result['stats']['versions'][0]['loop_summaries'], 0)
