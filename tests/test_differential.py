"""Independent CPython exhaustive oracle over seeded small programs."""
import itertools
import random
import tempfile
import unittest
from pathlib import Path

from analyzer import compare


def concrete_outcome(fn, values):
    try:
        result = fn(*values)
        return type(result).__name__, result
    except (ValueError, AssertionError) as error:
        return 'exception', type(error).__name__


class DifferentialTests(unittest.TestCase):
    def test_seeded_programs_against_exhaustive_python(self):
        rng = random.Random(20261204)
        with tempfile.TemporaryDirectory() as directory:
            a, b = Path(directory) / 'a.py', Path(directory) / 'b.py'
            for index in range(80):
                threshold, offset, modulus = rng.randint(-4, 4), rng.randint(-3, 3), rng.randint(1, 5)
                expression = rng.choice(['x + y', 'x - y', f'x // {modulus}', f'y % {modulus}', 'abs(x)', 'min(x, y)'])
                old = f'''def f(x: int, y: int):
    z = {expression}
    if x + y >= {threshold}:
        z += {offset}
    else:
        z -= {offset}
    if x < y:
        z = -z
    return z
'''
                new = old if index % 3 == 0 else old.replace(f'>= {threshold}', f'> {threshold}') if index % 3 == 1 else old.replace('return z', 'return z + 1')
                functions = []
                for path, source in ((a, old), (b, new)):
                    path.write_text(source)
                    namespace = {}
                    exec(source, namespace)
                    functions.append(namespace['f'])
                equivalent = all(concrete_outcome(functions[0], values) == concrete_outcome(functions[1], values)
                                 for values in itertools.product(range(-4, 5), repeat=2))
                for mode in (True, False):
                    result = compare(a, b, 'f', '-4 <= x <= 4 and -4 <= y <= 4', merge=mode, prune=mode)
                    self.assertEqual(result['status'], 'equivalent' if equivalent else 'different', (index, mode, result))
                    if not equivalent:
                        values = list(result['inputs'].values())
                        self.assertNotEqual(concrete_outcome(functions[0], values), concrete_outcome(functions[1], values))
