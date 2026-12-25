"""Transport and launcher tests use only a disposable loopback endpoint."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from coding_agent.model import InfiniLMClient, ModelError, build_client
from coding_agent.probe import probe


ROOT = Path(__file__).resolve().parents[1]


class MockEndpoint(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, value, status=200):
        data = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/health":
            return self.respond({"status": "healthy"})
        if self.path == "/v1/models":
            return self.respond({"data": [{"id": "fixture"}]})
        self.respond({}, 404)

    def do_POST(self):
        if self.path != "/v1/chat/completions":
            return self.respond({}, 404)
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append(request)
        message = {"role": "assistant"}
        reason = "stop"
        if request.get("tool_choice") == "required":
            reason = "tool_calls"
            message.update(content=None, tool_calls=[{
                "id": "call12345", "type": "function",
                "function": {"name": "read_probe_value", "arguments": "{}"},
            }])
        elif request.get("tool_choice") == "none":
            last = request["messages"][-1]
            if last["role"] != "tool" or last["tool_call_id"] != "call12345":
                return self.respond({}, 400)
            message["content"] = last["content"]
        elif len(request["messages"]) == 1:
            message["content"] = '{"tool":"read_probe_value"}'
        else:
            marker = json.loads(request["messages"][-1]["content"])["result"]
            message["content"] = json.dumps({"tool": "finish", "value": marker})
        response = {"id": "local-test", "model": request["model"],
                    "choices": [{"message": message, "finish_reason": reason}],
                    "usage": {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7}}
        self.server.mutate(response)
        self.respond(response)


class ModelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), MockEndpoint)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join()
        cls.server.server_close()

    def setUp(self):
        self.server.requests = []
        self.server.mutate = lambda response: None
        self.client = InfiniLMClient(self.url, "fixture", timeout=3)

    def test_text_and_native_round_trips(self):
        result = probe(self.client, native=True)
        self.assertEqual(result["text_round_trip"], "passed")
        self.assertEqual(result["native_round_trip"], "passed")
        self.assertEqual([u["total_tokens"] for u in result["requests"]], [7] * 4)
        self.assertEqual(len({u["request_id"] for u in result["requests"]}), 4)
        first, second, _, last = self.server.requests
        marker = json.loads(second["messages"][-1]["content"])["result"]
        self.assertNotIn(marker, json.dumps(first))
        self.assertNotIn("tools", first)
        self.assertFalse(first["stream"])
        self.assertEqual(last["messages"][-1]["role"], "tool")

    def test_text_challenge_detects_unconsumed_result(self):
        def mutate(response):
            if len(self.server.requests) == 2:
                response["choices"][0]["message"]["content"] = '{"tool":"finish","value":"guessed"}'
        self.server.mutate = mutate
        with self.assertRaisesRegex(ModelError, "did not consume"):
            probe(self.client)

    def test_probe_command_status(self):
        env = dict(os.environ, INFINILM_BASE_URL=self.url, INFINILM_MODEL_ID="fixture")
        command = [sys.executable, "-B", "-m", "coding_agent.probe", "--native"]
        ok = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=10)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout)["native_round_trip"], "passed")
        env["INFINILM_MODEL_ID"] = "wrong-checkpoint"
        bad = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=10)
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(json.loads(bad.stderr)["status"], "failed")

    def test_native_challenge_detects_wrong_id(self):
        def mutate(response):
            if response["choices"][0]["finish_reason"] == "tool_calls":
                response["choices"][0]["message"]["tool_calls"][0]["id"] = ""
        self.server.mutate = mutate
        with self.assertRaisesRegex(ModelError, "call ID"):
            probe(self.client, native=True)

    def test_malformed_or_truncated_actions_cannot_be_executed(self):
        invalid = [
            ("length", '{"tool":"edit"}'), ("stop", '{"tool":"edit","tool":"finish"}'),
            ("stop", 'prefix {"tool":"edit"}'), ("stop", '{"tool":"edit","x":NaN}'),
            ("stop", '["edit"]'),
        ]
        for reason, content in invalid:
            with self.subTest(reason=reason, content=content):
                def mutate(response):
                    response["choices"][0].update(finish_reason=reason, message={"role": "assistant", "content": content})
                self.server.mutate = mutate
                with self.assertRaises(ModelError) as caught:
                    self.client.next_action([{"role": "user", "content": "edit"}])
                self.assertEqual(caught.exception.usage["prompt_tokens"], 4)

    def test_identity_and_missing_usage(self):
        with self.assertRaisesRegex(ModelError, "/v1/models"):
            InfiniLMClient(self.url, "unexpected").check_identity()
        self.server.mutate = lambda response: response.pop("usage")
        _, usage = self.client.next_action([{"role": "user", "content": "text"}])
        self.assertEqual(usage["source"], "unavailable")
        self.assertIsNone(usage["total_tokens"])
        self.server.mutate = lambda response: response.update(model="changed")
        with self.assertRaisesRegex(ModelError, "checkpoint"):
            self.client.next_action([{"role": "user", "content": "text"}])

    def test_build_client_and_replay_guard(self):
        with patch.dict(os.environ, {"AGENT_MODEL_MODE": "infini", "INFINILM_BASE_URL": self.url + "/v1",
                                     "INFINILM_MODEL_ID": "fixture"}, clear=True):
            self.assertEqual(build_client().model_id, "fixture")
        replay = {"actions": [{"tool": "list"}, {"expect": "registration failed", "action": {"tool": "edit"}}]}
        with patch.object(Path, "read_text", return_value=json.dumps(replay)):
            with patch.dict(os.environ, {"AGENT_MODEL_MODE": "replay", "AGENT_REPLAY_FILE": "cpu.json"}, clear=True):
                client = build_client()
                self.assertEqual(client.next_action([])[1]["source"], "replay")
                with self.assertRaisesRegex(ModelError, "observation mismatch"):
                    client.next_action([{"role": "user", "content": "unrelated result"}])
                client = build_client()
                client.next_action([])
                self.assertEqual(client.next_action([{"content": "registration failed"}])[0], {"tool": "edit"})
                with self.assertRaisesRegex(ModelError, "ended"):
                    client.next_action([])


@unittest.skipUnless(os.name == "posix" and shutil.which("bash"), "Requires a POSIX shell")
class LauncherTests(unittest.TestCase):
    def test_launcher_preserves_paths_and_checks_weights(self):
        with tempfile.TemporaryDirectory(prefix="model test ") as tmp:
            checkpoint = Path(tmp, "weight space")
            checkpoint.mkdir()
            config = checkpoint / "config.json"
            config.write_text("{}", encoding="utf-8")
            manifest = Path(tmp, "manifest.sha256")
            manifest.write_text(hashlib.sha256(config.read_bytes()).hexdigest() + "  config.json\n", encoding="ascii")
            # Print the argument vector and terminate. No inference process starts.
            stub = Path(tmp, "fake python")
            stub.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="ascii")
            stub.chmod(0o755)
            env = dict(os.environ, INFINILM_PYTHON=str(stub), INFINILM_MODEL_PATH=str(checkpoint),
                       INFINILM_SHA256_MANIFEST=str(manifest), INFINILM_PORT="8073", INFINILM_DEVICE="cpu",
                       INFINILM_MODEL_ID=checkpoint.name)
            cmd = ["bash", str(ROOT / "start_model.sh")]
            result = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True, check=True, timeout=10)
            args = result.stdout.splitlines()
            self.assertEqual(args[args.index("--model") + 1], str(checkpoint))
            self.assertEqual(args[args.index("--port") + 1], "8073")
            self.assertEqual(args[args.index("-m") + 1], "infinilm.server.inference_server")
            config.write_text('{"changed":true}', encoding="utf-8")
            bad = subprocess.run(cmd, cwd=tmp, env=env, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(bad.returncode, 0)
            self.assertNotIn("--model", bad.stdout)


if __name__ == "__main__":
    unittest.main()
