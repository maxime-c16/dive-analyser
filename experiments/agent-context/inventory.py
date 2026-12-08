#!/usr/bin/env python3
"""Inventory committed prose, independent of the current working tree."""
import argparse
import csv
from pathlib import PurePosixPath
import subprocess
import sys


def kind(path):
    item = PurePosixPath(path)
    if path == '.github/workflows/open code-review.yml':
        return 'embedded agent instructions'
    if item.name in {'AGENTS.md', 'CLAUDE.md', 'GEMINI.md'}:
        return 'agent instructions'
    if item.name == 'SKILL.md' or any(part in ('skills', '.skills') for part in item.parts):
        return 'skill'
    if (item.suffix in ('.mdc', '.rules') or '.cursor' in item.parts
            or item.name in {'.cursorrules', 'copilot-instructions.md'}):
        return 'agent rule'
    if path in {'HEARTBEAT.md', 'IDENTITY.md', 'SOUL.md', 'TOOLS.md', 'USER.md'}:
        return 'agent workspace text'
    if item.suffix.lower() not in {'.md', '.mdx', '.rst', '.adoc'}:
        return None
    if path.startswith(('docs/audits/', 'docs/reviews/', 'docs/handoffs/')) or 'archive' in item.parts:
        return 'record'
    if path.startswith(('docs/architecture/', 'docs/design/', 'docs/features/')) or 'ARCHITECTURE' in item.stem:
        return 'architecture/spec'
    return 'documentation'


def inventory(revision):
    tree = subprocess.check_output(['git', 'ls-tree', '-rlz', revision])
    for entry in tree.split(b'\0'):
        if not entry:
            continue
        metadata, raw_path = entry.split(b'\t', 1)
        _, obj_type, _, size = metadata.split()
        path = raw_path.decode()
        category = kind(path)
        if category and obj_type == b'blob':
            yield path, int(size), category


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision')
    args = parser.parse_args()
    output = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    output.writerow(('path', 'bytes', 'kind'))
    output.writerows(inventory(args.revision))


if __name__ == '__main__':
    main()
