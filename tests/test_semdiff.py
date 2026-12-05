import tempfile
import unittest
from pathlib import Path
from semdiff import compare


class ComparisonTests(unittest.TestCase):
    def check_pair(self, old, new, assume='True'):
        with tempfile.TemporaryDirectory() as directory:
            a, b = Path(directory) / 'a.py', Path(directory) / 'b.py'
            a.write_text(old)
            b.write_text(new)
            return compare(a, b, 'f', assume)

    def test_refactoring(self):
        self.assertEqual(self.check_pair('def f(x: int):\n return x >= 0',
            'def f(x: int):\n if x < 0:\n  return False\n return True')['status'], 'equivalent')

    def test_boundary(self):
        result = self.check_pair('def f(x: int):\n return x >= 10', 'def f(x: int):\n return x > 10')
        self.assertEqual(result['inputs'], {'x': 10})
        self.assertEqual(result['old']['value'], True)
        self.assertEqual(result['new']['value'], False)

    def test_domain(self):
        self.assertEqual(self.check_pair('def f(x: int):\n return x >= 10',
            'def f(x: int):\n return x > 10', 'x > 10')['status'], 'equivalent')

    def test_empty(self):
        self.assertEqual(self.check_pair('def f(x: int):\n return x',
            'def f(x: int):\n return x', 'x < 0 and x > 0')['status'], 'empty_domain')

    def test_assignment(self):
        self.assertEqual(self.check_pair('def f(x: int):\n y = x + 1\n return y',
            'def f(x: int):\n return 1 + x')['status'], 'equivalent')

    def test_rejections(self):
        for body in ['return x / 2', 'return x ** x', 'return print(x)']:
            with self.subTest(body=body):
                self.assertEqual(self.check_pair('def f(x: int):\n ' + body,
                    'def f(x: int):\n return x')['status'], 'unsupported')

    def test_boolean(self):
        self.assertEqual(self.check_pair('def f(x: bool):\n return not x',
            'def f(x: bool):\n return x == False')['status'], 'equivalent')

    def test_modulo(self):
        self.assertEqual(self.check_pair('def f(x: int):\n return x % 4 == 0',
            'def f(x: int):\n return (x + 4) % 4 == 0')['status'], 'equivalent')

    def test_exhaustive_thresholds(self):
        for a in range(-3, 4):
            for b in range(-3, 4):
                result = self.check_pair(f'def f(x: int):\n return x >= {a}',
                    f'def f(x: int):\n return x > {b}', '-5 <= x <= 5')
                expected = all((x >= a) == (x > b) for x in range(-5, 6))
                self.assertEqual(result['status'] == 'equivalent', expected)
                if not expected:
                    x = result['inputs']['x']
                    self.assertNotEqual(x >= a, x > b)


if __name__ == '__main__':
    unittest.main()
