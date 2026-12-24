"""Exercise restore reconciliation without a Docker daemon or database."""
import os
from pathlib import Path
import subprocess
import tempfile
import textwrap
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "ops/postgres-restore-test.sh"


class PostgresRestoreTest(unittest.TestCase):
    def restore(self, source, restored):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "20260910T031500Z.dump.enc").write_text("fixture archive")
            commands = {
                "openssl": """
                    #!/usr/bin/env python3
                    from pathlib import Path
                    import sys
                    args = sys.argv[1:]
                    Path(args[args.index("-out") + 1]).write_bytes(
                        Path(args[args.index("-in") + 1]).read_bytes()
                    )
                """,
                "docker": """
                    #!/usr/bin/env python3
                    import os
                    import sys
                    args = sys.argv[1:]
                    if args[0] in ("rm", "run") or "pg_isready" in args:
                        sys.exit(0)
                    if "pg_restore" in args:
                        sys.stdin.buffer.read()
                        sys.exit(0)
                    assert args[0] == "exec" and args[1] in ("source-db", "restore-db")
                    assert args[2] == "psql" and args[-1].strip().startswith("SELECT count(*)")
                    if args[-1] == "SELECT count(*) FROM media_blob_locations WHERE environment='prod' AND verified;":
                        count = os.environ["SOURCE_COUNT" if args[1] == "source-db" else "RESTORED_COUNT"]
                        if count == "error":
                            sys.exit(1)
                        print(count)
                    else:
                        print(20)
                """,
            }
            for name, body in commands.items():
                command = root / name
                command.write_text(textwrap.dedent(body).lstrip())
                command.chmod(0o755)
            return subprocess.run(
                ["bash", str(SCRIPT), str(root / "absent-config")],
                env={
                    **os.environ,
                    "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                    "BACKUP_DIR": str(root),
                    "KEY_FILE": str(root / "unused-key"),
                    "POSTGRES_CONTAINER": "source-db",
                    "RESTORE_CONTAINER": "restore-db",
                    "SOURCE_COUNT": source,
                    "RESTORED_COUNT": restored,
                },
                capture_output=True,
                text=True,
                timeout=60,  # a hang, not a slow machine
            )

    def test_equal_verified_prod_counts_pass(self):
        run = self.restore("15", "15")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("OK verified PROD media_blob_locations = 15", run.stdout)
        self.assertIn("[restore-test] PASS", run.stdout)

    def test_equal_table_totals_do_not_mask_verified_prod_count_drift(self):
        run = self.restore("15", "14")
        self.assertEqual(run.returncode, 1, run.stderr)
        self.assertIn("OK media_blob_locations = 20", run.stdout)
        self.assertIn("MISMATCH verified PROD media_blob_locations: source=15 restored=14", run.stdout)
        self.assertIn("[restore-test] FAIL", run.stdout)

    def test_verified_prod_count_must_be_available_and_numeric(self):
        for source, restored in (("error", "15"), ("15", "error"), ("", ""), ("15", "unknown")):
            with self.subTest(source=source, restored=restored):
                run = self.restore(source, restored)
                self.assertEqual(run.returncode, 1, run.stderr)
                self.assertIn("[restore-test] ERROR", run.stdout)
                self.assertIn("[restore-test] FAIL", run.stdout)
