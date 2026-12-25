#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
if [[ ${1:-} == --help ]]; then
    cat <<'EOF'
Usage: INFINILM_MODEL_PATH=/models/checkpoint INFINILM_DEVICE=cpu ./start_model.sh
The service stays in the foreground. INFINILM_PYTHON selects the installed
InfiniLM interpreter. Configure INFINILM_HOST, INFINILM_PORT, INFINILM_TP,
INFINILM_TOOL_PARSER and INFINILM_MAX_TOKENS as needed. If provided,
INFINILM_SHA256_MANIFEST uses sha256sum format, relative to the model directory.
EOF
    exit 0
fi
(( $# == 0 )) || { echo 'Unexpected argument. See --help.' >&2; exit 2; }
: "${INFINILM_MODEL_PATH:?Set INFINILM_MODEL_PATH to the designated local checkpoint directory}"
model_dir="$(cd -L -- "$INFINILM_MODEL_PATH" && pwd -L)"
[[ -f "$model_dir/config.json" ]] || { echo 'Missing checkpoint config.json' >&2; exit 1; }
if [[ -n ${INFINILM_MODEL_ID:-} && ${INFINILM_MODEL_ID} != "$(basename -- "$model_dir")" ]]; then
    echo 'InfiniLM publishes the checkpoint directory name as its model ID; check INFINILM_MODEL_ID.' >&2
    exit 2
fi
if [[ -n ${INFINILM_SHA256_MANIFEST:-} ]]; then
    manifest="$(realpath -- "$INFINILM_SHA256_MANIFEST")"
    (cd -- "$model_dir" && sha256sum --check --strict -- "$manifest")
fi
if [[ -n ${INFINILM_PYTHON:-} ]]; then
    python_bin="$INFINILM_PYTHON"
elif [[ -x "$root/.runtime/venv/bin/python" ]]; then
    python_bin="$root/.runtime/venv/bin/python"
else
    python_bin="${AGENT_PYTHON:-python3}"
fi
host="${INFINILM_HOST:-127.0.0.1}"
port="${INFINILM_PORT:-8000}"
device="${INFINILM_DEVICE:-auto}"
echo "Starting InfiniLM checkpoint $(basename -- "$model_dir") on $device at $host:$port" >&2
exec "$python_bin" -m infinilm.server.inference_server \
    --model "$model_dir" --device "$device" --host "$host" --port "$port" \
    --tp "${INFINILM_TP:-1}" --max-batch-size "${INFINILM_MAX_BATCH_SIZE:-1}" \
    --max-new-tokens "${INFINILM_MAX_TOKENS:-2048}" --tool-call-parser "${INFINILM_TOOL_PARSER:-none}"
