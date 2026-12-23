#!/usr/bin/env python3
"""Select checks from changed paths; unknown inputs fail closed to all tiers."""
import argparse
import os
import subprocess

ALL = ('fast', 'frontend', 'playback', 'backend', 'agent', 'postgres', 'images')


def select(paths):
    tiers = {'fast'}
    for path in paths:
        if (path.startswith('backend/release-notes/') and path.endswith('.json')) or path.startswith(('docs/', 'design/', 'memory/', 'tools/')) or path.endswith('.md'):
            continue
        if path.startswith(('ci/', '.github/workflows/')):
            tiers.update(ALL)
        elif path.startswith('frontend/'):
            tiers.update(('frontend', 'playback'))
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
    return [tier for tier in ALL if tier in tiers]


# What a hosted runner has to install for each job. `bundle` is the half of the
# frontend tier that has its own runner (ci/gate.sh).
TOOLS = {'fast': 'python', 'frontend': 'node', 'bundle': 'node', 'playback': 'node', 'backend': 'python',
         'agent': 'python', 'postgres': 'python', 'images': 'docker'}


def changed(base, head):
    paths = subprocess.check_output([
        'git', 'diff', '--no-renames', '--name-only', '-z', base, head, '--',
    ], stderr=subprocess.DEVNULL).decode().split('\0')
    return [path for path in paths if path]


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
        return select(changed('HEAD^1', 'HEAD'))
    except (subprocess.CalledProcessError, UnicodeError):
        return list(ALL)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base')
    parser.add_argument('--head')
    parser.add_argument('--job', nargs='+', choices=sorted(TOOLS), metavar='TIER',
                        help='on a hosted runner: output which of these tiers to run, and the tools they need')
    parser.add_argument('paths', nargs='*')
    args = parser.parse_args()
    if bool(args.base) != bool(args.head):
        parser.error('--base and --head must be supplied together')
    if args.job:
        tiers = hosted()
        needed = [tier for tier in args.job if {'bundle': 'frontend'}.get(tier, tier) in tiers]
        with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
            out.write(f'run={" ".join(needed)}\n')
            out.write(f'tools={" ".join(sorted({TOOLS[tier] for tier in needed}))}\n')
        print(f'this job runs: {" ".join(needed) or "nothing"} (the pull request needs: {" ".join(tiers)})')
        return
    if args.base:
        try:
            tiers = select(changed(args.base, args.head))
        except (subprocess.CalledProcessError, UnicodeError):
            tiers = list(ALL)
    else:
        tiers = select(args.paths)
    print(' '.join(tiers))


if __name__ == '__main__':
    main()
