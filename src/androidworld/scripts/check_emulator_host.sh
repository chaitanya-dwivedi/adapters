#!/bin/bash
# Preflight for running AndroidWorld oracle/agents: is this host able to run the emulator?
#   Inside a built task container:  bash /opt/aw/../check_emulator_host.sh   (or copy it in)
#   On a Docker host:               bash check_emulator_host.sh <generated-task-dir>
# Prints /dev/kvm, arch and CPU virt flags, then tries to boot the emulator and the daemon.
set -u
echo "== uname -m: $(uname -m)"
echo "== /dev/kvm: $(ls -l /dev/kvm 2>&1)"
echo "== cpu virt flags (vmx/svm count): $(grep -E -c '(vmx|svm)' /proc/cpuinfo 2>/dev/null || echo n/a)"
[ "$(uname -m)" = "x86_64" ] || echo "WARN: not x86_64; the API-33 x86_64 system image will need emulation (too slow)."
[ -e /dev/kvm ] || echo "WARN: no /dev/kvm; boot.sh exits immediately unless ANDROIDWORLD_ALLOW_TCG=1 is explicitly set for slow software-emulation debugging."

boot_pid=""
_cleanup_boot_pid() {
  if [ -n "${boot_pid:-}" ]; then
    kill "$boot_pid" 2>/dev/null || true
    wait "$boot_pid" 2>/dev/null || true
  fi
}

_run_boot_check() {
  boot_pid=""
  trap _cleanup_boot_pid EXIT
  /opt/aw/boot.sh &
  boot_pid=$!
  local deadline=$((SECONDS + 1500))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if ! kill -0 "$boot_pid" 2>/dev/null; then
      echo "BOOT FAILED (boot.sh/daemon exited early)" >&2
      tail -50 /logs/aw/boot.log /logs/aw/emulator.log /logs/aw/daemon.log 2>/dev/null || true
      return 1
    fi
    if curl -fsS http://127.0.0.1:5000/ready >/dev/null 2>&1; then
      python3 /opt/aw/client.py wait || return 1
      echo "BOOT OK (task initialized)"
      adb devices -l
      return 0
    fi
    sleep 5
  done
  echo "BOOT FAILED (timed out waiting for /ready)" >&2
  tail -50 /logs/aw/boot.log /logs/aw/emulator.log /logs/aw/daemon.log 2>/dev/null || true
  return 1
}

if command -v emulator >/dev/null 2>&1 && [ -x /opt/aw/boot.sh ]; then
  echo "== inside task container: booting emulator + daemon"
  _run_boot_check
  exit $?
fi

TASK_DIR="${1:-}"
if [ -z "$TASK_DIR" ] || ! command -v docker >/dev/null 2>&1; then
  echo "Pass a generated task dir (e.g. datasets/androidworld/system-wifi-turn-on) and have docker available to run the container boot test."
  exit 0
fi
docker build --platform linux/amd64 -t aw-preflight "$TASK_DIR/environment/emulator" || exit 1
DEV=""; [ -e /dev/kvm ] && DEV="--device /dev/kvm"
docker run --rm --platform linux/amd64 --entrypoint bash $DEV aw-preflight -c '
  boot_pid=""
  trap '\''if [ -n "${boot_pid:-}" ]; then kill "$boot_pid" 2>/dev/null || true; wait "$boot_pid" 2>/dev/null || true; fi'\'' EXIT
  /opt/aw/boot.sh &
  boot_pid=$!
  deadline=$((SECONDS + 1500))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if ! kill -0 "$boot_pid" 2>/dev/null; then
      echo "BOOT FAILED (boot.sh/daemon exited early)" >&2
      tail -50 /logs/aw/*.log 2>/dev/null || true
      exit 1
    fi
    if curl -fsS http://127.0.0.1:5000/ready >/dev/null 2>&1; then
      python3 /opt/aw/client.py wait && echo "BOOT OK" && adb devices -l && exit 0
      echo "BOOT FAILED" >&2
      tail -50 /logs/aw/*.log 2>/dev/null || true
      exit 1
    fi
    sleep 5
  done
  echo "BOOT FAILED (timed out waiting for /ready)" >&2
  tail -50 /logs/aw/*.log 2>/dev/null || true
  exit 1
'
