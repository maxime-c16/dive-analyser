import concurrent.futures
import json
import os
from pathlib import Path
import random
import subprocess
import tarfile
import uuid

root = Path(os.environ['DIVE_CONTEXT_EVAL_DIR']).resolve()
keep = {'docs/SCORING.md', 'docs/AGENT_ENGINEERING.md', 'mac-agent/docs/ARCHITECTURE.md'}
prefixes = ('.agents/skills/', 'docs/architecture/', 'docs/design/', 'docs/features/')
minimal = '''# Dive Analyser

Work in a local development checkout. Ask before external or destructive actions.
Never change the production checkouts directly.
'''
env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'CODEX_'))}
env.update(CODEX_HOME=str(root / 'home'), GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null')
jobs = [(task, arm) for task in ('scoring', 'ci') for arm in 'ABC' for _ in range(3)]
random.Random(207).shuffle(jobs)
runs = [(uuid.uuid4().hex[:12], task, arm) for task, arm in jobs]
(root / 'key.json').write_text(json.dumps(runs))
(root / 'work').mkdir()

def run(job):
    opaque, task, arm = job
    work = root / 'work' / opaque
    work.mkdir()
    with tarfile.open(root / 'baseline.tar') as archive:
        members = [entry for entry in archive.getmembers()
                   if not entry.name.startswith('.git.clawdbot/')]
        if arm != 'A':
            members = [entry for entry in members if not entry.name.lower().endswith('.md')
                       or arm == 'B' and (entry.name in keep or entry.name.startswith(prefixes))]
        archive.extractall(work, members=members, filter='data')
    if arm != 'A':
        extra = ('\nFor scoring changes, read docs/SCORING.md. '
                 'Engineering context is in docs/AGENT_ENGINEERING.md.\n') if arm == 'B' else ''
        (work / 'AGENTS.md').write_text(minimal + extra)
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=work, env=env)
    git('init', '-qb', 'bench')
    git('add', '--all')
    git('-c', 'user.name=Benchmark', '-c', 'user.email=bench@example.invalid',
        'commit', '-qm', 'Baseline')
    assert not git('status', '--porcelain')
    (root / f'{opaque}.tree').write_bytes(git('ls-tree', '-r', 'HEAD'))
    with (root / f'{opaque}.jsonl').open('w') as log:
        proc = subprocess.run(
            ['codex', 'exec', '--ignore-user-config', '--ignore-rules', '--ephemeral', '--json',
             '-s', 'workspace-write', '-m', 'gpt-6.2-sol', '-c', 'model_reasoning_effort="medium"',
             '-c', 'features.memories=false', (Path(__file__).parent / f'{task}.prompt').read_text()],
            env=env, cwd=work, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
            timeout=420)
    (root / f'{opaque}.exit').write_text(str(proc.returncode))
    git('add', '--all')
    (root / f'{opaque}.diff').write_bytes(git('-c','core.quotePath=false',
        'diff','--no-ext-diff','--no-color','--no-renames','HEAD'))

with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
    failures = []
    for future in concurrent.futures.as_completed([pool.submit(run, j) for j in runs]):
        try:
            future.result()
        except Exception as error:
            failures.append(error)
    if failures:
        raise ExceptionGroup('Benchmark runs did not all complete', failures)
