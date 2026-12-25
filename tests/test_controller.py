import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from coding_agent.controller import main
from coding_agent.workspace import ToolError, Workspace


CHECK = {"tool": "test", "command": ["python", "-m", "unittest", "discover", "-s", "tests", "-v"]}
FINISH = {"tool": "finish", "summary": "Public checks passed"}


class ControllerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = self.root / "sample repo"
        self.repo.mkdir()
        self.task = self.root / "task.md"
        self.task.write_text("Implement the new return value", encoding="utf-8")
        self.out = self.root / "evidence"
        self.source = self.repo / "thing.py"
        self.source.write_bytes(b"def value():\r\n    return 1\r\n")
        self.suite = self.repo / "tests"
        self.suite.mkdir()
        self.edit = {"tool": "edit", "operation": "replace", "path": "thing.py",
                     "old": "    return 1\n", "new": "    return 2\n"}

    def make_test(self):
        (self.suite / "test_thing.py").write_text(
            "from thing import value\nimport unittest\n"
            "class Feature(unittest.TestCase):\n"
            "    def test_value(self):\n        self.assertEqual(value(), 2)\n", encoding="utf-8")

    def invoke(self, *extra):
        return main(["--repo-path", str(self.repo), "--output-dir", str(self.out),
                     "--task-file", str(self.task), *extra])

    def replay(self, actions, *options):
        recording = self.root / "recording.json"
        recording.write_text(json.dumps({"actions": actions}), encoding="utf-8")
        with patch.dict(os.environ, {"AGENT_MODEL_MODE": "replay", "AGENT_REPLAY_FILE": str(recording)}):
            return self.invoke(*options)

    def events(self):
        return [json.loads(line) for line in (self.out / "agent.log").read_text(encoding="utf-8").splitlines()]

    def test_success_changes_real_file_and_preserves_crlf(self):
        self.make_test()
        self.assertEqual(self.replay([CHECK, self.edit, CHECK, FINISH]), 0)
        self.assertIn(b"return 2\r\n", self.source.read_bytes())
        final = self.events()[-1]
        self.assertEqual(final["changed_files"], ["thing.py"])
        self.assertEqual(final["status"], "local_verified")
        self.assertIsNone(final["prompt_tokens"])

    def test_budget_restores_best_checked_revision(self):
        self.make_test()
        bad = dict(self.edit, old="return 2", new="return 9")
        self.assertEqual(self.replay([self.edit, CHECK, bad, CHECK], "--max-steps", "4"), 3)
        self.assertIn(b"return 2", self.source.read_bytes())
        self.assertTrue(any(a["event"] == "restore" for a in self.events()))

    def test_zero_test_collection_and_failed_finish(self):
        self.assertNotEqual(self.replay([self.edit, CHECK, FINISH], "--max-steps", "3"), 0)
        tool_events = [r for r in self.events() if r["event"] == "tool_result"]
        self.assertEqual(tool_events[1]["result"]["test_count"], 0)
        self.assertFalse(tool_events[-1]["ok"])

    def test_failing_suite_cannot_be_replaced_by_unrelated_smoke(self):
        self.make_test()
        (self.repo / "smoke.py").write_text("print('unrelated smoke')\n", encoding="utf-8")
        smoke = {"tool": "test", "command": ["python", "smoke.py"]}
        other_edit = dict(self.edit, old="return 1", new="return 9")
        self.assertNotEqual(self.replay([CHECK, other_edit, smoke, FINISH], "--max-steps", "4"), 0)
        results = [e for e in self.events() if e["event"] == "tool_result"]
        self.assertEqual(results[0]["result"]["test_count"], 1)
        self.assertTrue(results[-2]["ok"])
        self.assertFalse(results[-1]["ok"])

    def test_missing_task_is_reported(self):
        self.task = self.root / "missing.md"
        self.assertEqual(self.invoke(), 2)
        self.assertEqual(self.events()[-1]["status"], "input_error")

    def test_wall_clock_limits_model_initialization(self):
        def stalled_client():
            time.sleep(1.5)
        start = time.monotonic()
        with patch("coding_agent.controller.build_client", stalled_client):
            self.assertEqual(self.invoke("--timeout-seconds", "0.1"), 3)
        self.assertLess(time.monotonic() - start, 1)

    def test_token_budget_is_enforced_before_edit(self):
        class LargeResponse:
            model_id, mode = "test", "infini"
            def next_action(inner, messages):
                return self.edit, {"prompt_tokens": 10, "completion_tokens": 3, "total_tokens": 13}
        with patch("coding_agent.controller.build_client", return_value=LargeResponse()):
            self.assertEqual(self.invoke("--max-tokens", "9"), 3)
        self.assertIn(b"return 1", self.source.read_bytes())
        self.assertEqual(self.events()[-1]["prompt_tokens"], 10)

    def test_restricted_paths_ambiguous_edits_and_command_surface(self):
        ws = Workspace(self.repo, self.root)
        for path in ("../outside", ".env", ".git/config", "C:/private", ".env.local"):
            with self.subTest(path=path), self.assertRaises(ToolError):
                ws.resolve(path)
        self.source.write_text("duplicate\nduplicate\n", encoding="utf-8")
        with self.assertRaises(ToolError):
            ws.edit(dict(self.edit, old="duplicate", new="other"))
        for cmd in (["python", "-c", "print(1)"], ["sh", "-c", "true"],
                    ["python", "-m", "os"], ["python", "-m", "unittest", "discover", "-s", "../outside"],
                    ["python", "-m", "unittest", "discover", "-s../outside"]):
            with self.subTest(cmd=cmd), self.assertRaises(ToolError):
                ws.command({"command": cmd})

    def test_all_skipped_suite_remains_unverified(self):
        (self.suite / "test_skipped.py").write_text(
            "import unittest\nclass Skip(unittest.TestCase):\n"
            "    @unittest.skip('no dependency')\n    def test_skipped(self): pass\n", encoding="utf-8")
        result = Workspace(self.repo, self.root).test(CHECK, 5)
        self.assertEqual(result["test_count"], 1)
        self.assertEqual(result["skipped_count"], 1)
        self.assertFalse(result["passed"])

    def test_local_subprocess_environment_has_no_control_credentials(self):
        (self.repo / "envcheck.py").write_text(
            "import os\nassert 'AGENT_REPLAY_FILE' not in os.environ\n"
            "assert 'TEST_PRIVATE_VARIABLE' not in os.environ\n", encoding="utf-8")
        with patch.dict(os.environ, {"AGENT_REPLAY_FILE": "dummy", "TEST_PRIVATE_VARIABLE": "unused"}):
            result = Workspace(self.repo, self.root).test({"command": ["python", "envcheck.py"]}, 5)
        self.assertTrue(result["passed"])

    def test_restore_keeps_preexisting_work_and_handles_created_file(self):
        self.source.write_text("pre-existing change\n", encoding="utf-8")
        ws = Workspace(self.repo, self.root)
        ws.edit(dict(self.edit, old="pre-existing change", new="agent change"))
        ws.edit({"tool": "edit", "path": "created.py", "operation": "create", "content": "x = 1\n"})
        ws.restore({})
        self.assertEqual(self.source.read_text(encoding="utf-8"), "pre-existing change\n")
        self.assertFalse((self.repo / "created.py").exists())


if __name__ == "__main__":
    unittest.main()
