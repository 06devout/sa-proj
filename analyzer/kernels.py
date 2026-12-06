"""Inductively checked summaries for two exact binary-GCD kernel shapes.

The source must alpha-match a complete template; names/file paths are irrelevant.
Certificates use the well-founded binary recurrence as specification, not an
assumed result for a benchmark. Recursion stack exhaustion remains observable.
"""
import ast
import copy
import hashlib
from functools import lru_cache
import z3

from .semantics import GCD, RECURSION_SAFE

RECURSIVE = '''def kernel(u,v):
 if u == v:
  return u
 if u == 0:
  return v
 if v == 0:
  return u
 if not (u & 1):
  if v & 1:
   return kernel(u >> 1,v)
  else:
   return kernel(u >> 1,v >> 1) << 1
 else:
  if not (v & 1):
   return kernel(u,v >> 1)
  if u > v:
   return kernel((u-v) >> 1,v)
  return kernel((v-u) >> 1,u)
'''
ITERATIVE = '''def kernel(u,v):
 if u == 0:
  return v
 if v == 0:
  return u
 shift = 0
 while ((u | v) & 1) == 0:
  u = u >> 1
  v = v >> 1
  shift = shift + 1
 while (u & 1) == 0:
  u = u >> 1
 while True:
  while (v & 1) == 0:
   v = v >> 1
  if u > v:
   u,v = v,u
  v = v-u
  if v == 0:
   break
 return u << shift
'''


def canonical(fn):
    fn = copy.deepcopy(fn)
    names = {fn.name: '__self__'}
    for arg in fn.args.args:
        names[arg.arg] = 'p' + str(len(names))
    for node in ast.walk(fn):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id not in names:
            names[node.id] = 'local' + str(len(names))
    class Rename(ast.NodeTransformer):
        def visit_Name(self, node):
            node.id = names.get(node.id, node.id)
            return node
    fn = Rename().visit(fn)
    for arg in fn.args.args:
        arg.arg = names[arg.arg]
        arg.annotation = None
    fn.name, fn.returns = '__kernel__', None
    return ast.dump(fn, include_attributes=False)


SHAPES = {canonical(ast.parse(RECURSIVE).body[0]): 'binary_recursive',
          canonical(ast.parse(ITERATIVE).body[0]): 'binary_iterative'}


def value(a, b):
    return GCD(z3.If(a <= b, a, b), z3.If(a <= b, b, a))


def unfold(a, b):
    # This recurrence strictly decreases a+b at every non-base call on N^2.
    return z3.If(a == b, a, z3.If(a == 0, b, z3.If(b == 0, a,
        z3.If(a % 2 == 0,
              z3.If(b % 2 == 0, 2 * value(a / 2, b / 2), value(a / 2, b)),
              z3.If(b % 2 == 0, value(a, b / 2),
                    z3.If(a > b, value((a-b) / 2, b), value((b-a) / 2, a)))))))


@lru_cache(maxsize=8)
def certificate(kind, timeout=2000):
    a, b, factor, original = z3.Ints('kernel_a kernel_b kernel_factor kernel_original')
    positive = z3.And(a > 0, b > 0, a != b)
    even_a, even_b = a % 2 == 0, b % 2 == 0
    cases = [
        ('both_even', z3.And(positive, even_a, even_b), (a/2, b/2), 2),
        ('left_even', z3.And(positive, even_a, z3.Not(even_b)), (a/2, b), 1),
        ('right_even', z3.And(positive, z3.Not(even_a), even_b), (a, b/2), 1),
        ('odd_left_larger', z3.And(positive, z3.Not(even_a), z3.Not(even_b), a > b), ((a-b)/2, b), 1),
        ('odd_right_larger', z3.And(positive, z3.Not(even_a), z3.Not(even_b), b > a), ((b-a)/2, a), 1),
    ]
    obligations = []
    def prove(name, assumptions, conclusion):
        solver = z3.Solver()
        solver.set(timeout=timeout)
        from .semantics import applications
        for node in applications([assumptions, conclusion]):
            if node.decl() == GCD:
                x, y = node.children()
                solver.add(z3.Implies(z3.And(x >= 0, y >= 0, x == y), node == x),
                           z3.Implies(z3.And(x == 0, y >= 0), node == y),
                           z3.Implies(z3.And(y == 0, x >= 0), node == x))
        solver.add(assumptions, z3.Not(conclusion))
        query = solver.to_smt2()
        if solver.check() != z3.unsat:
            raise ValueError('Kernel induction obligation was not proved: ' + name)
        obligations.append({'name': name, 'smt2': query})
    for name, condition, (x, y), scale in cases:
        prove(name + '_recurrence', condition, unfold(a,b) == scale * value(x,y))
        prove(name + '_well_founded', condition, z3.And(x >= 0, y >= 0, x+y < a+b))
    prove('equal_base', z3.And(a >= 0, a == b), unfold(a,b) == a)
    prove('zero_left_base', z3.And(b >= 0, a == 0), unfold(a,b) == b)
    prove('zero_right_base', z3.And(a >= 0, b == 0), unfold(a,b) == a)
    t = z3.Int('kernel_bit_bound')
    prove('halving_drops_bit_bound', z3.And(a >= 0, t > 0, a < 2*t), a/2 < t)
    prove('odd_difference_drops_bit_bound', z3.And(a > b, b >= 0, t > 0, a < 2*t), (a-b)/2 < t)
    prove('recurrence_respects_sorting', z3.And(a >= 0, b >= 0), unfold(a,b) == unfold(b,a))
    prove('symmetric_specification', z3.And(a >= 0, b >= 0), value(a,b) == value(b,a))
    if kind == 'binary_iterative':
        nonzero = z3.And(a > 0, b > 0)
        prove('remove_common_twos', z3.And(nonzero, even_a, even_b), unfold(a,b) == 2 * value(a/2,b/2))
        prove('remove_left_twos', z3.And(nonzero, even_a, z3.Not(even_b)), unfold(a,b) == value(a/2,b))
        prove('remove_right_twos', z3.And(nonzero, z3.Not(even_a), even_b), unfold(a,b) == value(a,b/2))
        low_or = z3.If(z3.Or(a % 2 == 1, b % 2 == 1), 1, 0)
        prove('common_guard_parity', z3.And(a >= 0, b >= 0), (low_or == 0) == z3.And(even_a,even_b))
        prove('common_twos_exit', z3.And(nonzero, z3.Not(z3.And(even_a,even_b)), even_a), z3.Not(even_b))
        prove('subtract_odd_values', z3.And(nonzero, z3.Not(even_a), z3.Not(even_b), a <= b), unfold(a,b) == unfold(a,b-a))
        prove('subtraction_decreases_sum', z3.And(nonzero, a <= b), z3.And(b-a >= 0, a+(b-a) < a+b))
        prove('halving_positive_decreases', z3.And(a > 0, even_a), z3.And(a/2 > 0, a/2 < a))
        g, next_g = z3.Ints('kernel_g kernel_next_g')
        prove('scaling_invariant', z3.And(factor >= 1, factor*g == original, g == 2*next_g), (2*factor)*next_g == original)
        prove('final_return', z3.And(a > 0, factor >= 1, factor*value(a,0) == original), factor*a == original)
        shift = z3.Int('kernel_shift')
        prove('shift_nonnegative_step', shift >= 0, shift+1 >= 0)
    return {'kind': kind, 'specification': 'well-founded symmetric binary recurrence on nonnegative integers',
            'operator_rules': ['nonnegative x >> 1 is floor(x/2)', '(x|y)&1 is Boolean OR of the two parity bits', 'x << s is x*2**s for s>=0'],
            'foundation': 'recurrence calls decrease a+b; iterative invariant is 2**shift * G(u,v) = G(initial_u,initial_v)',
            'obligations': obligations}


def summarize(executor, fn, args, path):
    kind = SHAPES.get(canonical(fn))
    if kind is None or len(args) != 2 or any(not z3.is_int(a) for a in args):
        return None
    if executor.implicit_frames:
        # Generator/comprehension execution adds frames invisible to call_stack.
        # Reusing a plain-call stack predicate here can prove a false equivalence.
        executor.stats['kernel_context_rejections'] = executor.stats.get('kernel_context_rejections', 0) + 1
        return None
    a, b = args
    context = z3.And(executor.summary_context, executor.evaluation_guard, path)
    executor.solver.push()
    try:
        executor.solver.add(context, z3.Or(a < 0, b < 0))
        applicable = executor.solver.check() == z3.unsat
    finally:
        executor.solver.pop()
    if not applicable:
        return None
    try:
        proof = copy.deepcopy(certificate(kind, executor.options.timeout))
    except (ValueError, z3.Z3Exception):
        executor.stats['kernel_rejections'] = executor.stats.get('kernel_rejections', 0) + 1
        return None
    proof['source_ast_sha256'] = hashlib.sha256(canonical(fn).encode()).hexdigest()
    proof['function'] = fn.name
    executor.kernel_proofs.append(proof)
    executor.stats['kernel_contracts'] = executor.stats.get('kernel_contracts', 0) + 1
    if kind == 'binary_recursive':
        # Total mathematical recursion can still exhaust CPython's finite stack.
        safe = RECURSION_SAFE(a, b, len(executor.call_stack) + 1)
        executor.pending_errors.append((z3.And(path, z3.Not(safe)), 'RecursionError'))
    return value(a, b)
