import unittest
import tempfile
import shutil
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock
import subprocess

from coverage_ledger import Ledger, SummaryTable, search, fill_quiet_days, main


class TestCoverageLedger(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.ledger_path = os.path.join(self.tmp, "ledger.json")
        self.summary_path = os.path.join(self.tmp, "summary.json")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_known_unknown_forgotten(self):
        ledger = Ledger(self.ledger_path)
        ledger.record("a", 1)
        ledger.record("b", 2)
        ledger.mark_unknown("c")
        self.assertEqual(ledger.get("a").state, "known")
        self.assertEqual(ledger.get("c").state, "unknown")
        self.assertFalse(ledger.get("c").never_recorded)
        self.assertTrue(ledger.get("z").never_recorded)

        ledger.compact(["a", "c"])
        self.assertEqual(ledger.get("a").state, "known")
        self.assertEqual(ledger.get("b").state, "forgotten")
        self.assertEqual(ledger.get("c").state, "unknown")
        self.assertFalse(ledger.get("c").never_recorded)
        self.assertTrue(ledger.get("z").never_recorded)

        ledger.record("b", 42)
        self.assertEqual(ledger.get("b").state, "known")
        self.assertEqual(ledger.get("b").value, 42)

    def test_persistence(self):
        ledger = Ledger(self.ledger_path)
        ledger.record("x", {"nested": True})
        ledger.mark_unknown("y")
        ledger.compact(["x"])

        ledger2 = Ledger(self.ledger_path)
        self.assertEqual(ledger2.get("x").state, "known")
        self.assertEqual(ledger2.get("y").state, "unknown")
        self.assertFalse(ledger2.get("y").never_recorded)
        self.assertEqual(ledger2.get("z").state, "unknown")
        self.assertTrue(ledger2.get("z").never_recorded)
        self.assertEqual(ledger2.get("x").value, {"nested": True})

    def test_load_corrupt_raises(self):
        with open(self.ledger_path, "w") as f:
            f.write("not json")
        with self.assertRaises(ValueError):
            Ledger(self.ledger_path)

    def test_checkpoint_table(self):
        ledger = Ledger(self.ledger_path)
        ledger.record("k1", "v1")
        table = SummaryTable(self.ledger_path)
        table.checkpoint(5)
        res = table.get()
        self.assertEqual(res["turn"], 5)
        self.assertIn("k1", res["facts"])

        ledger.record("k2", 99)
        res2 = table.get()
        self.assertEqual(res2["turn"], 5)
        self.assertNotIn("k2", res2.get("facts", {}))

        table.checkpoint(10)
        res3 = table.get()
        self.assertEqual(res3["turn"], 10)
        self.assertIn("k2", res3["facts"])

    def test_checkpoint_diff(self):
        ledger = Ledger(self.ledger_path)
        ledger.record("a", 1)
        table = SummaryTable(self.ledger_path)
        table.checkpoint(1)
        ledger.mark_unknown("b")
        table.checkpoint(2)
        d = table.diff(1, 2)
        self.assertIn("from_turn", d)
        self.assertIn("to_turn", d)

    def test_search_hits(self):
        root = os.path.join(self.tmp, "src")
        os.makedirs(root)
        with open(os.path.join(root, "hello.py"), "w") as f:
            f.write("def hello():\n    print('world')\n")
        res = search(root, "world")
        self.assertEqual(res["verdict"], "hits")
        self.assertEqual(len(res["hits"]), 1)
        self.assertEqual(res["hits"][0]["file"], "hello.py")

    def test_search_zero_full(self):
        root = os.path.join(self.tmp, "empty")
        os.makedirs(root)
        with open(os.path.join(root, "note.txt"), "w") as f:
            f.write("nothing here\n")
        res = search(root, "missingpattern")
        self.assertEqual(res["verdict"], "zero_hits_full_coverage")
        self.assertEqual(res["coverage"]["files_indexed"], 1)
        self.assertEqual(res["coverage"]["files_skipped"], 0)

    def test_search_zero_incomplete(self):
        root = os.path.join(self.tmp, "mixed")
        os.makedirs(root)
        with open(os.path.join(root, "code.py"), "w") as f:
            f.write("print(42)")
        with open(os.path.join(root, "data.bin"), "wb") as f:
            f.write(b"\0binary")
        res = search(root, "xyz", index_extensions=[".py"])
        self.assertEqual(res["verdict"], "zero_hits_incomplete_coverage")
        self.assertGreater(res["coverage"]["files_skipped"], 0)

    def test_search_regex(self):
        root = os.path.join(self.tmp, "re")
        os.makedirs(root)
        with open(os.path.join(root, "log.txt"), "w") as f:
            f.write("error: 404\nwarning: low\n")
        res = search(root, r"\berror\b", index_extensions=[".txt"], use_regex=True)
        self.assertEqual(res["verdict"], "hits")
        self.assertEqual(len(res["hits"]), 1)

    def test_search_snapshot_stable(self):
        root = os.path.join(self.tmp, "snap")
        os.makedirs(root)
        p = Path(root) / "f.py"
        p.write_text("hello")
        res1 = search(root, "hello")
        snap1 = res1["coverage"]["snapshot_id"]
        res2 = search(root, "hello")
        self.assertEqual(res2["coverage"]["snapshot_id"], snap1)

    def test_fill_quiet_days(self):
        events = [
            {"date": "2023-01-01", "kind": "incident"},
            {"date": "2023-01-01", "kind": "incident"},
            {"date": "2023-01-01", "kind": "ok"},
            {"date": "2023-01-04", "kind": "incident"},
        ]
        res = fill_quiet_days(events, "2023-01-01", "2023-01-05")
        self.assertEqual(res["stats"]["total_days"], 5)
        self.assertEqual(res["stats"]["incident_days"], 2)
        self.assertEqual(res["stats"]["incident_rows"], 3)
        self.assertEqual(res["stats"]["total_rows"], 7)
        self.assertEqual(res["stats"]["ratio_rows"], 0.4286)
        kinds = [e["kind"] for e in res["events"] if e.get("synthetic")]
        self.assertEqual(len(kinds), 3)

    def test_incident_ratio_rows(self):
        events = [
            {"date": "2023-01-01", "kind": "incident"},
            {"date": "2023-01-01", "kind": "incident"},
            {"date": "2023-01-01", "kind": "incident"},
        ]
        res = fill_quiet_days(events, "2023-01-01", "2023-01-03")
        self.assertEqual(res["stats"]["incident_rows"], 3)
        self.assertEqual(res["stats"]["total_rows"], 5)
        self.assertEqual(res["stats"]["ratio_rows"], 0.6)

    def test_cli_fact(self):
        script = os.path.abspath("coverage_ledger.py")
        env = os.environ.copy()
        env["PYTHONPATH"] = os.path.dirname(script)
        ledger_file = os.path.join(self.tmp, "cli_ledger.json")

        out = subprocess.run(
            [sys.executable, script, "fact", "set", "testkey", "42", "--ledger", ledger_file, "--json"],
            cwd=self.tmp,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(out.returncode, 0)

        out = subprocess.run(
            [sys.executable, script, "fact", "get", "testkey", "--ledger", ledger_file, "--json"],
            cwd=self.tmp,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(out.returncode, 0)
        data = json.loads(out.stdout)
        self.assertEqual(data["state"], "known")
        self.assertEqual(data["value"], 42)

    def test_cli_search(self):
        script = os.path.abspath("coverage_ledger.py")
        env = os.environ.copy()
        env["PYTHONPATH"] = os.path.dirname(script)
        root = os.path.join(self.tmp, "cliroot")
        os.makedirs(root)
        with open(os.path.join(root, "f.txt"), "w") as f:
            f.write("MATCHME\n")
        out = subprocess.run(
            [
                sys.executable,
                script,
                "search",
                root,
                "MATCHME",
                "--ext",
                ".txt",
                "--json",
            ],
            cwd=self.tmp,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(out.returncode, 0, msg=out.stderr)
        data = json.loads(out.stdout)
        self.assertEqual(data["verdict"], "hits")
        self.assertGreaterEqual(len(data.get("hits", [])), 1)

    def test_cli_log(self):
        script = os.path.abspath("coverage_ledger.py")
        env = os.environ.copy()
        env["PYTHONPATH"] = os.path.dirname(script)
        events_file = os.path.join(self.tmp, "events.json")
        with open(events_file, "w") as f:
            json.dump(
                [{"date": "2023-01-01", "kind": "incident"}], f
            )
        out = subprocess.run(
            [
                sys.executable,
                script,
                "log",
                "fill",
                events_file,
                "--start",
                "2023-01-01",
                "--end",
                "2023-01-03",
                "--json",
            ],
            cwd=self.tmp,
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(out.returncode, 0)
        data = json.loads(out.stdout)
        self.assertIn("stats", data)
        self.assertEqual(data["stats"]["total_days"], 3)

    def test_main_no_args(self):
        with self.assertRaises(SystemExit):
            main([])


if __name__ == "__main__":
    unittest.main()
