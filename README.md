# Repository Feature Agent

[中文使用说明](README.zh-CN.md) · [Honor Code](HONOR_CODE.md) · [References](REFERENCE.md) · [Model Weights](MODEL_WEIGHTS.md)

> **Midterm Initial Public Release (2026-12-25)** — Team **你说的都队** (`Dreamt-Deer-Waking-Fish`), Track 4 Problem 1. This repository provides our clean, reproducible midterm baseline (`install.sh` / `start_model.sh` / `run_agent.sh`, pure-stdlib controller, workspace editing, InfiniLM probe, demo, and independent judge). Additional retrieval, verification, and inference optimizations will be updated on this repository prior to the final deadline (`2027-01-19`).

A command-line coding agent for the 2026 autumn InfiniTensor competition. It receives a repository and a UTF-8 task, edits the working tree, runs project checks and writes an auditable trace. A separate evaluator replays the resulting Git patch on a fresh tree and exercises the public CLI. This first iteration targets Python repositories and exposes a non-streaming JSON action interface to a self-hosted InfiniLM model.

## Run the CPU demonstration

Linux or WSL2 with Bash, Git and Python 3.10+ is sufficient. From the project directory:

```bash
./install.sh
python3 -B scripts/run_demo.py
python3 -B -m unittest discover -s tests -v
```

The demonstration adds JSON Lines to an existing CSV/JSON exporter. It replays recorded model responses through the production controller. A real CLI test fails on the missing registration. A subsequent recorded action requires that observed failure before it can repair the implementation. Each run creates a new evidence directory under `output/runs`. Inspect `result.json`, `agent/agent.log`, `judge/changes.patch` and `judge/judge.json`. The last file lists separate feature and compatibility checks. The independent tests use the pristine regression suite even if the candidate edits public test files.

## Run against InfiniLM

Use a prepared Linux environment with the official checkpoint, a compatible accelerator backend and the pinned InfiniLM revision `3a630d18024f781d58450ada534c9318ac3c04f9`. See the deployment notes for the dependency chain and packaging commands. Set `INFINILM_MODEL_PATH`, `INFINILM_DEVICE` and, if needed, `INFINILM_PYTHON` and `INFINILM_PORT`. Launch `./start_model.sh` in its own process, then run:

```bash
python3 -B -m coding_agent.probe
./run_agent.sh --repo-path /workspace/repo --task-file /workspace/task.md \
  --output-dir /workspace/output
```

The probe checks model identity, generation and a two-turn tool result. Add `--native` when a matching native tool parser is configured. The controller uses a single JSON action per non-streaming completion. An exit code of 0 means that the candidate passed the controller's visible checks. The external evaluator determines acceptance. Controller codes 2, 3 and 4 distinguish invalid input, budget or progress stops, and runtime failures. Keep the output directory separate from the repository.

## Verification and limits

- Generate portable archives with `python3 -B scripts/package_trial.py`. The runtime archive contains the runner and the public input archive contains the starting repository and task. Reference code, judge and replay responses stay with the evaluator. [Deployment notes](DEPLOYMENT.md)
- The controller bounds file reads, subprocesses and model steps. Repository tests execute Python as the current user. Provide OS-level isolation when running unfamiliar repositories. The bundled evaluator and its test fixtures target the JSONL task.
- Recorded responses and local HTTP fixtures validate integration and recovery. The designated competition model, accelerator performance, and model-driven completion rate remain to be measured when the organizers identify the checkpoint.
