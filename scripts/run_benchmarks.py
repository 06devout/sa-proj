"""Run provenance checks, functional cases, equal-wall-time random baseline and ablations."""
import argparse
import ast
import csv
import hashlib
import json
import platform
import random
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import z3
from analyzer import compare

BASE = ROOT / 'benchmarks'


def observed(fn, inputs):
    try:
        value = fn(*inputs.values())
        return type(value).__name__, value
    except (ValueError, TypeError, RuntimeError, AssertionError) as error:
        return 'exception', type(error).__name__


def compile_function(path, name):
    namespace = {}
    exec(compile(path.read_text(), str(path), 'exec'), namespace)
    return namespace[name]


def random_search(case, budget, seed):
    rng = random.Random(seed)
    old, new = [compile_function(BASE / case[key], case['function']) for key in ('old', 'new')]
    assumption = compile(case['assume'], '<constraint>', 'eval')
    started = time.perf_counter()
    samples = 0
    while time.perf_counter() - started < budget:
        inputs = {name: rng.randint(*bounds) for name, bounds in case['bounds'].items()}
        if not eval(assumption, {'__builtins__': {}}, inputs):
            continue
        samples += 1
        if observed(old, inputs) != observed(new, inputs):
            return {'found': True, 'samples': samples, 'seconds': time.perf_counter() - started}
    return {'found': False, 'samples': samples, 'seconds': time.perf_counter() - started}


def verify_provenance():
    for item in json.loads((BASE / 'provenance.json').read_text()):
        source = (BASE / 'upstream' / item['file']).read_text()
        assert hashlib.sha256(source.encode()).hexdigest() == item['sha256'], item
        original = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == item['function'])
        old_paths = list((BASE / 'cases').glob('*/old.py'))
        matches = []
        for path in old_paths:
            definitions = [n for n in ast.parse(path.read_text()).body if isinstance(n, ast.FunctionDef) and n.name == item['function']]
            matches.extend(definitions)
        assert matches, item
        for fn in matches:
            assert ast.dump(ast.Module(body=original.body, type_ignores=[])) == ast.dump(ast.Module(body=fn.body, type_ignores=[])), item


def ablations():
    fixtures = {}
    lines = ['def f(x: int):', '    y = 0']
    for index in range(7):
        lines.extend([f'    if x % {index + 2} == 0:', f'        y += {index + 1}', '    else:', f'        y -= {index + 1}'])
    lines.append('    return 0')
    fixtures['branch_merging'] = '\n'.join(lines)
    lines = ['def f(x: int):', '    y = 0']
    for index in range(7):
        lines.extend([f'    if x > {index + 10} and x < {index}:', '        y += 1', '    else:', '        y -= 1'])
    lines.append('    return 0')
    fixtures['infeasible_pruning'] = '\n'.join(lines)
    fixtures['summary_reuse'] = ('def helper(x: int):\n    return abs(x)\n\ndef f(x: int):\n    return '
                                + ' + '.join(f'helper(x + {index})' for index in range(20)))
    configurations = {'all': {}, 'no_merge': {'merge': False}, 'no_prune': {'prune': False},
                      'no_summaries': {'summaries': False},
                      'baseline': {'merge': False, 'prune': False, 'summaries': False}}
    rows = []
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'fixture.py'
        for name, source in fixtures.items():
            path.write_text(source)
            for mode, config in configurations.items():
                result = compare(path, path, 'f', **config)
                assert result['status'] == 'equivalent', (name, mode, result)
                stats = result['stats']['versions'][0]
                rows.append({'fixture': name, 'mode': mode, 'seconds': result['stats']['elapsed_seconds'], **stats})
    source = 'def f(n: int):\n i = 0\n total = 0\n while i < n:\n  total += 3\n  i += 1\n return total'
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'loop.py'
        path.write_text(source)
        for mode, config in [('all', {}), ('no_accelerate', {'accelerate': False})]:
            result = compare(path, path, 'f', assume='n >= 0', loop_bound=0, **config)
            expected = 'equivalent' if mode == 'all' else 'incomplete'
            assert result['status'] == expected, result
            rows.append({'fixture': 'unbounded_loop', 'mode': mode, 'seconds': result['stats']['elapsed_seconds'],
                         **result['stats']['versions'][0], 'status': result['status']})
    return rows


def run(output, repeats=3):
    output.mkdir(parents=True, exist_ok=True)
    verify_provenance()
    cases = json.loads((BASE / 'manifest.json').read_text())
    rows = []
    for index, case in enumerate(cases):
        result = compare(BASE / case['old'], BASE / case['new'], case['function'], case['assume'], loop_bound=case['loop_bound'])
        assert result['status'] == case['expected'], (case['name'], result)
        baseline = []
        if result['status'] in ('equivalent', 'different'):
            baseline = [random_search(case, result['stats']['elapsed_seconds'], 20261204 + seed) for seed in range(repeats)]
        rows.append({'name': case['name'], 'origin': case['origin'], 'expected': case['expected'],
                     'symbolic': result, 'random': baseline})
        print(f"{case['name']}: {result['status']}", flush=True)
    ablation_rows = ablations()
    data = {'environment': {'python': platform.python_version(), 'z3': z3.get_version_string(),
                            'platform': platform.platform()},
            'random_repeats': repeats, 'cases': rows, 'ablations': ablation_rows}
    (output / 'benchmarks.json').write_text(json.dumps(data, indent=2) + '\n')
    with (output / 'benchmarks.csv').open('w', newline='') as handle:
        writer = csv.writer(handle, lineterminator='\n')
        writer.writerow(['case', 'origin', 'expected', 'actual', 'symbolic_seconds', 'random_found', 'random_runs', 'replay_verified'])
        for row in rows:
            result = row['symbolic']
            writer.writerow([row['name'], row['origin'], row['expected'], result['status'], result['stats']['elapsed_seconds'],
                             sum(r['found'] for r in row['random']), len(row['random']), result.get('replay', {}).get('verified', '')])
    lines = ['# 实际实验结果', '', f"Python {data['environment']['python']}，Z3 {data['environment']['z3']}。", '',
             '随机测试对每个案例使用与符号分析实测耗时相同的墙钟预算，重复固定种子的三次实验。准备函数的编译时间不计入随机测试预算。符号分析耗时包含反例子进程复核。随机测试未发现差异仅表示预算耗尽。', '',
             '| 案例 | 符号结果 | 秒 | 随机发现次数 |', '|---|---|---:|---:|']
    for row in rows:
        result = row['symbolic']
        random_result = f"{sum(r['found'] for r in row['random'])}/{len(row['random'])}" if row['random'] else '未比较'
        lines.append(f"| {row['name']} | {result['status']} | {result['stats']['elapsed_seconds']:.4f} | {random_result} |")
    lines.extend(['', '## 优化消融', '', '每个配置比较相同函数的两个副本。无界循环关闭摘要时返回 incomplete，其余均为 equivalent。状态数、检查数等统计只展示旧版执行器，秒数包含两版及最终比较。', '',
                  '| 场景 | 配置 | 状态 | SMT 检查 | 合并 | 摘要构建 | 摘要命中 | 循环摘要 | 结果 | 秒 |', '|---|---|---:|---:|---:|---:|---:|---:|---|---:|'])
    for row in ablation_rows:
        lines.append(f"| {row['fixture']} | {row['mode']} | {row['states']} | {row['solver_checks']} | {row['merged']} | {row['summary_builds']} | {row['summary_hits']} | {row['loop_summaries']} | {row.get('status', 'equivalent')} | {row['seconds']:.4f} |")
    (output / 'RESULTS.md').write_text('\n'.join(lines) + '\n')
    return data


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, default=ROOT / 'results')
    args = parser.parse_args()
    run(args.output)
