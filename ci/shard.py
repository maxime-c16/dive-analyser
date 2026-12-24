#!/usr/bin/env python3
"""Split a test suite into parts that take about the same time.

    ci/shard.py backend 2/5                     # what part 2 runs, one per line
    ci/shard.py frontend 1/4 --check report.xml # fail unless all of part 1 ran
    ci/shard.py --learn <directory>             # refresh ci/timings.json from CI logs

The longest item goes first, each to the part with the least work so far. Every
runner computes the same split from the same checkout, so the parts are disjoint
and together hold every item. ci/timings.json only balances them: an item
missing from it counts as an average one, and is never left out.

Items are test files, or single tests for the player specs. PostgreSQL's come on
stdin (the list in ci/postgres.sh).
"""
import argparse
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
TIMINGS = Path(__file__).with_name('timings.json')
# Where each suite lives, and the patterns its own runner collects.
SUITES = {
    'backend': ('backend', ('tests/**/test_*.py', 'tests/**/*_test.py')),
    'frontend': ('frontend', ('src/**/*.test.ts', 'src/**/*.test.tsx', 'tests/**/*.test.ts', 'tests/**/*.test.tsx')),
}


def given(lines):
    return sorted({line.strip() for line in lines} - {''})


def files(suite, root=ROOT):
    directory, patterns = SUITES[suite]
    base = root / directory
    return sorted({path.relative_to(base).as_posix() for pattern in patterns for path in base.glob(pattern)})


def specs(root=ROOT):
    """The player specs, as --test-list takes them.

    Read from the sources: a hosted Mac needs seconds to have Playwright list
    them. The page job compares the two (--listed).
    """
    config = (root / 'frontend/playwright.playback.config.ts').read_text()
    projects = re.findall(r"name: '([^']+)'", config)
    names = re.findall(r"'([^']+\.spec\.ts)'", config)
    return sorted(f'[{project}] › {name} › {title}' for project in projects for name in names
                  for title in re.findall(r"^test\('([^']+)'", (root / 'frontend/e2e/tests' / name).read_text(), re.M))


def listed(lines):
    """The tests of `playwright test --list`, in the same form."""
    lines = [line.strip() for line in lines]
    tests = [line for line in lines if line.startswith('[')]
    if f'Total: {len(tests)} test' not in '\n'.join(lines):
        raise SystemExit('incomplete playwright test list')
    # Line numbers would forget a test's time at every edit above it.
    return sorted(re.sub(r'(\.spec\.tsx?):\d+:\d+ ', r'\1 ', test) for test in tests)


STDIN = {'postgres': given}


def project(name):
    """Playwright restarts its worker and browser between projects."""
    return name.split(']')[0] if name.startswith('[') else ''


def costs(names, timings):
    """Expected seconds per item. One unknown to the timings costs an average."""
    known = [timings[name] for name in names if name in timings]
    average = sum(known) / len(known) if known else 1.0
    files = [name.split('::')[0] for name in names]
    # A few single tests of a file share the time learned for it.
    return {name: timings.get(name, timings[file] / files.count(file) if file in timings else average)
            for name, file in zip(names, files)}


def split(names, count, timings, switch=5.0):
    cost = costs(names, timings)
    parts, loads, projects = [[] for _ in range(count)], [0.0] * count, [set() for _ in range(count)]
    for name in sorted(names, key=lambda name: (-cost[name], name)):
        after = [load + (switch if used - {project(name)} else 0) for load, used in zip(loads, projects)]
        part = after.index(min(after))
        parts[part].append(name)
        projects[part].add(project(name))
        loads[part] = after[part] + cost[name]
    return parts


def seconds(report):
    """What a JUnit report ran, by item."""
    ran = {}
    for suite in ET.parse(report).getroot().iter('testsuite'):
        for case in suite.iter('testcase'):
            name = case.get('classname', '')
            if name.startswith('tests.'):  # pytest: a module path, then any class
                name = '/'.join(name.split('.')[:2]) + '.py'
            elif '.spec.ts' in name:  # Playwright: the suite's hostname is the project
                name = f"[{suite.get('hostname')}] › {name} › {case.get('name')}"
            ran[name] = ran.get(name, 0.0) + float(case.get('time') or 0)
    return ran


def slowest(report, over=2.0):
    """pytest's slow tests, which ci/pytest_fork.py starts first."""
    return {f"{'/'.join(case.get('classname').split('.')[:2])}.py::{case.get('name')}": float(case.get('time'))
            for case in ET.parse(report).getroot().iter('testcase')
            if case.get('classname', '').startswith('tests.') and float(case.get('time') or 0) > over}


def learn(directory):
    """Read the JUnit reports kept as CI artifacts."""
    learned = {}
    for report in sorted(Path(directory).rglob('*-junit.xml')):
        suite = report.name.split('-')[0]
        if suite in (*SUITES, *STDIN, 'playback'):
            # vitest reports a file's tests, not the time to import it.
            extra = 1.2 if suite == 'frontend' else 0
            learned.setdefault(suite, {}).update({name: spent + extra for name, spent in seconds(report).items()})
        if suite in ('backend', 'postgres'):
            learned.setdefault('slowest', {}).update(slowest(report))
    return learned


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('suite', nargs='?', choices=sorted([*SUITES, *STDIN, 'playback']))
    parser.add_argument('part', nargs='?', help='<number>/<count>')
    parser.add_argument('--check', metavar='JUNIT')
    parser.add_argument('--listed', action='store_true', help='compare the player specs with a Playwright list on stdin')
    parser.add_argument('--learn', metavar='DIRECTORY')
    args = parser.parse_args()
    timings = json.loads(TIMINGS.read_text()) if TIMINGS.exists() else {}
    if args.learn:
        for suite, found in learn(args.learn).items():
            timings[suite] = {name: round(spent, 1) for name, spent in sorted(found.items())}
        TIMINGS.write_text(json.dumps(timings, indent=1, sort_keys=True, ensure_ascii=False) + '\n')
        return 0
    if args.listed:
        differ = sorted(set(specs()) ^ set(listed(sys.stdin)))
        if differ:
            print('ci/shard.py reads the player specs wrong:\n  ' + '\n  '.join(differ))
        return bool(differ)
    if not args.suite or not args.part:
        parser.error('a suite and a part are required')
    number, count = (int(value) for value in args.part.split('/'))
    if not 1 <= number <= count:
        parser.error(f'no part {args.part}')
    if args.suite in STDIN:
        names = STDIN[args.suite](sys.stdin)
    else:
        names = specs() if args.suite == 'playback' else files(args.suite)
    chosen = split(names, count, timings.get(args.suite, {}))[number - 1]
    if not chosen:
        parser.error(f'{args.suite} has fewer items than parts')
    if args.check:
        missing = sorted(set(chosen) - set(seconds(args.check)))
        print(f'{args.suite} {args.part}: {len(chosen) - len(missing)}/{len(chosen)} ran')
        if missing:
            print('not run:\n  ' + '\n  '.join(missing))
        return bool(missing)
    print('\n'.join(chosen))
    return 0


if __name__ == '__main__':
    sys.exit(main())
