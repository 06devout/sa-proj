"""Independent CPython replay in a time-limited subprocess."""
import json
import subprocess
import sys
from pathlib import Path

WORKER = r'''
import json, sys
payload = json.load(sys.stdin)
namespace = {'__builtins__': {'int': int, 'bool': bool, 'abs': abs, 'min': min, 'max': max,
    'range': range, 'sum': sum, 'reversed': reversed, 'len': len, 'all': all, 'any': any, 'ord': ord, 'chr': chr, 'str': str, 'IndexError': IndexError, 'ZeroDivisionError': ZeroDivisionError, 'ValueError': ValueError, 'TypeError': TypeError,
    'RuntimeError': RuntimeError, 'AssertionError': AssertionError}}
exec(compile(payload['source'], '<semdiff-replay>', 'exec'), namespace)
trace = []
def tracer(frame, event, arg):
    if event == 'line' and frame.f_code.co_filename == '<semdiff-replay>':
        trace.append(frame.f_lineno)
    return tracer
sys.settrace(tracer)
try:
    value = namespace[payload['function']](*payload['inputs'].values())
    outcome = {'kind': 'none' if value is None else 'return', 'value': value,
               'type': type(value).__name__}
except (ValueError, TypeError, RuntimeError, AssertionError, ZeroDivisionError, IndexError) as error:
    outcome = {'kind': 'exception', 'value': type(error).__name__, 'type': 'exception'}
sys.settrace(None)
outcome['trace'] = trace
print(json.dumps(outcome))
'''


def replay_source(source, function, inputs, timeout=3):
    completed = subprocess.run([sys.executable, '-I', '-c', WORKER],
                               input=json.dumps({'source': source, 'function': function, 'inputs': inputs}),
                               text=True, capture_output=True, timeout=timeout)
    if completed.returncode:
        raise RuntimeError('Replay process failed: ' + completed.stderr[-1000:])
    return json.loads(completed.stdout)


def export_test(path, sources, function, inputs, outcomes):
    """Write a standalone unittest that reproduces the observed behavior pair."""
    script = '''"""Generated SemDiff counterexample reproduction. Run with Python."""
import json
import unittest

SOURCES = {sources!r}
INPUTS = {inputs!r}
EXPECTED = {expected!r}


def run_source(source):
    namespace = {{}}
    exec(compile(source, '<captured-function>', 'exec'), namespace)
    try:
        value = namespace[{function!r}](*INPUTS.values())
        return ('none' if value is None else 'return', type(value).__name__, json.loads(json.dumps(value)))
    except (ValueError, TypeError, RuntimeError, AssertionError, ZeroDivisionError, IndexError) as error:
        return ('exception', 'exception', type(error).__name__)


class CounterexampleTest(unittest.TestCase):
    def test_difference_reproduces(self):
        actual = [run_source(source) for source in SOURCES]
        self.assertEqual(actual, EXPECTED)
        self.assertNotEqual(actual[0], actual[1])


if __name__ == '__main__':
    unittest.main()
'''.format(sources=sources, inputs=inputs, function=function,
           expected=[(o['kind'], o['type'], o['value']) for o in outcomes])
    destination = Path(path)
    with destination.open('x', encoding='utf-8') as handle:
        handle.write(script)
