#!/bin/bash
# Push the current radar software and settings to the running Pi and restart it.
#
#   tools/deploy.sh [ssh-host]     (default: speed-radar, from ~/.ssh/config)
# shellcheck disable=SC2029 # $STAGE is meant to expand locally
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOST="${1:-speed-radar}"
STAGE="/tmp/speed-radar-deploy"

cd "$REPO"
python3 -m py_compile radar/speed_radar.py
ssh "$HOST" "rm -rf $STAGE && mkdir -p $STAGE && chmod 700 $STAGE"
scp -q radar/speed_radar.py pi/install.sh pi/speed-radar.service config/speed-radar.env "$HOST:$STAGE/"
ssh "$HOST" "sudo bash $STAGE/install.sh; rm -rf $STAGE"
