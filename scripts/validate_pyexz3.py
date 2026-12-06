"""Audit every top-level PyExZ3 test; cross-check supported bodies with CPython tables."""
import ast
from collections import Counter
import hashlib
import itertools
import os
import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))
from analyzer import compare
from analyzer.engine import Program
from validate_domains import observed, table, changed

DATA = ROOT / 'benchmarks/real/pyexz3'
COMMIT = '7dac957d57bddb5db51a9b2adb130d47b2a71504'


def observe_fixture(fn, args, files):
    if files is None:
        with contextlib.redirect_stdout(io.StringIO()):
            return observed(fn, args)
    previous = os.getcwd()
    with tempfile.TemporaryDirectory() as directory:
        try:
            os.chdir(directory)
            for name, contents in files.items():
                if contents is not None:
                    Path(name).write_text(contents, encoding='ascii')
            return observed(fn, args)
        finally:
            os.chdir(previous)


def run(output):
    output.mkdir(exist_ok=True, parents=True)
    for name in ('pyexz3.json', 'PYEXZ3.md'):
        (output / name).unlink(missing_ok=True)
    manifest = json.loads((DATA / 'manifest.json').read_text())
    assert manifest['commit'] == COMMIT
    paths = sorted((DATA / 'test').glob('*.py'))
    assert [p.name for p in paths] == sorted(manifest['files'])
    for relative, digest in manifest.get('dependencies', {}).items():
        assert hashlib.sha256((DATA / relative).read_bytes()).hexdigest() == digest
    sys.path.insert(0, str(DATA / 'test'))
    sys.path.insert(0, str(DATA))
    cases = []
    with tempfile.TemporaryDirectory() as directory:
        oracle = Path(directory) / 'oracle.py'
        for path in paths:
            source = path.read_text()
            assert hashlib.sha256(path.read_bytes()).hexdigest() == manifest['files'][path.name]
            function = path.stem
            fn_ast = next(n for n in ast.parse(source).body if isinstance(n, ast.FunctionDef) and n.name == function)
            parameters = {a.arg: 'int' for a in fn_ast.args.args}
            inferred = compare(path, path, function, timeout=1000, call_bound=8, max_states=2000, max_pairs=20000, adaptive=True, total_timeout=3, max_attempts=1)
            audit = compare(path, path, function, timeout=1000, call_bound=8, parameter_types=parameters,
                            max_states=2000, max_pairs=20000, adaptive=True, total_timeout=3, max_attempts=1)
            files = {'tmp.txt': None} if function == 'filesys' else None
            integer_audit = audit
            metadata = Program(source, function).metadata_types.get(function, {})
            if any(kind == 'dict[int,int]' for kind in metadata.values()):
                parameters.update({key: kind for key, kind in metadata.items() if kind == 'dict[int,int]'})
                audit = compare(path, path, function, timeout=1000, call_bound=8, parameter_types=parameters,
                                max_states=2000, max_pairs=20000, adaptive=True, total_timeout=3, max_attempts=1)
            if files is not None:
                audit = compare(path, path, function, timeout=1000, call_bound=8, parameter_types=parameters, files=files,
                                max_states=2000, max_pairs=20000, adaptive=True, total_timeout=3, max_attempts=1)
            fixed_budget_audit = audit
            completion = None
            if audit['status'] in ('incomplete', 'unknown'):
                completed = compare(path, path, function, timeout=1000, call_bound=8, parameter_types=parameters,
                                    files=files, max_states=2000, max_pairs=20000, adaptive=True, total_timeout=30,
                                    max_attempts=4, max_call_bound=8, max_loop_bound=128,
                                    max_sequence_bound=16, max_query_timeout=1000)
                completion = completed.get('adaptive')
                audit = completed
            effective_loop_bound = completion['attempts'][-1]['limits']['loop_bound'] if completion else 16
            case = {'file_environment': files, 'file': path.name, 'inferred_audit': inferred, 'integer_audit': integer_audit, 'fixed_budget_audit': fixed_budget_audit, 'completion_attempt': completion, 'audit': audit, 'checks': []}
            # Self comparison measures front-end/coverage only, never counts as correctness evidence.
            if audit['status'] in ('equivalent', 'incomplete', 'unknown'):
                assert not audit['input_types'] or audit['input_types'] == parameters
                values = ([-15, -11, -6, -4, -2, -1, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 15, 53, 100, 2**32, 2**32+203]
                          if len(parameters) == 1 else ([-2, -1, 0, 1, 2, 5, 10] if len(parameters) == 2 else ([-1, 0, 1] if len(parameters) == 3 else [-1, 0])))
                if audit['status'] != 'equivalent':
                    values = [-2, -1, 0, 1, 2]
                if any(kind == 'dict[int,int]' for kind in parameters.values()):
                    values = [{}, *[{42: v} for v in (-2, -1, 0, 1, 2, 6)]]
                namespace = {}
                exec(compile(source, str(path), 'exec'), namespace)
                rows = [{'inputs': list(args), 'outcome': observe_fixture(namespace[function], args, files)}
                        for args in itertools.product(values, repeat=len(parameters))]
                assumption = ' and '.join('(' + ' or '.join(f'{key} == {v}' for v in values) + ')' for key in parameters)
                case.update(parameter_types=parameters, constraint=assumption, rows=rows)
                for perturb in (False, True):
                    oracle_rows = list(rows)
                    if perturb:
                        first = rows[0]['outcome']
                        value = changed(first['value']) if first['kind'] == 'return' and first['value'] is not None else 1
                        oracle_rows[0] = {'inputs': rows[0]['inputs'], 'outcome': {'kind': 'return', 'value': value}}
                    oracle_source = table(function, parameters, oracle_rows)
                    oracle.write_text(oracle_source)
                    result = compare(path, oracle, function, assumption, parameter_types=parameters,
                                     timeout=2000, call_bound=8, loop_bound=effective_loop_bound, max_pairs=100000, adaptive=True, total_timeout=15, max_attempts=1, files=files)
                    expected = 'different' if perturb else 'equivalent'
                    if result['status'] in ('incomplete', 'unknown') and not perturb:
                        case['finite_unfinished'] = result
                        break
                    assert result['status'] == expected, (path.name, perturb, result)
                    if perturb:
                        ns = {}
                        exec(oracle_source, ns)
                        args = [result['inputs'][key] for key in parameters]
                        assert observe_fixture(namespace[function], args, files) != observed(ns[function], args)
                        assert result['replay']['verified']
                    case['checks'].append({'perturbed': perturb, 'analysis': result})
            if files is not None:
                case['other_file_environments'] = []
                for contents in ('0\n', '4\n', '-4\n', 'bad\n'):
                    fixture = {'tmp.txt': contents}
                    extra_rows = [{'inputs': [value], 'outcome': observe_fixture(namespace[function], [value], fixture)}
                                  for value in (-2, -1, 0, 1, 2, 3, 4, 7, 8)]
                    extra_assume = ' or '.join(f'x == {row["inputs"][0]}' for row in extra_rows)
                    extra_checks = []
                    for perturb in (False, True):
                        other_rows = list(extra_rows)
                        if perturb:
                            first = extra_rows[0]['outcome']
                            value = changed(first['value']) if first['kind'] == 'return' else 1
                            other_rows[0] = {'inputs': extra_rows[0]['inputs'], 'outcome': {'kind': 'return', 'value': value}}
                        oracle.write_text(table(function, parameters, other_rows))
                        result = compare(path, oracle, function, extra_assume, parameter_types=parameters,
                                         files=fixture, call_bound=8, adaptive=True, total_timeout=10, max_attempts=1)
                        assert result['status'] == ('different' if perturb else 'equivalent'), result
                        if perturb:
                            assert result['replay']['verified']
                        extra_checks.append({'perturbed': perturb, 'analysis': result})
                    case['other_file_environments'].append({'files': fixture, 'rows': extra_rows, 'checks': extra_checks})
            cases.append(case)
            print(path.name, audit['status'], len(case['checks']), flush=True)
    summary = {'files': len(cases), 'inferred_audit': dict(Counter(c['inferred_audit']['status'] for c in cases)),
               'integer_domain_audit': dict(Counter(c['integer_audit']['status'] for c in cases)),
               'fixed_budget_declared_domain_audit': dict(Counter(c['fixed_budget_audit']['status'] for c in cases)),
               'declared_domain_audit': dict(Counter(c['audit']['status'] for c in cases)),
               'functions_cross_checked': sum(bool(c['checks']) for c in cases),
               'cpython_rows': sum(len(c.get('rows', [])) for c in cases),
               'verified_cpython_rows': sum(len(c.get('rows', [])) for c in cases if c['checks']),
               'comparisons': sum(len(c['checks']) for c in cases)}
    extra_environments = [e for c in cases for e in c.get('other_file_environments', [])]
    summary['additional_file_environments'] = len(extra_environments)
    summary['additional_environment_rows'] = sum(len(e['rows']) for e in extra_environments)
    summary['additional_environment_comparisons'] = sum(len(e['checks']) for e in extra_environments)
    summary['finite_unfinished'] = [c['file'] for c in cases if 'finite_unfinished' in c]
    summary['baseline'] = json.loads((DATA / 'baseline.json').read_text())['summary']
    assert summary['files'] == 49, summary
    data = {'source': manifest, 'summary': summary, 'cases': cases}
    output.mkdir(exist_ok=True, parents=True)
    (output / 'pyexz3.json').write_text(json.dumps(data, indent=2) + '\n')
    lines = ['# PyExZ3 外部符号执行测试集', '',
             '完整纳入固定提交 test/ 直属的所有 Python 文件，不含子目录。原始源码逐字节保存并核对 SHA256，默认调用深度为 8。保留自动推断、全整数投影两组审计；另按装饰器声明为 decorator_dict 指定只读 dict[int,int] 域，为 filesys 明确声明 tmp.txt 初始不存在。三组结果分别列出，整数投影不等于字典域。',
             '原始无界自比较仅测量前端支持和覆盖完整性，不作为语义正确性证据。对能进入符号分析的函数，使用独立 CPython 执行构建完整有限域查找表，要求证明等价，并检测第一行结果变异，反例必须实际执行验证。',
             '有限域按参数数量统一确定：单参数采用包含负数、分支阈值和 2**32 的 23 个固定值，双参数取 {-2,-1,0,1,2,5,10}，3 个参数取 {-1,0,1}，4 个以上取 {-1,0}。原始无界审计未完成时，各参数统一改用 {-2,-1,0,1,2} 的完整笛卡尔积单独验证，未完成结果继续列出。固定预算审计有 3 秒总上限。仍未完成时另记录最多 30 秒的循环预算重试，循环上限依次为 16/32/64/128，调用上限固定为 8、序列上限固定为 16。每次查找表比较上限为 15 秒，使用该案例的实际循环预算。没有收紧原始输入约束。字典案例使用空字典及键 42 分别取 {-2,-1,0,1,2,6} 的字典，完整限定其键集和取值。没有将有限域结果推广到所有输入。', '',
             '```json', json.dumps(summary, indent=2), '```', '',
             '| 文件 | 自动推断 | 整数投影 | 声明域审计 | 独立核查 | 声明域未完成/拒绝原因 |', '|---|---|---|---|---:|---|']
    for c in cases:
        lines.append(f"| {c['file']} | {c['inferred_audit']['status']} | {c['integer_audit']['status']} | {c['audit']['status']} | {len(c['checks'])} | {c['audit'].get('reason', '').replace('|', '/')} |")
    lines += ['', '上游 expected_result 记录符号探索路径结果，可能重复，也可能明确承认覆盖不足（如 power.py），不能直接视为数学规范。本实验不把那些列表当成完整正确性 oracle。',
              '归纳内核摘要保留递归栈异常，语义抽象的差异候选经精化和实际运行验证；文件系统案例只有在显式初始文件环境下支持，除初始缺失外，另核对 0、4、-4 及非法整数文本四个初始内容；独立 CPython 输入核查和反例复核均逐次在全新临时目录中执行；GCD 等预算耗尽结果保留为未完成，未计作正确性通过。print 只在明确的返回值/异常观察范围内支持，stdout 和最终文件内容不参与等价判断；原始无环境的文件系统审计仍保留拒绝状态。完整原始审计、有限域和验证反例见 pyexz3.json。']
    (output / 'PYEXZ3.md').write_text('\n'.join(lines) + '\n')
    print(json.dumps(summary, indent=2))
    return data


if __name__ == '__main__':
    run(ROOT / 'results')
