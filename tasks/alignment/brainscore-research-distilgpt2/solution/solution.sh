#!/usr/bin/env bash
set -euo pipefail
task="$(cd "$(dirname "$0")/.." && pwd)"
shared="$task/../_shared/research"
mkdir -p artifacts
"${BPB_PYTHON:-python3}" -I "$shared/reference.py" "brainscore-research-distilgpt2" "${BPB_LOCAL_DATA_ROOT:?}/artifacts/brainpilotbench-research-v1/brainscore-research-distilgpt2" artifacts/experiment.json
exec "${BPB_PYTHON:-python3}" -I "$shared/experiment.py" seal "$task"
