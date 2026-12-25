#!/usr/bin/env bash
# Run one prepared JSONL trial on an already allocated node. Billing is controlled by the provider.
set -euo pipefail
if (( $# != 3 )); then
  echo "Usage: bash scripts/gpu_trial.sh REPO TASK_FILE NEW_OUTPUT_DIRECTORY" >&2
  exit 2
fi
: "${INFINILM_MODEL_PATH:?Set the approved shared checkpoint directory}"
: "${TRIAL_MODEL_REVISION:?Set the published checkpoint revision}"
: "${INFINILM_SHA256_MANIFEST:?Set the trusted sha256sum-format manifest for that revision}"
: "${INFINILM_DEVICE:?Set the verified InfiniLM device backend}"
[[ -d "$INFINILM_MODEL_PATH" && -s "$INFINILM_SHA256_MANIFEST" ]] || { echo 'Missing weights or checksum manifest' >&2; exit 2; }
export INFINILM_MODEL_PATH="$(realpath -e -- "$INFINILM_MODEL_PATH")"
export INFINILM_SHA256_MANIFEST="$(realpath -e -- "$INFINILM_SHA256_MANIFEST")"
root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)"
repo="$(realpath -e -- "$1")"
task="$(realpath -e -- "$2")"
out="$(realpath -m -- "$3")"
[[ -d "$repo" && -f "$task" && "$repo" != / && "$out" != "$repo" && "$out" != "$repo/"* ]] || { echo 'Invalid trial input/output paths' >&2; exit 2; }
export INFINILM_HOST=127.0.0.1
export INFINILM_PORT="${INFINILM_PORT:-8000}"
export INFINILM_BASE_URL="http://127.0.0.1:$INFINILM_PORT"
export AGENT_MODEL_MODE=infini
unset AGENT_REPLAY_FILE
seconds="${TRIAL_WALL_SECONDS:-900}"
[[ "$seconds" =~ ^[1-9][0-9]*$ ]] && (( seconds <= 3600 )) || { echo 'TRIAL_WALL_SECONDS must be 1..3600' >&2; exit 2; }
python_bin="${AGENT_PYTHON:-python3}"
cd -- "$root"
# Fail before launching if another process already owns this port.
"$python_bin" -I -B -c 'import socket, sys; s=socket.socket(); s.bind(("127.0.0.1", int(sys.argv[1]))); s.close()' "$INFINILM_PORT"
mkdir -- "$out"
start=$SECONDS
remaining() { echo "$((seconds - SECONDS + start))"; }
service_pid=''
finish() {
  local rc=$?
  trap - EXIT INT TERM HUP
  if [[ -n "$service_pid" ]] && kill -0 -- "-$service_pid" 2>/dev/null; then
    kill -TERM -- "-$service_pid" 2>/dev/null || true
    for _ in 1 2 3 4 5; do
      kill -0 -- "-$service_pid" 2>/dev/null || break
      sleep 1
    done
    kill -KILL -- "-$service_pid" 2>/dev/null || true
    wait "$service_pid" 2>/dev/null || true
  fi
  # Only the public example working tree goes into this export. Weights stay on the shared volume.
  if tar --exclude=.git --exclude=__pycache__ -czf "$out/candidate.tar.gz" -C "$repo" .; then
    (cd -- "$out" && sha256sum candidate.tar.gz > candidate.sha256) || rc=2
  else
    rc=2
  fi
  printf '%s\n' "$rc" > "$out/trial.exit"
  echo "Export $out and confirm shutdown of this trial's instance in the provider console." >&2
  exit "$rc"
}
trap finish EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
printf 'expected_engine_commit=%s\ncheckpoint_revision=%s\ndevice=%s\nwall_limit_seconds=%s\n' \
  '3a630d18024f781d58450ada534c9318ac3c04f9' "$TRIAL_MODEL_REVISION" "$INFINILM_DEVICE" "$seconds" > "$out/config.txt"
source_dir="${INFINILM_SOURCE_DIR:-$root/.runtime/InfiniLM}"
if [[ -d "$source_dir/.git" || -f "$source_dir/.git" ]]; then
  engine_sha="$(git -C "$source_dir" rev-parse HEAD)"
  printf 'observed_source_commit=%s\n' "$engine_sha" >> "$out/config.txt"
  [[ "$engine_sha" == 3a630d18024f781d58450ada534c9318ac3c04f9 ]] || { echo 'Unexpected InfiniLM source revision' >&2; exit 2; }
fi
sha256sum -- "$INFINILM_SHA256_MANIFEST" > "$out/weights-manifest.sha256"
setsid bash ./start_model.sh > "$out/service.log" 2>&1 &
service_pid=$!
while true; do
  (( $(remaining) > 0 )) || { echo "Service startup timed out" >&2; exit 124; }
  if ! kill -0 "$service_pid" 2>/dev/null; then echo "Service exited; see service.log" >&2; exit 2; fi
  if "$python_bin" -I -B -c '
import json, sys, urllib.request
try:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(sys.argv[1]+"/health", timeout=1) as r:
        sys.exit(0 if json.load(r).get("status") == "healthy" else 1)
except (ValueError, OSError): sys.exit(1)
' "$INFINILM_BASE_URL"; then break; fi
  sleep 1
done
probe_opts=()
if [[ "${INFINILM_TOOL_PARSER:-none}" != none ]]; then probe_opts+=(--native); fi
left="$(remaining)"
(( left > 0 )) || exit 124
timeout -k 2s "${left}s" "$python_bin" -B -m coding_agent.probe "${probe_opts[@]}" > "$out/probe.json" 2> "$out/probe.stderr"
left="$(remaining)"
(( left > 0 )) || exit 124
timeout -k 2s "${left}s" bash ./run_agent.sh --repo-path "$repo" --task-file "$task" \
  --output-dir "$out/agent" --timeout-seconds "$left"
