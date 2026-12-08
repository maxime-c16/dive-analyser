#!/usr/bin/env python3
"""Build a source-indexed disposition ledger for a pinned Markdown corpus."""
import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import sys
from urllib.parse import unquote

from claim_candidates import FENCE
from inventory import inventory


HEADING = re.compile(r'^\s{0,3}#{1,6}\s+(.+)$')
LIST = re.compile(r'^\s*(?:[-*+]\s+|\d+[.)]\s+|>\s?)')
TABLE_SEPARATOR = re.compile(r'^[ |:-]+$')
LINK = re.compile(r'\[[^\]\n]+\]\(([^)\s]+)\)')
INLINE = re.compile(r'`([^`\n]+)`')
PATH = re.compile(r'^(?:[\w.+ -]+/)*[\w.@ +-]+\.(?:py|tsx?|jsx?|mjs|sh|sql|ya?ml|json|jsonl|md|txt|png|jpe?g|toml)$', re.I)
COMMIT = re.compile(r'^(?=[0-9a-f]*[a-f])(?=[0-9a-f]*[0-9])[0-9a-f]{7,40}$')
IDENTIFIER = re.compile(r'^[A-Za-z_]\w{4,}$')
PY_SYMBOL = re.compile(r'^\s*(?:(?:async\s+)?(?:def|class)\s+|(?=[A-Z_]{5,}\s*(?::|=)))([A-Za-z_]\w+)\b')
TS_SYMBOL = re.compile(r'^\s*export\s+(?:(?:default|declare|async)\s+)*(?:const|type|interface|class|function)\s+(\w+)')
SQL_SYMBOL = re.compile(r'^\s*CREATE\s+(?:UNIQUE\s+)?(?:TABLE|INDEX|TYPE)\s+(?:IF NOT EXISTS\s+)?(\w+)', re.I)
SENTENCE = re.compile(r'(?:[.!?][”"’\')\]]*\s+(?=[A-ZÀ-Ü0-9#])|;\s+)')
DATE = re.compile(r'\b20\d\d[-/]\d\d[-/]\d\d\b')
MEASUREMENT = re.compile(
    r'\b(?:\d+(?:[.,]\d+)?\s*(?:%|ms|MB|GB|MiB|GiB|seconds?|tests?\s+pass(?:ed)?|rows?)'
    r'|(?:passed|échecs?|failed|success)\s*[:=]\s*\d+)\b', re.I,
)
OBSERVATION = re.compile(
    r'\b(?:live|production|prod|measured|observed|verified|deployed|shipped|'
    r'mesuré|observé|vérifié|déployé|commit|capture|screenshots?|preuve|evidence)\b', re.I,
)
POLICY = re.compile(r'\b(?:must|shall|never|always|requires?|forbid\w*|ensure|'
                    r'interdit|doit|doivent|obligatoire|jamais|garantir)\b', re.I)
PROPOSAL = re.compile(r'\b(?:option|proposal|propose|recommend\w*|rationale|trade[ -]off|'
                      r'future|defer\w*|recommendation|recommand\w*|hors périmètre|choix)\b', re.I)
CONTRACT = re.compile(r'\b(?:API|code|function|query|schema|route|endpoint|status|'
                      r'flag|test|type|migration|cookie|retry|guard|delet\w*|verif\w*|'
                      r'secret|threshold|rollback|reconcil\w*|retention|state|[45]\d\d)\b', re.I)
SOURCE_EXTENSIONS = {'.py', '.ts', '.tsx', '.js', '.mjs', '.sh', '.sql', '.yaml', '.yml', '.toml'}
TEST_PATH = re.compile(r'(^|/)tests?/|(?:^|/)test_|\.test\.')
RECORD_PREFIXES = ('docs/science/', 'experiments/', 'mac-agent/docs/reference/')


@dataclass(frozen=True)
class Claim:
    start: int
    end: int
    ordinal: int
    section: str
    form: str
    text: str
    literal: str = ''


def git(*args, data=None):
    return subprocess.check_output(['git', *args], input=data)


def corpus(revision):
    for path, size, kind in inventory(revision):
        if kind in {'architecture/spec', 'record', 'documentation'}:
            if kind == 'documentation' and (path.startswith(RECORD_PREFIXES) or path == 'docs/PROJECT_STATE.md'):
                kind = 'research/history'
            yield path, size, kind


def sentences(text):
    """Split prose sentences while keeping code, URLs and initials intact."""
    masked = list(text)
    for match in re.finditer(r'`[^`]+`|https?://\S+|\b(?:[A-Z]|e\.g|i\.e|etc|cf|vs|Fig|Dr)\.', text):
        masked[match.start():match.end()] = 'x' * len(match.group())
    start = 0
    for match in SENTENCE.finditer(''.join(masked)):
        yield text[start:match.end()].strip()
        start = match.end()
    if text[start:].strip():
        yield text[start:].strip()


def claims(text):
    section = ''
    fence = None
    start = 0
    pending = []
    form = 'prose'

    def emit():
        joined = ' '.join(line.strip() for line in pending).strip()
        units = sentences(joined) if form in {'prose', 'list', 'quote'} else (joined,)
        for ordinal, unit in enumerate(units, 1):
            if unit:
                literal = '\n'.join(pending[1:-1]) if form == 'example' else ''
                yield Claim(start, start + len(pending) - 1, ordinal, section, form, unit, literal)

    for number, line in enumerate(text.splitlines(), 1):
        trimmed = line.strip()
        marker = FENCE.match(line)
        title = HEADING.match(line)
        if fence:
            pending.append(line)
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                yield from emit()
                pending, fence = [], None
            continue
        new_item = LIST.match(line) and not (form == 'quote' and trimmed.startswith('>') and trimmed != '>')
        if not trimmed or marker or title or trimmed.startswith('|') or new_item or TABLE_SEPARATOR.fullmatch(trimmed):
            yield from emit()
            pending = []
        if marker:
            start, pending, form, fence = number, [line], 'example', marker[1]
        elif title:
            section = title[1].rstrip('#').strip()
            yield Claim(number, number, 1, section, 'heading', section)
        elif trimmed.startswith('|') and not TABLE_SEPARATOR.fullmatch(trimmed):
            yield Claim(number, number, 1, section, 'table', trimmed)
        elif trimmed and not TABLE_SEPARATOR.fullmatch(trimmed):
            if not pending:
                start = number
                form = 'quote' if trimmed.startswith('>') else 'list' if LIST.match(line) else 'prose'
            pending.append(line.lstrip()[1:].lstrip() if form == 'quote' else line)
    yield from emit()


class Sources:
    def __init__(self, revision):
        self.revision = revision
        self.paths = set(git('ls-tree', '-r', '-z', '--name-only', revision).decode().split('\0')) - {''}
        self.by_name = defaultdict(list)
        for path in sorted(self.paths):
            self.by_name[PurePosixPath(path).name].append(path)
        self.symbols = defaultdict(list)
        self.contents = {}

    def text(self, path):
        if path not in self.contents:
            self.contents[path] = git('show', f'{self.revision}:{path}').decode(errors='replace')
        return self.contents[path]

    def index_symbols(self, requested):
        definitions = {'.py': PY_SYMBOL, '.ts': TS_SYMBOL, '.tsx': TS_SYMBOL, '.sql': SQL_SYMBOL}
        for path in sorted(self.paths):
            matcher = definitions.get(PurePosixPath(path).suffix)
            if not matcher:
                continue
            for number, line in enumerate(self.text(path).splitlines(), 1):
                match = matcher.match(line)
                if match and match[1] in requested:
                    self.symbols[match[1]].append(f'{path}:{number}')

    def path(self, ref, doc, nearby=()):
        relative = posixpath.normpath(posixpath.join(posixpath.dirname(doc), ref))
        normalized = posixpath.normpath(ref)
        candidates = (relative, normalized) if ref.startswith(('./', '../')) else (normalized, relative)
        for name in (*candidates, *(posixpath.normpath(posixpath.join(posixpath.dirname(p), ref)) for p in nearby)):
            if name in self.paths:
                return name
        if '/' not in normalized and len(self.by_name.get(normalized, ())) == 1:
            return self.by_name[normalized][0]
        if '/' in normalized:
            suffix_matches = [p for p in self.by_name.get(PurePosixPath(normalized).name, ()) if p.endswith('/' + normalized)]
            if len(suffix_matches) == 1:
                return suffix_matches[0]
        return ''

    def evidence(self, claim, doc, commits):
        found, missing, anchors = set(), set(), set()
        inline = INLINE.findall(claim.text)
        if claim.form == 'example':
            inline = []
        refs = LINK.findall(claim.text) + [part for part in inline if PATH.fullmatch(re.split(r'::|:\d+', part)[0])]
        for item in refs:
            if item.startswith(('https:', 'http:', 'mailto:', '#')):
                continue
            base = unquote(re.split(r'::|:\d+|[?#]', item.strip('<>'))[0])
            if not base:
                continue
            if resolved := self.path(base, doc, sorted(found)):
                found.add(resolved)
            else:
                missing.add(base)
        for item in inline:
            if COMMIT.fullmatch(item) and item in commits:
                anchors.add(f'git:{item}')
            symbol = re.split(r'[.(]', item.rsplit('::', 1)[-1], maxsplit=1)[0]
            if matches := self.symbols.get(symbol):
                local_matches = [entry for entry in matches if entry.rsplit(':', 1)[0] in found]
                if len(local_matches or matches) == 1:
                    anchors.add((local_matches or matches)[0])
        return sorted(found), sorted(missing), sorted(anchors)

    def exact_example(self, claim, nearby):
        language = FENCE.match(claim.text)
        if not language or language[2] not in {'python', 'py', 'typescript', 'ts', 'javascript', 'js', 'sql', 'yaml', 'yml', 'json', 'bash', 'sh'}:
            return ''
        snippet = claim.literal.strip()
        if len(snippet) < 70 or len(snippet.splitlines()) < 2:
            return ''
        for path in nearby:
            source = self.text(path)
            if (start := source.find(snippet)) >= 0:
                first = source.count('\n', 0, start) + 1
                last = first + snippet.count('\n')
                return f'{path}:{first}-{last}'
        return ''


def known_commits(claims_by_file):
    candidates = sorted({
        token for claims_for_file in claims_by_file.values() for claim in claims_for_file
        for token in INLINE.findall(claim.text) if COMMIT.fullmatch(token)
    })
    if not candidates:
        return set()
    proof = git('cat-file', '--batch-check=%(objecttype)',
                data=''.join(f'{candidate}^{{commit}}\n' for candidate in candidates).encode()).decode().splitlines()
    return {candidate for candidate, status in zip(candidates, proof, strict=True) if status == 'commit'}


def classify(claim, kind, paths, missing, anchors):
    text = claim.text
    if claim.form == 'heading':
        return 'judgment or context', 'retain', 'section scope or heading'
    if claim.form == 'example':
        return 'judgment or context', 'retain', 'example or artifact; no output replayed'
    if DATE.search(text) or (MEASUREMENT.search(text) and OBSERVATION.search(text)):
        return 'judgment or context', 'retain as historical evidence', 'recorded observation; reference availability checked separately'
    if PROPOSAL.search(text) and not (POLICY.search(text) and CONTRACT.search(text)):
        return 'judgment or context', 'retain', 'proposal, decision, or tradeoff'
    if POLICY.search(text) and CONTRACT.search(text):
        return 'mechanically enforceable', 'retain pending coverage proof', 'testable contract; a source reference is insufficient to delete it'
    if anchors and any(TEST_PATH.search(anchor) for anchor in anchors if not anchor.startswith('git:')):
        return 'mechanically enforceable', 'retain pending equivalence proof', 'named executable assertion exists; behavior comparison requires review'
    if kind in {'record', 'research/history'} and OBSERVATION.search(text):
        return 'judgment or context', 'retain as historical evidence', 'recorded observation; reference availability checked separately'
    if any(PurePosixPath(path).suffix in SOURCE_EXTENSIONS for path in paths):
        return 'judgment or context', 'retain pending equivalence proof', 'implementation reference exists; no literal equivalence established'
    if missing:
        return 'judgment or context', 'retain; evidence missing', 'named local reference absent from the source snapshot'
    return 'judgment or context', 'retain', 'context, policy, or observation without proof of a deletable duplicate'


def adjudications(path, by_file, sources):
    overrides = {}
    if not path:
        return overrides
    rows = json.loads(path.read_text())
    for row in rows:
        claims_for_file = by_file[row['document']]
        targets = [claim for claim in claims_for_file if row['anchor'] in claim.text]
        if len(targets) != 1:
            raise ValueError(f"{row['document']}: expected a unique claim for {row['anchor']!r}, found {len(targets)}")
        refs = []
        for proof in row['evidence']:
            if proof['path'] not in sources.paths:
                raise ValueError(f"Untracked evidence path: {proof['path']}")
            lines = sources.text(proof['path']).splitlines()
            low, high = proof['lines']
            if not 1 <= low <= high <= len(lines) or proof['needle'] not in '\n'.join(lines[low - 1:high]):
                raise ValueError(f"Evidence changed: {proof}")
            refs.append(f"{proof['path']}:{low}-{high}")
        target = targets[0]
        key = row['document'], target.start, target.end, target.ordinal
        if key in overrides:
            raise ValueError(f'Duplicate reviewed claim: {key}')
        overrides[key] = row['classification'], row['disposition'], row['reason'], refs
    return overrides


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('revision')
    parser.add_argument('--evidence-revision', help='defaults to the document revision')
    parser.add_argument('--adjudications', type=Path)
    parser.add_argument('--file-summary', type=Path)
    args = parser.parse_args()
    records = list(corpus(args.revision))
    documents = Sources(args.revision)
    by_file = {path: list(claims(documents.text(path))) for path, _, _ in records}
    sources = Sources(args.evidence_revision or args.revision)
    reviewed = adjudications(args.adjudications, by_file, sources)
    identifiers = {
        candidate
        for entries in by_file.values()
        for claim in entries
        for token in INLINE.findall(claim.text)
        if IDENTIFIER.fullmatch(candidate := re.split(r'[.(]', token.rsplit('::', 1)[-1], maxsplit=1)[0])
    }
    sources.index_symbols(identifiers)
    commits = known_commits(by_file)
    output = csv.writer(sys.stdout, delimiter='\t', lineterminator='\n')
    output.writerow(('path', 'start', 'end', 'claim', 'form', 'section', 'classification', 'disposition',
                     'verification', 'evidence', 'missing_refs', 'reason'))
    totals = Counter()
    file_stats = []
    for path, size, kind in records:
        counts = Counter()
        claims_with_evidence = [
            (claim, *sources.evidence(claim, path, commits)) for claim in by_file[path]
        ]
        nearby_code = sorted({
            ref for _, refs, _, _ in claims_with_evidence for ref in refs
            if PurePosixPath(ref).suffix in SOURCE_EXTENSIONS | {'.json'}
        })
        for claim, refs, missing, anchors in claims_with_evidence:
            key = path, claim.start, claim.end, claim.ordinal
            if key in reviewed:
                category, disposition, reason, evidence = reviewed[key]
                verification = 'source adjudicated'
            elif claim.form == 'example' and (proof := sources.exact_example(claim, nearby_code)):
                category, disposition = 'restates code or types', 'candidate to remove duplicate example'
                reason, evidence = 'verbatim executable excerpt matched a source referenced by this file', [proof]
                verification = 'exact source match'
            else:
                category, disposition, reason = classify(claim, kind, refs, missing, anchors)
                evidence = anchors + refs
                verification = 'reference resolved' if evidence else 'no local corroboration'
            output.writerow((path, claim.start, claim.end, claim.ordinal, claim.form, claim.section, category,
                             disposition, verification, ' | '.join(evidence), ' | '.join(missing), reason))
            totals[verification] += 1
            counts[verification] += 1
            counts[category] += 1
            counts['missing'] += bool(missing)
        file_stats.append((path, size, kind, len(by_file[path]), counts['source adjudicated'],
                           counts['exact source match'], counts['reference resolved'], counts['no local corroboration'], counts['missing'],
                           counts['restates code or types'], counts['mechanically enforceable'],
                           counts['judgment or context']))
    if args.file_summary:
        with args.file_summary.open('w', newline='') as stream:
            summary = csv.writer(stream, delimiter='\t', lineterminator='\n')
            summary.writerow(('path', 'bytes', 'kind', 'audit_rows', 'source_adjudicated', 'exact_source_match',
                              'reference_resolved', 'no_local_corroboration', 'missing_refs',
                              'restates_code_or_types', 'mechanically_enforceable', 'judgment_or_context'))
            summary.writerows(file_stats)
    print(json.dumps({'files':len(records), 'rows':sum(totals.values()), 'verification':totals}), file=sys.stderr)


if __name__ == '__main__':
    main()
