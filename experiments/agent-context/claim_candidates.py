#!/usr/bin/env python3
"""Generate a conservative review queue. Never delete text from these labels."""
import argparse
import csv
import re
import subprocess
import sys

from inventory import inventory


FENCE = re.compile(r'^\s*(`{3,}|~{3,})\s*(\w*)')
COMMAND_LANGUAGES = {'bash', 'sh', 'shell', 'console', 'zsh'}
NORMATIVE = re.compile(
    r'\b(must|shall|never|require[sd]?|only|reject[sd]?|always|interdit|doit|doivent)\b',
    re.IGNORECASE,
)
CHECKABLE = re.compile(
    r'\b(test|schema|route|endpoint|status|query|column|table|flag|function|permission'
    r'|limit|timeout|migration|type|header|command|fixture|retry|format)s?\b',
    re.IGNORECASE,
)
CODE_REF = re.compile(r'[`(](?:\.?\.?/)?[\w/.-]+\.(?:py|tsx?|sh|sql|ya?ml)(?:[`):#])')


def blocks(lines):
    start = None
    content = []
    fence = None
    for number, line in enumerate(lines, 1):
        marker = FENCE.match(line)
        if fence:
            content.append(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                yield start, number, content
                start, content, fence = None, [], None
        elif marker or not line.strip() or line.lstrip().startswith(('# ', '## ', '### ', '#### ')):
            if content:
                yield start, number - 1, content
                start, content = None, []
            if marker:
                start, content, fence = number, [line], marker[1]
        else:
            if start is None:
                start = number
            content.append(line)
    if content:
        yield start, len(lines), content


def classify(content):
    first_line = content[0]
    marker = FENCE.match(first_line)
    if marker and marker[2].lower() in COMMAND_LANGUAGES:
        return 'restates code or types', 'command example; check for unique operational context'
    paragraph = '\n'.join(content)
    if NORMATIVE.search(paragraph) and CHECKABLE.search(paragraph):
        return 'mechanically enforceable', 'normative statement with a testable software surface'
    if CODE_REF.search(paragraph) and not NORMATIVE.search(paragraph):
        return 'restates code or types', 'cites an implementation; compare the source before pruning'
    return 'judgment or context', 'review rationale, historical evidence or an unrecognized invariant'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision')
    args = parser.parse_args()
    output = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    output.writerow(('path', 'start_line', 'end_line', 'candidate_class', 'review_prompt'))
    for path, _, _ in inventory(args.revision):
        source = subprocess.check_output(['git', 'show', f'{args.revision}:{path}'])
        for start, end, content in blocks(source.decode(errors='replace').splitlines()):
            output.writerow((path, start, end, *classify(content)))


if __name__ == '__main__':
    main()
