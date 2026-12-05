"""Compare default bounds with automatic growth on unchanged finite input domains."""
import gzip
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analyzer import compare


def run(output):
    output.mkdir(parents=True, exist_ok=True)
    (output / 'budgets.json').unlink(missing_ok=True)
    (output / 'BUDGETS.md').unlink(missing_ok=True)
    tasks = [json.loads(line) for line in gzip.open(ROOT / 'benchmarks/real/HumanEval.jsonl.gz', 'rt')]
    def canonical(index):
        task = tasks[index]
        return task['prompt'] + task['canonical_solution']
    counter = 'def f(n: int):\n if n == 0:\n  return 0\n return 1 + f(n-1)'
    exponential = 'def f(n: int):\n i = 0\n value = 1\n while i < n:\n  value *= 2\n  i += 1\n return value'
    records = [
        dict(name='recursive_counter', old=counter, new='def f(n: int):\n return n', function='f', assume='0 <= n <= 24', expected='equivalent'),
        dict(name='HumanEval/55_fib', old=canonical(55),
             new='def fib(n: int):\n a,b = 0,1\n for i in range(n):\n  a,b = b,a+b\n return a',
             function='fib', assume='0 <= n <= 10', expected='equivalent'),
        dict(name='HumanEval/42_incr_list', old=canonical(42), new='def incr_list(l: list[int]):\n return [1+x for x in l]',
             function='incr_list', assume='len(l) <= 24', expected='equivalent'),
        dict(name='HumanEval/48_palindrome', old=canonical(48), new='def is_palindrome(text: str):\n return True',
             function='is_palindrome', assume='text == ' + repr('abcddcba' * 3), expected='equivalent'),
        dict(name='HumanEval/27_swapcase', old=canonical(27),
             new='def flip_case(string: str):\n return ' + repr(('Ab a' * 6).swapcase()),
             function='flip_case', assume='string == ' + repr('Ab a' * 6), expected='equivalent'),
        dict(name='exponential_loop', old=exponential,
             new='def f(n: int):\n value = 1\n for i in range(n):\n  value = 2 * value\n return value',
             function='f', assume='0 <= n <= 24', expected='equivalent'),
        dict(name='already_complete', old='def f(n: int):\n return n+1', new='def f(n: int):\n return 1+n',
             function='f', assume='True', expected='equivalent'),
        dict(name='unbounded_control', old='def f(n: int):\n while True:\n  pass',
             new='def f(n: int):\n while True:\n  pass', function='f', assume='True', expected='incomplete'),
    ]
    rows = []
    with tempfile.TemporaryDirectory() as directory:
        a,b = Path(directory)/'old.py',Path(directory)/'new.py'
        for record in records:
            a.write_text(record['old'])
            b.write_text(record['new'])
            arguments = dict(function=record['function'], assume=record['assume'], timeout=500,
                             adaptive=True, total_timeout=20)
            baseline = compare(a,b,**arguments,max_attempts=1)
            grown = compare(a,b,**arguments,max_attempts=4)
            assert grown['status'] == record['expected'], (record['name'], grown)
            if record['name'] not in ('already_complete','unbounded_control'):
                assert baseline['status'] == 'incomplete', (record['name'],baseline)
            assert baseline['adaptive']['assume'] == grown['adaptive']['assume'] == record['assume']
            assert baseline['adaptive']['source_sha256'] == grown['adaptive']['source_sha256']
            rows.append({**record,'baseline':baseline,'adaptive':grown})
            print(record['name'],baseline['status'],'->',grown['status'],flush=True)
    summary = {'cases':len(rows),'resolved_incomplete':sum(row['baseline']['status']=='incomplete' and row['adaptive']['status']=='equivalent' for row in rows),
               'remaining_incomplete':sum(row['adaptive']['status']=='incomplete' for row in rows),
               'already_complete':sum(row['baseline']['status']=='equivalent' for row in rows)}
    data = {'summary':summary,'cases':rows}
    (output/'budgets.json').write_text(json.dumps(data,indent=2)+'\n')
    lines = ['# 自动预算增长实验','','每组比较的源码快照与输入约束保持不变。基线运行一次，自动模式最多运行四次。两种模式每组总墙钟预算均为 20 秒，初始 SMT 查询预算为 500 毫秒，其他深度参数采用默认值。',
             '字符串案例使用具体的 24 字符输入，整数与列表案例使用表中给出的有限域。预算增加未对输入域增加限制。', '',
             '| 案例 | 原输入约束 | 初始结果 | 自动结果 | 自动尝试次数 |', '|---|---|---|---|---:|']
    for row in rows:
        lines.append(f"| {row['name']} | `{row['assume']}` | {row['baseline']['status']} | {row['adaptive']['status']} | {len(row['adaptive']['adaptive']['attempts'])} |")
    lines += ['', '```json',json.dumps(summary,indent=2),'```','',
              '无界控制案例保留 incomplete，表明增长预算没有被当作输入假设或等价证明。原样 HumanEval 的无界审计与这里的有限域预算实验分别记录。',
              '每次尝试的循环、调用、序列、单查询上限，未覆盖样例、实际耗时、停止原因及源码哈希保存在 budgets.json。']
    (output/'BUDGETS.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps(summary,indent=2))
    return data


if __name__=='__main__':
    run(ROOT/'results')
