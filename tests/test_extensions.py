"""Regression checks for inferred numeric domains and Python arithmetic semantics."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from analyzer import compare


class ExtensionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def pair(self, old, new=None, **options):
        a, b = self.root / 'a.py', self.root / 'b.py'
        a.write_text(old)
        b.write_text(old if new is None else new)
        return compare(a, b, 'f', **options)

    def test_inferred_numeric_domain_is_reported(self):
        result = self.pair('def f(n):\n return n % 2 == 0 and n >= 8')
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(result['input_types'], {'n': 'int'})

    def test_boolean_inference_and_alias_propagation(self):
        self.assertEqual(self.pair('def f(flag):\n if flag:\n  return 1\n return 0')['input_types'], {'flag': 'bool'})
        result = self.pair('def f(x):\n y = x\n return y + 1')
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(result['input_types'], {'x': 'int'})

    def test_explicit_domains_and_conflicts(self):
        source = 'def f(x):\n return x'
        self.assertEqual(self.pair(source)['status'], 'unsupported')
        self.assertEqual(self.pair(source, parameter_types={'x': 'bool'})['status'], 'equivalent')
        for types in ({'y': 'int'}, {'x': 'float'}):
            self.assertEqual(self.pair(source, parameter_types=types)['status'], 'unsupported')
        self.assertEqual(self.pair('def f(x: int):\n return x', parameter_types={'x': 'bool'})['status'], 'unsupported')

    def test_tuple_unpacking_uses_original_rhs(self):
        old = 'def f(a: int, b: int):\n a, b = b, a + b\n return a * 10 + b'
        self.assertEqual(self.pair(old, 'def f(a: int, b: int):\n return b * 11 + a')['status'], 'equivalent')
        nested = 'def f(x: int):\n a, (b, c) = x, (x + 1, x + 2)\n return a + b + c'
        self.assertEqual(self.pair(nested, 'def f(x: int):\n return x * 3 + 3')['status'], 'equivalent')
        self.assertEqual(self.pair('def f(x: int):\n a,b = (x,)\n return a')['status'], 'unsupported')

    def test_multiplication_and_fixed_powers(self):
        self.assertEqual(self.pair('def f(x: int):\n return x ** 2', 'def f(x: int):\n return x * x')['status'], 'equivalent')
        self.assertEqual(self.pair('def f(x: int, y: int):\n return x * y',
                                   'def f(x: int, y: int):\n return y * x')['status'], 'equivalent')
        for exponent in (-1, 17):
            self.assertEqual(self.pair(f'def f(x: int):\n return x ** {exponent}')['status'], 'unsupported')

    def test_signed_dynamic_division_and_modulo_against_python(self):
        for operator in ('//', '%'):
            for a in range(-5, 6):
                for b in range(-5, 6):
                    old = f'def f(a, b):\n return a {operator} b'
                    expected = f'def f(a: int, b: int):\n return {a // b if operator == "//" else a % b}' if b else 'def f(a: int, b: int):\n raise ZeroDivisionError()'
                    result = self.pair(old, expected, assume=f'a == {a} and b == {b}')
                    self.assertEqual(result['status'], 'equivalent', (a, b, operator, result))

    def test_zero_division_counterexample_is_replayed(self):
        result = self.pair('def f(x: int):\n return 1 // x', 'def f(x: int):\n return 0', assume='x == 0')
        self.assertEqual(result['status'], 'different', result)
        self.assertEqual(result['old']['value'], 'ZeroDivisionError')
        self.assertTrue(result['replay']['verified'])

    def test_short_circuit_and_conditional_definedness(self):
        cases = [
            ('return x and 10 // x', 'if x:\n  return 10 // x\n return 0'),
            ('return x or 10 // x', 'if x:\n  return x\n return 10 // x'),
            ('return 10 // x if x else 7', 'if x:\n  return 10 // x\n return 7'),
        ]
        for old, new in cases:
            result = self.pair('def f(x: int):\n ' + old, 'def f(x: int):\n ' + new)
            self.assertEqual(result['status'], 'equivalent', result)
        old = 'def f(a: int, b: int):\n return 0 > a > 1 // b'
        new = 'def f(a: int, b: int):\n return False'
        self.assertEqual(self.pair(old, new, assume='a >= 0 and b == 0')['status'], 'equivalent')

    def test_integer_truthiness_preserves_operand_values(self):
        result = self.pair('def f(x: int):\n return x or 7', 'def f(x: int):\n return x if x != 0 else 7')
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(self.pair('def f(x: int):\n return not x', 'def f(x: int):\n return x == 0')['status'], 'equivalent')

    def test_sum_range_and_reversed_ranges(self):
        self.assertEqual(self.pair('def f(n: int):\n return sum(range(n + 1))',
                                  'def f(n: int):\n return n * (n + 1) // 2', assume='n >= 0')['status'], 'equivalent')
        for start, stop, step in [(0, 0, 1), (2, 15, 3), (8, -4, -3), (0, 10, -1)]:
            old = f'def f(x: int):\n return sum(reversed(range({start}, {stop}, {step})), x)'
            new = f'def f(x: int):\n return x + {sum(range(start,stop,step))}'
            self.assertEqual(self.pair(old, new)['status'], 'equivalent')
        old = 'def f(n: int):\n total = 0\n for i in reversed(range(n)):\n  total += i\n return total'
        new = 'def f(n: int):\n return sum(range(n))'
        self.assertEqual(self.pair(old, new, assume='0 <= n <= 8', loop_bound=8)['status'], 'equivalent')

    def test_range_argument_zero_division_is_an_outcome(self):
        old = 'def f(x: int):\n for i in range(1 // x):\n  pass\n return 0'
        self.assertEqual(self.pair(old, 'def f(x: int):\n raise ZeroDivisionError()', assume='x == 0')['status'], 'equivalent')

    def test_cli_type_override(self):
        self.pair('def f(x):\n return x')
        process = subprocess.run([sys.executable, 'semdiff.py', str(self.root/'a.py'), str(self.root/'b.py'),
                                  '--function','f','--type','x=int'],capture_output=True,text=True)
        self.assertEqual(process.returncode,0,process.stderr)
        self.assertEqual(json.loads(process.stdout)['input_types'],{'x':'int'})

    def test_zero_division_propagates_through_helpers(self):
        source = 'def quotient(a: int, b: int):\n return a // b\n\ndef f(a: int, b: int):\n return quotient(a, b)'
        self.assertEqual(self.pair(source, 'def f(a: int, b: int):\n return a // b')['status'], 'equivalent')
        source = 'def bad():\n return 1 // 0\n\ndef f(x: int):\n return x and bad()'
        self.assertEqual(self.pair(source, 'def f(x: int):\n if x:\n  raise ZeroDivisionError()\n return 0')['status'], 'equivalent')
