# Reference Disclosure (`REFERENCE.md`) — Track 4 Problem 1 (Repository-Level Autonomous Coding Agent)

Updated: 2026-12-25 (CST / UTC+08:00) — Midterm Initial Public Release

## 1. Upstream Frameworks & Runtime Dependencies

| Resource | URL & Pinned Revision | License | Scope Referenced / Reused | Independent Modifications & Contributions |
|---|---|---|---|---|
| **InfiniLM** | `https://github.com/InfiniTensor/InfiniLM` @ `3a630d18024f781d58450ada534c9318ac3c04f9` | MIT | OpenAI-compatible HTTP inference server (`infinilm.server.inference_server`) and tool-calling documentation | Invoked unmodified via `install.sh`, `start_model.sh`, `coding_agent/model.py`, and `coding_agent/probe.py` to serve the organizer-designated checkpoint. |
| **InfiniCore** | `https://github.com/InfiniTensor/InfiniCore` (pinned submodule of InfiniLM `3a630d18024f781d58450ada534c9318ac3c04f9`) | MIT | Native C++ operator/runtime backend for InfiniLM | Unmodified upstream dependency built or loaded according to the target hardware environment. |
| **Python Standard Library (3.10+)** | `https://docs.python.org/3/library/` | PSF License | `http.client`, `urllib`, `json`, `subprocess`, `difflib`, `unittest`, `tarfile`, `hashlib` | Zero third-party Python package dependencies in `coding_agent/` and `evaluation/`. |

## 2. Originality & Midterm Scope Statement

All agent controller, workspace editing, model probing, packaging, demonstration, and independent evaluation code in this midterm repository (`coding_agent/`, `evaluation/`, `scripts/`, `examples/jsonl/`, `tests/`, `install.sh`, `start_model.sh`, `run_agent.sh`) was independently designed and implemented by team **你说的都队** (`Dreamt-Deer-Waking-Fish`). Subsequent algorithmic and inference enhancements prior to the final submission deadline (`2027-01-19`) will be pushed to this repository with updated disclosures in `REFERENCE.md`.
