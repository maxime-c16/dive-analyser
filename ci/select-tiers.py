#!/usr/bin/env python3
"""Select checks from changed paths; unknown inputs fail closed to all tiers."""
import argparse
import hashlib
import os
from pathlib import Path
import posixpath
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
ALL = ('fast', 'frontend', 'playback', 'backend', 'agent', 'postgres', 'images')


# The page the player specs open; it imports the real player.
PLAYER_PAGE = 'frontend/e2e/fixtures/playback-regression.tsx'
IMPORT = re.compile(r'''(?:\bfrom|\bimport)\s*\(?\s*["'](\.[^"']+)["']''')
CSS_IMPORT = re.compile(r'''@import\s+(?:url\(\s*)?["']?(\.[^"')\s]+)''')
LOCALES = 'frontend/src/i18n/locales/'
PLAYER_SPECS = ('frontend/e2e/tests/progressivePlayback.spec.ts', 'frontend/e2e/tests/playButtonStates.spec.ts')


def player_sources(root):
    """Every file the player's page is made of, following relative imports.

    None when one cannot be resolved: the caller then assumes the worst.
    """
    found, todo = set(), [PLAYER_PAGE]
    while todo:
        name = todo.pop()
        if name in found:
            continue
        found.add(name)
        if not name.endswith(('.ts', '.tsx', '.css')):
            continue
        imports = CSS_IMPORT if name.endswith('.css') else IMPORT
        for target in imports.findall((root / name).read_text()):
            base = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
            for candidate in (base, *(base + end for end in ('.ts', '.tsx', '.json', '/index.ts', '/index.tsx'))):
                if (root / candidate).is_file():
                    todo.append(candidate)
                    break
            else:
                return None
    return found


def player_needs(paths, root=ROOT, reworded=lambda path: True):
    """Whether these frontend changes can reach the player specs.

    They run on hosted Macs, which can take minutes to start. A source file
    outside the player's page, or a unit test, cannot change their result. Every
    other frontend file (build configuration, dependencies, specs, assets) can.
    Nor can strings the specs do not look for (they run in English): `reworded`
    tells whether one of those changed.
    """
    sources = player_sources(root) if (root / PLAYER_PAGE).is_file() else None
    for path in paths:
        if not path.startswith('frontend/'):
            continue
        if sources is None or not path.startswith('frontend/src/'):
            return True
        if '.test.' in path or path not in sources:
            continue
        if not path.startswith(LOCALES) or path == LOCALES + 'en.ts' and reworded(path):
            return True
    return False


def player_key(root=ROOT):
    """Fingerprint of all that decides the player specs' result: same as player_needs, and what runs them.

    A pull request whose fingerprint already passed does not run them again.
    """
    # Git's own hashes: a sparse checkout does not hold every file.
    listing = subprocess.check_output(['git', '-C', str(root), 'ls-tree', '-r', '-z', 'HEAD'], text=True).split('\0')
    page = player_sources(root)
    runs = ('ci/gate.sh', 'ci/lib.sh', 'ci/shard.py', 'ci/timings.json', '.github/workflows/ci.yml')
    relevant = [entry for entry in listing for name in [entry.partition('\t')[2]]
                if name in runs or name.startswith('frontend/')
                and (page is None or name in page or not name.startswith('frontend/src/'))]
    return hashlib.sha256('\n'.join(sorted(relevant)).encode()).hexdigest()


def select(paths, **player):
    paths = list(paths)
    tiers = {'fast'}
    for path in paths:
        if (path.startswith('backend/release-notes/') and path.endswith('.json')) or path.startswith(('docs/', 'design/', 'memory/', 'tools/')) or path.endswith('.md'):
            continue
        if path.startswith(('ci/', '.github/workflows/')):
            tiers.update(ALL)
        elif path.startswith('frontend/'):
            tiers.add('frontend')
            if path.startswith('frontend/Dockerfile') or path in ('frontend/package.json', 'frontend/package-lock.json'):
                tiers.add('images')
        elif path.startswith(('backend/', 'layer2/', 'docker/')):
            tiers.update(('backend', 'postgres'))
            if path in ('backend/requirements.txt', 'backend/Dockerfile'):
                tiers.add('images')
        elif path.startswith('mac-agent/'):
            tiers.add('agent')
        elif path == 'docker-compose.yml' or path.startswith('nginx/'):
            tiers.update(('frontend', 'backend', 'postgres', 'images'))
        elif path.startswith('ops/'):
            # Shell syntax is checked by fast; deployment behavior still needs review.
            if path.startswith('ops/tailscale/'):
                tiers.add('images')
        elif path in ('.gitignore', '.gitattributes', '.github/pull_request_template.md', 'LICENSE'):
            continue
        else:
            tiers.update(ALL)
    if player_needs(paths, **player):
        tiers.add('playback')
    return [tier for tier in ALL if tier in tiers]


# What a hosted runner has to install for each job. `bundle` is the half of the
# frontend tier that has its own runner, `page` builds what the player specs open
# (ci/gate.sh).
PART_OF = {'bundle': 'frontend', 'page': 'playback'}
TOOLS = {'fast': 'python', 'frontend': 'node', 'bundle': 'node', 'playback': 'node', 'page': 'node', 'backend': 'python',
         'agent': 'python', 'postgres': 'python', 'images': 'docker'}


def changed(base, head):
    paths = subprocess.check_output([
        'git', 'diff', '--no-renames', '--name-only', '-z', base, head, '--',
    ], stderr=subprocess.DEVNULL).decode().split('\0')
    return [path for path in paths if path]


def rewords(base, head, root=ROOT):
    """Whether a file lost or changed a line with a text the player specs look for."""
    def check(path):
        diff = subprocess.check_output(['git', 'diff', '--no-renames', '-U0', base, head, '--', path], text=True)
        gone = '\n'.join(line[1:] for line in diff.splitlines() if line.startswith('-') and not line.startswith('---'))
        wanted = {text for spec in PLAYER_SPECS for text in re.findall(r"'([^'\n]{2,})'", (root / spec).read_text())}
        return any(text in gone for text in wanted)
    return check


def hosted():
    """The tiers this workflow run needs.

    A pull request is tested on its merge with master (GitHub's merge ref), so
    what it changes is the difference with that commit's first parent. A push
    to master runs everything: it proves the commit a deploy will ship.
    """
    if os.environ.get('GITHUB_EVENT_NAME') != 'pull_request':
        return list(ALL)
    try:
        subprocess.check_output(['git', 'rev-parse', '--verify', 'HEAD^2'], stderr=subprocess.DEVNULL)
        tiers = select(changed('HEAD^1', 'HEAD'), reworded=rewords('HEAD^1', 'HEAD'))
    except (subprocess.CalledProcessError, UnicodeError, OSError):
        return list(ALL)
    if os.environ.get('PLAYER_PASSED') == 'true':  # with this player_key(), earlier in this pull request
        return [tier for tier in tiers if tier != 'playback']
    return tiers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base')
    parser.add_argument('--head')
    parser.add_argument('--job', nargs='+', choices=sorted(TOOLS), metavar='TIER',
                        help='on a hosted runner: output which of these tiers to run, and the tools they need')
    parser.add_argument('--player-key', action='store_true',
                        help='on a hosted runner: output the fingerprint of what the player specs test')
    parser.add_argument('paths', nargs='*')
    args = parser.parse_args()
    if bool(args.base) != bool(args.head):
        parser.error('--base and --head must be supplied together')
    if args.player_key:
        with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            out.write(f'key=player-passed-{player_key()}\n')
        return
    if args.job:
        tiers = hosted()
        needed = [tier for tier in args.job if PART_OF.get(tier, tier) in tiers]
        with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            out.write(f'run={" ".join(needed)}\n')
            out.write(f'tools={" ".join(sorted({TOOLS[tier] for tier in needed}))}\n')
        print(f'this job runs: {" ".join(needed) or "nothing"} (the pull request needs: {" ".join(tiers)})')
        return
    if args.base:
        try:
            tiers = select(changed(args.base, args.head), reworded=rewords(args.base, args.head))
        except (subprocess.CalledProcessError, UnicodeError, OSError):
            tiers = list(ALL)
    else:
        tiers = select(args.paths)
    print(' '.join(tiers))


if __name__ == '__main__':
    main()
