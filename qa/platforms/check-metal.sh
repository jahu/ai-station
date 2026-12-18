#!/bin/bash
# Run only from a reviewed checkout in a disposable, unprivileged Mac account.
set -euo pipefail
umask 077
if [[ "$#" != 1 || "$1" != --run-native-inference || "$(uname -s)" != Darwin || "$(uname -m)" != arm64 || "$EUID" == 0 ]]; then
    echo 'Requires explicit --run-native-inference on an Apple Silicon Mac as a regular user.' >&2
    exit 2
fi
cd "$(dirname "$0")/../.."
root="$(pwd -P)"
python3.12 -IBS - <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, str(Path("host-runner").resolve()))
from ai_station_runner import darwin_metal

report = darwin_metal.observe()
devices = report.get("devices", [])
if not (report.get("complete") and len(devices) == 1
        and devices[0].get("unified_memory") is True
        and devices[0].get("simdgroup_reduction") is True):
    sys.exit("Metal unavailable or insufficient GPU capabilities. No downloads started.")
PY
work=$(mktemp -d "$root/.localune-metal.XXXXXXXX")
echo "Private test directory $work"
python3.12 -Im venv "$work/venv"
"$work/venv/bin/python" -Im pip install --no-cache-dir --require-hashes -r packaging/macos/checks.lock
PYTHONPATH="$root/host-runner:$root/scripts" "$work/venv/bin/python" -Bs scripts/macos_ci_inference.py \
    --root "$work/probe" --run-native-inference --compute metal | tee "$work/report.jsonl"
