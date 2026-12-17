#!/usr/bin/env bash
set -euo pipefail
task="$(cd "$(dirname "$0")/.." && pwd)"
exec python3 -I "$task/../_shared/session.py" grade "$task"
