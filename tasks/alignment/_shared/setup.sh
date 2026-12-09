#!/usr/bin/env bash
set -euo pipefail
task="$1"
shift
case "${1:---role}:${2:-agent}" in
  --role:agent)
    # Replace the staged client atomically, including when a workspace is reused.
    python3 -I - "$task/../_shared/probe.py" <<'PY'
import os
from pathlib import Path
import sys
import tempfile

with tempfile.NamedTemporaryFile(dir=".", delete=False) as out:
    out.write(Path(sys.argv[1]).read_bytes())
try:
    os.chmod(out.name, 0o644)
    os.replace(out.name, "probe.py")
finally:
    Path(out.name).unlink(missing_ok=True)
PY
    ;;
  --role:evaluator)
    exec "${BPB_PYTHON:-python3}" "$task/../_shared/prepare_scores.py" "$task" \
      "${BPB_LOCAL_DATA_ROOT:?set the owner FP32 export root}" "$PWD/scores.json" ;;
  *) echo "expected --role agent or --role evaluator" >&2; exit 2 ;;
esac
