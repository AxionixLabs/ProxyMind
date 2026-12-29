#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
if [[ -x venv/bin/python ]]; then
  exec venv/bin/python -m sidecars.helix.compile
fi
exec python3 -m sidecars.helix.compile
