"""Text-action transport for a self-hosted InfiniLM endpoint and CPU replay."""

import json
import math
import os
import uuid
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import (
    HTTPRedirectHandler, ProxyHandler, Request, build_opener,
)


def usage_record(source="unavailable", request_id=None):
    return {
        "source": source, "request_id": request_id,
        "prompt_tokens": None, "completion_tokens": None, "total_tokens": None,
    }


class ModelError(RuntimeError):
    """A request or model output failed before an executable action was produced."""

    def __init__(self, message, usage=None):
        super().__init__(message)
        self.usage = usage if usage is not None else usage_record()


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key: " + key)
        result[key] = value
    return result


def _invalid_number(value):
    raise ValueError("Invalid JSON number: " + value)


def _decode(raw):
    return json.loads(raw, object_pairs_hook=_unique_keys, parse_constant=_invalid_number)


def _action(value, usage):
    if not isinstance(value, dict) or not isinstance(value.get("tool"), str) or not value["tool"].strip():
        raise ModelError("Expected one JSON action object with a tool name", usage)
    return value


class ReplayClient:
    mode = "replay"
    model_id = "replay"

    def __init__(self, path):
        try:
            plan = _decode(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ModelError("Cannot read replay: " + str(exc)) from exc
        if not isinstance(plan, dict) or not isinstance(plan.get("actions"), list) or not plan["actions"]:
            raise ModelError("Replay must contain a nonempty actions array")
        self.actions = iter(plan["actions"])
        self.step = 0

    def next_action(self, messages):
        self.step += 1
        usage = usage_record("replay", "replay-" + str(self.step))
        try:
            entry = next(self.actions)
        except StopIteration as exc:
            raise ModelError("Replay ended before the agent finished", usage) from exc
        if isinstance(entry, dict) and "action" in entry:
            expected = entry.get("expect")
            if expected is not None:
                content = messages[-1].get("content") if messages else ""
                if not isinstance(expected, str) or not expected or not isinstance(content, str) or expected not in content:
                    raise ModelError("Replay observation mismatch at step " + str(self.step), usage)
            entry = entry["action"]
        return _action(entry, usage), usage


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class InfiniLMClient:
    mode = "infini"

    def __init__(self, base_url, model_id, timeout=60, max_tokens=2048):
        self.base_url = base_url.rstrip("/")
        url = urlsplit(self.base_url)
        if (url.scheme not in {"http", "https"} or not url.hostname or url.username is not None
                or url.password is not None or url.query or url.fragment or url.path not in {"", "/v1"}):
            raise ModelError("INFINILM_BASE_URL must be an HTTP(S) service root without credentials")
        if url.path == "/v1":
            self.base_url = self.base_url[:-3]
        if not isinstance(model_id, str) or not model_id.strip():
            raise ModelError("Set INFINILM_MODEL_ID or INFINILM_MODEL_PATH to identify the expected checkpoint")
        if not math.isfinite(timeout) or timeout <= 0 or max_tokens <= 0:
            raise ModelError("Request timeout and maximum output tokens must be positive")
        self.model_id = model_id
        self.timeout = timeout
        self.max_tokens = max_tokens
        self.http = build_opener(ProxyHandler({}), _NoRedirect())

    @classmethod
    def from_environment(cls):
        path = os.environ.get("INFINILM_MODEL_PATH")
        model_id = os.environ.get("INFINILM_MODEL_ID") or (Path(path).name if path else "")
        try:
            port = int(os.environ.get("INFINILM_PORT", "8000"))
            timeout = float(os.environ.get("INFINILM_REQUEST_TIMEOUT", "60"))
            max_tokens = int(os.environ.get("INFINILM_MAX_TOKENS", "2048"))
        except ValueError as exc:
            raise ModelError("Invalid numeric InfiniLM configuration") from exc
        url = os.environ.get("INFINILM_BASE_URL") or "http://127.0.0.1:" + str(port)
        return cls(url, model_id, timeout, max_tokens)

    def _request(self, path, payload=None, request_id=None):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if request_id is not None:
            headers["X-Request-ID"] = request_id
        try:
            req = Request(self.base_url + path, data=data, headers=headers)
            with self.http.open(req, timeout=self.timeout) as response:
                limit = 4 * 1024 * 1024
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise ValueError("HTTP response exceeded 4 MiB")
            result = _decode(raw.decode("utf-8"))
            if not isinstance(result, dict):
                raise ValueError("HTTP response must be a JSON object")
            return result
        except HTTPError as exc:
            exc.close()
            raise ModelError(f"InfiniLM {path}: HTTP {exc.code}", usage_record(request_id=request_id)) from exc
        except (OSError, HTTPException, URLError, ValueError) as exc:
            raise ModelError(f"InfiniLM {path}: {exc}", usage_record(request_id=request_id)) from exc

    def check_identity(self):
        if self._request("/health").get("status") != "healthy":
            raise ModelError("InfiniLM has not reported healthy")
        rows = self._request("/v1/models").get("data")
        if not isinstance(rows, list) or self.model_id not in [r.get("id") for r in rows if isinstance(r, dict)]:
            raise ModelError("Configured checkpoint is absent from /v1/models")

    def completion(self, messages, **options):
        request_id = uuid.uuid4().hex
        payload = {"model": self.model_id, "messages": messages, "stream": False,
                   "temperature": 0.0, "max_tokens": self.max_tokens, **options}
        response = self._request("/v1/chat/completions", payload, request_id)
        usage = usage_record(request_id=request_id)
        raw = response.get("usage")
        if isinstance(raw, dict):
            for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
                if type(raw.get(field)) is int and raw[field] >= 0:
                    usage[field] = raw[field]
            if usage["prompt_tokens"] is not None and usage["completion_tokens"] is not None:
                usage["source"] = "server"
            elif any(usage[f] is not None for f in ("prompt_tokens", "completion_tokens", "total_tokens")):
                usage["source"] = "partial"
        if isinstance(response.get("id"), str):
            usage["response_id"] = response["id"]
        if response.get("model") != self.model_id:
            raise ModelError("Completion checkpoint does not match the expected model ID", usage)
        choices = response.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ModelError("Expected a single completion choice", usage)
        choice = choices[0]
        usage["finish_reason"] = choice.get("finish_reason")
        if not isinstance(choice.get("message"), dict) or choice["message"].get("role") != "assistant":
            raise ModelError("Expected an assistant message", usage)
        return choice["message"], usage

    def next_action(self, messages):
        message, usage = self.completion(messages)
        if usage["finish_reason"] != "stop" or message.get("tool_calls") or not isinstance(message.get("content"), str):
            raise ModelError("Expected a complete text action, got " + str(usage["finish_reason"]), usage)
        try:
            parsed = _decode(message["content"])
        except (TypeError, ValueError) as exc:
            raise ModelError("Invalid JSON action: " + str(exc), usage) from exc
        return _action(parsed, usage), usage


def build_client():
    mode = os.environ.get("AGENT_MODEL_MODE", "infini")
    if mode == "replay":
        path = os.environ.get("AGENT_REPLAY_FILE")
        if not path:
            raise ModelError("AGENT_REPLAY_FILE is required in replay mode")
        return ReplayClient(path)
    if mode != "infini":
        raise ModelError("AGENT_MODEL_MODE must be infini or replay")
    client = InfiniLMClient.from_environment()
    client.check_identity()
    return client
