#!/bin/bash
# Prepare a freshly flashed Raspberry Pi OS Lite (64-bit) SD card for the speed radar.
#
# 1. Flash Raspberry Pi OS Lite (64-bit) with Raspberry Pi Imager, choosing NO
#    OS customisation.
# 2. Re-insert the card so the "bootfs" volume mounts, then run:
#      tools/prepare-sd-card.sh [/Volumes/bootfs]
#
# On first boot, cloud-init sets the hostname, user, SSH keys and Wi-Fi, then runs
# pi/install.sh, which installs updates and the radar service (about 10 minutes).
#
# Reads (not committed): config/speed-radar.env, config/wifi.env
# SSH keys authorized: every file listed in SSH_KEYS below.
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
BOOT="${1:-/Volumes/bootfs}"
PI_USER="${PI_USER:-ekiczek}"
PI_HOSTNAME="${PI_HOSTNAME:-speed-radar}"
TIMEZONE="${TIMEZONE:-America/New_York}"
SSH_KEYS="${SSH_KEYS:-$HOME/.ssh/speed_radar.pub $HOME/.ssh/homelab_ed25519.pub}"

die() { echo "ERROR: $*" >&2; exit 1; }

[ -d "$BOOT" ] || die "$BOOT is not mounted. Re-insert the SD card after flashing."
[ -f "$BOOT/config.txt" ] && [ -f "$BOOT/cmdline.txt" ] || die "$BOOT does not look like a Raspberry Pi boot partition."
[ -f "$REPO/config/speed-radar.env" ] || die "Missing config/speed-radar.env (see config/speed-radar.env.example)."
[ -f "$REPO/config/wifi.env" ] || die "Missing config/wifi.env (see config/wifi.env.example)."
for key in $SSH_KEYS; do [ -f "$key" ] || die "SSH public key $key not found."; done

if [ ! -f "$BOOT/user-data" ] && [ ! -f "$BOOT/meta-data" ]; then
  echo "WARNING: no cloud-init files found on $BOOT. This image may not support cloud-init"
  echo "         (Raspberry Pi OS Trixie or later does). Continuing anyway."
fi

# Keep the image's original files for reference.
for f in user-data network-config meta-data; do
  if [ -f "$BOOT/$f" ] && [ ! -f "$BOOT/$f.orig" ]; then cp "$BOOT/$f" "$BOOT/$f.orig"; fi
done

# shellcheck disable=SC2086 # SSH_KEYS is a space-separated list
python3 - "$BOOT" "$REPO/config/wifi.env" "$PI_USER" "$PI_HOSTNAME" "$TIMEZONE" $SSH_KEYS <<'PY'
import json, sys, time
boot, wifi_env, user, hostname, tz, *keys = sys.argv[1:]
wifi = {}
for line in open(wifi_env):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        wifi[k] = v
q = json.dumps  # a JSON string is a valid double-quoted YAML string
authorized = "\n".join(f"      - {q(open(k).read().strip())}" for k in keys)

user_data = f"""#cloud-config
# Written by tools/prepare-sd-card.sh (raspberry-pi-speed-radar)
hostname: {hostname}
manage_etc_hosts: true
timezone: {tz}
locale: en_US.UTF-8
users:
  - name: {user}
    gecos: Speed radar admin
    groups: [adm, sudo, dialout, plugdev, netdev, video]
    shell: /bin/bash
    sudo: "ALL=(ALL) NOPASSWD:ALL"
    lock_passwd: true
    ssh_authorized_keys:
{authorized}
ssh_pwauth: false
enable_ssh: true
bootcmd:
  - [ sh, -c, "rfkill unblock wifi || true" ]
runcmd:
  - [ sh, -c, "raspi-config nonint do_wifi_country {wifi['WIFI_COUNTRY']} || true" ]
  - [ systemctl, enable, --now, ssh ]
  - [ sh, -c, "test -f /var/lib/speed-radar-installed || bash /boot/firmware/speed-radar/install.sh --first-boot >> /var/log/speed-radar-install.log 2>&1" ]
"""

network_config = f"""network:
  version: 2
  wifis:
    wlan0:
      dhcp4: true
      optional: true
      regulatory-domain: {q(wifi['WIFI_COUNTRY'])}
      access-points:
        {q(wifi['WIFI_SSID'])}:
          password: {q(wifi['WIFI_PASSWORD'])}
"""

# dsmode local: apply user-data before networking starts (the image's default).
# Raspberry Pi OS's template spells the key instance_id; cloud-init's standard is
# instance-id. Write both; a new value makes cloud-init run first-boot setup.
instance = f"speed-radar-{time.strftime('%Y%m%d%H%M%S')}"
meta_data = f"dsmode: local\ninstance-id: {instance}\ninstance_id: {instance}\nlocal-hostname: {hostname}\n"

for name, content in [("user-data", user_data), ("network-config", network_config), ("meta-data", meta_data)]:
    with open(f"{boot}/{name}", "w") as f:
        f.write(content)
print(f"Wrote user-data ({len(keys)} SSH keys), network-config (SSID {wifi['WIFI_SSID']}), meta-data")
PY

# Legacy switch that enables SSH on Raspberry Pi OS, in addition to cloud-init.
touch "$BOOT/ssh"

mkdir -p "$BOOT/speed-radar"
cp "$REPO/radar/speed_radar.py" "$REPO/pi/install.sh" "$REPO/pi/speed-radar.service" "$BOOT/speed-radar/"
cp "$REPO/config/speed-radar.env" "$BOOT/speed-radar/speed-radar.env"
echo "Copied radar software to $BOOT/speed-radar/"

# Remove the ._* metadata files macOS adds to FAT volumes.
command -v dot_clean >/dev/null && dot_clean -m "$BOOT" || true
sync
echo
echo "Done. Eject with: diskutil eject \"$BOOT\""
echo "Then boot the Pi and allow ~10 minutes. Connect with: ssh $PI_USER@$PI_HOSTNAME.local"
