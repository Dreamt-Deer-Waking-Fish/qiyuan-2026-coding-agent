"""Calibrate the independent JSONL judge against deliberate controls."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from evaluation.judge import jsonl_checks, judge, replay, run


FIXTURE = Path(__file__).resolve().parents[1] / "examples" / "jsonl"


class JudgeTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.temp = Path(self.scratch.name)

    def evaluate(self, candidate):
        results = self.temp / "evaluation"
        report = judge(FIXTURE / "base", candidate, results)
        self.assertEqual(report, json.loads((results / "judge.json").read_text(encoding="utf-8")))
        self.assertEqual(report["patch_sha256"], hashlib.sha256((results / "changes.patch").read_bytes()).hexdigest())
        return report

    def test_empty_patch_fails_new_feature_but_preserves_legacy(self):
        report = self.evaluate(FIXTURE / "base")
        self.assertFalse(report["feature_pass"])
        self.assertTrue(report["regression_pass"])
        self.assertFalse(report["joint_pass"])
        self.assertEqual(report["changes"], [])

    def test_reference_passes_both_and_patch_carries_added_file(self):
        report = self.evaluate(FIXTURE / "reference")
        self.assertTrue(report["joint_pass"])
        paths = {change["path"]: change for change in report["changes"]}
        self.assertIsNone(paths["record_formats/jsonl.py"]["before"])
        self.assertIn("record_formats/__init__.py", paths)

    def test_formatter_without_cli_registration_is_rejected(self):
        candidate = self.temp / "candidate"
        shutil.copytree(FIXTURE / "base", candidate)
        shutil.copy2(FIXTURE / "reference" / "record_formats/jsonl.py", candidate / "record_formats")
        report = self.evaluate(candidate)
        self.assertFalse(report["feature_pass"])
        self.assertTrue(report["regression_pass"])
        failure = next(case for case in report["f2p"] if case["case"] == "unicode_nested_order")
        self.assertIn("invalid choice", failure["stderr"])

    def test_regression_fails_even_when_candidate_replaces_legacy_tests(self):
        candidate = self.temp / "candidate"
        shutil.copytree(FIXTURE / "reference", candidate)
        cli = candidate / "record_export.py"
        source = cli.read_text(encoding="utf-8")
        self.assertIn('default="csv"', source)
        cli.write_text(source.replace('default="csv"', 'default="json"'), encoding="utf-8")
        (candidate / "tests/test_cli.py").write_text("# No tests here.\n", encoding="utf-8")
        report = self.evaluate(candidate)
        self.assertTrue(report["feature_pass"])
        self.assertFalse(report["joint_pass"])
        failures = {case["case"] for case in report["p2p"] if not case["passed"]}
        self.assertIn("default_csv", failures)
        self.assertIn("protected_original_suite", failures)

    def test_exact_patch_roundtrip_for_binary_deletion_crlf_and_mode(self):
        base, candidate, store, out = (self.temp / name for name in ("old", "new", "work", "out"))
        for path in (base, candidate, store, out):
            path.mkdir()
        (base / "gone").write_bytes(b"old\n")
        (base / "notes.txt").write_bytes(b"before\r\n")
        (candidate / "notes.txt").write_bytes(b"after\r\n")
        (candidate / "新增.bin").write_bytes(bytes(range(256)))
        if os.name != "nt":
            (candidate / "notes.txt").chmod(0o755)
        fresh, changes, _ = replay(base, candidate, store, out)
        self.assertFalse((fresh / "gone").exists())
        self.assertEqual((fresh / "notes.txt").read_bytes(), b"after\r\n")
        self.assertEqual((fresh / "新增.bin").read_bytes(), bytes(range(256)))
        if os.name != "nt":
            changed = next(item for item in changes if item["path"] == "notes.txt")
            self.assertEqual(changed["after"]["mode"], "100755")

    def test_jsonl_allows_escaped_unicode(self):
        candidate = self.temp / "candidate"
        shutil.copytree(FIXTURE / "reference", candidate)
        renderer = candidate / "record_formats/jsonl.py"
        renderer.write_text(renderer.read_text(encoding="utf-8").replace("ensure_ascii=False", "ensure_ascii=True"),
                            encoding="utf-8")
        self.assertTrue(all(case["passed"] for case in jsonl_checks(candidate, 5)))

    def test_nonempty_output_and_nonfinite_timeouts_are_rejected(self):
        base = FIXTURE / "base"
        output = self.temp / "previous-results"
        output.mkdir()
        marker = output / "judge.json"
        marker.write_text("previous", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "empty output"):
            judge(base, base, output)
        self.assertEqual(marker.read_text(encoding="utf-8"), "previous")
        for invalid in (0, -1, float("inf"), float("nan")):
            with self.subTest(timeout=invalid), self.assertRaisesRegex(ValueError, "finite positive"):
                judge(base, base, self.temp / "unused", timeout=invalid)

    def test_candidate_command_does_not_receive_parent_environment(self):
        with patch.dict(os.environ, {"JUDGE_SYNTHETIC_SENTINEL": "test"}):
            args = ["-I", "-c", "import os;print('JUDGE_SYNTHETIC_SENTINEL' in os.environ)"]
            code, stdout, _ = run(self.temp, args, b"", 5)
        self.assertEqual(code, 0)
        self.assertEqual(stdout.strip(), b"False")


if __name__ == "__main__":
    unittest.main()
