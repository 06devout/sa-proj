"""Adversarial checks for implicit Python frames in verified kernel summaries."""
from pathlib import Path
import sys
import subprocess
import z3
import tempfile
import unittest
from unittest.mock import patch

from analyzer import compare
from analyzer.kernels import RECURSIVE, summarize
from analyzer.replay import replay_source

DIRECT = RECURSIVE + '\ndef f(x: int):\n return kernel(x,1)\n'
GENERATOR = RECURSIVE + '\ndef f(x: int):\n return sum(kernel(x,1) for i in range(1))\n'


def ignore_implicit_frames(executor, fn, args, path):
    """Fault injection reproducing the old summary precondition, never production."""
    previous = executor.implicit_frames
    executor.implicit_frames = 0
    try:
        return summarize(executor,fn,args,path)
    finally:
        executor.implicit_frames = previous


def native_boundary():
    for bits in range(sys.getrecursionlimit()-12,sys.getrecursionlimit()+2):
        before = replay_source(DIRECT,'f',{'x':1<<bits})
        after = replay_source(GENERATOR,'f',{'x':1<<bits})
        keys = ('kind','type','value')
        if tuple(before[k] for k in keys) != tuple(after[k] for k in keys):
            return {'input':1<<bits,'bits':bits,
                    'direct':{key:before[key] for key in keys},
                    'generator':{key:after[key] for key in keys}}
    raise AssertionError('Could not locate the native generator stack boundary')


class ReviewSoundnessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def pair(self,old,new,assume='x >= 0',**options):
        a,b = self.root/'a.py',self.root/'b.py'
        a.write_text(old)
        b.write_text(new)
        return compare(a,b,'f',assume,max_states=300,sequence_bound=1,**options)

    def test_old_false_equivalence_is_reproduced_and_blocked(self):
        with patch('analyzer.kernels.summarize',side_effect=ignore_implicit_frames):
            old = self.pair(DIRECT,GENERATOR)
        self.assertEqual(old['status'],'equivalent',old)
        fixed = self.pair(DIRECT,GENERATOR)
        self.assertIn(fixed['status'],('incomplete','unknown'),fixed)
        self.assertGreater(fixed['stats']['versions'][1].get('kernel_context_rejections',0),0)

    def test_cache_does_not_reuse_plain_context_summary_inside_generator(self):
        helper = RECURSIVE + '\ndef h(x):\n if x >= 0:\n  return kernel(x,1)\n return 0\n'
        direct = helper + '\ndef f(x: int):\n a=h(x)\n b=h(x)\n return (a,b)\n'
        generator = helper + '\ndef f(x: int):\n a=h(x)\n b=sum(h(x) for i in range(1))\n return (a,b)\n'
        result = self.pair(direct,generator)
        self.assertIn(result['status'],('incomplete','unknown'),result)

    def test_bounded_comprehensions_and_frame_restoration(self):
        result = self.pair(DIRECT,GENERATOR,'0 <= x <= 16',max_pairs=10000)
        self.assertEqual(result['status'],'equivalent',result)
        listed = RECURSIVE + '\ndef f(x: int):\n return [kernel(x,1) for i in range(1)][0]\n'
        self.assertEqual(self.pair(DIRECT,listed,'0 <= x <= 16')['status'],'equivalent')
        after_empty = RECURSIVE + '\ndef f(x: int):\n unused=[i for i in range(0)]\n return kernel(x,1)\n'
        result = self.pair(DIRECT,after_empty)
        self.assertEqual(result['status'],'equivalent',result)
        self.assertGreater(result['stats']['versions'][1].get('kernel_contracts',0),0)

    def test_min_max_keep_bool_result_type(self):
        for op, constant in (('min','True'),('max','False')):
            old = f'def f(x: bool):\n return {op}(x,{constant})'
            same = 'def f(x: bool):\n return x'
            numeric = 'def f(x: bool):\n return int(x)'
            self.assertEqual(self.pair(old,same,'True')['status'],'equivalent')
            result = self.pair(old,numeric,'True')
            self.assertEqual(result['status'],'different',result)
            self.assertEqual(result['old']['type'],'bool')
            self.assertEqual(result['new']['type'],'int')
            self.assertTrue(result['replay']['verified'])

    def test_mixed_min_max_and_bool_sum_seed_are_rejected(self):
        for op in ('min','max'):
            source = f'def f(x: int):\n return {op}(True,x)'
            self.assertEqual(self.pair(source,source,'True')['status'],'unsupported')
        for expr in ('sum(range(x),True)','sum([],True)','sum([x],False)'):
            source = 'def f(x: int):\n return '+expr
            self.assertEqual(self.pair(source,source,'True')['status'],'unsupported')
        source = 'def f(x: int):\n return sum(range(x),int(True))'
        other = 'def f(x: int):\n return sum(range(x),1)'
        self.assertEqual(self.pair(source,other,'True')['status'],'equivalent')

    def test_bool_list_elements_are_not_silently_integerized(self):
        old = 'def f(x: bool):\n return [x]'
        new = 'def f(x: bool):\n return [int(x)]'
        self.assertEqual(self.pair(old,new,'True')['status'],'unsupported')
        result = self.pair(new,new,'True')
        self.assertEqual(result['status'],'equivalent',result)
        source = 'def f(x: int):\n return [i > 0 for i in range(x)]'
        self.assertEqual(self.pair(source,source,'0 <= x <= 1')['status'],'unsupported')

    def test_nested_type_differences_export_as_working_tests(self):
        cases = [('(True,)','(1,)'), ('((1,),)','([1],)')]
        for index,(left,right) in enumerate(cases):
            target = self.root/('nested_'+str(index)+'.py')
            result = self.pair('def f(x: int):\n return '+left, 'def f(x: int):\n return '+right,
                               'x == 0',export=target)
            self.assertEqual(result['status'],'different',result)
            self.assertNotEqual(result['replay']['old']['value_schema'],result['replay']['new']['value_schema'])
            run = subprocess.run([sys.executable,str(target)],capture_output=True,text=True)
            self.assertEqual(run.returncode,0,run.stderr)

    def test_nested_replay_type_mismatch_is_rejected(self):
        fake_old = {'kind':'return','type':'tuple','value':[True], 'value_schema':['tuple',['bool']],
                    'constraint_verified':True,'trace':[]}
        fake_new = {'kind':'return','type':'tuple','value':[2], 'value_schema':['tuple',['int']],
                    'constraint_verified':True,'trace':[]}
        with patch('analyzer.api.replay_source',side_effect=[fake_old,fake_new]):
            result = self.pair('def f(x: int):\n return (1,)', 'def f(x: int):\n return (2,)','True')
        self.assertEqual(result['status'],'validation_failed',result)

    def test_counterexample_must_satisfy_original_constraint(self):
        from analyzer.api import concrete
        def wrong_input(model,value):
            if isinstance(value,z3.ExprRef) and z3.is_const(value) and str(value.decl().name()) == 'x':
                return 1
            return concrete(model,value)
        with patch('analyzer.api.concrete',side_effect=wrong_input):
            result = self.pair('def f(x: int):\n return 0','def f(x: int):\n return 1','x == 0')
        self.assertEqual(result['status'],'validation_failed',result)
        self.assertIn('input constraint',result['reason'])

    def test_constraint_is_evaluated_in_original_version_environment(self):
        old = 'LIMIT=1\ndef f(x: int):\n return x'
        new = 'LIMIT=2\ndef f(x: int):\n return x+1'
        result = self.pair(old,new,'x == LIMIT')
        self.assertEqual(result['status'],'different',result)
        self.assertEqual(result['inputs']['x'],1)
        self.assertTrue(result['replay']['old']['constraint_verified'])

    def test_unsupported_nested_objects_fail_closed(self):
        source = 'def f(x: int):\n return ({1:x},)'
        self.assertEqual(self.pair(source,source,'True')['status'],'unsupported')

    def test_replay_rejects_a_symbolic_false_difference(self):
        source = 'def f(x: int):\n return 0'
        with patch('analyzer.api.differs',return_value=z3.BoolVal(True)):
            result = self.pair(source,source,'True')
        self.assertEqual(result['status'],'validation_failed',result)
        self.assertIn('equal',result['reason'])

    def test_implicit_ascii_and_list_domains_are_checked(self):
        from analyzer.api import concrete
        for annotation,bad in (('str','汉'),('list[int]',[True])):
            def wrong_input(model,value):
                if isinstance(value,z3.ExprRef) and z3.is_const(value) and str(value.decl().name()) == 'x':
                    return bad
                return concrete(model,value)
            old = 'def f(x: '+annotation+'):\n return 0'
            new = 'def f(x: '+annotation+'):\n return 1'
            with patch('analyzer.api.concrete',side_effect=wrong_input):
                result = self.pair(old,new,'True')
            self.assertEqual(result['status'],'validation_failed',result)
            self.assertFalse(result['replay'][0]['input_domain_verified'])

    def test_module_namespace_rebinding_is_rejected(self):
        sources = [
            '__builtins__ = {}\ndef f(x: int):\n return abs(x)',
            'def __builtins__():\n return 0\ndef f(x: int):\n return abs(x)',
            'import sys\ndef sys(x):\n return x\ndef f(x: int):\n return sys.maxsize',
            'import sys\nsys.maxsize = 3\ndef f(x: int):\n return sys.maxsize',
            'import os\nos.path.exists = 0\ndef f(x: int):\n return x',
        ]
        for source in sources:
            with self.subTest(source=source):
                self.assertEqual(self.pair(source,source,'True')['status'],'unsupported')

    def test_real_cpython_resource_behavior_differs(self):
        evidence = native_boundary()
        self.assertEqual(evidence['direct']['kind'],'return')
        self.assertEqual(evidence['generator']['value'],'RecursionError')


if __name__ == '__main__':
    unittest.main()
