"""Read-only integer sequences checked against independent finite Python executions."""
import itertools
import tempfile
import unittest
from pathlib import Path

from analyzer import compare


class IntegerListTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def pair(self, old, new=None, **options):
        a, b = self.root / 'a.py', self.root / 'b.py'
        a.write_text(old)
        b.write_text(old if new is None else new)
        options.setdefault('sequence_bound', 3)
        return compare(a, b, 'f', **options)

    def test_comprehension_and_inference(self):
        source = 'def f(xs):\n return [x + 1 for x in xs]'
        result = self.pair(source, assume='len(xs) <= 3')
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(result['input_types'], {'xs': 'list[int]'})
        self.assertEqual(self.pair(source)['status'], 'incomplete')
        result = self.pair(source, source.replace('x + 1', 'x + 2'), assume='len(xs) <= 3')
        self.assertEqual(result['status'], 'different', result)
        self.assertTrue(result['replay']['verified'])

    def test_sum_min_max_count_and_slices_against_python(self):
        expressions = ['sum(xs)', 'min(xs)', 'max(xs)', 'xs.count(1)', 'xs[::-1]',
                       '[x * 2 for x in xs if x > 0]', 'xs[1:]', 'xs + [2]']
        values = [list(items) for length in range(3) for items in itertools.product((-1,0,1), repeat=length)]
        for xs, expression in itertools.product(values, expressions):
            try:
                expected = eval(expression)
                returned = 'return ' + repr(expected)
            except ValueError:
                returned = 'raise ValueError()'
            source = 'def f(xs: list[int]):\n return ' + expression
            result = self.pair(source, 'def f(xs: list[int]):\n ' + returned, assume='xs == ' + repr(xs))
            self.assertEqual(result['status'], 'equivalent', (xs, expression, result))

    def test_list_iteration_and_membership(self):
        a = 'def f(xs: list[int]):\n total = 0\n for x in xs:\n  total += x\n return total'
        b = 'def f(xs: list[int]):\n return sum(xs)'
        self.assertEqual(self.pair(a, b, assume='len(xs) <= 3', loop_bound=3)['status'], 'equivalent')
        a = 'def f(xs: list[int]):\n return 1 in xs'
        b = 'def f(xs: list[int]):\n return not (1 not in xs)'
        self.assertEqual(self.pair(a, b)['status'], 'equivalent')

    def test_generator_short_circuit_differs_from_list_comprehension(self):
        a = 'def f(xs: list[int]):\n return any(1 // x for x in xs)'
        b = 'def f(xs: list[int]):\n return True'
        self.assertEqual(self.pair(a, b, assume='xs == [1,0]')['status'], 'equivalent')
        a = 'def f(xs: list[int]):\n return any([1 // x for x in xs])'
        b = 'def f(xs: list[int]):\n raise ZeroDivisionError()'
        self.assertEqual(self.pair(a, b, assume='xs == [1,0]')['status'], 'equivalent')
        a = 'def f(xs: list[int]):\n return all(0 // x for x in xs)'
        b = 'def f(xs: list[int]):\n return False'
        self.assertEqual(self.pair(a, b, assume='xs == [1,0]')['status'], 'equivalent')

    def test_generator_decisive_prefix_covers_long_inputs(self):
        a = 'def f(xs: list[int]):\n return any(x == 1 for x in xs)'
        b = 'def f(xs: list[int]):\n return True'
        self.assertEqual(self.pair(a, b, assume='len(xs) > 0 and xs[0] == 1', sequence_bound=1)['status'], 'equivalent')

    def test_range_comprehension_and_sum_generator(self):
        a = 'def f(n: int):\n return sum(x*x for x in range(n))'
        b = 'def f(n: int):\n return sum([x*x for x in range(n)])'
        self.assertEqual(self.pair(a, b, assume='0 <= n <= 3')['status'], 'equivalent')

    def test_local_binding_and_read_only_aliases(self):
        a = 'def f(xs: list[int]):\n x = 9\n ys = [x for x in xs]\n return x'
        b = 'def f(xs: list[int]):\n return 9'
        self.assertEqual(self.pair(a, b, assume='len(xs) <= 3')['status'], 'equivalent')
        a = 'def f(xs: list[int]):\n ys = xs\n xs = xs + [1]\n return ys'
        b = 'def f(xs: list[int]):\n return xs'
        self.assertEqual(self.pair(a, b)['status'], 'equivalent')
        a = a.replace('xs = xs + [1]', 'xs += [1]')
        self.assertEqual(self.pair(a)['status'], 'unsupported')

    def test_index_error_and_nested_exceptions(self):
        a = 'def f(xs: list[int]):\n return xs[-1]'
        b = 'def f(xs: list[int]):\n raise IndexError()'
        self.assertEqual(self.pair(a, b, assume='len(xs) == 0')['status'], 'equivalent')
        a = 'def helper(xs: list[int]):\n return [x+1 for x in xs]\n\ndef f(xs: list[int]):\n return helper(xs)'
        b = 'def f(xs: list[int]):\n return [x+1 for x in xs]'
        self.assertEqual(self.pair(a, b, assume='len(xs) <= 3')['status'], 'equivalent')

    def test_tuple_returns_and_exported_test(self):
        import subprocess
        import sys
        source = 'def f(xs: list[int]):\n return sum(xs), len(xs)'
        result = self.pair(source, assume='len(xs) <= 3')
        self.assertEqual(result['status'], 'equivalent', result)
        destination = self.root / 'tuple_case.py'
        result = self.pair(source, source.replace('len(xs)', 'len(xs) + 1'), assume='len(xs) <= 3', export=destination)
        self.assertEqual(result['status'], 'different', result)
        process = subprocess.run([sys.executable, str(destination)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_bounded_list_repetition(self):
        source = 'def f(n: int):\n return [1,2] * n'
        for n in range(-2, 5):
            expected = [1,2] * n
            result = self.pair(source, 'def f(n: int):\n return ' + repr(expected), assume=f'n == {n}', sequence_bound=4)
            self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(self.pair(source, sequence_bound=2)['status'], 'incomplete')

    def test_mutation_and_partial_constraints_are_rejected(self):
        source = 'def f(xs: list[int]):\n xs[0] += 1\n return xs'
        self.assertEqual(self.pair(source)['status'], 'unsupported')
        source = 'def f(xs: list[int]):\n return xs'
        self.assertEqual(self.pair(source, assume='xs[::-1] == [1]')['status'], 'unsupported')

    def test_recursive_list_processing(self):
        source = 'def f(xs: list[int]):\n if not xs:\n  return []\n return [xs[0]+1] + f(xs[1:])'
        other = 'def f(xs: list[int]):\n return [x+1 for x in xs]'
        result = self.pair(source, other, assume='len(xs) <= 3', call_bound=5)
        self.assertEqual(result['status'], 'equivalent', result)
