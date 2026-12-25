#!/usr/bin/env bash
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
# Preserve the caller's directory so relative task and repository arguments work.
# Isolated startup keeps the target repository off the controller's import path.
exec "${AGENT_PYTHON:-python3}" -I -B -c '
import runpy, sys
sys.path.insert(0, sys.argv.pop(1))
runpy.run_module("coding_agent.controller", run_name="__main__")
' "$project_dir" "$@"
