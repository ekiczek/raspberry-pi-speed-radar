# raspberry-pi-speed-radar

A Raspberry Pi and an OmniPreSense OPS243-A Doppler radar, mounted in a tree, measure the speed of every vehicle on our street. Each vehicle goes to a local MQTT broker. Home Assistant stores the data and shows it on a dashboard. No cloud services are involved.

![Raspberry Pi Speed Radar](PiRadar.jpg)

> **Looking for the AWS version?** Version 1 sent data to AWS IoT Core, Timestream and Managed Grafana. It's preserved on the [`aws-legacy`](../../tree/aws-legacy) branch (tag `aws-v1`), with its own README and setup instructions.

## Purpose

I wanted to see whether we have a speeding problem on our street, so I built a Raspberry Pi-based radar speed meter. It's based heavily on https://www.hackster.io/rob-lauer/busted-create-an-ml-powered-speed-trap-b1e5d1, with modifications.

## How it works

```
OPS243-A radar --USB--> Raspberry Pi --Wi-Fi/MQTT--> Mosquitto add-on --> Home Assistant
                        radar/speed_radar.py                              dashboard + alerts
```

- **On the Pi**, [`radar/speed_radar.py`](radar/speed_radar.py) reads the radar's speed readings and finds each vehicle's peak speed in each direction. It publishes one MQTT message per vehicle and runs as the `speed-radar` systemd service. It also keeps a CSV of every vehicle and lifetime totals in `/var/lib/speed-radar/`.
- **In Home Assistant**, the Pi creates its own device and entities through MQTT discovery:

  | Entity | What it is |
  |---|---|
  | `sensor.speed_radar_last_vehicle_speed` | Speed of the most recent vehicle (mph), with direction and time as attributes. Every vehicle is recorded, even at the same speed. |
  | `sensor.speed_radar_vehicles`, `sensor.speed_radar_speeders` | Lifetime counts (all vehicles; vehicles over the limit) |
  | `binary_sensor.speed_radar_radar_sensor` | Whether the radar module is sending readings (unavailable when the Pi is offline). After 30 s with no readings the Pi reopens the radar. |
  | `binary_sensor.speed_radar_module_responding` | Whether the module answered its last status query. Every 5 minutes the Pi sends `??`; the reply includes the module's clock. |
  | `sensor.speed_radar_readings_per_second` | Readings the module sent in the last minute, per second (normally ~9, including `0.0` with nothing in view) |
  | `sensor.speed_radar_motion_readings`, `sensor.speed_radar_max_raw_speed` | Non-zero readings in the last minute and the fastest, before the `MIN_SPEED` filter. Hours of zeros mean the radar is blocked or aimed away from the street. |
  | `sensor.speed_radar_module_uptime` | Seconds since the radar module powered up (a drop means it reset) |
  | `sensor.speed_radar_wifi_signal`, `_cpu_temperature`, `_uptime`, `_ip_address`, `_speed_limit` | Device health |

- [`homeassistant/packages/speed_radar.yaml`](homeassistant/packages/speed_radar.yaml) adds daily counts and notifications: radar offline or not sending readings for 30 minutes, module not answering status queries for 15 minutes, and no vehicle counted for 3 daytime hours (09:00-19:00; the radar can stream valid zero readings while seeing nothing).
- The **Speed Radar dashboard** ([`homeassistant/dashboards/speed_radar.yaml`](homeassistant/dashboards/speed_radar.yaml)) uses a custom card ([`homeassistant/www/speed-radar-card.js`](homeassistant/www/speed-radar-card.js)) to show every vehicle for the last hour to 7 days: a speed scatter plot with the limit line, a speed distribution, and the vehicle count, number over the limit, average, 85th percentile and fastest. Built-in statistics graphs show daily trends indefinitely.

Recent data: Home Assistant keeps every vehicle for 10 days (the recorder default). Daily and hourly statistics are kept indefinitely. The Pi's CSV keeps every vehicle indefinitely.

## Setup

### 1. Home Assistant (HA OS)

1. Install the **Mosquitto broker** add-on. Add a login for the radar in its configuration (`logins: [{username: speedradar, password: …}]`), then start it.
2. Under **Settings → Devices & services**, accept the discovered **MQTT** integration.
3. Copy the package, dashboard and card into the HA config folder. Then register the card and dashboard in `configuration.yaml`:
   ```yaml
   lovelace:
     resources:
       - url: /local/speed-radar-card.js?v=2
         type: module
     dashboards:
       speed-radar:
         mode: yaml
         filename: dashboards/speed_radar.yaml
         title: Speed Radar
         icon: mdi:car-speed-limiter
         show_in_sidebar: true
   ```
   (Packages must be enabled: `homeassistant: packages: !include_dir_named packages`.)
   `tools/deploy-homeassistant.sh` does the copying over SSH and runs a config check. Restart Home Assistant afterwards.

### 2. Settings

```bash
cp config/speed-radar.env.example config/speed-radar.env   # MQTT login, speed limit
cp config/wifi.env.example config/wifi.env                 # Wi-Fi for the Pi
```

Both files are git-ignored.

### 3. SD card

1. In [Raspberry Pi Imager](https://www.raspberrypi.com/software/), write **Raspberry Pi OS Lite (64-bit)** to the card. When asked about OS customisation, choose **No**.
2. Re-insert the card so `bootfs` mounts, then run:
   ```bash
   tools/prepare-sd-card.sh
   ```
   This writes cloud-init settings to the card: the hostname `speed-radar`, an admin user with your SSH keys only (no password login), and Wi-Fi. It also copies the radar software onto the card.
3. Eject the card, put it in the Pi and power it on. First boot takes about 10 minutes: it installs updates, the radar service, automatic security updates, a hardware watchdog and journal size limits. The log is in `/var/log/speed-radar-install.log`.
4. Add an SSH shortcut on your computer:
   ```
   Host speed-radar
       HostName speed-radar.local
       User ekiczek
       IdentityFile ~/.ssh/speed_radar
       IdentitiesOnly yes
   ```

### Updating the Pi later (no ladder needed)

```bash
tools/deploy.sh                      # push radar/speed_radar.py and config/speed-radar.env, restart
ssh speed-radar 'journalctl -u speed-radar -f'
```

Operating system updates install automatically. If an update needs a reboot, it happens at 04:00.

### Testing without the radar

`SIMULATE=1` generates fake vehicles. Use a different `DEVICE_ID` so the test data stays out of the real entities:

```bash
pip install paho-mqtt
set -a; . config/speed-radar.env; set +a
SIMULATE=1 DEVICE_ID=speed_radar_test DATA_DIR=/tmp/radar python3 radar/speed_radar.py
```

Unit tests: `cd radar && python3 -m unittest`.

## Hardware inventory

* 1 Raspberry Pi 4B, 8GB: https://www.amazon.com/gp/product/B0899VXM8F
* 1 OmniPreSense OPS243-A Doppler Radar Sensor
* 1 Outdoor IoT Enclosure for Raspberry Pi & Development Boards: https://www.amazon.com/gp/product/B09TRZ5BTB
* 1 microSD card, 32 GB or larger
* 1 CableCreation 6 inch USB to USB C cable: https://www.amazon.com/gp/product/B01CZVEUIE
* 1 StarTech.com 6in right-angle USB C cable: https://www.amazon.com/gp/product/B0B944QCHN
* 1 Anker 711 30W USB C charger: https://www.amazon.com/gp/product/B09J4XRSZJ

Total cost (April 2023): $390. A USB microSD card reader is needed to write the card.

## References

* https://www.hackster.io/rob-lauer/busted-create-an-ml-powered-speed-trap-b1e5d1, the article that sparked this project
* OmniPreSense OPS243 API reference, for the radar's serial commands
