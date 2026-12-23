#!/usr/bin/env python3
"""Run the pipeline's own tests (ci/tests), several files at a time.

Most of them wait on git, bash and docker stand-ins. Each file runs in its own
process with DIVE_CI_WORKERS processes at once: half the CPUs by default, so
one at a time on the small deploy host.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys
import time

TESTS = Path(__file__).resolve().parent / 'tests'


def run(path):
    started = time.monotonic()
    result = subprocess.run([sys.executable, '-m', 'unittest', 'discover', '-s', str(TESTS), '-p', path.name, '-q'],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors='replace')
    # Before Python 3.12 a file without tests exits 0: never count it as a pass.
    ok = result.returncode == 0 and '\nRan 0 tests' not in result.stdout
    return path.name, ok, time.monotonic() - started, result.stdout


def main():
    paths = sorted(TESTS.glob('test_*.py'))
    if not paths:
        sys.exit(f'no test file in {TESTS}')
    workers = int(os.environ.get('DIVE_CI_WORKERS') or max(1, (os.cpu_count() or 1) // 2))
    failed = []
    with ThreadPoolExecutor(workers) as pool:
        for name, ok, seconds, output in pool.map(run, paths):
            print(f"{'ok  ' if ok else 'FAIL'} {seconds:5.1f}s {name}")
            if not ok:
                failed.append(name)
                print(output)
    # Last, where ci_run's excerpt of the log ends.
    print(f"{len(paths) - len(failed)}/{len(paths)} files passed" + (f"; failed: {', '.join(failed)}" if failed else ''))
    return bool(failed)


if __name__ == '__main__':
    sys.exit(main())
