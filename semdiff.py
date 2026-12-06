"""Compare typed Python rule functions using differential symbolic execution."""
import argparse
import json

from analyzer import compare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('old')
    parser.add_argument('new')
    parser.add_argument('--function', required=True)
    parser.add_argument('--type', action='append', default=[], metavar='NAME=TYPE', help='Explicit int/bool/str/list[int]/dict[int,int] input domain')
    parser.add_argument('--files-json', help='Explicit initial ASCII file environment, e.g. {"tmp.txt":null}')
    parser.add_argument('--assume', default='True', help='Boolean input constraint using parameter names')
    parser.add_argument('--timeout', type=int, default=5000, help='Milliseconds per SMT check')
    parser.add_argument('--auto-budget', action='store_true', help='Retry with increasing bounds in isolated workers')
    parser.add_argument('--total-timeout', type=float, default=30.0, help='Total wall seconds for auto-budget mode')
    parser.add_argument('--max-attempts', type=int, default=4)
    parser.add_argument('--max-call-bound', type=int)
    parser.add_argument('--max-loop-bound', type=int)
    parser.add_argument('--max-sequence-bound', type=int)
    parser.add_argument('--max-query-timeout', type=int, help='Maximum milliseconds per query during retries')
    parser.add_argument('--call-bound', type=int, default=8)
    parser.add_argument('--sequence-bound', type=int, default=16)
    parser.add_argument('--loop-bound', type=int, default=16)
    parser.add_argument('--max-states', type=int, default=20000)
    parser.add_argument('--max-pairs', type=int, default=100000)
    parser.add_argument('--no-accelerate', action='store_true', help='Use bounded loop unfolding only')
    parser.add_argument('--no-prune', action='store_true')
    parser.add_argument('--no-merge', action='store_true')
    parser.add_argument('--no-summaries', action='store_true')
    parser.add_argument('--export-test', help='Write a standalone counterexample unittest to a new file')
    args = parser.parse_args()
    if args.timeout <= 0 or args.loop_bound < 0 or args.max_states <= 0 or args.max_pairs <= 0:
        parser.error('Timeout and budgets must be positive, loop bound must be nonnegative')
    try:
        files = json.loads(args.files_json) if args.files_json is not None else None
    except json.JSONDecodeError as error:
        parser.error('Invalid --files-json: ' + str(error))
    parameter_types = {}
    for item in args.type:
        name, separator, kind = item.partition('=')
        if not separator or not name.isidentifier() or kind not in ('int', 'bool', 'str', 'list[int]', 'dict[int,int]') or name in parameter_types:
            parser.error('--type requires unique NAME=int, NAME=bool, NAME=str, NAME=list[int] or NAME=dict[int,int] entries')
        parameter_types[name] = kind
    result = compare(args.old, args.new, args.function, args.assume, args.timeout,
                     loop_bound=args.loop_bound, max_states=args.max_states, max_pairs=args.max_pairs,
                     prune=not args.no_prune, merge=not args.no_merge, summaries=not args.no_summaries,
                     export=args.export_test, accelerate=not args.no_accelerate, parameter_types=parameter_types, call_bound=args.call_bound, sequence_bound=args.sequence_bound, adaptive=args.auto_budget, total_timeout=args.total_timeout,
                     max_attempts=args.max_attempts, max_call_bound=args.max_call_bound,
                     max_loop_bound=args.max_loop_bound, max_sequence_bound=args.max_sequence_bound,
                     max_query_timeout=args.max_query_timeout, files=files)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return {'equivalent': 0, 'different': 1}.get(result['status'], 2)


if __name__ == '__main__':
    raise SystemExit(main())
