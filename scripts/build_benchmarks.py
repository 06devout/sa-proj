"""Rebuild all benchmark inputs deterministically from pinned sources and explicit mutations."""
import ast
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / 'benchmarks'
CASES = BASE / 'cases'


def main():
    CASES.mkdir(exist_ok=True)
    cases = []
    provenance = []
    def add(name, old, new, function='f', assume='True', bounds=None, expected='different', origin='synthetic', loop_bound=16):
        directory = CASES / name
        directory.mkdir(exist_ok=True)
        (directory / 'old.py').write_text(old.strip() + '\n')
        (directory / 'new.py').write_text(new.strip() + '\n')
        cases.append(dict(name=name, old=f'cases/{name}/old.py', new=f'cases/{name}/new.py',
                          function=function, assume=assume, bounds=bounds or {'x': [-1000000, 1000000]},
                          expected=expected, origin=origin, loop_bound=loop_bound))
    specs = [
        ('calendar.py.txt', 'isleap', ['year']),
        ('calendar.py.txt', 'leapdays', ['y1', 'y2']),
        ('pydatetime.py.txt', '_days_before_year', ['year']),
        ('pydatetime.py.txt', '_cmp', ['x', 'y']),
    ]
    extracted = {}
    for filename, name, parameters in specs:
        source = (BASE / 'upstream' / filename).read_text()
        fn = next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == name)
        original_body = ast.dump(ast.Module(body=fn.body, type_ignores=[]), include_attributes=False)
        for arg in fn.args.args:
            arg.annotation = ast.Name(id='int', ctx=ast.Load())
        code = ast.unparse(fn)
        adapted = ast.parse(code).body[0]
        assert original_body == ast.dump(ast.Module(body=adapted.body, type_ignores=[]), include_attributes=False)
        extracted[name] = code
        provenance.append({'function': name, 'file': filename, 'version': 'CPython v3.13.0',
                           'original_lines': [fn.lineno, fn.end_lineno],
                           'sha256': hashlib.sha256(source.encode()).hexdigest(),
                           'adaptation': 'Added int parameter annotations only; function body AST unchanged'})
    source = extracted['isleap']
    add('leap_century_mutant', source, source.replace('year % 100 != 0', 'True'), 'isleap',
        '1 <= year <= 9999', {'year': [1, 9999]}, origin='CPython-derived mutant')
    add('leap_refactor', source, '''def isleap(year: int):
    if year % 400 == 0:
        return True
    if year % 100 == 0:
        return False
    return year % 4 == 0''', 'isleap', '1 <= year <= 9999', {'year': [1, 9999]}, 'equivalent', 'CPython-derived refactor')
    source = extracted['leapdays']
    add('leapdays_off_by_one', source, source.replace('y2 -= 1', 'y2 -= 0'), 'leapdays',
        '1 <= y1 <= y2 <= 9999', {'y1': [1, 9999], 'y2': [1, 9999]}, origin='CPython-derived mutant')
    add('leapdays_refactor', source, '''def count(y: int):
    return y // 4 - y // 100 + y // 400

def leapdays(y1: int, y2: int):
    return count(y2 - 1) - count(y1 - 1)''', 'leapdays', '1 <= y1 <= y2 <= 9999',
        {'y1': [1, 9999], 'y2': [1, 9999]}, 'equivalent', 'CPython-derived refactor')
    source = extracted['_days_before_year']
    add('days_century_sign', source, source.replace('- y // 100', '+ y // 100'), '_days_before_year',
        '1 <= year <= 9999', {'year': [1, 9999]}, origin='CPython-derived mutant')
    add('days_refactor', source, '''def _days_before_year(year: int):
    prior = year - 1
    leap = prior // 4 - prior // 100 + prior // 400
    return 365 * prior + leap''', '_days_before_year', '1 <= year <= 9999', {'year': [1, 9999]}, 'equivalent', 'CPython-derived refactor')
    source = extracted['_cmp']
    add('compare_equal_mutant', source, source.replace('0 if x == y', '1 if x == y'), '_cmp',
        '-1000000 <= x <= 1000000 and -1000000 <= y <= 1000000', {'x': [-1000000, 1000000], 'y': [-1000000, 1000000]}, origin='CPython-derived mutant')
    add('compare_refactor', source, '''def _cmp(x: int, y: int):
    if x < y:
        return -1
    if x > y:
        return 1
    return 0''', '_cmp', bounds={'x': [-1000000, 1000000], 'y': [-1000000, 1000000]}, expected='equivalent', origin='CPython-derived refactor')
    add('rare_boundary', 'def f(x: int):\n return x >= 123456789', 'def f(x: int):\n return x > 123456789',
        assume='0 <= x <= 1000000000', bounds={'x': [0, 1000000000]})
    add('discount_boundary', 'def f(subtotal: int, discount: int):\n return subtotal >= 10000 and subtotal - discount >= 8000',
        'def f(subtotal: int, discount: int):\n return subtotal >= 10000 and subtotal - discount > 8000',
        assume='0 <= discount <= subtotal <= 1000000', bounds={'subtotal': [0, 1000000], 'discount': [0, 1000000]})
    add('overlapping_priority', '''def f(x: int):
    if x >= 100:
        return 1
    if x >= 50:
        return 2
    return 3''', '''def f(x: int):
    if x >= 50:
        return 2
    if x >= 100:
        return 1
    return 3''')
    add('exception_type', 'def f(x: int):\n assert x >= 0\n return x',
        'def f(x: int):\n if x < 0:\n  raise ValueError("negative")\n return x')
    add('clamp_refactor', 'def f(x: int):\n return max(0, min(100, x))',
        'def f(x: int):\n if x < 0:\n  return 0\n if x > 100:\n  return 100\n return x', expected='equivalent')
    add('signed_division', 'def f(x: int):\n return x // 4', 'def f(x: int):\n return (x + 3) // 4')
    loop = '''def f(n: int):
    total = 0
    for i in range(n):
        total += 3
    return total'''
    add('loop_refactor', loop, 'def f(n: int):\n return n * 3', assume='0 <= n <= 12', bounds={'n': [0, 12]}, expected='equivalent', loop_bound=12)
    add('loop_mutant', loop, loop.replace('total += 3', 'total += 4'), assume='0 <= n <= 12', bounds={'n': [0, 12]}, loop_bound=12)
    add('loop_unbounded', loop, loop, assume='n >= 0', bounds={'n': [0, 1000]}, expected='equivalent', loop_bound=0)
    while_loop = 'def f(n: int):\n i = 0\n total = 0\n while i < n:\n  total += 3\n  i += 1\n return total'
    add('while_unbounded', while_loop, 'def f(n: int):\n return max(n, 0) * 3',
        bounds={'n': [-1000, 1000]}, expected='equivalent', loop_bound=0)
    add('while_stride_two', 'def f(n: int):\n i = 0\n while i <= n:\n  i += 2\n return i',
        'def f(n: int):\n return max(0, n // 2 + 1) * 2', bounds={'n': [-1000, 1000]}, expected='equivalent', loop_bound=0)
    add('negative_range_unbounded', 'def f(n: int):\n total = 0\n for i in range(n, 0, -3):\n  total += 2\n return total',
        'def f(n: int):\n return max(0, (n + 2) // 3) * 2', bounds={'n': [-1000, 1000]}, expected='equivalent', loop_bound=0)
    dependent_loop = 'def f(n: int):\n i = 0\n total = 1\n while i < n:\n  total *= 2\n  i += 1\n return total'
    add('loop_dependent_fallback', dependent_loop, dependent_loop, assume='n >= 0',
        bounds={'n': [0, 1000]}, expected='incomplete', loop_bound=4)
    sum_for = 'def f(n: int):\n total = 0\n for i in range(n):\n  total += i\n return total'
    sum_while = 'def f(n: int):\n i = 0\n total = 0\n while i < n:\n  total += i\n  i += 1\n return total'
    add('sum_unbounded_refactor', sum_for, sum_while, bounds={'n': [-1000, 1000]}, expected='equivalent', loop_bound=0)
    add('sum_unbounded_mutant', sum_for, sum_while.replace('total += i', 'total += i + 1'), bounds={'n': [-1000, 1000]}, loop_bound=0)
    add('variable_power_rejected', 'def f(x: int):\n return x ** x', 'def f(x: int):\n return x ** x', expected='unsupported')
    source = '''def helper(x: int):
    if x < 0:
        return -x
    return x

def f(x: int):
    return helper(x) + helper(x + 1)'''
    add('helper_refactor', source, 'def f(x: int):\n return abs(x) + abs(x + 1)', expected='equivalent')
    add('helper_mutant', source, source.replace('return -x', 'return x'))
    (BASE / 'manifest.json').write_text(json.dumps(cases, indent=2) + '\n')
    (BASE / 'provenance.json').write_text(json.dumps(provenance, indent=2) + '\n')
    print(f'Built {len(cases)} benchmark pairs')


if __name__ == '__main__':
    main()
