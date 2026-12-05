"""Budget growth never narrows inputs or upgrades an unresolved result into a proof."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from analyzer import compare


class BudgetTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.old, self.new = self.root / 'old.py', self.root / 'new.py'

    def pair(self, source, other=None, **kwargs):
        self.old.write_text(source)
        self.new.write_text(source if other is None else other)
        return compare(self.old, self.new, 'f', adaptive=True, **kwargs)

    def test_recursion_grows_to_complete_same_domain(self):
        source = 'def f(n: int):\n if n == 0:\n  return 0\n return 1 + f(n-1)'
        result = self.pair(source, 'def f(n: int):\n return n', assume='0 <= n <= 12', total_timeout=10)
        self.assertEqual(result['status'], 'equivalent', result)
        history = result['adaptive']['attempts']
        self.assertEqual([row['status'] for row in history], ['incomplete', 'equivalent'])
        self.assertEqual([row['limits']['call_bound'] for row in history], [8,16])
        self.assertEqual(result['adaptive']['assume'], '0 <= n <= 12')

    def test_caps_and_attempts_preserve_incomplete(self):
        source = 'def f(n: int):\n while True:\n  pass'
        result = self.pair(source, max_attempts=2, total_timeout=5)
        self.assertEqual(result['status'], 'incomplete', result)
        self.assertEqual(len(result['adaptive']['attempts']), 2)
        result = self.pair(source, max_call_bound=8, max_loop_bound=16, max_sequence_bound=16, max_query_timeout=5000)
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['adaptive']['stop_reason'], 'budget_caps')
        self.assertEqual(len(result['adaptive']['attempts']), 1)

    def test_complete_and_unsupported_do_not_retry(self):
        for source, status in [('def f(n: int):\n return n', 'equivalent'),
                               ('def f(n: float):\n return n', 'unsupported')]:
            result = self.pair(source)
            self.assertEqual(result['status'], status)
            self.assertEqual(len(result['adaptive']['attempts']), 1)

    def test_total_timeout_kills_worker(self):
        started = time.perf_counter()
        with patch('analyzer.budgets.WORKER', 'import time; time.sleep(30)'):
            result = self.pair('def f(n: int):\n return n', total_timeout=0.2)
        self.assertEqual(result['status'], 'incomplete')
        self.assertEqual(result['adaptive']['stop_reason'], 'total_timeout')
        self.assertLess(time.perf_counter()-started, 3)
        self.assertEqual(result['adaptive']['attempts'][0]['status'], 'timed_out')

    def test_invalid_worker_output_fails_closed(self):
        with patch('analyzer.budgets.WORKER', 'print("not json")'):
            result = self.pair('def f(n: int):\n return n')
        self.assertEqual(result['status'], 'validation_failed')
        self.assertEqual(result['adaptive']['stop_reason'], 'worker_failed')

    def test_invalid_limits_start_no_worker(self):
        for kwargs in ({'total_timeout': float('nan')}, {'total_timeout': 0}, {'max_attempts': 0},
                       {'max_attempts': 1.5}, {'max_call_bound': 1}, {'max_sequence_bound': 1}):
            with self.subTest(kwargs=kwargs), patch('analyzer.budgets._run_attempt') as runner:
                result = self.pair('def f(n: int):\n return n', **kwargs)
                self.assertEqual(result['status'], 'unsupported')
                runner.assert_not_called()

    def test_retry_snapshots_sources_and_preserves_assumption(self):
        original = 'def f(n: int):\n return n'
        recorded = []
        def run(arguments, timeout):
            recorded.append((Path(arguments['old']).read_text(), arguments['assume']))
            self.old.write_text('def f(n: int):\n return 99')
            return {'status': 'incomplete' if len(recorded)==1 else 'equivalent', 'stats': {}, 'input_types': {'n':'int'}}
        with patch('analyzer.budgets._run_attempt', side_effect=run):
            result = self.pair(original, assume='n >= 0')
        self.assertEqual(result['status'], 'equivalent')
        self.assertEqual(recorded, [(original,'n >= 0'),(original,'n >= 0')])
        self.assertTrue(result['adaptive']['source_sha256']['old'])

    def test_difference_export_is_standalone(self):
        destination = self.root / 'reproduce.py'
        result = self.pair('def f(n: int):\n return n', 'def f(n: int):\n return n+1', export=destination)
        self.assertEqual(result['status'], 'different', result)
        self.assertEqual(len(result['adaptive']['attempts']), 1)
        process = subprocess.run([sys.executable, str(destination)], capture_output=True, text=True)
        self.assertEqual(process.returncode, 0, process.stderr)

    def test_cli_auto_budget(self):
        self.pair('def f(n: int):\n return n')
        result = subprocess.run([sys.executable,'semdiff.py',str(self.old),str(self.new),'--function','f',
                                 '--auto-budget','--total-timeout','5'],capture_output=True,text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)['adaptive']['stop_reason'], 'conclusive_result')

    def test_short_circuited_partial_calls_need_no_extra_budget(self):
        source = 'def helper(n: int):\n i = 0\n while i < n:\n  i += 1\n return True\n\ndef f(n: int):\n return False and helper(n)'
        result = self.pair(source, 'def f(n: int):\n return False', accelerate=False, loop_bound=0)
        self.assertEqual(result['status'], 'equivalent', result)
        self.assertEqual(len(result['adaptive']['attempts']), 1)
