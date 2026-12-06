"""Complete the five previously unfinished cases; check independent restructurings and mutations."""
import ast
import hashlib
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from analyzer import compare
from analyzer.engine import Program
from analyzer.replay import replay_source
from analyzer.semantics import overflow_limit

DATA = ROOT/'benchmarks/real/pyexz3'


def alternatives():
    limit = overflow_limit(2)
    original = (DATA/'test/gcd.py').read_text()
    recursion = next(n for n in ast.parse(original).body if isinstance(n,ast.FunctionDef) and n.name == 'rec_gcd')
    return {
        'cseppento3': ('def cseppento3(x: int):\n t=min(100,max(1,x+1))\n k=t//3\n return t*(t+1)//2-1-3*k*(k+1)//2\n', 'int'),
        'fp': (f'''def fp(a: int):
 if a % 2:
  return 2
 if a >= {limit} or a <= {-limit}:
  raise OverflowError()
 return 0 if a == 0 else 1
''', 'int'),
        'logical_op': ('def logical_op(in1: int,in2: int):\n return 2 if in2 & in1 == 1 else 3\n', 'int'),
        'hashval': ('def hashval(key: int):\n h=key*1025\n return 0 if (h ^ (h//64)) == key+1 else 1\n', 'int'),
        # The recursive call preserves genuine stack exhaustion. Returning OK
        # unconditionally on every positive input would be an incorrect oracle.
        'gcd': (ast.unparse(recursion) + '\n\ndef gcd(x: int,y: int):\n if x >= 0 and y >= 0:\n  value=rec_gcd(x,y)\n  return "OK"\n return "PRE"\n', 'str'),
    }


def mutate(source, entry, kind):
    tree = ast.parse(source)
    fn = next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name == entry)
    class Change(ast.NodeTransformer):
        def visit_Return(self,node):
            node.value = ast.BinOp(left=node.value,op=ast.Add(),right=ast.Constant(value='!' if kind == 'str' else 1))
            return node
    Change().visit(fn)
    return ast.unparse(ast.fix_missing_locations(tree)) + '\n'


def run(output):
    output.mkdir(exist_ok=True,parents=True)
    for name in ('completion.json','COMPLETION.md'):
        (output/name).unlink(missing_ok=True)
    baseline = json.loads((DATA/'remaining_five_baseline.json').read_text())
    manifest = json.loads((DATA/'manifest.json').read_text())
    records = []
    specifications = alternatives()
    with tempfile.TemporaryDirectory() as directory:
        other = Path(directory)/'reference.py'
        for case in baseline['cases']:
            path = DATA/'test'/case['file']
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            assert digest == manifest['files'][path.name]
            entry = path.stem
            fn = next(n for n in ast.parse(path.read_text()).body if isinstance(n,ast.FunctionDef) and n.name == entry)
            types = {arg.arg:'int' for arg in fn.args.args}
            common = dict(parameter_types=types,call_bound=8,timeout=1000,max_states=2000,max_pairs=20000,adaptive=True,
                          total_timeout=30,max_attempts=4,max_call_bound=8,max_loop_bound=128,
                          max_sequence_bound=16,max_query_timeout=1000)
            current = compare(path,path,entry,**common)
            assert current['status'] == 'equivalent',(entry,current)
            loop_bound = current['adaptive']['attempts'][-1]['limits']['loop_bound']
            source,kind = specifications[entry]
            checks = []
            for perturbed in (False,True):
                reference = mutate(source,entry,kind) if perturbed else source
                other.write_text(reference)
                result = compare(path,other,entry,parameter_types=types,call_bound=8,loop_bound=loop_bound,
                                 adaptive=True,total_timeout=30,max_attempts=1)
                assert result['status'] == ('different' if perturbed else 'equivalent'),(entry,perturbed,result)
                if perturbed:
                    assert result['replay']['verified']
                checks.append({'perturbed':perturbed,'source':reference,'result':result})
            records.append({'file':path.name,'sha256':digest,'input_constraint':'True','input_types':types,
                            'baseline':case['audit'],'current':current,'checks':checks})
            print(entry+' completed and independent alternative/mutation checked',flush=True)
    boundaries = []
    for entry, inputs in (('fp',{'a':overflow_limit(2)}),('gcd',{'x':1<<1500,'y':1})):
        source = (DATA/'test'/(entry+'.py')).read_text()
        program = Program(source,entry,{key:'int' for key in inputs})
        outcome = replay_source(program.replay_source(entry),entry,inputs)
        expected = 'OverflowError' if entry == 'fp' else 'RecursionError'
        assert outcome['kind'] == 'exception' and outcome['value'] == expected,outcome
        boundaries.append({'function':entry,'inputs':inputs,'actual':{key:outcome[key] for key in ('kind','value','type')}})
    summary = {'previously_unfinished':len(records),'now_complete':len(records),
               'non_reflexive_equivalence_checks':len(records),'validated_mutation_checks':len(records),
               'call_bound':8,'original_input_constraints_unchanged':True,
               'runtime_exception_examples':len(boundaries)}
    data = {'summary':summary,'cases':records,'runtime_boundaries':boundaries}
    (output/'completion.json').write_text(json.dumps(data,indent=2)+'\n')
    lines = ['# 五个未完成案例的进一步处理','','调用深度保持 8，原始文件哈希和输入约束 True 均不变。',
             'cseppento3 在多轮总预算 30 秒内仅增长循环上限到 128，单查询 1000ms、状态 2000、调用 8 保持固定；其他案例通过语义抽象精化或经过归纳义务检查的内核摘要完成。',
             '原样自比较只测量支持与覆盖；另外与独立重构版本比较，并检测人为错误结果。', '',
             '| 案例 | 原因与处理 | 循环预算 | 完成 | 独立版本 | 错误版本 |', '|---|---|---:|---|---|---|']
    explanations = {'cseppento3':'有限循环含 continue/break，16 次不足；同域重试并由覆盖查询证明无遗漏',
                    'fp':'加入大整数正确舍入的保守抽象、精确溢出界和数值反例精化',
                    'gcd':'递归/迭代内核 AST 形状核对、归纳证明及真实递归栈异常',
                    'hashval':'任意精度纯位运算抽象与精确数值候选精化，替代 64 位截断',
                    'logical_op':'共享纯位运算表达式保留重复条件关联，无界域无需 64 位前提'}
    for case in records:
        entry = Path(case['file']).stem
        loops = case['current']['adaptive']['attempts'][-1]['limits']['loop_bound']
        lines.append(f'| {entry} | {explanations[entry]} | {loops} | equivalent | equivalent | different + replay |')
    lines += ['', '```json',json.dumps(summary,indent=2),'```','',
              'FP 与 GCD 的原始 CPython 程序分别在超大输入上产生 OverflowError、RecursionError，边界证据保存在 completion.json；这些错误没有被改写为正常结果。',
              '位运算/舍入采用保守的确定性函数抽象，UNSAT 在更大模型域成立时可证明真实程序等价；SAT 候选需数值精化和 CPython 复核，精化预算用尽返回 unknown。',
              'GCD 摘要只用于完整 AST 形状匹配、整数非负前提成立且无生成器/推导式隐式帧的两个内核；源代码变异不匹配时回退普通执行。证书义务独立重查。递归栈安全区间外保留可能的 RecursionError，不宣称对任意大整数都返回 OK。',
              '全部比较仍只观察返回类型/值或异常类别，不比较 stdout、异常消息与最终文件内容。']
    (output/'COMPLETION.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps(summary,indent=2))
    return data


if __name__ == '__main__':
    run(ROOT/'results')
