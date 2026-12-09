#!/bin/bash
# Install or update the speed radar on Raspberry Pi OS. Safe to run again.
#
#   sudo ./install.sh [--first-boot]
#
# Expects speed_radar.py, speed-radar.service and speed-radar.env next to this
# script. --first-boot also waits for the network and clock, upgrades the
# system and sets up automatic updates, the watchdog and log limits.
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"
FIRST_BOOT=0
[ "${1:-}" = "--first-boot" ] && FIRST_BOOT=1

log() { echo "[speed-radar install] $(date '+%F %T') $*"; }

if [ "$FIRST_BOOT" = 1 ]; then
  # The Pi has no real-time clock: apt fails with "Release file not valid yet"
  # until NTP has set the time, so wait for network and clock first.
  log "Waiting for network and time sync"
  for _ in $(seq 1 120); do
    if [ "$(timedatectl show -p NTPSynchronized --value 2>/dev/null)" = "yes" ] &&
       getent hosts deb.debian.org >/dev/null; then
      break
    fi
    sleep 5
  done
  log "Clock: $(date)"

  export DEBIAN_FRONTEND=noninteractive
  log "Upgrading system packages"
  # A failed upgrade should not stop the radar from being installed.
  apt-get update || log "apt-get update failed; continuing"
  apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold full-upgrade ||
    log "System upgrade failed; continuing"
fi

log "Installing dependencies"
export DEBIAN_FRONTEND=noninteractive
if ! dpkg -s python3-serial python3-paho-mqtt >/dev/null 2>&1; then
  apt-get update
  apt-get install -y python3-serial python3-paho-mqtt
fi

log "Installing the speed radar service"
id speedradar >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin --groups dialout speedradar
install -d -m 0755 /opt/speed-radar
install -m 0644 "$SRC/speed_radar.py" /opt/speed-radar/speed_radar.py
install -d -m 0750 -g speedradar /etc/speed-radar
if [ -f "$SRC/speed-radar.env" ]; then
  install -m 0640 -g speedradar "$SRC/speed-radar.env" /etc/speed-radar/speed-radar.env
fi
install -m 0644 "$SRC/speed-radar.service" /etc/systemd/system/speed-radar.service
systemctl daemon-reload
systemctl enable speed-radar
systemctl restart speed-radar

if [ "$FIRST_BOOT" = 1 ]; then
  log "Configuring automatic updates, watchdog and log limits"
  apt-get install -y unattended-upgrades
  cat > /etc/apt/apt.conf.d/20auto-upgrades <<'EOF'
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
APT::Periodic::AutocleanInterval "7";
EOF
  cat > /etc/apt/apt.conf.d/52speed-radar-upgrades <<'EOF'
// Security updates (Debian default) plus Debian point releases and Raspberry Pi
// kernel/firmware updates. Reboot at 04:00 when an update needs it.
Unattended-Upgrade::Origins-Pattern {
        "origin=Debian,codename=${distro_codename}-updates";
        "origin=Raspberry Pi Foundation,codename=${distro_codename}";
};
Unattended-Upgrade::Automatic-Reboot "true";
Unattended-Upgrade::Automatic-Reboot-Time "04:00";
EOF

  # Hardware watchdog: if the system hangs, the Pi reboots itself.
  mkdir -p /etc/systemd/system.conf.d
  cat > /etc/systemd/system.conf.d/watchdog.conf <<'EOF'
[Manager]
RuntimeWatchdogSec=15
RebootWatchdogSec=2min
EOF

  # Keep the journal small to spare the SD card.
  mkdir -p /etc/systemd/journald.conf.d
  cat > /etc/systemd/journald.conf.d/size.conf <<'EOF'
[Journal]
SystemMaxUse=100M
EOF
  systemctl daemon-reexec
  systemctl restart systemd-journald

  # Secrets were staged on the FAT boot partition; remove them now they are installed.
  rm -f "$SRC/speed-radar.env"
  touch /var/lib/speed-radar-installed
  log "First-boot setup complete"
fi

systemctl --no-pager --lines=5 status speed-radar || true
