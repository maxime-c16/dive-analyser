"""A split suite must run every item exactly once, whatever the timings say."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

CI = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('shard', CI / 'shard.py')
shard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(shard)

LISTED = '''Listing tests:
  [webkit-desktop] › player.spec.ts:93:1 › a stall shows a ring
  [webkit-mobile] › player.spec.ts:93:1 › a stall shows a ring
Total: 2 tests in 1 file
'''


class ShardTests(unittest.TestCase):
    def test_parts_hold_every_real_file_once(self):
        for suite in shard.SUITES:
            names = shard.files(suite)
            self.assertGreater(len(names), 50, suite)
            # Known, unknown and wrong timings alike.
            for timings in ({}, {names[0]: 90.0, names[1]: 0.0, 'gone.py': 5.0}):
                for count in (1, 4, 5):
                    parts = shard.split(names, count, timings)
                    self.assertEqual(sorted(name for part in parts for name in part), names)
                    self.assertTrue(all(parts))

    def test_split_finds_what_pytest_and_vitest_collect(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ['backend/tests/test_a.py', 'backend/tests/deep/b_test.py', 'backend/tests/conftest.py',
                         'frontend/src/x/a.test.tsx', 'frontend/tests/b.test.ts', 'frontend/e2e/tests/c.spec.ts']:
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text('')
            self.assertEqual(shard.files('backend', root), ['tests/deep/b_test.py', 'tests/test_a.py'])
            self.assertEqual(shard.files('frontend', root), ['src/x/a.test.tsx', 'tests/b.test.ts'])

    def test_long_items_are_spread(self):
        parts = shard.split(list('abcdef'), 2, {'a': 10, 'b': 10, 'c': 1, 'd': 1, 'e': 1, 'f': 1})
        self.assertEqual([len(part) for part in parts], [3, 3])
        self.assertNotIn('b', next(part for part in parts if 'a' in part))

    def test_playwright_list_keeps_projects_apart_and_must_be_complete(self):
        self.assertEqual(shard.listed(LISTED.splitlines()), [
            '[webkit-desktop] › player.spec.ts › a stall shows a ring',
            '[webkit-mobile] › player.spec.ts › a stall shows a ring'])
        with self.assertRaises(SystemExit):
            shard.listed(LISTED.splitlines()[:2])

    def test_player_specs_are_found_in_their_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            tests = Path(tmp) / 'frontend/e2e/tests'
            tests.mkdir(parents=True)
            (Path(tmp) / 'frontend/playwright.playback.config.ts').write_text(
                "testMatch: ['player.spec.ts'], projects: [{ name: 'webkit-desktop' }, { name: 'webkit-mobile' }]")
            (tests / 'player.spec.ts').write_text("test.beforeEach(() => {})\ntest('a stall shows a ring', async () => {})\n")
            self.assertEqual(shard.specs(Path(tmp)), shard.listed(LISTED.splitlines()))

    def test_reports_name_what_the_split_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / 'backend-junit.xml'
            report.write_text('''<testsuites><testsuite name="pytest" hostname="runner">
                <testcase classname="tests.test_a" name="test_x" time="1.5"/>
                <testcase classname="tests.test_a.TestClass" name="test_y" time="1"/></testsuite>
                <testsuite name="src/b.test.ts" hostname="runner">
                <testcase classname="src/b.test.ts" name="does b" time="0.5"/></testsuite>
                <testsuite name="player.spec.ts" hostname="webkit-mobile">
                <testcase classname="player.spec.ts" name="a stall shows a ring" time="9"/></testsuite></testsuites>''')
            self.assertEqual(shard.seconds(report), {
                'tests/test_a.py': 2.5, 'src/b.test.ts': 0.5,
                '[webkit-mobile] › player.spec.ts › a stall shows a ring': 9.0})
            self.assertEqual(shard.learn(tmp)['slowest'], {})
            self.assertEqual(shard.slowest(report, over=1.2), {'tests/test_a.py::test_x': 1.5})


if __name__ == '__main__':
    unittest.main()
