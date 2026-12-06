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
from validate_real_data import run as validate_real_data
from validate_domains import run as validate_domains
from evaluate_budgets import run as evaluate_budgets
from evaluate_completion import run as evaluate_completion
from review_models import run as review_models
from validate_pyexz3 import run as validate_pyexz3
import z3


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
    checked_obligations = 0
    for case in data['cases']:
        for version in case['symbolic']['stats']['loop_proofs']:
            for proof in version:
                for query in proof['smt2'].values():
                    solver = z3.Solver()
                    solver.set(timeout=5000)
                    solver.add(z3.parse_smt2_string(query))
                    assert solver.check() == z3.unsat, proof
                    checked_obligations += 1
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
    loop_demo = {}
    for mode, flags, expected in [('inductive', [], 0), ('bounded_only', ['--no-accelerate'], 2)]:
        command = [sys.executable, str(ROOT / 'semdiff.py'), str(ROOT / 'examples/loop_before.py'),
                   str(ROOT / 'examples/loop_after.py'), '--function', 'sum_indices',
                   '--assume', 'n >= 0', '--loop-bound', '0'] + flags
        process = subprocess.run(command, capture_output=True, text=True)
        assert process.returncode == expected, process.stderr
        loop_demo[mode] = json.loads(process.stdout)
    assert loop_demo['inductive']['status'] == 'equivalent'
    assert loop_demo['bounded_only']['status'] == 'incomplete'
    (output / 'loop_demo.json').write_text(json.dumps(loop_demo, indent=2) + '\n')
    real_data = validate_real_data(output)
    domain_data = validate_domains(output)
    budget_data = evaluate_budgets(output)
    pyexz3_data = validate_pyexz3(output)
    completion_data = evaluate_completion(output)
    review_data = review_models(output)
    kernel_queries = {obligation['smt2'] for case in pyexz3_data['cases']
                      for version in case['audit']['stats'].get('kernel_proofs', [])
                      for proof in version for obligation in proof['obligations']}
    for query in kernel_queries:
        solver = z3.Solver()
        solver.set(timeout=5000)
        solver.add(z3.parse_smt2_string(query))
        assert solver.check() == z3.unsat
    summary = {'passed': True, 'python': platform.python_version(), 'unit_tests': result.testsRun,
               'benchmark_cases': len(data['cases']), 'ablation_runs': len(data['ablations']),
               'exhaustive_generated_pairs': 80, 'exhaustive_inputs_per_generated_pair': 81,
               'optimization_modes_per_generated_pair': 2,
               'loop_oracle_configurations': 24, 'loop_oracle_inputs_per_configuration': 11,
               'progression_oracle_configurations': 8, 'progression_oracle_inputs_per_configuration': 11,
               'rechecked_loop_obligations': checked_obligations, 'rechecked_kernel_obligations': len(kernel_queries),
               'standalone_counterexample_test': 'passed', 'unbounded_loop_cli': 'passed',
               'real_data': real_data['summary'], 'domain_data': domain_data['summary'], 'budget_data': budget_data['summary'],
               'pyexz3_data': pyexz3_data['summary'], 'completion_data': completion_data['summary'], 'review_data': review_data['summary'],
               'elapsed_seconds': round(time.perf_counter() - started, 3)}
    (output / 'verification.json').write_text(json.dumps(summary, indent=2) + '\n')
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
