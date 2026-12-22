#!/bin/bash
# Exec boot.sh directly as PID 1 so boot or daemon initialization failures
# exit the `emulator` sidecar container non-zero immediately.
exec /opt/aw/boot.sh
