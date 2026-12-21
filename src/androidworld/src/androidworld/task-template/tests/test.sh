#!/bin/bash
# Separate verifier entrypoint: strictly validates the sidecar-collected score
# payload (and /workspace/answer.txt for IR tasks) and writes reward.txt only on
# valid grading. Exits non-zero without writing reward.txt on any verifier failure.
set -euo pipefail
mkdir -p /logs/verifier
rm -f /logs/verifier/reward.txt
exec python3 /tests/grade.py \
  --score-file /var/run/aw/score.json \
  --answer-file /workspace/answer.txt \
  --out /logs/verifier/reward.txt
