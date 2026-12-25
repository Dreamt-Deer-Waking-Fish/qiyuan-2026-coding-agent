# Deploying the first InfiniLM trial

## Prepare before allocating an accelerator

Use Linux, Bash, Git, Python 3.10+, GNU coreutils, tar and util-linux (`setsid`). The agent and evaluator have no external Python package dependencies. The evaluator remains on the local machine.

```bash
./install.sh
python3 -B -m unittest discover -s tests -v
python3 -B scripts/package_trial.py
(cd output/release && sha256sum -c SHA256SUMS)
```

Transfer only `agent-runtime.tar.gz`, `jsonl-input.tar.gz` and `SHA256SUMS` to a private directory on the selected instance. The runner expects a Python interpreter with InfiniLM and its server dependencies. Use the image's verified build or prepare a matching environment in advance:

1. Pin InfiniLM to `3a630d18024f781d58450ada534c9318ac3c04f9`. Its pinned InfiniCore submodule selects InfiniRT, InfiniOps and InfiniCCL. Prepare this native SDK for the target backend with the matching vendor toolchain. Preserve the SDK licenses and record the image digest, backend, driver, compiler and ABI. [Upstream installation instructions](https://github.com/InfiniTensor/InfiniLM/tree/3a630d18024f781d58450ada534c9318ac3c04f9) · [Pinned submodule](https://github.com/InfiniTensor/InfiniLM/tree/3a630d18024f781d58450ada534c9318ac3c04f9/third_party)
2. For a source build, provide the native prefix in `INFINI_ROOT`, its ABI in `INFINILM_CXX11_ABI` (0 or 1), and Git, xmake, readelf and Python venv/pip. Run `./install.sh --with-infinilm` on the compatible build environment. The script verifies the Git revision, updates submodules and installs the editable server package under `.runtime/venv`. Rebuild when moving between architectures. A preinstalled server interpreter can be selected via `INFINILM_PYTHON`; verify its provenance against the pinned revision in the image build record.
3. Obtain the organizer-designated checkpoint identity, revision, shared model location and verified checksums. Set `INFINILM_MODEL_PATH`, `TRIAL_MODEL_REVISION`, `INFINILM_SHA256_MANIFEST` (sha256sum-format, entries relative to the model directory) and `INFINILM_DEVICE`. Select a compatible native parser only when appropriate for the checkpoint. [InfiniLM tool protocol](https://github.com/InfiniTensor/InfiniLM/blob/3a630d18024f781d58450ada534c9318ac3c04f9/docs/tool-calling.md)

## Single-instance trial

Use one pay-as-you-go card for this task. Before creation, verify that the competition voucher covers the entire chosen SKU and order, is still valid, and leaves room for concurrent track usage. The first trial's ceiling is CNY 5 in voucher value and CNY 0 cash. When full voucher coverage cannot be established, postpone allocation. Record the instance ID, rate, other live commitments and start time. Match all subsequent actions to the instance ID and a dedicated name such as `qiyuan-agent1-YYYYMMDD-01`.

Allocate from the remaining voucher amount and current hourly rate, including provisioning, startup, export and shutdown. Moark documents minute-level accounting from power-on to power-off; creation preauthorizes one hour. Use a shorter software deadline to leave time for export and verified console shutdown. The wrapper defaults to 900 seconds and accepts `TRIAL_WALL_SECONDS`. Exiting the script stops its service processes; the provider continues billing until its console confirms shutdown. [Moark billing](https://moark.com/docs/compute/billing)

In a **new** Linux directory containing the three delivered files:

```bash
sha256sum -c SHA256SUMS
mkdir runtime input
tar -xzf agent-runtime.tar.gz -C runtime
tar -xzf jsonl-input.tar.gz -C input
bash runtime/install.sh
bash runtime/scripts/gpu_trial.sh "$PWD/input/repo" "$PWD/input/task.md" "$PWD/trial-output"
```

The trial runs the foreground server in its own process group, checks readiness and model identity, sends a two-turn text tool probe, and invokes the standard runner on the public task. If a native parser is configured it additionally probes a native tool call and its result. Each phase shares the same wall-clock deadline. A mismatched checkpoint, failed probe or exhausted deadline ends the run. Preserve the service log, probe output, run log, checkpoint metadata and candidate archive from `trial-output`. On any error, retrieve available evidence immediately.

Copy the output back, check `candidate.sha256` **locally**, then power off this trial's instance via the provider console and verify its status. Record actual start/end, billed minutes and voucher/cash amounts from the settlement details. Other tracks' instances are independent. A powered-off instance can be automatically destroyed after 36 hours. [Container lifecycle](https://moark.com/docs/compute/container)

## Independent scoring after power-off

On a local Linux filesystem, extract the original input and the exported candidate into separate fresh directories. Using the packaged input as the baseline preserves the exact bytes and executable modes that were sent to the node. Example from the project directory, with the returned files placed in `output/returned`:

```bash
case_dir="$(mktemp -d)"
mkdir "$case_dir/baseline" "$case_dir/candidate"
(cd output/returned && sha256sum -c candidate.sha256)
tar -xzf output/release/jsonl-input.tar.gz -C "$case_dir/baseline"
tar -xzf output/returned/candidate.tar.gz -C "$case_dir/candidate"
python3 -B evaluation/judge.py --base "$case_dir/baseline/repo" \
  --candidate "$case_dir/candidate" --output-dir "$case_dir/judgment"
```

The judge produces `changes.patch` and `judge.json`. Keep them together with the exported run data. Record the result under the actual model, backend and checkpoint revision before starting any six-task comparison.
