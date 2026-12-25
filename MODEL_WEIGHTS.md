# Designated Model & Weight Provenance (`MODEL_WEIGHTS.md`)

## 1. Competition Designated Model Status (2026-12-25)

- Official competition Q&A notices on 2026-12-24 and 2026-12-25 confirmed using **`Qwen3.5-27B`** served via **`InfiniLM`** for Track 4 Problem 1 (earlier 2026-12-16 notice referenced `Qwen3.8-27B`; W4 quantization applies only to Problem 2 edge deployment).
- Exact official checkpoint revision and evaluation container digest remain subject to final organizer release. Always verify runtime configuration and checksums directly from the mounted checkpoint directory.

## 2. Weight Mounting & Checksum Verification

No model weights are bundled in this repository. Mount the designated local checkpoint read-only and verify its SHA-256 manifest before launching InfiniLM:

```bash
export INFINILM_MODEL_PATH=/data/shared/models/<designated-checkpoint>
export INFINILM_SHA256_MANIFEST=/data/shared/models/<designated-checkpoint>/SHA256SUMS
export INFINILM_CHECKPOINT_OUTPUT=/workspace/output/checkpoint.json
export INFINILM_DEVICE=nvidia   # or metax / ascend / iluvatar
./start_model.sh
```
