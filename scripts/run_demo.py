"""Exercise the public runner and score its final workspace in an independent process."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "examples" / "jsonl"


def create_run_directory(requested):
    if requested is None:
        parent = ROOT / "output" / "runs"
        parent.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="jsonl-", dir=parent))
    directory = requested.resolve()
    directory.mkdir(parents=True, exist_ok=True)
    if any(directory.iterdir()):
        raise ValueError(f"Use a new or empty output directory: {directory}")
    return directory


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def bash_executable():
    if os.name == "nt":
        git = shutil.which("git")
        if git:
            for parent in Path(git).resolve().parents:
                bash = parent / "bin" / "bash.exe"
                if bash.is_file():
                    return str(bash)
        raise ValueError("Run the demo inside WSL2, or install Git for Windows with Bash.")
    return "bash"


def run_command(args, environment, log_file):
    with log_file.open("wb") as stream:
        return subprocess.run(args, env=environment, cwd=ROOT, stdout=stream,
                              stderr=subprocess.STDOUT, check=False).returncode


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("replay", "infini"), default="replay")
    parser.add_argument("--output-dir", type=Path, help="new or empty evidence directory")
    parser.add_argument("--max-steps", type=int, default=28)
    parser.add_argument("--timeout-seconds", type=int, default=240)
    args = parser.parse_args()
    try:
        bash = bash_executable()
        run = create_run_directory(args.output_dir)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    started = time.monotonic()
    base = FIXTURE / "base"
    work = run / "workspace"
    shutil.copytree(base, work)
    task = run / "task.md"
    shutil.copy2(FIXTURE / "task.md", task)
    env = os.environ.copy()
    env.update({"AGENT_MODEL_MODE": args.mode, "AGENT_PYTHON": sys.executable,
                "PYTHONDONTWRITEBYTECODE": "1"})
    if args.mode == "replay":
        env["AGENT_REPLAY_FILE"] = str(FIXTURE / "replay.json")
    else:
        env.pop("AGENT_REPLAY_FILE", None)
    agent = run_command([
        bash, "./run_agent.sh", "--repo-path", str(work),
        "--task-file", str(task), "--output-dir", str(run / "agent"),
        "--max-steps", str(args.max_steps), "--timeout-seconds", str(args.timeout_seconds),
    ], env, run / "runner-console.log")
    # Always score the actual workspace, including when the agent timed out.
    judge = run_command([
        sys.executable, "-I", "-B", str(ROOT / "evaluation" / "judge.py"),
        "--base", str(base), "--candidate", str(work), "--output-dir", str(run / "judge"),
    ], os.environ.copy(), run / "judge-console.log")
    evidence = run / "judge" / "judge.json"
    score = json.loads(evidence.read_text(encoding="utf-8")) if evidence.is_file() else {}
    report = {
        "mode": args.mode, "task_sha256": digest(task),
        "agent_exit": agent, "judge_exit": judge,
        "feature_pass": score.get("feature_pass"), "regression_pass": score.get("regression_pass"),
        "joint_pass": score.get("joint_pass"), "patch_sha256": score.get("patch_sha256"),
        "wall_seconds": round(time.monotonic() - started, 3),
        "log": "agent/agent.log", "judge": "judge/judge.json",
    }
    if args.mode == "replay":
        report.update({"recording_sha256": digest(FIXTURE / "replay.json"),
                       "model_requests_to_inference_server": 0,
                       "rental_gpu_minutes": 0, "rental_cost_cny": 0})
    (run / "result.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(run)
    print(json.dumps(report, indent=2))
    return 0 if agent == 0 and judge == 0 and report["joint_pass"] is True else 1


if __name__ == "__main__":
    sys.exit(main())
