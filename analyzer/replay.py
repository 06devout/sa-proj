"""Independent CPython replay in a time-limited subprocess."""
import json
import inspect
import subprocess
import sys
from pathlib import Path

def value_schema(value):
    """Preserve nested type observations lost by JSON and Python == (True == 1)."""
    if isinstance(value, tuple):
        return ['tuple', [value_schema(item) for item in value]]
    if isinstance(value, list):
        return ['list', 'int'] if all(type(item) is int for item in value) else ['list', [value_schema(item) for item in value]]
    return type(value).__name__


def input_matches(value, kind):
    if kind == 'int':
        return type(value) is int
    if kind == 'bool':
        return type(value) is bool
    if kind == 'str':
        return type(value) is str and value.isascii()
    if kind == 'list[int]':
        return type(value) is list and all(type(item) is int for item in value)
    if kind == 'dict[int,int]':
        return type(value) is dict and all(type(key) is int and type(item) is int for key, item in value.items())
    return False


VALUE_SCHEMA_SOURCE = inspect.getsource(value_schema)
INPUT_MATCHES_SOURCE = inspect.getsource(input_matches)


WORKER = VALUE_SCHEMA_SOURCE + '\n' + INPUT_MATCHES_SOURCE + r'''
import json, sys, contextlib, io, os, tempfile
payload = json.load(sys.stdin)
sys.setrecursionlimit(payload.get('recursion_limit', 1000))
payload['inputs'] = {name: {int(k): v for k, v in value.items()} if isinstance(value, dict) else value for name, value in payload['inputs'].items()}
directory = tempfile.TemporaryDirectory(prefix='semdiff-replay-')
os.chdir(directory.name)
for name, contents in (payload.get('files') or {}).items():
    if contents is not None:
        with open(name, 'w', encoding='ascii', newline='') as stream:
            stream.write(contents)
namespace = {'os': os, 'sys': sys, '__name__': '__semdiff__', '__builtins__': {'int': int, 'bool': bool, 'abs': abs, 'min': min, 'max': max,
    'range': range, 'sum': sum, 'reversed': reversed, 'len': len, 'all': all, 'any': any, 'ord': ord, 'chr': chr, 'str': str, 'hash': hash, 'print': print, 'KeyError': KeyError, 'OverflowError': OverflowError, '__build_class__': __build_class__, 'object': object, 'dict': dict, 'open': open, 'FileNotFoundError': FileNotFoundError, 'RecursionError': RecursionError, 'IndexError': IndexError, 'ZeroDivisionError': ZeroDivisionError, 'ValueError': ValueError, 'TypeError': TypeError,
    'RuntimeError': RuntimeError, 'AssertionError': AssertionError}}
exec(compile(payload['source'], '<semdiff-replay>', 'exec'), namespace)
if any(name not in payload['inputs'] or not input_matches(payload['inputs'][name], kind) for name, kind in (payload.get('input_types') or {}).items()):
    print(json.dumps({'constraint_verified': False, 'input_domain_verified': False, 'constraint_error': 'Input violates a declared type or ASCII domain'}))
    sys.exit(0)
constraint_namespace = dict(namespace)
constraint_namespace.update(payload['inputs'])
try:
    condition = eval(payload['assume'], constraint_namespace) if payload.get('assume') is not None else True
    constraint_verified = type(condition) is bool and condition
except Exception as error:
    print(json.dumps({'constraint_verified': False, 'constraint_error': type(error).__name__}))
    sys.exit(0)
if not constraint_verified:
    print(json.dumps({'constraint_verified': False, 'constraint_error': 'Input constraint evaluated to false or non-bool'}))
    sys.exit(0)
trace = []
def tracer(frame, event, arg):
    if event == 'line' and frame.f_code.co_filename == '<semdiff-replay>':
        trace.append(frame.f_lineno)
    return tracer
sys.settrace(tracer)
try:
    with contextlib.redirect_stdout(io.StringIO()):
        value = namespace[payload['function']](*payload['inputs'].values())
    outcome = {'kind': 'none' if value is None else 'return', 'value': value,
               'type': type(value).__name__}
except (ValueError, TypeError, RuntimeError, AssertionError, ZeroDivisionError, IndexError, KeyError, OverflowError, FileNotFoundError) as error:
    outcome = {'kind': 'exception', 'value': type(error).__name__, 'type': 'exception'}
sys.settrace(None)
outcome['value_schema'] = 'exception' if outcome['kind'] == 'exception' else value_schema(value)
outcome['constraint_verified'] = True
outcome['input_domain_verified'] = True
outcome['trace'] = trace
print(json.dumps(outcome))
'''


def replay_source(source, function, inputs, timeout=3, files=None, assume=None, input_types=None):
    completed = subprocess.run([sys.executable, '-I', '-c', WORKER],
                               input=json.dumps({'source': source, 'function': function, 'inputs': inputs, 'files': files, 'recursion_limit': sys.getrecursionlimit(), 'assume': assume, 'input_types': input_types}),
                               text=True, capture_output=True, timeout=timeout)
    if completed.returncode:
        raise RuntimeError('Replay process failed: ' + completed.stderr[-1000:])
    return json.loads(completed.stdout)


def export_test(path, sources, function, inputs, outcomes, files=None, assume=None, input_types=None):
    """Write a standalone unittest that reproduces the observed behavior pair."""
    script = '''"""Generated SemDiff counterexample reproduction. Run with Python."""
import json
import unittest
import os
import tempfile
import sys

SOURCES = {sources!r}
INPUTS = {inputs!r}
EXPECTED = {expected!r}
FILES = {files!r}
RECURSION_LIMIT = {recursion_limit!r}
ASSUME = {assume!r}
INPUT_TYPES = {input_types!r}

{schema_source}
{input_matches_source}


def run_source(source, check_input=False):
    sys.setrecursionlimit(RECURSION_LIMIT)
    previous = os.getcwd()
    with tempfile.TemporaryDirectory() as directory:
        try:
            os.chdir(directory)
            for name, contents in (FILES or {{}}).items():
                if contents is not None:
                    with open(name, 'w', encoding='ascii', newline='') as stream:
                        stream.write(contents)
            return run_captured(source, check_input)
        finally:
            os.chdir(previous)


def run_captured(source, check_input):
    namespace = {{'os': os, 'sys': sys}}
    exec(compile(source, '<captured-function>', 'exec'), namespace)
    if check_input and any(name not in INPUTS or not input_matches(INPUTS[name], kind) for name, kind in (INPUT_TYPES or {{}}).items()):
        raise AssertionError('Captured input violates the declared type or ASCII domain')
    if check_input and ASSUME is not None:
        constraint_namespace = dict(namespace)
        constraint_namespace.update(INPUTS)
        condition = eval(ASSUME, constraint_namespace)
        if type(condition) is not bool or not condition:
            raise AssertionError('Captured input violates the original constraint')
    try:
        value = namespace[{function!r}](*INPUTS.values())
    except (ValueError, TypeError, RuntimeError, AssertionError, ZeroDivisionError, IndexError, KeyError, OverflowError, FileNotFoundError) as error:
        return ('exception', 'exception', 'exception', type(error).__name__)
    return ('none' if value is None else 'return', type(value).__name__, value_schema(value), json.loads(json.dumps(value)))


class CounterexampleTest(unittest.TestCase):
    def test_difference_reproduces(self):
        actual = [run_source(source, index == 0) for index, source in enumerate(SOURCES)]
        self.assertEqual(actual, EXPECTED)
        self.assertNotEqual(actual[0], actual[1])


if __name__ == '__main__':
    unittest.main()
'''.format(sources=sources, inputs=inputs, function=function, files=files, recursion_limit=sys.getrecursionlimit(), assume=assume, input_types=input_types, schema_source=VALUE_SCHEMA_SOURCE, input_matches_source=INPUT_MATCHES_SOURCE,
           expected=[(o['kind'], o['type'], o['value_schema'], o['value']) for o in outcomes])
    destination = Path(path)
    with destination.open('x', encoding='utf-8') as handle:
        handle.write(script)
