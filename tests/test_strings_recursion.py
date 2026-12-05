"""Independent Python checks for ASCII strings and bounded recursive summaries."""
import itertools
import tempfile
import unittest
from pathlib import Path

from analyzer import compare


class StringRecursionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def pair(self, old, new=None, **options):
        a, b = self.root / 'a.py', self.root / 'b.py'
        a.write_text(old)
        b.write_text(old if new is None else new)
        return compare(a, b, 'f', **options)

    def test_string_length_concat_and_inference(self):
        a = 'def f(text: str):\n return len(text + "abc")'
        b = 'def f(text: str):\n return len(text) + 3'
        self.assertEqual(self.pair(a, b)['status'], 'equivalent')
        self.assertEqual(self.pair('def f(s):\n return s.startswith("a")')['input_types'], {'s': 'str'})
        self.assertEqual(self.pair('def f(s):\n return s + "!"')['input_types'], {'s': 'str'})

    def test_prefix_suffix_find_membership(self):
        cases = [
            ('return s.startswith("ab")', 'return s[:2] == "ab"'),
            ('return s.endswith("ab")', 'return s[-2:] == "ab"'),
            ('return "ab" in s', 'return s.find("ab") >= 0'),
            ('return "ab" not in s', 'return s.find("ab") == -1'),
        ]
        for a, b in cases:
            result = self.pair('def f(s: str):\n ' + a, 'def f(s: str):\n ' + b, assume='len(s) <= 6')
            self.assertEqual(result['status'], 'equivalent', result)

    def test_index_errors_negative_indices_and_order(self):
        a = 'def f(s: str):\n return s[0]'
        b = 'def f(s: str):\n return s[:1]'
        result = self.pair(a, b)
        self.assertEqual(result['status'], 'different', result)
        self.assertEqual(result['inputs'], {'s': ''})
        self.assertTrue(result['replay']['verified'])
        self.assertEqual(self.pair('def f(s: str):\n return s[-1]',
                                   'def f(s: str):\n return s[len(s)-1]', assume='len(s) > 0')['status'], 'equivalent')
        # Tuple RHS checks which error occurs first.
        a = 'def f(s: str):\n a,b = s[0], 1 // 0\n return b'
        self.assertEqual(self.pair(a, 'def f(s: str):\n raise IndexError()', assume='s == ""')['status'], 'equivalent')
        a = 'def f(s: str):\n a,b = 1 // 0, s[0]\n return a'
        self.assertEqual(self.pair(a, 'def f(s: str):\n raise ZeroDivisionError()', assume='s == ""')['status'], 'equivalent')

    def test_ascii_model_replay_preserves_control_and_escape_characters(self):
        for text in ('\x00', '\n', '\\u{0}', '\\n', 'a"b'):
            result = self.pair('def f(s: str):\n return s', 'def f(s: str):\n return s + "x"', assume='s == ' + repr(text))
            self.assertEqual(result['status'], 'different', result)
            self.assertEqual(result['inputs']['s'], text)
            self.assertTrue(result['replay']['verified'])
        self.assertEqual(self.pair('def f(s: str):\n return s', assume='s == "é"')['status'], 'unsupported')

    def test_slices_against_python(self):
        for text in ('', 'a', 'ab', 'abc', 'abca'):
            for part in (':', '1:', ':-1', '-8:2', '2:1', '-3:-1', '::-1', '::2', '::-2'):
                expected = eval('text[' + part + ']')
                old = f'def f(s: str):\n return s[{part}]'
                new = f'def f(s: str):\n return {expected!r}'
                result = self.pair(old, new, assume='s == ' + repr(text), sequence_bound=4)
                self.assertEqual(result['status'], 'equivalent', (text, part, result))
        self.assertEqual(self.pair('def f(s: str):\n return s[::-1]', sequence_bound=2)['status'], 'incomplete')
        self.assertEqual(self.pair('def f(s: str):\n return s[::0]', 'def f(s: str):\n raise ValueError()')['status'], 'equivalent')

    def test_count_replace_against_python(self):
        for text, needle, replacement in itertools.product(('', 'a', 'aaaa', 'ababa'), ('', 'a', 'ab'), ('', 'a', 'ab')):
            for expression, expected in [('s.count(' + repr(needle) + ')', text.count(needle)),
                    ('s.replace(' + repr(needle) + ',' + repr(replacement) + ')', text.replace(needle, replacement))]:
                old = 'def f(s: str):\n return ' + expression
                new = 'def f(s: str):\n return ' + repr(expected)
                result = self.pair(old, new, assume='s == ' + repr(text), sequence_bound=5)
                self.assertEqual(result['status'], 'equivalent', (text, needle, replacement, result))
        self.assertEqual(self.pair('def f(s: str):\n return s.replace("a", "b")', sequence_bound=2)['status'], 'incomplete')

    def test_string_iteration_and_truthiness(self):
        a = 'def f(s: str):\n result = ""\n for c in s:\n  result = result + c\n return result'
        self.assertEqual(self.pair(a, 'def f(s: str):\n return s', assume='len(s) <= 3', loop_bound=3)['status'], 'equivalent')
        self.assertEqual(self.pair(a, loop_bound=1)['status'], 'incomplete')
        self.assertEqual(self.pair('def f(s: str):\n return s or "fallback"',
                                   'def f(s: str):\n return s if len(s) else "fallback"')['status'], 'equivalent')

    def test_fibonacci_recursion_exact_bounded_domain(self):
        source = 'def f(n: int):\n if n < 2:\n  return n\n return f(n-1) + f(n-2)'
        for n, expected in enumerate((0,1,1,2,3,5,8)):
            result = self.pair(source, f'def f(n: int):\n return {expected}', assume=f'n == {n}', call_bound=8)
            self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(self.pair(source, call_bound=3)['status'], 'incomplete')
        self.assertEqual(self.pair(source, 'def f(n: int):\n return 999', assume='n == 0')['status'], 'different')

    def test_mutual_recursion_and_infinite_recursion(self):
        source = 'def odd(n: int):\n if n == 0:\n  return False\n return f(n-1)\n\ndef f(n: int):\n if n == 0:\n  return True\n return odd(n-1)'
        result = self.pair(source, 'def f(n: int):\n return n % 2 == 0', assume='0 <= n <= 5', call_bound=7)
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(self.pair('def f(n: int):\n return f(n)', call_bound=2)['status'], 'incomplete')

    def test_recursive_strings_and_exception_propagation(self):
        source = 'def f(s: str):\n if not s:\n  return ""\n return s[-1] + f(s[:-1])'
        result = self.pair(source, 'def f(s: str):\n return s[::-1]', assume='len(s) <= 3', call_bound=5, sequence_bound=4)
        self.assertEqual(result['status'], 'equivalent', result)
        a = 'def helper(s: str):\n return s[0]\n\ndef f(s: str):\n return helper(s)'
        self.assertEqual(self.pair(a, 'def f(s: str):\n return s[0]')['status'], 'equivalent')

    def test_invalid_bounds_and_constraint_keyword_calls(self):
        source = 'def f(s: str):\n return s'
        self.assertEqual(self.pair(source, call_bound=0)['status'], 'unsupported')
        self.assertEqual(self.pair(source, sequence_bound=0)['status'], 'unsupported')
        self.assertEqual(self.pair(source, assume='len(s, bad=1) == 0')['status'], 'unsupported')

    def test_string_repetition(self):
        for n in range(-2,5):
            a = 'def f(n: int):\n return "ab" * n'
            b = 'def f(n: int):\n return ' + repr('ab' * n)
            self.assertEqual(self.pair(a, b, assume=f'n == {n}', sequence_bound=4)['status'], 'equivalent')
        self.assertEqual(self.pair('def f(n: int):\n return "" * n', 'def f(n: int):\n return ""')['status'], 'equivalent')

    def test_case_classification_strip_and_join_against_python(self):
        inputs = ('', 'aB2', ' Ab ', '\x1cA\x1f', '\t\n', '\\u{0}')
        expressions = ('s.lower()', 's.upper()', 's.swapcase()', 's.strip()', 's.lstrip()', 's.rstrip()',
                       's.isdigit()', 's.isalpha()', 's.isalnum()', 's.isspace()',
                       '"-".join(s)', '"".join(c for c in s if c not in ["a", "B"])')
        for text, expression in itertools.product(inputs, expressions):
            expected = eval(expression, {}, {'s': text})
            a = 'def f(s: str):\n return ' + expression
            b = 'def f(s: str):\n return ' + repr(expected)
            result = self.pair(a, b, assume='s == ' + repr(text), sequence_bound=8)
            self.assertEqual(result['status'], 'equivalent', (text, expression, result))

    def test_character_and_decimal_conversions(self):
        for number in (0, 1, 65, 97, 127):
            result = self.pair('def f(n: int):\n return ord(chr(n))', 'def f(n: int):\n return n', assume=f'n == {number}')
            self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(self.pair('def f(n: int):\n return chr(n)', assume='n == 128')['status'], 'incomplete')
        self.assertEqual(self.pair('def f(n: int):\n return chr(n)', 'def f(n: int):\n raise ValueError()', assume='n == -1')['status'], 'equivalent')
        for text in ('0', '-10', '+12', '001'):
            self.assertEqual(self.pair('def f(s: str):\n return int(s)', 'def f(s: str):\n return ' + str(int(text)), assume='s == ' + repr(text))['status'], 'equivalent')
        self.assertEqual(self.pair('def f(s: str):\n return int(s)', assume='s == " 1"')['status'], 'incomplete')
        self.assertEqual(self.pair('def f(n: int):\n return int(str(n))', 'def f(n: int):\n return n')['status'], 'equivalent')

    def test_equality_alone_does_not_force_string_characters_to_integers(self):
        source = 'def f(s):\n return s[0] == s[1]'
        result = self.pair(source, assume='len(s) >= 2')
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(result['input_types'], {'s': 'str'})

    def test_summary_cache_respects_remaining_call_depth(self):
        source = 'def h(n: int):\n if n == 0:\n  return 0\n return 1 + h(n-1)\n\ndef wrap(n: int):\n return h(n)\n\ndef f(n: int):\n return h(n) + wrap(n)'
        self.assertEqual(self.pair(source, assume='n == 1', call_bound=3)['status'], 'incomplete')
        self.assertEqual(self.pair(source, 'def f(n: int):\n return 2', assume='n == 1', call_bound=4)['status'], 'equivalent')

    def test_incomplete_reports_an_uncovered_input(self):
        source = 'def f(s: str):\n return s[::-1]'
        result = self.pair(source, sequence_bound=2)
        self.assertEqual(result['status'], 'incomplete')
        self.assertGreater(len(result['uncovered_inputs']['s']), 2)
        self.assertEqual(result['sequence_bound'], 2)
        source = 'def f(n: int):\n if n == 0:\n  return 0\n return 1 + f(n-1)'
        result = self.pair(source, assume='n >= 0', call_bound=2)
        self.assertEqual(result['status'], 'incomplete')
        self.assertGreaterEqual(result['uncovered_inputs']['n'], 2)
