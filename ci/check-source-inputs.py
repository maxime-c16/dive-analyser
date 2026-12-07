#!/usr/bin/env python3
"""Reject newly tracked runtime inputs in a PR's tree."""
import argparse
from pathlib import Path, PurePosixPath
import subprocess


def is_runtime_input(path):
    item = PurePosixPath(path)
    if item.parts[0] in {'media', 'runs'} or item.suffix in {'.pt', '.pth', '.safetensors'}:
        return True
    if item.name.endswith('.example'):
        return False
    return item.name.endswith('.env') or item.name.startswith('.env.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('base')
    args = parser.parse_args()
    added = subprocess.check_output([
        'git', 'diff', '--no-renames', '--diff-filter=A', '--name-only', '-z', args.base, 'HEAD', '--',
    ], cwd=Path(__file__).resolve().parents[1])
    blocked = [path for path in added.decode(errors='surrogateescape').split('\0')
               if path and is_runtime_input(path)]
    if blocked:
        parser.exit(1, 'Keep runtime inputs outside Git:\n' + '\n'.join(map(ascii, blocked)) + '\n')


if __name__ == '__main__':
    main()
