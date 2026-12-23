#!/usr/bin/env python3
"""Split a test suite into parts that take about the same time.

    ci/shard.py backend 2/5            # files of part 2, one per line
    ci/shard.py --learn <directory>    # refresh ci/timings.json from CI logs

The longest file goes first, each to the part with the least work so far. Every
runner computes the same split from the same checkout, so the parts are disjoint
and together hold every file. ci/timings.json only balances them: a file missing
from it counts as an average one, and is never left out.
"""
import argparse
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
TIMINGS = Path(__file__).with_name('timings.json')
# Where each suite lives, and the patterns its own runner collects.
SUITES = {
    'backend': ('backend', ('tests/**/test_*.py', 'tests/**/*_test.py')),
    'frontend': ('frontend', ('src/**/*.test.ts', 'src/**/*.test.tsx', 'tests/**/*.test.ts', 'tests/**/*.test.tsx')),
}


def files(suite, root=ROOT):
    directory, patterns = SUITES[suite]
    base = root / directory
    return sorted({path.relative_to(base).as_posix() for pattern in patterns for path in base.glob(pattern)})


def split(names, count, timings):
    known = [timings[name] for name in names if name in timings]
    average = sum(known) / len(known) if known else 1.0
    parts, loads = [[] for _ in range(count)], [0.0] * count
    for name in sorted(names, key=lambda name: (-timings.get(name, average), name)):
        part = loads.index(min(loads))
        parts[part].append(name)
        loads[part] += timings.get(name, average)
    return parts


def learn(directory):
    """Read the JUnit reports kept as CI artifacts (ci-<suite>-*-logs)."""
    learned = {suite: {} for suite in SUITES}
    for report in sorted(Path(directory).rglob('*-junit.xml')):
        suite = report.name.split('-')[0]
        if suite not in SUITES:
            continue
        known = set(files(suite))
        for case in ET.parse(report).getroot().iter('testcase'):
            name = case.get('classname', '')
            if suite == 'backend':
                name = '/'.join(name.split('.')[:2]) + '.py'
            if name in known:
                learned[suite][name] = learned[suite].get(name, 0.0) + float(case.get('time') or 0)
    return learned


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('suite', nargs='?', choices=sorted(SUITES))
    parser.add_argument('part', nargs='?', help='<number>/<count>')
    parser.add_argument('--learn', metavar='DIRECTORY')
    args = parser.parse_args()
    timings = json.loads(TIMINGS.read_text()) if TIMINGS.exists() else {}
    if args.learn:
        for suite, found in learn(args.learn).items():
            if found:
                timings[suite] = {name: round(seconds, 1) for name, seconds in sorted(found.items())}
        TIMINGS.write_text(json.dumps(timings, indent=1, sort_keys=True) + '\n')
        return 0
    if not args.suite or not args.part:
        parser.error('a suite and a part are required')
    number, count = (int(value) for value in args.part.split('/'))
    if not 1 <= number <= count:
        parser.error(f'no part {args.part}')
    chosen = split(files(args.suite), count, timings.get(args.suite, {}))[number - 1]
    if not chosen:
        parser.error(f'{args.suite} has fewer files than parts')
    print('\n'.join(chosen))
    return 0


if __name__ == '__main__':
    sys.exit(main())
