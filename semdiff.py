"""Compare typed Python rule functions using differential symbolic execution."""
import argparse
import json

from analyzer import compare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('old')
    parser.add_argument('new')
    parser.add_argument('--function', required=True)
    parser.add_argument('--type', action='append', default=[], metavar='NAME=TYPE', help='Explicit int/bool/str/list[int] input domain')
    parser.add_argument('--assume', default='True', help='Boolean input constraint using parameter names')
    parser.add_argument('--timeout', type=int, default=5000, help='Milliseconds per SMT check')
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
    parameter_types = {}
    for item in args.type:
        name, separator, kind = item.partition('=')
        if not separator or not name.isidentifier() or kind not in ('int', 'bool', 'str', 'list[int]') or name in parameter_types:
            parser.error('--type requires unique NAME=int, NAME=bool, NAME=str or NAME=list[int] entries')
        parameter_types[name] = kind
    result = compare(args.old, args.new, args.function, args.assume, args.timeout,
                     loop_bound=args.loop_bound, max_states=args.max_states, max_pairs=args.max_pairs,
                     prune=not args.no_prune, merge=not args.no_merge, summaries=not args.no_summaries,
                     export=args.export_test, accelerate=not args.no_accelerate, parameter_types=parameter_types, call_bound=args.call_bound, sequence_bound=args.sequence_bound)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return {'equivalent': 0, 'different': 1}.get(result['status'], 2)


if __name__ == '__main__':
    raise SystemExit(main())
