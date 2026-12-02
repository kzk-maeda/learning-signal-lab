from concurrent.futures import ThreadPoolExecutor, TimeoutError
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from uuid import uuid4

import duckdb

from learning_signal_lab.history import append_run, finish_run, recent_runs


def make_record(**changes):
    return {
        "run_id": str(uuid4()),
        "started_at": "2026-12-02T13:00:00+00:00",
        "command": "evaluate",
        "case_id": "baseline",
        "route": "simple",
        "backend": "bedrock",
        "requested_model": "global.amazon.ergo-1.0",
        "reported_model": "bedrock/amazon.ergo-1.0:0",
        "model_source": "x-litellm-model-name",
        "status": "ok",
        "passed": True,
        "latency_ms": 18.25,
        "retries": 0,
        "cost_usd": 0.000047,
        **changes,
    }


class HistoryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "state" / "history.duckdb"

    def test_reads_missing_history_without_creating_files(self):
        self.assertEqual(recent_runs(self.path), [])
        self.assertFalse(self.path.parent.exists())
        with self.assertRaisesRegex(ValueError, "no matching running"):
            finish_run(self.path, make_record())
        self.assertFalse(self.path.parent.exists())

    def test_roundtrip_stores_only_allowed_metadata(self):
        record = make_record()
        unpersisted = uuid4().hex
        append_run(self.path, record | {
            "csv_path": unpersisted, "prompt": unpersisted,
            "evidence": [unpersisted], "error": unpersisted,
        })

        self.assertEqual(recent_runs(self.path), [record])
        self.assertNotIn(unpersisted.encode(), self.path.read_bytes())

    def test_sort_uses_start_time_instead_of_insertion_order(self):
        newer = make_record(started_at="2026-12-02T13:31:01.001000Z")
        older = make_record(started_at="2026-12-02T13:30:59.999999+00:00")
        append_run(self.path, newer)
        append_run(self.path, older)
        newer["started_at"] = "2026-12-02T13:31:01.001000+00:00"

        self.assertEqual(recent_runs(self.path), [newer, older])
        self.assertEqual(recent_runs(self.path, limit=1), [newer])
        self.assertEqual(recent_runs(self.path, limit=0), [])

    def test_pending_can_be_completed_exactly_once(self):
        pending = make_record(
            status="running", case_id=None, passed=None, backend=None, requested_model=None,
            reported_model=None, model_source=None, latency_ms=None, retries=None, cost_usd=None,
        )
        done = pending | {"status": "error", "backend": "switchyard", "latency_ms": 20.5}
        append_run(self.path, pending)
        self.assertEqual(recent_runs(self.path), [pending])

        with self.assertRaisesRegex(ValueError, "no matching running"):
            finish_run(self.path, done | {"route": "stub"})
        self.assertEqual(recent_runs(self.path), [pending])

        finish_run(self.path, done)
        with self.assertRaisesRegex(ValueError, "no matching running"):
            finish_run(self.path, done | {"status": "ok"})
        self.assertEqual(recent_runs(self.path), [done])

    def test_duplicate_insert_preserves_the_original_row(self):
        record = make_record()
        append_run(self.path, record)
        with self.assertRaisesRegex(ValueError, "already contains"):
            append_run(self.path, record | {"cost_usd": 0.0})
        self.assertEqual(recent_runs(self.path), [record])

    def test_rejects_invalid_values_before_creating_history(self):
        for changes in (
            {"run_id": "bad"}, {"started_at": "2026-12-02T13:00"},
            {"started_at": "2026-12-02T13:00+09:00"}, {"status": "unknown"},
            {"latency_ms": None}, {"latency_ms": float("nan")},
            {"cost_usd": float("inf")}, {"retries": True},
            {"reported_model": "/private/records.csv"}, {"case_id": "a long optional note"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                append_run(self.path, make_record(**changes))
        for limit in (-1, False, 2.5):
            with self.subTest(limit=limit), self.assertRaises(ValueError):
                recent_runs(self.path, limit=limit)
        self.assertFalse(self.path.parent.exists())

    def test_rejects_remote_and_conflicting_paths_without_mutation(self):
        for path in (Path("s3://example/history.duckdb"), Path("md:analytics"), Path(":memory:")):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, "local database file"):
                append_run(path, make_record())

        self.path.parent.mkdir()
        csv_path = self.path.with_suffix(".csv")
        payload = b"column\n123\n"
        csv_path.write_bytes(payload)
        with self.assertRaisesRegex(ValueError, "local DuckDB database"):
            append_run(csv_path, make_record())
        self.assertEqual(csv_path.read_bytes(), payload)

        with duckdb.connect(str(self.path)) as connection:
            connection.execute("CREATE TABLE unmanaged (i INTEGER)")
        with self.assertRaisesRegex(ValueError, "incompatible run history"):
            append_run(self.path, make_record())
        with duckdb.connect(str(self.path), read_only=True) as connection:
            self.assertEqual(connection.execute("SHOW TABLES").fetchall(), [("unmanaged",)])

    def test_read_retries_a_transient_lock_held_by_another_process(self):
        record = make_record()
        append_run(self.path, record)
        holder = (
            "import duckdb, sys\n"
            "with duckdb.connect(sys.argv[1]):\n"
            "    print('locked', flush=True)\n"
            "    sys.stdin.readline()\n"
        )
        with subprocess.Popen(
            [sys.executable, "-c", holder, str(self.path)], stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, text=True,
        ) as process:
            self.assertEqual(process.stdout.readline().strip(), "locked")
            with ThreadPoolExecutor(max_workers=1) as workers:
                results = workers.submit(recent_runs, self.path)
                with self.assertRaises(TimeoutError):
                    results.result(timeout=0.12)
                process.stdin.write("release\n")
                process.stdin.flush()
                self.assertEqual(results.result(timeout=2), [record])


if __name__ == "__main__":
    unittest.main()
