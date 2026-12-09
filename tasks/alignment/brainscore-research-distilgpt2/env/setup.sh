#!/usr/bin/env bash
set -euo pipefail
case "${2:-agent}" in
  agent) for input in dev.npz challenge.npz evidence.json; do test -r "${BPB_PUBLIC_DATA_ROOT:?}/$input"; done ;;
  evaluator) : "${BPB_LOCAL_DATA_ROOT:?set the prepared owner root}" ;;
  *) exit 2 ;;
esac
