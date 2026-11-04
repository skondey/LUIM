#!/usr/bin/env bash
# Regenerate the hash-pinned requirements*.txt files from requirements*.in (pip-tools).
# scripts/check_pins.py requires the --hash= lines this produces.
#
#   scripts/compile_requirements.sh        # run from anywhere; works from the repo root
#
# Needs pip-compile: pip install -r requirements-dev.txt (or pip install pip-tools).
# Base runs first: requirements-dev/-prod/-voice.in constrain against requirements.txt.
set -euo pipefail

cd "$(dirname "$0")/.."

command -v pip-compile >/dev/null 2>&1 || {
  echo "pip-compile not found; install pip-tools (requirements-dev.in) first" >&2
  exit 1
}

for suffix in "" "-dev" "-prod" "-voice"; do
  extra=()
  # resemblyzer needs torch; take the CPU-only wheels (same index as CI).
  if [ "$suffix" = "-voice" ]; then
    extra=(--extra-index-url https://download.pytorch.org/whl/cpu)
  fi
  echo "Compiling requirements${suffix}.in -> requirements${suffix}.txt"
  pip-compile --generate-hashes --allow-unsafe ${extra[@]+"${extra[@]}"} \
    --output-file="requirements${suffix}.txt" "requirements${suffix}.in"
done
echo "Done. Run: python scripts/check_pins.py"
