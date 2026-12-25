#!/usr/bin/env bash
set -euo pipefail

root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
python_bin="${AGENT_PYTHON:-python3}"
revision=3a630d18024f781d58450ada534c9318ac3c04f9

if [[ ${1:-} == --help ]]; then
    cat <<'EOF'
Usage: ./install.sh [--with-infinilm]
The source checkout is the Agent installation (Python 3.10+; no pip packages).
Optional native build requires git, xmake, readelf, Python venv/pip, a C++
toolchain and INFINI_ROOT pointing to a matching RT/Ops/CCL installation.
Set INFINILM_CXX11_ABI to match that prefix (0 or 1). The optional build uses
.runtime/InfiniLM and .runtime/venv within the project. An already prepared
pinned source checkout can be selected with INFINILM_SOURCE_DIR.
EOF
    exit 0
fi
if (( $# > 1 )) || { (( $# == 1 )) && [[ $1 != --with-infinilm ]]; }; then
    echo 'Usage: ./install.sh [--with-infinilm]' >&2
    exit 2
fi
cd -- "$root"
"$python_bin" -B -c 'import sys; sys.exit("Python 3.10+ required") if sys.version_info < (3, 10) else None; import coding_agent.model, coding_agent.probe'
echo "Agent ready in $root"
if (( $# == 0 )); then
    exit 0
fi

: "${INFINI_ROOT:?Set INFINI_ROOT to the matching installed InfiniRT/Ops/CCL prefix}"
: "${INFINILM_CXX11_ABI:?Set INFINILM_CXX11_ABI to the 0 or 1 ABI of the installed native stack}"
[[ "${INFINILM_CXX11_ABI}" =~ ^[01]$ ]] || { echo 'Invalid INFINILM_CXX11_ABI' >&2; exit 2; }
for command in git xmake readelf; do
    command -v "$command" >/dev/null || { echo "Missing native build command: $command" >&2; exit 1; }
done
INFINI_ROOT="$(cd -- "$INFINI_ROOT" && pwd -P)"
export INFINI_ROOT INFINILM_CXX11_ABI
[[ -f "$INFINI_ROOT/share/licenses/InfiniOps/THIRD_PARTY.txt" ]] || {
    echo 'The installed native prefix is missing the InfiniOps SDK notices' >&2; exit 1;
}
runtime="$root/.runtime"
src="${INFINILM_SOURCE_DIR:-$runtime/InfiniLM}"
if [[ ! -e "$src" ]]; then
    mkdir -p -- "$runtime"
    git clone --no-checkout https://github.com/InfiniTensor/InfiniLM.git "$src"
    git -C "$src" checkout --detach "$revision"
fi
[[ "$(git -C "$src" rev-parse HEAD)" == "$revision" ]] || {
    echo "Expected InfiniLM $revision. Select a matching checkout." >&2; exit 1;
}
git -C "$src" submodule update --init --recursive
if [[ ! -x "$runtime/venv/bin/python" ]]; then
    "$python_bin" -m venv "$runtime/venv"
fi
source "$runtime/venv/bin/activate"
cd -- "$src"
python -m pip install 'setuptools>=64' wheel
xmake f -y -m release "--cxx11-abi=$INFINILM_CXX11_ABI" --capability-profile=release
python -m pip install --no-build-isolation --editable '.[server]'
python -B -c 'import infinilm.server.inference_server'
echo "InfiniLM $revision installed into $runtime/venv"
