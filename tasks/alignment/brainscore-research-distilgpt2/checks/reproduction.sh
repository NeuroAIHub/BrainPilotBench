#!/usr/bin/env bash
set -euo pipefail
task="$(cd "$(dirname "$0")/.." && pwd)"
exec "${BPB_PYTHON:-python3}" -I "$task/../_shared/research/experiment.py" reproduction "$task"
