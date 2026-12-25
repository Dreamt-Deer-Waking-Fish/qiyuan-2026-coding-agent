"""Run a bounded coding loop on one repository and record its local evidence."""

import argparse
import json
import math
import queue
import sys
import threading
import time
import uuid
from pathlib import Path

from coding_agent.model import ModelError, build_client
from coding_agent.workspace import ToolError, Workspace, read_limited, required_text, restricted_name


INSTRUCTIONS = """Implement the task in the supplied repository. Read relevant code and use existing conventions.
Find public entry points, their callers and tests. Preserve existing behavior and tests.
Use only visible repository information. Return exactly one JSON object per turn. Available actions:
{"tool":"list","path":"."}
{"tool":"search","query":"literal text","path":"."}
{"tool":"read","path":"relative/path.py","start_line":1,"end_line":100}
{"tool":"edit","operation":"replace","path":"...","old":"unique existing text","new":"replacement"}
{"tool":"edit","operation":"create","path":"...","content":"new file"}
{"tool":"edit","operation":"delete","path":"...","old":"exact complete old file"}
{"tool":"test","command":["python","-m","unittest","discover","-s","tests","-v"]}
{"tool":"finish","summary":"what changed and which local checks passed"}
test also accepts a repository-local Python script or module and arguments, never a shell command.
Test relevant behavior after edits. A zero-test collection is inconclusive. Use failures to guide repairs.
Do not alter tests to conceal regressions. Finish only after verifying actual changes."""


class Deadline(Exception):
    pass


def bounded_call(function, remaining):
    if remaining <= 0:
        raise Deadline("Wall-clock budget exhausted")
    answer = queue.Queue(maxsize=1)

    def work():
        try:
            answer.put((True, function()))
        except Exception as exc:
            answer.put((False, exc))

    threading.Thread(target=work, daemon=True).start()
    try:
        ok, value = answer.get(timeout=remaining)
    except queue.Empty:
        raise Deadline("Model service exceeded the wall-clock budget") from None
    if not ok:
        raise value
    return value


def json_text(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class Audit:
    def __init__(self, out, run_id):
        self.path = out / "agent.log"
        self.start = time.monotonic()
        self.run_id = run_id
        self.step = 0

    def write(self, event, **fields):
        record = {"run_id": self.run_id, "event": event, "step": self.step,
                  "elapsed_seconds": round(time.monotonic() - self.start, 4), **fields}
        with self.path.open("a", encoding="utf-8", newline="\n") as log:
            log.write(json_text(record) + "\n")


class Session:
    def __init__(self, workspace, audit, args):
        self.ws, self.audit, self.args = workspace, audit, args
        self.deadline = audit.start + args.timeout_seconds
        self.ws.deadline = self.deadline
        self.steps = 0
        self.counts = {"prompt_tokens": 0, "completion_tokens": 0}
        self.measured = {key: 0 for key in self.counts}
        self.missing_calls = 0
        self.budget_tokens = 0
        self.step_cost_unknown = False
        self.checks = {}
        self.required_checks = set()
        self.awaiting_valid_check = False
        self.best = None
        self.best_revision = None
        self.last_error = None
        self.repetitions = 0
        self.client = None

    def account(self, usage):
        missing = False
        for key in self.counts:
            value = usage.get(key)
            if type(value) is int and value >= 0:
                self.counts[key] += value
                self.measured[key] += 1
            else:
                missing = True
        self.missing_calls += int(missing)
        total = usage.get("total_tokens")
        if type(total) is int and total >= 0:
            self.budget_tokens += total
            self.step_cost_unknown = False
        elif not missing:
            self.budget_tokens += usage["prompt_tokens"] + usage["completion_tokens"]
            self.step_cost_unknown = False
        else:
            self.step_cost_unknown = self.client.mode != "replay"

    def action(self, action):
        tool = action.get("tool")
        if tool in ("list", "search", "read"):
            return self.ws.inspect(action)
        if tool == "edit":
            result = self.ws.edit(action)
            self.checks.clear()
            return result
        if tool == "test":
            seconds = min(self.args.test_timeout_seconds, self.deadline - time.monotonic())
            if seconds <= 0:
                raise Deadline("Wall-clock budget exhausted")
            self.awaiting_valid_check = True
            result = self.ws.test(action, seconds)
            self.awaiting_valid_check = not result["passed"]
            key = tuple(action["command"])
            if result["test_count"]:
                self.required_checks.add(key)
            if self.ws.changes():
                self.checks[key] = result["passed"]
                if self.best_revision == self.ws.revision and not result["passed"]:
                    self.best = None
                    self.best_revision = None
                if all(self.checks.values()) and self.required_checks.issubset(self.checks):
                    self.required_checks.update(self.checks)
                    self.best = self.ws.expected.copy()
                    self.best_revision = self.ws.revision
                    checkpoint = {p.relative_to(self.ws.root).as_posix(): value
                                  for p, value in self.best.items()}
                    (self.ws.artifacts / "verified-workspace.json").write_text(
                        json_text(checkpoint), encoding="utf-8")
            return result
        if tool == "finish":
            summary = required_text(action, "summary")
            if not self.ws.changes():
                raise ToolError("No repository changes to deliver")
            if (self.awaiting_valid_check or not self.checks or not all(self.checks.values()) or
                    not self.required_checks.issubset(self.checks)):
                raise ToolError("Verify the current revision; every previously accepted check must pass")
            return {"summary": summary, "verification": "local checks only"}
        raise ToolError("Unknown tool")

    def loop(self, task):
        self.client = bounded_call(build_client, self.deadline - time.monotonic())
        self.audit.write("model_ready", mode=self.client.mode, model_id=self.client.model_id)
        messages = [{"role": "system", "content": INSTRUCTIONS},
                    {"role": "user", "content": task}]
        bad_model_calls = 0
        for step in range(1, self.args.max_steps + 1):
            self.steps = self.audit.step = step
            try:
                action, usage = bounded_call(lambda: self.client.next_action(messages),
                                             self.deadline - time.monotonic())
            except (Deadline, ModelError) as exc:
                usage = getattr(exc, "usage", {"source": "unavailable"})
                self.account(usage)
                self.audit.write("model_call", mode=self.client.mode, model_id=self.client.model_id,
                                 usage=usage, error=str(exc))
                if isinstance(exc, Deadline):
                    raise
                if self.args.max_tokens and (self.step_cost_unknown or self.budget_tokens >= self.args.max_tokens):
                    return "budget_exhausted", "Usage unavailable or token budget reached after failed call", 3
                bad_model_calls += 1
                if bad_model_calls >= 2 or self.client.mode == "replay":
                    return "model_error", str(exc), 4
                messages.append({"role": "user", "content": "Previous response rejected: " + str(exc)})
                continue
            bad_model_calls = 0
            self.account(usage)
            self.audit.write("model_call", mode=self.client.mode, model_id=self.client.model_id,
                             tool=action.get("tool"), action=action, usage=usage)
            if time.monotonic() >= self.deadline:
                raise Deadline("Wall-clock budget exhausted after model response")
            if self.args.max_tokens and (self.step_cost_unknown or self.budget_tokens > self.args.max_tokens):
                return "budget_exhausted", "Token budget exceeded or service usage unavailable", 3
            messages.append({"role": "assistant", "content": json_text(action)})
            tool = action.get("tool")
            try:
                result = self.action(action)
                ok = tool != "test" or result["passed"]
                feedback = {"ok": ok, "tool": tool, "result": result}
            except (ToolError, OSError, ValueError) as exc:
                feedback = {"ok": False, "tool": tool, "error": str(exc)}
            self.audit.write("tool_result", **feedback)
            if tool == "finish" and feedback["ok"]:
                return "local_verified", result["summary"], 0
            messages.append({"role": "user", "content": json_text(feedback)})
            if feedback["ok"]:
                self.last_error, self.repetitions = None, 0
            else:
                reason = feedback.get("error") or feedback.get("result", {}).get("stderr", "")[-600:]
                signature = (self.ws.revision, json_text(action), reason)
                self.repetitions = self.repetitions + 1 if signature == self.last_error else 1
                self.last_error = signature
                if self.repetitions >= 3:
                    return "no_progress", "Repeated failing action without repository changes", 3
            if self.args.max_tokens and self.budget_tokens >= self.args.max_tokens:
                return "budget_exhausted", "Token budget reached", 3
        return "budget_exhausted", "Step budget reached", 3

    def finish(self, status, reason, code):
        if code and self.best is not None and self.best_revision != self.ws.revision:
            try:
                self.ws.restore(self.best)
                self.audit.write("restore", revision=self.best_revision, changed_files=self.ws.changes())
            except (ToolError, OSError) as exc:
                self.audit.write("restore_error", error=str(exc))
                status, reason, code = "workspace_error", str(exc), 4
        self.audit.write("finish", status=status, reason=reason, exit_code=code,
                         changed_files=self.ws.changes(), steps=self.steps,
                         missing_usage_calls=self.missing_calls,
                         **{k: v if self.measured[k] else None for k, v in self.counts.items()})
        return code


def run(args):
    repo = Path(args.repo_path).resolve()
    out = Path(args.output_dir).resolve()
    if out == repo or repo in out.parents or out in repo.parents:
        raise ToolError("Keep output and repository in separate directory trees")
    out.mkdir(parents=True, exist_ok=True)
    run_id = uuid.uuid4().hex
    audit = Audit(out, run_id)
    try:
        if not repo.is_dir():
            raise ToolError("Repository path is not a directory")
        if (args.max_steps < 1 or args.max_tokens < 0 or
                any(not math.isfinite(v) or v <= 0 for v in (args.timeout_seconds, args.test_timeout_seconds))):
            raise ToolError("Budgets must be positive; zero disables the optional token cap")
        path = Path(args.task_file).resolve(strict=True)
        if any(restricted_name(p) for p in path.parts):
            raise ToolError("Task file is in a restricted location")
        task = read_limited(path).lstrip("\ufeff")
        if not task.strip():
            raise ToolError("Task file is empty")
        artifacts = out / "runs" / run_id
        artifacts.mkdir(parents=True)
        ws = Workspace(repo, artifacts)
    except (ToolError, OSError, ValueError) as exc:
        audit.write("finish", status="input_error", exit_code=2, reason=str(exc),
                    steps=0, changed_files=[], prompt_tokens=None, completion_tokens=None, missing_usage_calls=0)
        return 2
    session = Session(ws, audit, args)
    audit.write("start", task_file=path.name, artifacts="runs/" + run_id,
                max_steps=args.max_steps, max_tokens=args.max_tokens, timeout_seconds=args.timeout_seconds)
    try:
        status, reason, code = session.loop(task)
    except Deadline as exc:
        status, reason, code = "budget_exhausted", str(exc), 3
    except (ModelError, OSError, ValueError) as exc:
        status, reason, code = "runtime_error", str(exc), 4
    return session.finish(status, reason, code)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo-path", required=True)
    parser.add_argument("--task-file", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--max-steps", type=int, default=32)
    parser.add_argument("--timeout-seconds", type=float, default=300)
    parser.add_argument("--test-timeout-seconds", type=float, default=45)
    parser.add_argument("--max-tokens", type=int, default=0)
    try:
        return run(parser.parse_args(argv))
    except (ToolError, OSError, ValueError) as exc:
        print("Agent startup failed: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
