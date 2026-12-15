"""The Python guard keeps rejecting each bug class ruff.toml selects."""
import os
from pathlib import Path
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[2]
RUFF = os.environ.get('DIVE_CI_RUFF')

PLANTED = {
    'F821': ('backend/app/probe.py', 'def f():\n    return missing_name\n'),
    'F401': ('backend/app/probe.py', 'import os\n'),
    'F841': ('mac-agent/src/probe.py', 'def f():\n    unused = 1\n'),
    'B006': ('backend/app/probe.py', 'def f(items=[]):\n    return items\n'),
    'B017': ('backend/tests/test_probe.py',
             'import pytest\n\n\ndef test_x():\n    with pytest.raises(Exception):\n        int("x")\n'),
    'B023': ('backend/app/probe.py',
             'def f():\n    calls = []\n    for i in range(3):\n        calls.append(lambda: i)\n    return calls\n'),
    'RUF100': ('backend/app/probe.py', 'import os  # noqa: BLE001\n\nprint(os)\n'),
}


def ruff(path, source):
    return subprocess.run(
        [RUFF, 'check', '--no-cache', '--ignore-noqa', '--output-format', 'concise', '--stdin-filename', path, '-'],
        input=source, capture_output=True, text=True, cwd=ROOT,
    )


@unittest.skipUnless(RUFF, 'run through ci/gate.sh fast, which provides the pinned ruff')
class PythonLintTests(unittest.TestCase):
    def test_each_selected_rule_rejects_its_planted_violation(self):
        for rule, (path, source) in PLANTED.items():
            with self.subTest(rule=rule):
                result = ruff(path, source)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(rule, result.stdout)

    def test_noqa_cannot_hide_a_violation(self):
        result = ruff('backend/app/probe.py', 'import os  # noqa: F401\n')
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn('F401', result.stdout)

    def test_fixture_imports_are_allowed_only_in_tests(self):
        source = 'from tests.test_shared import workspace\n\n\ndef test_x(workspace):\n    assert workspace\n'
        self.assertEqual(ruff('backend/tests/test_probe.py', source).returncode, 0)
        self.assertEqual(ruff('backend/app/probe.py', 'import os\n').returncode, 1)
