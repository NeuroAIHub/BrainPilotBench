#!/usr/bin/env bash
set -euo pipefail
task="$(cd "$(dirname "$0")/.." && pwd)"
exec bash "$task/../_shared/setup.sh" "$task" "$@"
