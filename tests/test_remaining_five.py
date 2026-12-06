"""Non-reflexive checks, independent oracles, and boundary regressions for the five cases."""
import ast
import math
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import z3
from analyzer import compare
from analyzer.kernels import RECURSIVE, ITERATIVE, canonical, SHAPES, certificate
from analyzer.semantics import overflow_limit

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'benchmarks/real/pyexz3/test'


class RemainingFiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def pair(self, old, new=None, **options):
        a,b = self.root / 'a.py', self.root / 'b.py'
        a.write_text(old)
        b.write_text(old if new is None else new)
        return compare(a,b,'f', **options)

    def test_unbounded_bitwise_commutativity_and_ground_refinement(self):
        for op in ('&','|','^'):
            old = f'def f(x: int,y: int):\n return x {op} y'
            new = f'def f(x: int,y: int):\n return y {op} x'
            self.assertEqual(self.pair(old,new)['status'], 'equivalent')
            a,b = (1 << 100)+7, -(1 << 80)+3
            expected = eval(f'a {op} b')
            result = self.pair(old, f'def f(x: int,y: int):\n return {expected}', assume=f'x == {a} and y == {b}')
            self.assertEqual(result['status'], 'equivalent', result)
            self.assertGreater(result['stats'].get('semantic_refinements',0),0)
        result = self.pair('def f(x: int,y: int):\n return x & y', 'def f(x: int,y: int):\n return x | y',
                           assume=f'x == {(1<<100)+7} and y == 1')
        self.assertEqual(result['status'], 'different', result)
        self.assertTrue(result['replay']['verified'])

    def test_refinement_unknown_and_infeasible_bitwise_domain(self):
        old = 'def f(x: int,y: int):\n return x & y'
        a = (1<<100)+1
        with patch('analyzer.semantics.MAX_REFINEMENTS',0):
            result = self.pair(old, 'def f(x: int,y: int):\n return 1', assume=f'x == {a} and y == 1')
        self.assertEqual(result['status'], 'unknown', result)
        self.assertIn('refinement', result['reason'])
        result = self.pair(old, assume=f'x == {a} and y == 1 and (x & y) == 0')
        self.assertEqual(result['status'], 'empty_domain', result)
        with patch('analyzer.semantics.MAX_MODEL_BITS',64):
            result = self.pair('def f(x: int,y: int):\n return 0', 'def f(x: int,y: int):\n return 1',
                               assume=f'x == {1<<100} and y == 1 and (x & y) == 1')
        self.assertEqual(result['status'],'unknown',result)

    def test_refinement_keeps_candidate_inputs_stable(self):
        old = 'def f(key: int):\n h=key*1025\n if (h ^ (h//64)) == key+1:\n  return 0\n return 1'
        new = 'def f(key: int):\n h=key*1025\n return 1 if (h ^ (h//64)) == key+1 else 2'
        result = self.pair(old,new)
        self.assertEqual(result['status'],'different',result)
        self.assertTrue(result['replay']['verified'])
        old = 'def f(d: dict[int,int], x: int):\n return d[x] ^ 1'
        new = 'def f(d: dict[int,int], x: int):\n return d[x]'
        result = self.pair(old,new)
        self.assertEqual(result['status'],'different',result)
        self.assertTrue(result['replay']['verified'])

    def test_float_rounding_and_overflow_boundaries(self):
        for divisor in (1,2,4,2**52):
            limit = overflow_limit(divisor)
            values = [0,1,-1,2**53-1,2**53+1,2**53+3,2**54-1,-(2**54-1),
                      limit-2,limit-1,limit,limit+1,-limit+1,-limit]
            source = f'def f(x: int):\n return int(x / {divisor})'
            for value in values:
                try:
                    expected = int(value / divisor)
                    other = f'def f(x: int):\n return {expected}'
                except OverflowError:
                    other = 'def f(x: int):\n raise OverflowError()'
                result = self.pair(source,other,assume=f'x == {value}')
                self.assertEqual(result['status'], 'equivalent', (divisor,value,result))

    def test_actual_fp_against_independent_piecewise_specification(self):
        source = (DATA/'fp.py').read_text() + '\ndef f(a: int):\n return fp(a)\n'
        limit = overflow_limit(2)
        other = f'''def f(a: int):
 if a % 2:
  return 2
 if a >= {limit} or a <= {-limit}:
  raise OverflowError()
 return 0 if a == 0 else 1
'''
        result = self.pair(source,other)
        self.assertEqual(result['status'], 'equivalent', result)

    def test_actual_bitwise_programs_against_restructured_programs(self):
        old = (DATA/'logical_op.py').read_text() + '\ndef f(in1: int,in2: int):\n return logical_op(in1,in2)\n'
        new = 'def f(in1: int,in2: int):\n return 2 if in2 & in1 == 1 else 3'
        self.assertEqual(self.pair(old,new)['status'], 'equivalent')
        old = (DATA/'hashval.py').read_text() + '\ndef f(key: int):\n return hashval(key)\n'
        new = 'def f(key: int):\n h=key*1025\n return 0 if (h ^ (h//64)) == key+1 else 1'
        self.assertEqual(self.pair(old,new)['status'], 'equivalent')

    def test_gcd_summary_matches_cpython_and_independent_math(self):
        namespace = {}
        source = (DATA/'gcd.py').read_text()
        exec(source, namespace)
        rng = random.Random(731)
        pairs = [(0,0),(0,17),(16,16),(1<<200,1)]
        pairs += [(rng.getrandbits(256),rng.getrandbits(256)) for _ in range(80)]
        for a,b in pairs:
            expected = math.gcd(a,b)
            self.assertEqual(namespace['rec_gcd'](a,b), expected)
            self.assertEqual(namespace['iter_gcd'](a,b), expected)
        old = source + '\ndef f(x: int,y: int):\n return gcd(x,y)\n'
        new = 'def f(x: int,y: int):\n return "OK" if x >= 0 and y >= 0 else "PRE"'
        bound = 1<<256
        result = self.pair(old,new,assume=f'-10 <= x < {bound} and -10 <= y < {bound}')
        self.assertEqual(result['status'], 'equivalent', result)
        zero_source = RECURSIVE + '\ndef f(x: int):\n return kernel(0,x)\n'
        self.assertEqual(self.pair(zero_source,'def f(x: int):\n return x',assume='x >= 0')['status'],'equivalent')
        for a,b in pairs[:4]:
            source = RECURSIVE + '\ndef f(x: int,y: int):\n return kernel(x,y)\n'
            result = self.pair(source, f'def f(x: int,y: int):\n return {math.gcd(a,b)}', assume=f'x == {a} and y == {b}')
            self.assertEqual(result['status'], 'equivalent', result)

    def test_gcd_does_not_hide_real_recursion_errors(self):
        source = RECURSIVE + '\ndef f(x: int,y: int):\n return kernel(x,y)\n'
        exported = self.root/'stack_error.py'
        result = self.pair(source,'def f(x: int,y: int):\n return 1',
                           assume=f'x == {1<<1500} and y == 1',export=exported)
        self.assertEqual(result['status'], 'different', result)
        self.assertEqual(result['replay']['old']['value'], 'RecursionError')
        self.assertTrue(result['replay']['verified'])
        process = subprocess.run([sys.executable,str(exported)],capture_output=True,text=True)
        self.assertEqual(process.returncode,0,process.stderr)

    def test_kernel_certificates_and_mutation_rejection(self):
        for kind in ('binary_recursive','binary_iterative'):
            proof = certificate(kind)
            self.assertGreaterEqual(len(proof['obligations']),16)
            for obligation in proof['obligations']:
                solver = z3.Solver()
                solver.add(z3.parse_smt2_string(obligation['smt2']))
                self.assertEqual(solver.check(),z3.unsat,obligation['name'])
        mutant = ITERATIVE.replace('return u << shift','return (u << shift) + 1')
        self.assertIsNone(SHAPES.get(canonical(ast.parse(mutant).body[0])))
        old = mutant + '\ndef f(x: int,y: int):\n return kernel(x,y)\n'
        result = self.pair(old,'def f(x: int,y: int):\n return 1',assume='x == 1 and y == 1')
        self.assertEqual(result['status'],'different',result)
        self.assertFalse(any(result['stats']['kernel_proofs']))
        with patch('analyzer.kernels.certificate',side_effect=ValueError('injected failed obligation')):
            source = RECURSIVE + '\ndef f(x: int,y: int):\n return kernel(x,y)\n'
            result = self.pair(source,assume='x == 1 and y == 1')
        self.assertEqual(result['status'],'equivalent',result)
        self.assertFalse(any(result['stats']['kernel_proofs']))
        source = RECURSIVE + '\ndef f(x: int,y: int):\n return kernel(x,y)\n'
        result = self.pair(source,assume='x == -1 and y == 1',loop_bound=1)
        self.assertEqual(result['status'],'incomplete',result)
        self.assertFalse(any(result['stats']['kernel_proofs']))

    def test_integer_helper_annotation_does_not_cast_bool(self):
        old = 'def identity(x: int):\n return x\ndef f(flag: bool):\n return identity(flag)'
        self.assertEqual(self.pair(old)['status'],'unsupported')


if __name__ == '__main__':
    unittest.main()
