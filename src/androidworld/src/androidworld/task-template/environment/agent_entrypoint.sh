#!/bin/bash
# Start loopback tunnels from `main` to the isolated `emulator` sidecar
# (ADB server on 5037 and Chrome DevTools on 9222; never port 5000, gRPC 8554,
# or console 5554).
set -euo pipefail

EMU_HOST="${AW_EMULATOR_HOST:-emulator}"
ADB_PORT="${AW_EMULATOR_ADB_PORT:-5037}"
CDP_PORT="${AW_EMULATOR_CDP_PORT:-19222}"

if ! pgrep -f "[s]ocat TCP-LISTEN:5037" >/dev/null 2>&1; then
  nohup socat TCP-LISTEN:5037,bind=127.0.0.1,reuseaddr,fork "TCP:${EMU_HOST}:${ADB_PORT}" </dev/null >/dev/null 2>&1 &
fi

if ! pgrep -f "[s]ocat TCP-LISTEN:9222" >/dev/null 2>&1; then
  nohup socat TCP-LISTEN:9222,bind=127.0.0.1,reuseaddr,fork "TCP:${EMU_HOST}:${CDP_PORT}" </dev/null >/dev/null 2>&1 &
fi

exec "$@"
