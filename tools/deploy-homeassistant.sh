#!/bin/bash
# Copy the Home Assistant package, dashboard and card to HA OS, then check the
# configuration. Restart HA yourself (or pass --restart) when the dashboard
# registration in configuration.yaml changed.
#
#   tools/deploy-homeassistant.sh [--restart]
#
# Uses the "ha-host" SSH alias (HA OS host shell on port 22222).
# shellcheck disable=SC2029 # paths are meant to expand locally
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
HOST="${HA_HOST:-ha-host}"
CONFIG=/mnt/data/supervisor/homeassistant

cd "$REPO/homeassistant"
# HA OS has no SFTP server, so copy with cat over ssh.
put() { ssh "$HOST" "cat > '$CONFIG/$1'" < "$1"; }
put packages/speed_radar.yaml
put dashboards/speed_radar.yaml
put www/speed-radar-card.js
echo "Copied package, dashboard and card."

ssh "$HOST" "docker exec hassio_cli ha core check"
if [ "${1:-}" = "--restart" ]; then
  ssh "$HOST" "docker exec hassio_cli ha core restart"
fi
