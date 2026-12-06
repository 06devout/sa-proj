"""Retry analysis with increasing bounds in isolated, wall-time-limited worker processes."""
import json
import hashlib
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from .modules import load_source
from .engine import Options, Program, Unsupported
from .replay import export_test

ROOT = Path(__file__).resolve().parents[1]
WORKER = '''
import json,sys
payload=json.load(sys.stdin)
sys.path.insert(0,payload['root'])
from analyzer.api import compare
result=compare(**payload['arguments'])
print(json.dumps(result))
'''
RETRYABLE = {'incomplete', 'unknown'}


def _run_attempt(arguments, timeout):
    payload = json.dumps({'root': str(ROOT), 'arguments': arguments})
    process = subprocess.Popen([sys.executable, '-I', '-c', WORKER],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, start_new_session=os.name == 'posix')
    try:
        stdout, stderr = process.communicate(payload, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            if os.name == 'posix':
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            pass
        process.communicate()
        raise
    if process.returncode:
        raise RuntimeError('Adaptive worker failed: ' + stderr[-1000:])
    try:
        result = json.loads(stdout)
    except json.JSONDecodeError as error:
        raise RuntimeError('Adaptive worker returned invalid JSON') from error
    if not isinstance(result, dict) or result.get('status') not in {
            'equivalent', 'different', 'empty_domain', 'incomplete', 'unknown', 'unsupported', 'validation_failed'}:
        raise RuntimeError('Adaptive worker returned an invalid result')
    for field in ('inputs', 'uncovered_inputs'):
        for name, kind in result.get('input_types', {}).items():
            if kind == 'dict[int,int]' and name in result.get(field, {}):
                result[field][name] = {int(k): v for k, v in result[field][name].items()}
    return result


def compare_adaptive(arguments, *, total_timeout=30.0, max_attempts=4,
                     max_call_bound=None, max_loop_bound=None, max_sequence_bound=None,
                     max_query_timeout=None):
    arguments = dict(arguments)
    if isinstance(arguments.get('parameter_types'), dict):
        arguments['parameter_types'] = dict(arguments['parameter_types'])
    if isinstance(arguments.get('files'), dict):
        arguments['files'] = dict(arguments['files'])
    started = time.perf_counter()
    source_paths = {key: arguments[key] for key in ('old', 'new')}
    source_hashes = {}
    attempts = []
    latest = {'status': 'incomplete', 'reason': 'No analysis attempt completed',
              'input_types': {}, 'string_domain': None, 'stats': {}}
    caps = {}
    stop = 'max_attempts'
    export = arguments.pop('export', None)

    def finish():
        elapsed = round(time.perf_counter() - started, 6)
        latest['file_environment'] = arguments.get('files')
        latest.setdefault('stats', {})['elapsed_seconds'] = elapsed
        latest['adaptive'] = {'attempts': attempts, 'stop_reason': stop, 'total_timeout': total_timeout,
                              'max_attempts': max_attempts, 'caps': caps, 'elapsed_seconds': elapsed,
                              'source_paths': source_paths, 'source_sha256': source_hashes, 'assume': arguments['assume']}
        return latest

    try:
        if not isinstance(total_timeout, (int, float)) or not math.isfinite(total_timeout) or total_timeout <= 0:
            raise ValueError('Total timeout must be a finite positive number')
        if type(max_attempts) is not int or max_attempts < 1:
            raise ValueError('Attempt count must be a positive integer')
        for key in ('timeout', 'loop_bound', 'call_bound', 'sequence_bound', 'max_states', 'max_pairs'):
            if type(arguments[key]) is not int:
                raise ValueError(f'{key} must be an integer')
        Options(timeout=arguments['timeout'], loop_bound=arguments['loop_bound'],
                max_states=arguments['max_states'], max_pairs=arguments['max_pairs'],
                call_bound=arguments['call_bound'], sequence_bound=arguments['sequence_bound']).validate()
        configured = {'call_bound': (max_call_bound, 64), 'loop_bound': (max_loop_bound, 128),
                      'sequence_bound': (max_sequence_bound, 128), 'timeout': (max_query_timeout, 20000)}
        for key, (explicit, default) in configured.items():
            caps[key] = explicit if explicit is not None else max(default, arguments[key])
            if type(caps[key]) is not int or caps[key] < arguments[key]:
                raise ValueError(f'{key} cap must be at least its initial value')
        sources = [load_source(arguments[key]) for key in ('old', 'new')]
        source_hashes.update({key: hashlib.sha256(source.encode()).hexdigest() for key, source in zip(('old', 'new'), sources)})
        # All retries use immutable snapshots of the same source and the same input constraint.
        with tempfile.TemporaryDirectory(prefix='semdiff-adaptive-') as directory:
            for key, source in zip(('old', 'new'), sources):
                path = Path(directory) / (key + '.py')
                path.write_text(source, encoding='utf-8')
                arguments[key] = str(path)
            for attempt in range(max_attempts):
                remaining = total_timeout - (time.perf_counter() - started)
                if remaining <= 0:
                    stop = 'total_timeout'
                    break
                limits = {key: arguments[key] for key in configured}
                record = {'attempt': attempt + 1, 'limits': limits}
                attempt_started = time.perf_counter()
                try:
                    result = _run_attempt(dict(arguments), remaining)
                except subprocess.TimeoutExpired:
                    record.update(status='timed_out', elapsed_seconds=round(time.perf_counter() - attempt_started, 6))
                    attempts.append(record)
                    stop = 'total_timeout'
                    break
                record.update(status=result['status'], elapsed_seconds=round(time.perf_counter() - attempt_started, 6))
                for field in ('reason', 'uncovered_inputs'):
                    if field in result:
                        record[field] = result[field]
                attempts.append(record)
                latest = result
                if result['status'] not in RETRYABLE:
                    stop = 'conclusive_result' if result['status'] in ('equivalent', 'different', 'empty_domain') else 'non_retryable_result'
                    break
                increased = {key: min(caps[key], max(1, arguments[key] * 2)) for key in configured}
                if all(increased[key] == arguments[key] for key in configured):
                    stop = 'budget_caps'
                    break
                arguments.update(increased)
            if stop == 'total_timeout':
                latest['reason'] = 'Adaptive analysis exhausted its total wall-time budget'
            if latest['status'] == 'different' and export:
                programs = [Program(source, arguments['function'], arguments.get('parameter_types'), files=arguments.get('files')) for source in sources]
                replay_sources = [program.replay_source(arguments['function']) for program in programs]
                export_test(export, replay_sources, arguments['function'], latest['inputs'],
                            [latest['replay']['old'], latest['replay']['new']], files=arguments.get('files'), assume=arguments['assume'], input_types=latest.get('input_types'))
        return finish()
    except (OSError, ValueError, TypeError, Unsupported) as error:
        latest = {'status': 'unsupported', 'reason': str(error), 'input_types': {}, 'stats': {}}
        stop = 'invalid_input'
        return finish()
    except RuntimeError as error:
        latest = {'status': 'validation_failed', 'reason': str(error), 'input_types': {}, 'stats': {}}
        stop = 'worker_failed'
        return finish()
