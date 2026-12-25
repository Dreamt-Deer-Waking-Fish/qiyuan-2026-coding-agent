"""Exercise the Linux trial wrapper with a loopback fixture, never a GPU or InfiniLM."""

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "jsonl"


def serve_fixture(args):
    # This entry point is also launched in isolated-mode Python by the fake interpreter.
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from coding_agent.model import ReplayClient
    from test_model import MockEndpoint

    if args[:2] != ["-m", "infinilm.server.inference_server"]:
        raise ValueError("Unexpected server launch command")
    if args[args.index("--device") + 1] != "cpu":
        raise ValueError("Trial tests must use CPU")
    port = int(args[args.index("--port") + 1])
    script = ReplayClient(EXAMPLE / "replay.json")

    class TrialEndpoint(MockEndpoint):
        def do_POST(self):
            if len(self.server.requests) < 2:
                # Reuse the two-turn text probe fixture from the transport tests.
                return super().do_POST()
            if self.path != "/v1/chat/completions":
                return self.respond({}, 404)
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            try:
                action, _ = script.next_action(body["messages"])
            except RuntimeError as exc:
                return self.respond({"error": str(exc)}, 409)
            self.respond({
                "id": f"fixture-{script.step}", "model": "fixture",
                "choices": [{"finish_reason": "stop", "message": {
                    "role": "assistant", "content": json.dumps(action, ensure_ascii=False),
                }}],
                "usage": {"prompt_tokens": 11, "completion_tokens": 3, "total_tokens": 14},
            })

    with ThreadingHTTPServer(("127.0.0.1", port), TrialEndpoint) as server:
        server.requests = []
        if os.environ["TEST_TRIAL_RESULT"] == "fail_probe":
            server.mutate = lambda response: response.update(model="wrong-checkpoint")
        else:
            server.mutate = lambda response: None
        print("TEST ONLY: scripted HTTP fixture; InfiniLM was not run", flush=True)
        Path(os.environ["TEST_TRIAL_PID"]).write_text(str(os.getpid()), encoding="ascii")
        server.serve_forever()


@unittest.skipUnless(sys.platform.startswith("linux"), "Requires the Linux competition shell interface")
class TrialTests(unittest.TestCase):
    def exercise(self, scenario):
        with tempfile.TemporaryDirectory(prefix="local CPU trial ") as folder:
            work = Path(folder)
            repo = work / "target repo"
            shutil.copytree(EXAMPLE / "base", repo)
            checkpoint = work / "fixture"
            checkpoint.mkdir()
            config = checkpoint / "config.json"
            config.write_text("{}", encoding="ascii")
            manifest = work / "sha256 manifest"
            manifest.write_text(hashlib.sha256(config.read_bytes()).hexdigest() + "  config.json\n", encoding="ascii")
            launcher = work / "fixture interpreter"
            launcher.write_text('#!/bin/sh\nexec "$TEST_PYTHON" -I -B "$TEST_SERVER" serve "$@"\n', encoding="ascii")
            launcher.chmod(0o755)
            pid_path = work / "fixture.pid"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            out = work / "export"
            env = {
                **os.environ, "AGENT_PYTHON": sys.executable, "TEST_PYTHON": sys.executable,
                "TEST_SERVER": str(Path(__file__).resolve()), "INFINILM_PYTHON": str(launcher),
                "INFINILM_MODEL_PATH": str(checkpoint), "INFINILM_MODEL_ID": "fixture",
                "TEST_TRIAL_PID": str(pid_path), "TEST_TRIAL_RESULT": scenario,
                "TRIAL_MODEL_REVISION": "cpu-http-fixture", "INFINILM_DEVICE": "cpu",
                "INFINILM_SOURCE_DIR": str(work / "no-engine-checkout"),
                "INFINILM_SHA256_MANIFEST": str(manifest), "INFINILM_PORT": str(port),
                "TRIAL_WALL_SECONDS": "25", "INFINILM_TOOL_PARSER": "none",
                "INFINILM_REQUEST_TIMEOUT": "3", "INFINILM_MAX_TOKENS": "2048",
            }
            result = subprocess.run(
                ["bash", str(ROOT / "scripts" / "gpu_trial.sh"), str(repo), str(EXAMPLE / "task.md"), str(out)],
                cwd=work, env=env, text=True, capture_output=True, timeout=40,
            )
            self.assertTrue(pid_path.exists(), result.stderr)
            with self.assertRaises(ProcessLookupError, msg="Fixture service still running after wrapper exit"):
                os.kill(int(pid_path.read_text()), 0)
            with socket.socket() as sock:
                self.assertNotEqual(sock.connect_ex(("127.0.0.1", port)), 0)
            self.assertEqual(int((out / "trial.exit").read_text()), result.returncode)
            self.assertIn("InfiniLM was not run", (out / "service.log").read_text())
            archive = out / "candidate.tar.gz"
            self.assertEqual((out / "candidate.sha256").read_text().split()[0],
                             hashlib.sha256(archive.read_bytes()).hexdigest())
            archive_root = work / "unpacked"
            archive_root.mkdir()
            expected = {p.relative_to(repo).as_posix() for p in repo.rglob("*")
                        if p.is_file() and not {".git", "__pycache__"}.intersection(p.parts)}
            with tarfile.open(archive, "r:gz") as packed:
                names = {Path(entry.name).as_posix(): entry for entry in packed if entry.isfile()}
                self.assertEqual(set(names), expected)
                for name, entry in names.items():
                    content = packed.extractfile(entry).read()
                    self.assertEqual(content, (repo / name).read_bytes())
                    target = archive_root / name
                    target.parent.mkdir(exist_ok=True, parents=True)
                    target.write_bytes(content)
            if scenario == "fail_probe":
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("checkpoint", (out / "probe.stderr").read_text())
                self.assertFalse((out / "agent" / "agent.log").exists())
                self.assertNotIn("record_formats/jsonl.py", expected)
                return
            self.assertEqual(result.returncode, 0, result.stderr)
            probe = json.loads((out / "probe.json").read_text())
            self.assertEqual(probe["text_round_trip"], "passed")
            self.assertEqual(len(probe["requests"]), 2)
            lines = (out / "agent" / "agent.log").read_text(encoding="utf-8").splitlines()
            records = [json.loads(line) for line in lines]
            calls = [r for r in records if r["event"] == "model_call"]
            steps = json.loads((EXAMPLE / "replay.json").read_text(encoding="utf-8"))["actions"]
            self.assertEqual(len(calls), len(steps))
            self.assertTrue(all(r["mode"] == "infini" and r["usage"]["source"] == "server" for r in calls))
            self.assertEqual(records[-1]["status"], "local_verified")
            checks = [r["ok"] for r in records if r["event"] == "tool_result" and r["tool"] == "test"]
            self.assertEqual(checks, [False, True])
            self.assertIn("record_formats/jsonl.py", expected)
            # Verify the exported bytes using the project's independent judge.
            judged = subprocess.run(
                [sys.executable, "-B", str(ROOT / "evaluation" / "judge.py"),
                 "--base", str(EXAMPLE / "base"), "--candidate", str(archive_root),
                 "--output-dir", str(work / "judge")],
                cwd=work, text=True, capture_output=True, timeout=30,
            )
            self.assertEqual(judged.returncode, 0, judged.stderr)
            self.assertTrue(json.loads(judged.stdout)["joint_pass"])

    def test_mock_http_trial_packs_verified_candidate_and_stops_service(self):
        self.exercise("complete")

    def test_mock_http_probe_failure_stops_service_and_exports_status(self):
        self.exercise("fail_probe")


if __name__ == "__main__":
    if sys.argv[1:2] == ["serve"]:
        serve_fixture(sys.argv[2:])
    else:
        unittest.main()
