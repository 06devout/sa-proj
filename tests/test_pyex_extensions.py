"""Independent CPython checks for semantics needed by external symbolic-execution cases."""
import itertools
from pathlib import Path
import sys
import tempfile
import unittest

from analyzer import compare
from analyzer.engine import Program
from analyzer.modules import load_source


class PyExExtensionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def pair(self, source, other=None, **kwargs):
        old, new = self.root / 'a.py', self.root / 'b.py'
        old.write_text(source)
        new.write_text(source if other is None else other)
        return compare(old, new, 'f', **kwargs)

    def oracle(self, expression, values, parameters=('x', 'y')):
        source = 'def f(' + ', '.join(n + ': int' for n in parameters) + '):\n return ' + expression
        ns = {}
        exec(source, ns)
        rows = list(itertools.product(values, repeat=len(parameters)))
        lines = ['def f(' + ', '.join(n + ': int' for n in parameters) + '):']
        for row in rows:
            lines.append(' if ' + ' and '.join(f'{n} == {v}' for n, v in zip(parameters, row)) + ':')
            try:
                value = ns['f'](*row)
                lines.append('  return ' + repr(value))
            except (ValueError, ZeroDivisionError) as error:
                lines.append('  raise ' + type(error).__name__ + '()')
        lines.append(' raise ValueError()')
        assumption = ' and '.join('(' + ' or '.join(f'{n} == {v}' for v in values) + ')' for n in parameters)
        result = self.pair(source, '\n'.join(lines), assume=assumption, timeout=3000)
        self.assertEqual(result['status'], 'equivalent', (expression, result))

    def test_signed_bitwise_against_cpython(self):
        for op in ('&', '|', '^'):
            with self.subTest(op=op):
                self.oracle('x ' + op + ' y', [-3, -1, 0, 1, 3])
        self.oracle('~x', [-2**80, -9, -1, 0, 1, 9, 2**80], ('x',))

    def test_xor_cancellation_is_exact_for_unbounded_integers(self):
        source = 'def f(x: int, y: int):\n a=x^y\n b=a^y\n c=a^b\n return (b,c)'
        result = self.pair(source, 'def f(x: int, y: int):\n return (x,y)')
        self.assertEqual(result['status'], 'equivalent', result)
        source = 'def f(x: int):\n unused=x^1\n return 0'
        self.assertEqual(self.pair(source)['status'], 'equivalent')
        self.assertEqual(self.pair('def f(x: int):\n return x ^ x', 'def f(x: int):\n return 0')['status'], 'equivalent')

    def test_constant_masks_are_unbounded(self):
        self.oracle('x & 5', [-2**80, -9, -1, 0, 1, 9, 2**80 + 7], ('x',))
        result = self.pair('def f(x: int):\n return x & 1', 'def f(x: int):\n return x % 2')
        self.assertEqual(result['status'], 'equivalent', result)

    def test_bitwise_abstract_model_covers_unbounded_integers(self):
        result = self.pair('def f(x: int, y: int):\n return x ^ y')
        self.assertEqual(result['status'], 'equivalent', result)
        result = self.pair('def f(x: int, y: int):\n return x ^ y', assume=f'x == {2**70} and y == 1')
        self.assertEqual(result['status'], 'equivalent', result)
        result = self.pair('def f(x: int):\n if False:\n  return x ^ (2**70)\n return 0')
        self.assertEqual(result['status'], 'equivalent', result)

    def test_signed_shifts_and_negative_count(self):
        for op in ('<<', '>>'):
            self.oracle('x ' + op + ' y', [-2, -1, 0, 1, 2])
        self.oracle('x >> 3', [-2**80-1, -9, -1, 0, 1, 9, 2**80], ('x',))
        self.assertEqual(self.pair('def f(x: int):\n return x << 64')['status'], 'equivalent')
        self.assertEqual(self.pair('def f(x: int):\n return 1 << x')['status'], 'incomplete')

    def test_boolean_numeric_coercion(self):
        self.assertEqual(self.pair('def f(x: bool, y: bool):\n return x & y', 'def f(x: bool, y: bool):\n return x and y')['status'], 'equivalent')
        self.oracle('(x < y) + x', [-2, -1, 0, 1, 2])
        self.assertEqual(self.pair('def f(x: int):\n return abs(x > 0)', 'def f(x: int):\n return 1 if x > 0 else 0')['status'], 'equivalent')
        self.assertEqual(self.pair('def f(x: int):\n return (x == 0) == 1', 'def f(x: int):\n return x == 0')['status'], 'equivalent')

    def test_globals_lookup_membership_and_replay(self):
        source = 'A = [4, 7]\nD = {1: 9, -2: 4}\nS = {1, 3}\ndef f(x: int):\n if x in S:\n  return D[x]\n return A[x]'
        different = source.replace('1: 9', '1: 10')
        result = self.pair(source, different, assume='x == 1')
        self.assertEqual(result['status'], 'different', result)
        self.assertTrue(result['replay']['verified'])
        ns = {}
        exec(Program(source, 'f').replay_source('f'), ns)
        for value, kind in ((3, KeyError), (4, IndexError)):
            with self.assertRaises(kind):
                ns['f'](value)
        self.assertEqual(self.pair(source, assume='x == 3')['status'], 'equivalent')

    def test_invalidated_or_mutating_globals_are_rejected(self):
        for setup in ('A = [1]\nA[0] = 2', 'A = [1]\nA = unknown()', 'A = [1]\nif True:\n A[0] = 2'):
            result = self.pair(setup + '\ndef f(x: int):\n return A[x]')
            self.assertEqual(result['status'], 'unsupported', result)
        result = self.pair('S = {1,2}\ndef f(x: int):\n return S[x]')
        self.assertEqual(result['status'], 'unsupported')

    def test_builtin_shadow_local_and_helper_shapes(self):
        source = 'def pick(a,b):\n a0,a1=a\n b0,b1=b\n return a0 < b0 or a1 < b1\ndef f(x: int, y: int):\n return pick((x,1),(y,2))'
        result = self.pair(source, 'def f(x: int, y: int):\n return True')
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(self.pair('def f(x: int):\n sum = x + 2\n return sum')['status'], 'equivalent')
        self.assertEqual(self.pair('def f(x: int):\n sum = x\n return sum([1])')['status'], 'unsupported')
        self.assertEqual(self.pair('def helper(x):\n return x\ndef f(x: int):\n return helper(x)')['status'], 'equivalent')
        decorated = '@unknown\ndef helper(x):\n return x\ndef f(x: int):\n return helper(x)'
        self.assertEqual(self.pair(decorated)['status'], 'unsupported')

    def test_specialized_summaries_preserve_call_context(self):
        source = 'def h(n):\n while n < 0:\n  pass\n return n\ndef f(x: int):\n if x >= 0:\n  return h(x)\n return h(x)'
        result = self.pair(source, loop_bound=1, adaptive=True, total_timeout=5, max_attempts=1)
        self.assertEqual(result['status'], 'incomplete', result)
        source = source.replace('return h(x)\n return h(x)', 'return h(x)\n return 0')
        result = self.pair(source, 'def f(x: int):\n return x if x >= 0 else 0', loop_bound=0)
        self.assertEqual(result['status'], 'equivalent', result)

    def test_local_helper_snapshot_and_adaptive_replay(self):
        lib = self.root / 'lib'
        lib.mkdir()
        helper = lib / 'util.py'
        helper.write_text('def twice(x):\n return x * 2\n')
        source = 'from lib.util import twice\ndef f(x: int):\n return twice(x)'
        result = self.pair(source, 'def f(x: int):\n return x * 2')
        self.assertEqual(result['status'], 'equivalent', result)
        result = self.pair(source, 'def f(x: int):\n return x * 2 + 1', adaptive=True, total_timeout=5)
        self.assertEqual(result['status'], 'different', result)
        self.assertTrue(result['replay']['verified'])
        helper.write_text('raise RuntimeError("Do not run")\ndef twice(x):\n return x * 2\n')
        self.assertEqual(self.pair(source)['status'], 'unsupported')

    def test_hash_and_platform_constant(self):
        self.oracle('hash(x)', [-2**100, -sys.hash_info.modulus, -1, 0, 1, sys.hash_info.modulus, 2**100], ('x',))
        source = 'import sys\ndef f(x: int):\n return x == sys.maxsize'
        result = self.pair(source, 'def f(x: int):\n return False', assume=f'x == {sys.maxsize}')
        self.assertEqual(result['status'], 'different', result)
        self.assertTrue(result['replay']['verified'])

    def test_fresh_dictionary_updates_preserve_keys_and_reject_aliases(self):
        source = 'def f(x: int):\n d = {1: 4, 2: 5, 1: x}\n d[3] = 9\n d[1] = x + 1\n return d[1] + len(d)'
        self.assertEqual(self.pair(source, 'def f(x: int):\n return x + 4')['status'], 'equivalent')
        source = 'def f(x: int):\n d={1: x}\n e=d\n e[1]=2\n return d[1]'
        self.assertEqual(self.pair(source)['status'], 'unsupported')
        self.assertEqual(self.pair('def f(x: int):\n d={}\n return d.has_key(x)')['status'], 'unsupported')
        self.assertEqual(self.pair('def f(x: int):\n d={}\n d[x]=1\n return 0')['status'], 'unsupported')
        source = 'def f(x: int):\n d={1:x,2:0,1:x}\n return [k for k in d.keys()]'
        self.assertEqual(self.pair(source, 'def f(x: int):\n return [1,2]')['status'], 'equivalent')

    def test_read_only_dictionary_inputs_and_missing_keys(self):
        source = 'def f(d: dict[int,int], x: int):\n return d[x]'
        other = 'def f(d: dict[int,int], x: int):\n if x not in d:\n  raise KeyError()\n return d[x]'
        self.assertEqual(self.pair(source, other)['status'], 'equivalent')
        self.assertEqual(self.pair('def f(d: dict[int,int]):\n return len(d)')['status'], 'unsupported')
        self.assertEqual(self.pair('def f(d: dict[int,int]):\n d[1]=0\n return 0')['status'], 'unsupported')
        source = 'def f(d: dict[int,int]):\n return d[42]'
        result = self.pair(source, 'def f(d: dict[int,int]):\n return 0', assume='d == {42:6}', adaptive=True, total_timeout=5)
        self.assertEqual(result['status'], 'different', result)
        self.assertEqual(result['inputs']['d'], {42: 6})
        self.assertTrue(result['replay']['verified'])

    def test_dictionary_witness_preserves_finite_map_constraints(self):
        for assumption in ('d == {7:3}', 'd != {}', 'd != {} and 42 not in d'):
            result = self.pair('def f(d: dict[int,int]):\n return 0', 'def f(d: dict[int,int]):\n return 1', assume=assumption)
            self.assertEqual(result['status'], 'different', result)
            self.assertTrue(eval(assumption, {}, result['inputs']), result)
        result = self.pair('def f(d: dict[int,int]):\n return d[1]', 'def f(d: dict[int,int]):\n return 0', assume='d == {}')
        self.assertEqual(result['status'], 'different', result)
        self.assertEqual(result['replay']['old']['value'], 'KeyError')
        self.assertEqual(result['inputs']['d'], {})

    def test_metadata_decorators_and_simple_length_objects(self):
        source = 'from symbolic.args import *\n@symbolic(a=0)\ndef f(a):\n return a + 1'
        self.assertEqual(self.pair(source)['status'], 'equivalent')
        missing = source.replace('import *', 'import concrete')
        self.assertEqual(self.pair(missing)['status'], 'unsupported')
        source = 'class Foo:\n def __init__(self,x):\n  self.x=x\n def __len__(self):\n  return self.x\ndef f(x: int):\n a=Foo(x)\n return len(a)'
        other = 'def f(x: int):\n if x < 0:\n  raise ValueError()\n if x > ' + str(sys.maxsize) + ':\n  raise OverflowError()\n return x'
        self.assertEqual(self.pair(source, other)['status'], 'equivalent')
        result = self.pair(source, 'def f(x: int):\n return 0', assume='x == 2')
        self.assertEqual(result['status'], 'different', result)
        self.assertTrue(result['replay']['verified'])
        unsafe = source.replace('def __init__(self,x):', 'def __init__(self,x: unknown()):')
        self.assertEqual(self.pair(unsafe)['status'], 'unsupported')

    def test_print_is_explicitly_outside_return_observation(self):
        result = self.pair('def f(x: int):\n print("hello",x)\n return x', 'def f(x: int):\n return x + 1')
        self.assertEqual(result['status'], 'different', result)
        self.assertTrue(result['replay']['verified'])
        self.assertIn('stdout and final file contents are not compared', result['observation'])

    def test_restricted_float_conversion_and_coverage(self):
        self.oracle('int(x / 2)', [-2**53, -9, -1, 0, 1, 9, 2**53], ('x',))
        self.assertEqual(self.pair('def f(x: int):\n return int(x / 2)')['status'], 'equivalent')
        self.assertEqual(self.pair('def f(x: int):\n return int(x / 3)')['status'], 'unsupported')
        self.assertEqual(self.pair('def f(x: int):\n return x / 2')['status'], 'unsupported')


if __name__ == '__main__':
    unittest.main()
