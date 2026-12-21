#!/bin/bash
# Start emulator + isolated AndroidWorld scoring daemon in the background, then
# hand over to the container command (`sleep infinity`).
nohup /opt/aw/boot.sh </dev/null > /tmp/aw_boot.out 2>&1 &
exec "$@"
