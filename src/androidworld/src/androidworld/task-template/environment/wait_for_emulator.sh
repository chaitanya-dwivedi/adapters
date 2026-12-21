#!/bin/bash
# Idempotently ensure the loopback ADB/gRPC/CDP tunnels to the `emulator` sidecar
# are running and wait until `emulator-5554` reports `device` over ADB.
set -euo pipefail

EMU_HOST="${AW_EMULATOR_HOST:-emulator}"
ADB_PORT="${AW_EMULATOR_ADB_PORT:-5037}"
GRPC_PORT="${AW_EMULATOR_GRPC_PORT:-18554}"
CDP_PORT="${AW_EMULATOR_CDP_PORT:-19222}"
TIMEOUT_SEC="${AW_WAIT_TIMEOUT_SEC:-600}"

if ! pgrep -f "[s]ocat TCP-LISTEN:5037" >/dev/null 2>&1; then
  nohup socat TCP-LISTEN:5037,bind=127.0.0.1,reuseaddr,fork "TCP:${EMU_HOST}:${ADB_PORT}" </dev/null >/dev/null 2>&1 &
fi

if ! pgrep -f "[s]ocat TCP-LISTEN:8554" >/dev/null 2>&1; then
  nohup socat TCP-LISTEN:8554,bind=127.0.0.1,reuseaddr,fork "TCP:${EMU_HOST}:${GRPC_PORT}" </dev/null >/dev/null 2>&1 &
fi

if ! pgrep -f "[s]ocat TCP-LISTEN:9222" >/dev/null 2>&1; then
  nohup socat TCP-LISTEN:9222,bind=127.0.0.1,reuseaddr,fork "TCP:${EMU_HOST}:${CDP_PORT}" </dev/null >/dev/null 2>&1 &
fi

deadline=$((SECONDS + TIMEOUT_SEC))
while [ "$SECONDS" -lt "$deadline" ]; do
  if [ "$(adb -s emulator-5554 get-state 2>/dev/null | tr -d '\r')" = "device" ]; then
    exit 0
  fi
  sleep 2
done

echo "Timed out waiting for emulator-5554 via ${EMU_HOST}:${ADB_PORT}" >&2
exit 1
