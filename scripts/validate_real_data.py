"""Audit an external corpus and cross-check real numeric functions with independent CPython oracles."""
import ast
import calendar
import collections
import copy
import gzip
import hashlib
import itertools
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analyzer import compare
from analyzer.replay import value_schema

DATA = ROOT / 'benchmarks' / 'real'
UPSTREAM = ROOT / 'benchmarks' / 'upstream'
OFFICIAL_WORKER = '''
import json,random,sys,traceback
random.seed(20261205)
payload=json.load(sys.stdin)
namespace={'__name__':'reference_validation'}
try:
    exec(payload['source'],namespace)
    exec(payload['test'],namespace)
    original=namespace[payload['entry_point']]
    calls=[0]
    def counted(*args,**kwargs):
        calls[0]+=1
        return original(*args,**kwargs)
    namespace['check'](counted)
    print(json.dumps({'passed':True,'candidate_calls':calls[0]}))
except Exception:
    print(json.dumps({'passed':False,'error':traceback.format_exc()}))
'''


def extract(source, name, annotate=False):
    fn = next(node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef) and node.name == name)
    original = ast.dump(ast.Module(body=fn.body, type_ignores=[]))
    if annotate:
        for arg in fn.args.args:
            arg.annotation = ast.Name(id='int', ctx=ast.Load())
    adapted = ast.unparse(fn) + '\n'
    parsed = ast.parse(adapted).body[0]
    assert original == ast.dump(ast.Module(body=parsed.body, type_ignores=[]))
    return adapted


def function(source, name):
    namespace = {}
    exec(source, namespace)
    return namespace[name]


def observed(fn, values):
    try:
        result = fn(*values)
        return {'type': type(result).__name__, 'value': result, 'value_schema': value_schema(result)}
    except (ValueError, TypeError, AssertionError, RuntimeError, ZeroDivisionError) as error:
        return {'type': 'exception', 'value': type(error).__name__}


def variants(source, name):
    """Explicit safe edits retain termination of these selected reference functions."""
    result = [('identity', source)]
    tree = ast.parse(source)
    target = tree.body[0]
    # A return-value rewrite exercises equivalence without relying only on identical sources.
    rewritten = copy.deepcopy(tree)
    for node in ast.walk(rewritten):
        if isinstance(node, ast.Return) and node.value is not None:
            node.value = ast.IfExp(test=ast.Constant(value=True), body=node.value, orelse=copy.deepcopy(node.value))
    result.append(('return_refactor', ast.unparse(ast.fix_missing_locations(rewritten))))
    if name == 'sum_of_digits':
        edits = [
            ('initial_offset', source.replace('res = 0', 'res = 1')),
            ('wrong_digit_modulus', source.replace('n % 10', 'n % 9')),
            ('wrong_digit_divisor', source.replace('n //= 10', 'n //= 11')),
            ('digit_offset', source.replace('res += n % 10', 'res += n % 10 + 1')),
        ]
        return result + edits
    candidates = [node for node in ast.walk(target) if isinstance(node, ast.Constant) and type(node.value) is int]
    # Ignore docstrings and restrict edits to a small, deterministic set of literals.
    for index, original in enumerate(candidates[:5]):
        changed = copy.deepcopy(tree)
        literals = [node for node in ast.walk(changed.body[0]) if isinstance(node, ast.Constant) and type(node.value) is int]
        literals[index].value = original.value + 1
        result.append((f'literal_{index}_plus_one', ast.unparse(changed)))
    operators = [node for node in ast.walk(target) if isinstance(node, ast.Compare)]
    replacements = {ast.Eq: ast.NotEq, ast.NotEq: ast.Eq, ast.Lt: ast.LtE,
                    ast.LtE: ast.Lt, ast.Gt: ast.GtE, ast.GtE: ast.Gt}
    for index, original in enumerate(operators[:3]):
        if type(original.ops[0]) not in replacements:
            continue
        changed = copy.deepcopy(tree)
        comparisons = [node for node in ast.walk(changed.body[0]) if isinstance(node, ast.Compare)]
        comparisons[index].ops[0] = replacements[type(original.ops[0])]()
        result.append((f'comparison_{index}', ast.unparse(changed)))
    if name == 'add':
        result.append(('subtract_mutant', source.replace('return x + y', 'return x - y')))
    return result


def run(output):
    output.mkdir(parents=True, exist_ok=True)
    (output / 'real_data.json').unlink(missing_ok=True)
    (output / 'REAL_DATA.md').unlink(missing_ok=True)
    for source in json.loads((DATA / 'sources.json').read_text()):
        assert hashlib.sha256((DATA / source['file']).read_bytes()).hexdigest() == source['sha256'], source
    tasks = [json.loads(line) for line in gzip.open(DATA / 'HumanEval.jsonl.gz', 'rt')]
    assert len(tasks) == 164
    audit = []
    official = []
    selected = []
    with tempfile.TemporaryDirectory() as directory:
        before, after = Path(directory) / 'before.py', Path(directory) / 'after.py'
        for task in tasks:
            source = task['prompt'] + task['canonical_solution']
            before.write_text(source)
            result = compare(before, before, task['entry_point'], timeout=300, max_states=1000, loop_bound=4)
            assert result['status'] in ('equivalent', 'unsupported', 'incomplete', 'unknown'), (task['task_id'], result)
            audit.append({'task': task['task_id'], 'function': task['entry_point'], 'result': result})
            process = subprocess.run([sys.executable, '-I', '-c', OFFICIAL_WORKER],
                input=json.dumps({'source': source, 'test': task['test'], 'entry_point': task['entry_point']}),
                text=True, capture_output=True, timeout=10)
            assert process.returncode == 0, (task['task_id'], process.stderr)
            checked = json.loads(process.stdout)
            official.append({'task': task['task_id'], **checked})
            assert checked['passed'], (task['task_id'], checked)
            if task['task_id'] in ('HumanEval/53', 'HumanEval/138'):
                selected.append({'name': task['entry_point'], 'source': extract(source, task['entry_point'], annotate=True),
                                 'origin': task['task_id'], 'axes': [list(range(-20, 21))] * (2 if task['task_id'].endswith('/53') else 1),
                                 'constraint': '-20 <= x <= 20 and -20 <= y <= 20' if task['task_id'].endswith('/53') else '-20 <= n <= 20'})
        for index, axes, constraint in [
            (24, [list(range(2, 13))], '2 <= n <= 12'),
            (41, [list(range(-20, 21))], '-20 <= n <= 20'),
            (60, [list(range(0, 41))], '0 <= n <= 40'),
            (97, [list(range(-20, 21))] * 2, '-20 <= a <= 20 and -20 <= b <= 20'),
            (102, [list(range(1, 21))] * 2, '1 <= x <= 20 and 1 <= y <= 20'),
            (157, [list(range(1, 11))] * 3, '1 <= a <= 10 and 1 <= b <= 10 and 1 <= c <= 10'),
        ]:
            task = tasks[index]
            selected.append({'name': task['entry_point'],
                             'source': extract(task['prompt'] + task['canonical_solution'], task['entry_point'], annotate=True),
                             'origin': task['task_id'], 'axes': axes, 'constraint': constraint})
        for file, name, axes, constraint in [
            ('calendar.py.txt', 'isleap', [list(range(1, 1000))], '1 <= year <= 999'),
            ('calendar.py.txt', 'leapdays', [list(range(1, 402)), list(range(1, 402))], '1 <= y1 <= 401 and 1 <= y2 <= 401'),
            ('pydatetime.py.txt', '_days_before_year', [list(range(1, 1000))], '1 <= year <= 999'),
            ('pydatetime.py.txt', '_cmp', [list(range(-20, 21))] * 2, '-20 <= x <= 20 and -20 <= y <= 20'),
        ]:
            source = extract((UPSTREAM / file).read_text(), name, annotate=True)
            selected.append({'name': name, 'source': source, 'origin': 'CPython v3.13.0', 'axes': axes, 'constraint': constraint})
        selected.append({'name': 'sum_of_digits', 'source': extract((DATA / 'sum_of_digits.py.txt').read_text(), 'sum_of_digits'),
                         'origin': 'TheAlgorithms/Python', 'axes': [list(range(-999, 1000))], 'constraint': '-999 <= n <= 999'})
        comparisons = []
        for case in selected:
            before.write_text(case['source'])
            reference = function(case['source'], case['name'])
            inputs = list(itertools.product(*case['axes']))
            expected = [observed(reference, values) for values in inputs]
            for label, candidate in variants(case['source'], case['name']):
                after.write_text(candidate)
                concrete = function(candidate, case['name'])
                actual = [observed(concrete, values) for values in inputs]
                equivalent = expected == actual
                result = compare(before, after, case['name'], case['constraint'], timeout=2000, loop_bound=12)
                assert result['status'] == ('equivalent' if equivalent else 'different'), (case['name'], label, result)
                if not equivalent:
                    values = list(result['inputs'].values())
                    assert observed(reference, values) != observed(concrete, values)
                comparisons.append({'function': case['name'], 'origin': case['origin'], 'variant': label,
                    'input_count': len(inputs), 'constraint': case['constraint'], 'oracle_equivalent': equivalent, 'candidate_source': candidate,
                    'analysis': result})
        # A separate specification check is kept apart from source-equivalence labels.
        task = tasks[97]
        canonical = task['prompt'] + task['canonical_solution']
        decimal_units = 'def multiply(a: int, b: int):\n    return (abs(a) % 10) * (abs(b) % 10)\n'
        before.write_text(canonical)
        after.write_text(decimal_units)
        specification_result = compare(before, after, 'multiply', '-20 <= a <= 20 and -20 <= b <= 20')
        assert specification_result['status'] == 'different', specification_result
        witness = specification_result['inputs']
        expected_units = int(str(abs(witness['a']))[-1]) * int(str(abs(witness['b']))[-1])
        assert specification_result['new']['value'] == expected_units
        specification_check = {
            'task': task['task_id'],
            'assumption': 'A signed integer unit digit is the final decimal digit of its absolute value.',
            'comparison_source': decimal_units, 'analysis': specification_result,
            'independent_decimal_digit_oracle': expected_units,
        }
        # Unmodified historical versions are also compared; parameter annotations are the only adaptation.
        history = []
        for name, old_file, new_file in [('isleap', 'calendar_3_8.py.txt', 'calendar.py.txt'),
                ('leapdays', 'calendar_3_8.py.txt', 'calendar.py.txt'),
                ('_days_before_year', 'datetime_3_8.py.txt', 'pydatetime.py.txt'),
                ('_cmp', 'datetime_3_8.py.txt', 'pydatetime.py.txt')]:
            before.write_text(extract((DATA / old_file).read_text(), name, annotate=True))
            after.write_text(extract((UPSTREAM / new_file).read_text(), name, annotate=True))
            result = compare(before, after, name)
            assert result['status'] == 'equivalent', (name, result)
            history.append({'function': name, 'versions': ['CPython v3.8.0', 'CPython v3.13.0'], 'analysis': result})
    # Different implementation families provide an additional oracle for original runtime semantics.
    runtime_checks = 0
    digit = function(next(c['source'] for c in selected if c['name'] == 'sum_of_digits'), 'sum_of_digits')
    for n in range(-10000, 10001):
        assert digit(n) == sum(map(int, str(abs(n))))
        runtime_checks += 1
    leap = function(next(c['source'] for c in selected if c['name'] == 'isleap'), 'isleap')
    days = function(next(c['source'] for c in selected if c['name'] == '_days_before_year'), '_days_before_year')
    import datetime
    for year in range(1, 10000):
        assert leap(year) == calendar.isleap(year)
        assert days(year) == datetime.date(year, 1, 1).toordinal() - 1
        runtime_checks += 2
    selected_sources = [{key: value for key, value in case.items() if key != 'axes'}
                        for case in selected]
    data = {'specification_check': specification_check, 'selected_sources': selected_sources, 'sources': json.loads((DATA / 'sources.json').read_text()), 'humaneval_audit': audit,
            'official_reference_tests': official, 'comparisons': comparisons, 'historical_pairs': history,
            'summary': {'humaneval_tasks': len(tasks), 'audit_statuses': dict(collections.Counter(x['result']['status'] for x in audit)),
                        'coverage_baseline': json.loads((DATA / 'coverage_baseline.json').read_text())['summary']['audit_statuses'],
                        'previous_extension': json.loads((DATA / 'domain_extension_baseline.json').read_text())['audit_statuses'],
                        'official_passed': sum(x['passed'] for x in official),
                        'official_candidate_calls': sum(x['candidate_calls'] for x in official),
                        'selected_real_functions': len(selected), 'comparison_pairs': len(comparisons),
                        'exhaustive_input_pairs': sum(c['input_count'] for c in comparisons),
                        'historical_pairs': len(history), 'independent_runtime_checks': runtime_checks,
                        'different': sum(c['analysis']['status'] == 'different' for c in comparisons),
                        'equivalent': sum(c['analysis']['status'] == 'equivalent' for c in comparisons)}}
    (output / 'real_data.json').write_text(json.dumps(data, indent=2) + '\n')
    summary = data['summary']
    lines = ['# 外部真实数据核查', '', '## 数据与适配', '',
        'HumanEval 原样审计全部 164 题，并执行每题官方参考解及官方测试。审计原样源码的自比较用于测量支持范围，输入约束为 True，未自动提取题目文字中的正数或长度前提。',
        f'选取 {len(selected)} 个整数函数做完整有限域穷举与差分分析；缺少注解时添加 int 参数注解，函数体 AST 经核对保持一致。TheAlgorithms 的函数保持原样。',
        '变体包含人工重构和人工变异，标签来自 CPython 在完整指定有限域中的执行结果。另比较四个 CPython 函数的真实历史版本。', '',
        '## 实测摘要', '', '```json', json.dumps(summary, indent=2), '```', '',
        '## 逐函数变体核对', '', '| 函数 | 来源 | 变体数 | 每变体输入数 | 结论一致 |', '|---|---|---:|---:|---|']
    for case in selected:
        rows = [r for r in comparisons if r['function'] == case['name']]
        lines.append(f"| {case['name']} | {case['origin']} | {len(rows)} | {rows[0]['input_count']} | 是 |")
    lines += ['', '## 负数个位的规格核查', '',
        '另对 HumanEval/97 按“有符号整数的个位取绝对值十进制表示的最后一位”这一规格解释，与参考解作差分比较。分析器生成的反例通过 Python 复核，期望个位值还使用字符串实现独立计算。具体假设、比较源码和输入保存在 specification_check。',
        '参考解使用 abs(a % 10)，在部分负数上与 abs(a) % 10 不同。官方测试包含的负数以 5 结尾，未区分这两种行为。此项是单独的规格解释核查，未计入源码等价验证的正确标签。',
        '', '## 结论的适用范围', '',
        '本次未发现符号结论与指定有限域穷举结果不一致。所有 different 均额外验证了具体输入。此结果覆盖实际检查过的代码与输入域。',
        'HumanEval 官方测试通过验证的是原始参考解，原样自比较的 equivalent 也只用于支持范围统计。正确性证据来自变体与独立穷举的交叉核对。',
        '原样 HumanEval 的源码保持不变，推断输入域保存在 input_types 中，字符串域限定 ASCII。equivalent 表示在所报告的输入域内证明自等价，incomplete 表示语法已接受但覆盖尚未完成。详细拒绝原因保存在 real_data.json。',
        '列表、字符串和递归还在 DOMAINS.md 中以明确有限域与完整真值表独立核查。',
        '本次人工变异用于核查分析器，没有把它们当作真实历史缺陷。四组历史版本比较均为等价，尚未覆盖真实缺陷修复提交。']
    (output / 'REAL_DATA.md').write_text('\n'.join(lines) + '\n')
    print(json.dumps(summary, indent=2))
    return data


if __name__ == '__main__':
    run(ROOT / 'results')
