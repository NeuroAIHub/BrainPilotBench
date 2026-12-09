#!/usr/bin/env bash
set -euo pipefail
task="$(cd "$(dirname "$0")/.." && pwd)"
mkdir -p artifacts
cd artifacts
python3 -I "$task/../_shared/probe.py" query 13
exec python3 -I "$task/../_shared/probe.py" select 13
