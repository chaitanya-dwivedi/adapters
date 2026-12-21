#!/bin/bash
# Oracle: UI-free reference solution (state injection / computed answer) uploaded
# ONLY when `-a oracle` runs. See solution/oracles.py and the adapter README.
set -euo pipefail
/opt/aw/wait_for_emulator.sh
exec python3 /solution/run_oracle.py
