"""Adversarial numerical/resource audit of the five-case completion models."""
import json
import ast
import subprocess
import z3
import random
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'tests'))
from analyzer import compare
from analyzer.engine import Executor
from analyzer import sequences
from analyzer.numeric import range_length
from analyzer.replay import replay_source
from analyzer.semantics import overflow_limit
from test_review_soundness import DIRECT, GENERATOR, ignore_implicit_frames, native_boundary


def type_cases(directory):
    """Controlled ablation reproduces the old bool->int coercions for this audit."""
    original_expression = Executor.expression
    def legacy_expression(executor,node,env,path=True,defer_xor=False):
        if isinstance(node,ast.Call) and isinstance(node.func,ast.Name):
            if node.func.id in ('min','max') and len(node.args) == 2:
                args = [executor.integer(original_expression(executor,arg,env,path),node) for arg in node.args]
                return z3.If(args[0] <= args[1] if node.func.id == 'min' else args[0] >= args[1],args[0],args[1])
            if node.func.id == 'sum' and len(node.args) == 2 and isinstance(node.args[0],ast.Call):
                start,stop,step = executor.range_spec(node.args[0],env,path)
                count = range_length(start,stop,step)
                initial = executor.integer(original_expression(executor,node.args[1],env,path),node)
                return initial + count*(2*start+(count-1)*step)/2
        return original_expression(executor,node,env,path,defer_xor=defer_xor)
    def legacy_literal(executor,elements,env,path):
        values = [executor.integer(executor.expression(element,env,path),element) for element in elements]
        return z3.Concat(sequences.empty(),*[z3.Unit(value) for value in values])
    cases = [
        ('bool_min','minmax','def f(x: bool):\n return min(x,True)','def f(x: bool):\n return int(x)',False),
        ('bool_max','minmax','def f(x: bool):\n return max(x,False)','def f(x: bool):\n return int(x)',True),
        ('mixed_min','minmax','def f(x: int):\n return min(True,x)','def f(x: int):\n return min(1,x)',1),
        ('bool_sum_seed','sum','def f(x: int):\n return sum(range(x),True)','def f(x: int):\n return sum(range(x),1)',0),
        ('bool_list','list','def f(x: bool):\n return [x]','def f(x: bool):\n return [int(x)]',True),
    ]
    a,b = Path(directory)/'type_old.py',Path(directory)/'type_new.py'
    records = []
    for name,family,old,new,value in cases:
        a.write_text(old)
        b.write_text(new)
        with patch.object(Executor,'expression',new=legacy_expression), patch('analyzer.sequences.literal',side_effect=legacy_literal):
            before = compare(a,b,'f')
        assert before['status'] == 'equivalent',(name,before)
        after = compare(a,b,'f')
        assert after['status'] in ('different','unsupported'),(name,after)
        native = [replay_source(source,'f',{'x':value}) for source in (old,new)]
        keys = ('kind','type','value_schema','value')
        assert tuple(native[0][key] for key in keys) != tuple(native[1][key] for key in keys)
        records.append({'name':name,'family':family,'old_source':old,'new_source':new,'inputs':{'x':value},
                        'pre_fix_fault_injection':before,'after':after,
                        'native':[{key:item[key] for key in keys} for item in native]})
    exported = []
    for index,(old_value,new_value) in enumerate((('(True,)','(1,)'),('((1,),)','([1],)'))):
        a.write_text('def f(x: int):\n return '+old_value)
        b.write_text('def f(x: int):\n return '+new_value)
        target = Path(directory)/('nested_type_'+str(index)+'.py')
        result = compare(a,b,'f','x == 0',export=target)
        assert result['status'] == 'different' and result['replay']['verified'],result
        process = subprocess.run([sys.executable,str(target)],capture_output=True,text=True)
        assert process.returncode == 0,process.stderr
        exported.append({'values':[old_value,new_value],'analysis':result,'standalone_exit':process.returncode})
    return records,exported


def run(output):
    output.mkdir(exist_ok=True,parents=True)
    for name in ('review.json','REVIEW.md'):
        (output/name).unlink(missing_ok=True)
    rows = []
    rng = random.Random(20261205)
    with tempfile.TemporaryDirectory() as directory:
        a,b = Path(directory)/'old.py',Path(directory)/'new.py'
        a.write_text(DIRECT)
        b.write_text(GENERATOR)
        settings = dict(max_states=300,sequence_bound=1,call_bound=8)
        with patch('analyzer.kernels.summarize',side_effect=ignore_implicit_frames):
            before = compare(a,b,'f','x >= 0',**settings)
        assert before['status'] == 'equivalent',before
        after = compare(a,b,'f','x >= 0',**settings)
        assert after['status'] in ('incomplete','unknown'),after
        boundary = native_boundary()
        defect = {'old_source':DIRECT,'new_source':GENERATOR,
                  'pre_fix_behavior_reproduced_by_fault_injection':before,
                  'after_context_fix':after,'actual_counterexample':boundary}
        print('implicit-frame false equivalence reproduced and blocked',flush=True)
        type_records,exports = type_cases(directory)
        print('bool result types and nested standalone exports checked',flush=True)
        for power in (0,1,2,7,26,52):
            divisor = 1<<power
            limit = overflow_limit(divisor)
            values = [0,1,-1,2**53-1,2**53,2**53+1,2**53+3,2**54-1,-(2**54)-1,
                      limit-2,limit-1,limit,limit+1,-(limit-2),-(limit-1),-limit,-limit-1]
            for _ in range(8):
                value = rng.getrandbits(rng.randrange(1,1028+power))
                values.append(-value if rng.randrange(2) else value)
            a.write_text(f'def f(x: int):\n return int(x / {divisor})')
            for value in values:
                try:
                    expected = int(value/divisor)
                    source = f'def f(x: int):\n return {expected}'
                    observation = {'kind':'return','value':expected}
                    mutant = f'def f(x: int):\n return {expected+1}'
                except OverflowError:
                    source = 'def f(x: int):\n raise OverflowError()'
                    observation = {'kind':'exception','value':'OverflowError'}
                    mutant = 'def f(x: int):\n return 0'
                b.write_text(source)
                good = compare(a,b,'f',f'x == {value}')
                assert good['status'] == 'equivalent',(power,value,good)
                b.write_text(mutant)
                bad = compare(a,b,'f',f'x == {value}')
                assert bad['status'] == 'different' and bad['replay']['verified'],(power,value,bad)
                rows.append({'category':'integer_float','divisor':divisor,'input':value,'cpython':observation,
                             'correct_reference':good['status'],'wrong_reference':bad['status'],'replay_verified':True})
            print('float divisor 2**'+str(power)+' checked',flush=True)
        for op in ('&','|','^'):
            a.write_text(f'def f(x: int,y: int):\n return x {op} y')
            for index in range(30):
                width = (0,1,31,63,64,65,100,256,512)[index%9]
                x,y = rng.getrandbits(width),rng.getrandbits(width+1)
                if index%2:
                    x=-x
                if index%3:
                    y=-y
                expected = {'&':lambda:x&y,'|':lambda:x|y,'^':lambda:x^y}[op]()
                constraint = f'x == {x} and y == {y}'
                b.write_text(f'def f(x: int,y: int):\n return {expected}')
                good = compare(a,b,'f',constraint)
                assert good['status'] == 'equivalent',(op,index,good)
                b.write_text(f'def f(x: int,y: int):\n return {expected+1}')
                bad = compare(a,b,'f',constraint)
                assert bad['status'] == 'different' and bad['replay']['verified'],(op,index,bad)
                rows.append({'category':'bitwise','operator':op,'inputs':[x,y],'cpython':expected,
                             'correct_reference':good['status'],'wrong_reference':bad['status'],'replay_verified':True})
            print('bitwise '+op+' checked',flush=True)
    summary = {'soundness_defects_reproduced':1,'soundness_defects_fixed':1,
               'numeric_points':len(rows),'equivalence_controls':len(rows),
               'validated_difference_controls':len(rows),'numeric_comparisons':2*len(rows),
               'float_points':sum(r['category']=='integer_float' for r in rows),
               'bitwise_points':sum(r['category']=='bitwise' for r in rows),
               'return_type_families_reproduced':len({r['family'] for r in type_records}),
               'return_type_families_fixed':len({r['family'] for r in type_records}),
               'return_type_counterexamples':len(type_records),'nested_standalone_tests_passed':len(exports)}
    result = {'summary':summary,'implicit_frame_defect':defect,'numerical_checks':rows,'return_type_checks':type_records,'nested_exports':exports}
    (output/'review.json').write_text(json.dumps(result,indent=2)+'\n')
    lines = ['# 五项模型的对抗性复核','',
             '复核覆盖递归资源上下文、返回类型、反例重放及模块命名空间。以下分别记录发现的问题与验证范围。',
             '原模型只记录显式函数调用深度，未记录生成器/推导式隐式帧。直接调用递归 GCD 与在生成器中调用同一函数，旧模型会误判 equivalent；实际 CPython 在栈边界附近可一边返回、一边抛 RecursionError。',
             '为复现旧行为，审计脚本仅在受控故障注入时临时关闭新增上下文保护；该结果不是生产分析结果。真实反例及完整两版源码见 review.json。','',
             '修复后：生成器和推导式中不使用这些内核摘要，回退有界执行；辅助摘要缓存也区分隐式帧上下文，避免复用先前在普通调用位置生成的摘要。小范围输入仍能完成，无法覆盖的大范围保留 incomplete/unknown，不再误报等价。','',
             f"本机反例使用 x=2**{boundary['bits']}，直接调用结果为 {boundary['direct']['kind']}，生成器结果为 {boundary['generator']['value']}；阈值依本机 Python 栈限制动态发现，不硬编码为所有平台通用阈值。",'',
             '另外对正确舍入/溢出边界、正负数、不同位宽做独立 CPython 数值核查，每个输入还比较错误常量作为负对照，要求实际重放确认差异，避免只做等价自比较。','',
             '```json',json.dumps(summary,indent=2),'```','',
             '本轮继续复核还发现 min/max、空 sum 布尔初值和布尔列表元素三类错误整数化；受控故障注入能重现 5 个错误等价，原始 CPython 类型观察均不同。现已保留可表示的布尔类型，混合类型 min/max、布尔 sum 初值和布尔列表返回明确拒绝，不再冒充整数等价。', '',
             '嵌套元组/列表的重放和导出测试增加递归类型结构，解决 (True,) 与 (1,) 以及嵌套 tuple/list 被默认相等比较混淆的问题；两个独立导出测试均实际执行通过。反例还必须在原版本环境中通过原始输入约束，测试包含故障注入和不同版本全局常量的情况。', '',
             '模块级重绑定 __builtins__、sys/os 或直接改写其属性会破坏建模前提，现明确拒绝。回归测试覆盖内建名称失效、模块被同名函数替换和模块属性写入，避免错误报告等价。反例同时检查显式输入约束和 ASCII/整数列表等隐式类型域。', '',
             '这些新增数值检查是明确输入上的验证，不单独证明所有输入。原五项的完整比较、独立参考版本、错误结果检测和 SMT 义务另由完整验证流水线重新运行。']
    (output/'REVIEW.md').write_text('\n'.join(lines)+'\n')
    print(json.dumps(summary,indent=2))
    return result


if __name__ == '__main__':
    run(ROOT/'results')
