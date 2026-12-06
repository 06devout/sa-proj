"""Compare external list/string/recursive functions against complete finite-domain truth tables."""
import gzip
import hashlib
import itertools
import json
import sys
from pathlib import Path
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analyzer import compare
from analyzer.replay import value_schema

DATA = ROOT / 'benchmarks' / 'real'


def domain(kind, size=3, alphabet=None):
    if kind == 'int':
        values = list(range(size + 1))
        return values, lambda name: f'0 <= {name} <= {size}'
    alphabet = alphabet or ((-1, 0, 1) if kind == 'list[int]' else ('a', 'B', ' '))
    values = [list(items) if kind == 'list[int]' else ''.join(items)
              for length in range(size + 1) for items in itertools.product(alphabet, repeat=length)]
    def constraint(name):
        clauses = [f'len({name}) <= {size}']
        for index in range(size):
            choices = ' or '.join(f'{name}[{index}] == {value!r}' for value in alphabet)
            clauses.append(f'(len({name}) <= {index} or ({choices}))')
        return ' and '.join(clauses)
    return values, constraint


def observed(fn, values):
    try:
        value = fn(*values)
        return {'kind': 'return', 'value': value, 'value_schema': value_schema(value)}
    except (IndexError, ValueError, TypeError, ZeroDivisionError, AssertionError, RuntimeError, KeyError, OverflowError, FileNotFoundError) as error:
        return {'kind': 'exception', 'value': type(error).__name__}


def changed(value):
    if type(value) is bool:
        return not value
    if type(value) is int:
        return value + 1
    if type(value) is str:
        return value + 'x'
    if type(value) is list:
        return value + [1]
    if type(value) is tuple:
        return (changed(value[0]),) + value[1:]
    raise ValueError('Unsupported truth-table result type')


def table(name, parameters, rows, perturb=False):
    source = [f'def {name}(' + ', '.join(f'{key}: {kind}' for key, kind in parameters.items()) + '):']
    for index, row in enumerate(rows):
        guard = ' and '.join(f'{key} == {value!r}' for key, value in zip(parameters, row['inputs']))
        source.append('    if ' + guard + ':')
        outcome = row['outcome']
        if outcome['kind'] == 'exception':
            source.append('        raise ' + outcome['value'] + '()')
        else:
            value = changed(outcome['value']) if perturb and index == 0 else outcome['value']
            source.append('        return ' + repr(value))
    source.append('    raise ValueError("Outside checked domain")')
    return '\n'.join(source) + '\n'


def run(output):
    output.mkdir(parents=True, exist_ok=True)
    (output / 'domains.json').unlink(missing_ok=True)
    (output / 'DOMAINS.md').unlink(missing_ok=True)
    snapshot = DATA / 'HumanEval.jsonl.gz'
    item = next(item for item in json.loads((DATA / 'sources.json').read_text()) if item['file'] == snapshot.name)
    assert hashlib.sha256(snapshot.read_bytes()).hexdigest() == item['sha256']
    tasks = [json.loads(line) for line in gzip.open(snapshot, 'rt')]
    schemas = [
        (3, {'operations': ('list[int]', 3, None)}),
        (8, {'numbers': ('list[int]', 3, None)}),
        (18, {'string': ('str', 2, ('a','b')), 'substring': ('str', 1, ('a','b'))}),
        (23, {'string': ('str', 3, None)}),
        (27, {'string': ('str', 3, None)}),
        (42, {'l': ('list[int]', 3, None)}),
        (48, {'text': ('str', 3, None)}),
        (50, {'s': ('str', 2, ('a','b','c'))}),
        (51, {'text': ('str', 3, None)}),
        (55, {'n': ('int', 5, None)}),
        (63, {'n': ('int', 5, None)}),
        (73, {'arr': ('list[int]', 3, None)}),
        (100, {'n': ('int', 3, None)}),
    ]
    cases = []
    with tempfile.TemporaryDirectory() as directory:
        old, oracle_path = Path(directory) / 'old.py', Path(directory) / 'oracle.py'
        for index, schema in schemas:
            task = tasks[index]
            source = task['prompt'] + task['canonical_solution']
            namespace = {}
            exec(source, namespace)
            fn = namespace[task['entry_point']]
            axes, constraints, parameters = [], [], {}
            for name, (kind, size, alphabet) in schema.items():
                values, constraint = domain(kind, size, alphabet)
                # The substring problem assumes a nonempty pattern.
                if index == 18 and name == 'substring':
                    values = [value for value in values if value]
                    constraints.append(f'len({name}) >= 1')
                axes.append(values)
                constraints.append('(' + constraint(name) + ')')
                parameters[name] = kind
            inputs = list(itertools.product(*axes))
            rows = [{'inputs': values, 'outcome': observed(fn, values)} for values in inputs]
            assert all(row['outcome']['kind'] == 'return' for row in rows), task['task_id']
            assumption = ' and '.join(constraints)
            old.write_text(source)
            comparisons = []
            for perturb in (False, True):
                oracle = table(task['entry_point'], parameters, rows, perturb)
                oracle_path.write_text(oracle)
                result = compare(old, oracle_path, task['entry_point'], assumption, parameter_types=parameters,
                                 timeout=2000, loop_bound=4, sequence_bound=4, call_bound=8)
                expected = 'different' if perturb else 'equivalent'
                assert result['status'] == expected, (task['task_id'], perturb, result)
                if perturb:
                    actual = [result['inputs'][name] for name in parameters]
                    other_namespace = {}
                    exec(oracle, other_namespace)
                    assert observed(fn, actual) != observed(other_namespace[task['entry_point']], actual)
                comparisons.append({'perturbed': perturb, 'source': oracle, 'analysis': result})
            cases.append({'task': task['task_id'], 'function': task['entry_point'], 'source': source,
                          'parameter_types': parameters, 'constraint': assumption, 'rows': rows, 'comparisons': comparisons})
            print(task['task_id'] + ' truth table verified', flush=True)
    summary = {'real_functions': len(cases), 'comparisons': len(cases) * 2,
               'truth_table_rows': sum(len(case['rows']) for case in cases),
               'equivalent': len(cases), 'different': len(cases)}
    data = {'dataset': item, 'summary': summary, 'cases': cases}
    (output / 'domains.json').write_text(json.dumps(data, indent=2) + '\n')
    lines = ['# 列表、字符串与递归的外部核查', '',
             '原始 HumanEval 函数体保持不变，参数域按题目的整数列表、ASCII 字符串或整数用途显式指定。每个域完整枚举，以独立 CPython 执行构造查找表程序。',
             '分析器必须证明原函数与整张查找表等价，并找出修改第一行结果后的差异，反例还需通过实际执行。所有列表项和字符串字符都受显式约束，查找表覆盖完整声明域。', '',
             '```json', json.dumps(summary, indent=2), '```', '',
             '| 题目 | 函数 | 输入行数 | 正确表 | 修改表 |', '|---|---|---:|---|---|']
    for case in cases:
        lines.append(f"| {case['task']} | {case['function']} | {len(case['rows'])} | equivalent | different |")
    lines += ['', '有限域检查覆盖空序列、正负整数、重复元素、混合大小写、空格与递归基例。字符串域限定 ASCII，列表域限定只读整数列表。',
              '表程序与原始实现采用不同控制结构，原始实现的循环、递归和序列操作都必须在给定域内完整覆盖。原始全量审计的 incomplete 表示无界输入覆盖不足，有限域成功结果另行记录。',
              '本检查证明的是明确有限域内的行为一致，未将有限枚举结果推广到所有输入。完整域、原始源码、表程序、结果和反例保存在 domains.json。']
    (output / 'DOMAINS.md').write_text('\n'.join(lines) + '\n')
    print(json.dumps(summary, indent=2))
    return data


if __name__ == '__main__':
    run(ROOT / 'results')
