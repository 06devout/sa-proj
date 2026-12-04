"""One-command project verification, with a persisted, machine-readable result."""
import io
import json
import os
import platform
import subprocess
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'scripts'))
from run_benchmarks import run


def main():
    started = time.perf_counter()
    os.chdir(ROOT)
    output = ROOT / 'results'
    output.mkdir(exist_ok=True)
    (output / 'verification.json').unlink(missing_ok=True)
    for directory in ('analyzer', 'tests', 'scripts', 'examples'):
        for path in (ROOT / directory).rglob('*.py'):
            compile(path.read_text(), str(path), 'exec')
    compile((ROOT / 'semdiff.py').read_text(), 'semdiff.py', 'exec')
    suite = unittest.defaultTestLoader.discover(str(ROOT / 'tests'))
    stream = io.StringIO()
    result = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    (output / 'tests.txt').write_text(stream.getvalue())
    print(stream.getvalue(), end='')
    if not result.wasSuccessful():
        return 1
    data = run(output)
    # Exercise the real CLI and generated standalone regression artifact end to end.
    import tempfile
    with tempfile.TemporaryDirectory() as directory:
        generated = Path(directory) / 'counterexample.py'
        process = subprocess.run([sys.executable, str(ROOT / 'semdiff.py'), str(ROOT / 'examples/old.py'),
                                  str(ROOT / 'examples/new.py'), '--function', 'eligible',
                                  '--assume', 'subtotal >= 0 and 0 <= discount <= subtotal',
                                  '--export-test', str(generated)], capture_output=True, text=True)
        assert process.returncode == 1, process.stderr
        demo = json.loads(process.stdout)
        assert demo['replay']['verified']
        (output / 'demo.json').write_text(json.dumps(demo, indent=2) + '\n')
        process = subprocess.run([sys.executable, str(generated)], capture_output=True, text=True)
        assert process.returncode == 0, process.stderr
    summary = {'passed': True, 'python': platform.python_version(), 'unit_tests': result.testsRun,
               'benchmark_cases': len(data['cases']), 'ablation_runs': len(data['ablations']),
               'exhaustive_generated_pairs': 80, 'exhaustive_inputs_per_generated_pair': 81,
               'optimization_modes_per_generated_pair': 2,
               'standalone_counterexample_test': 'passed',
               'elapsed_seconds': round(time.perf_counter() - started, 3)}
    (output / 'verification.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
