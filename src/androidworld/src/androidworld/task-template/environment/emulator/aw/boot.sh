#!/bin/bash
# Boots the headless emulator + isolated AndroidWorld daemon inside the
# `emulator` sidecar and execs `daemon.py` as PID 1 so boot/init failures exit
# non-zero immediately. Exposes only ADB server (0.0.0.0:5037), non-secret RPC
# bridge (0.0.0.0:5002), and CDP proxy (0.0.0.0:19222 -> 127.0.0.1:9222) on the
# Compose network; emulator gRPC stays local on 127.0.0.1:8554 and scoring stays
# strictly on 127.0.0.1:5000 (bearer-token authenticated).
set -euo pipefail

mkdir -p /logs/aw /var/run/aw
if pgrep -f "[a]w/daemon.py" >/dev/null 2>&1; then
  echo "aw/daemon.py is already running" >&2
  exit 1
fi
exec 9>/tmp/aw_boot.lock
flock -n 9 || { echo "failed to acquire /tmp/aw_boot.lock" >&2; exit 1; }

export ANDROID_HOME="${ANDROID_HOME:-/opt/android}"
export ANDROID_SDK_ROOT="${ANDROID_SDK_ROOT:-$ANDROID_HOME}"
export EMULATOR_NAME="${EMULATOR_NAME:-AndroidWorldAvd}"
export PATH="$PATH:$ANDROID_HOME/platform-tools:$ANDROID_HOME/emulator"

log() { printf '[aw-boot] %s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >> /logs/aw/boot.log; }

if [ ! -e /dev/kvm ] && [ "${ANDROIDWORLD_ALLOW_TCG:-0}" != "1" ]; then
  msg="AndroidWorld requires /dev/kvm. Set ANDROIDWORLD_ALLOW_TCG=1 only for slow software-emulation debugging."
  log "ERROR: $msg"
  printf '%s\n' "$msg" >&2
  exit 1
fi

ACCEL="-accel on"
if [ ! -e /dev/kvm ]; then
  export ANDROID_I_WANT_MY_TCG=yes
  ACCEL="-accel off -qemu -accel tcg,thread=multi"
fi
log "starting boot (emulator=$EMULATOR_NAME accel='$ACCEL')"

adb kill-server >/dev/null 2>&1 || true
if ! pgrep -f "[a]db -a -P 5037 nodaemon server" >/dev/null 2>&1; then
  nohup sh -c 'while true; do adb -a -P 5037 nodaemon server >> /logs/aw/adb_server.log 2>&1; sleep 1; done' </dev/null >/dev/null 2>&1 9>&- &
  echo $! > /tmp/aw_adb_server.pid
fi
for i in $(seq 1 15); do
  if adb devices >/dev/null 2>&1; then break; fi
  sleep 1
done
# Clean up any orphan emulator holding console/gRPC ports before launching a fresh one.
while IFS= read -r serial; do
  [ -n "$serial" ] || continue
  adb -s "$serial" emu kill >/dev/null 2>&1 || true
done < <(adb devices | awk '/^emulator-/{print $1}')

nohup emulator @"${EMULATOR_NAME}" -no-window -no-snapshot -no-boot-anim -noaudio -no-metrics \
    -memory 4096 $ACCEL -gpu swiftshader_indirect -grpc 8554 </dev/null > /logs/aw/emulator.log 2>&1 9>&- &
EMU_PID=$!

booted=0
for i in $(seq 1 150); do
  if ! kill -0 "$EMU_PID" 2>/dev/null; then
    log "ERROR: emulator process ($EMU_PID) exited unexpectedly before boot completed"
    exit 1
  fi
  if [ "$(adb shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)" = "1" ]; then
    booted=1
    break
  fi
  sleep 4
done
if [ "$booted" != "1" ]; then
  log "ERROR: emulator failed to complete boot within 600s"
  exit 1
fi
log "emulator boot_completed=1; restarting adbd as root"

adb root >> /logs/aw/boot.log 2>&1 || true
timeout 60 adb wait-for-device
for i in $(seq 1 30); do
  if adb shell true >/dev/null 2>&1; then break; fi
  sleep 1
done

adb shell input keyevent 82 >> /logs/aw/boot.log 2>&1 || true
adb shell "settings put global window_animation_scale 0.0; settings put global transition_animation_scale 0.0; settings put global animator_duration_scale 0.0" >> /logs/aw/boot.log 2>&1 || true
adb shell "settings put global package_verifier_enable 0; settings put global verifier_verify_adb_installs 0" >> /logs/aw/boot.log 2>&1 || true
adb shell "settings put global hidden_api_policy_pre_p_apps 1; settings put global hidden_api_policy_p_apps 1; settings put global hidden_api_policy 1" >> /logs/aw/boot.log 2>&1 || true

if ! pgrep -f "[s]ocat TCP-LISTEN:19222" >/dev/null 2>&1; then
  nohup socat TCP-LISTEN:19222,bind=0.0.0.0,reuseaddr,fork TCP:127.0.0.1:9222 </dev/null >> /logs/aw/cdp_proxy.log 2>&1 9>&- &
fi

export GRPC_VERBOSITY=ERROR GRPC_ENABLE_FORK_SUPPORT=0 GLOG_minloglevel=2
log "launching /opt/aw/daemon.py as PID 1"
exec 9>&-
exec >>/logs/aw/daemon.log 2>&1
exec python3 /opt/aw/daemon.py
