#!/usr/bin/env python3
"""Speed radar: read an OmniPreSense OPS243-A over USB serial and publish each
vehicle to a local MQTT broker, with Home Assistant MQTT discovery.

Configuration comes from environment variables (see speed-radar.env.example).
"""
import csv
import glob
import json
import logging
import os
import random
import signal
import socket
import threading
import time
from datetime import datetime, timezone

import paho.mqtt.client as mqtt

try:
    import serial  # pyserial
except ImportError:  # only needed for real hardware
    serial = None

VERSION = "2.1.0"
log = logging.getLogger("speed_radar")


# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------
def env(name, default=None, cast=str):
    value = os.environ.get(name)
    if value is None or value == "":
        return default
    return cast(value)


class Config:
    def __init__(self):
        self.mqtt_host = env("MQTT_HOST", "localhost")
        self.mqtt_port = env("MQTT_PORT", 1883, int)
        self.mqtt_user = env("MQTT_USER")
        self.mqtt_password = env("MQTT_PASSWORD")
        self.device_id = env("DEVICE_ID", "speed_radar")
        self.device_name = env("DEVICE_NAME", "Speed Radar")
        self.min_speed = env("MIN_SPEED", 10, int)  # ignore readings at or below this (mph)
        self.speed_limit = env("SPEED_LIMIT", 25, int)  # count vehicles above this as speeders (mph)
        self.quiet_seconds = env("QUIET_SECONDS", 1.5, float)  # gap that ends one vehicle
        self.serial_port = env("SERIAL_PORT", "auto")
        self.data_dir = env("DATA_DIR", "/var/lib/speed-radar")
        self.simulate = env("SIMULATE", "0") == "1"
        self.diagnostics_interval = env("DIAGNOSTICS_INTERVAL", 60, int)


# --------------------------------------------------------------------------
# Vehicle detection
# --------------------------------------------------------------------------
class VehicleDetector:
    """Turn a stream of speed readings into one peak speed per vehicle.

    The radar reports many readings while a vehicle is in view. Positive and
    negative speeds (the two directions of travel) are tracked separately; a
    vehicle is finished once no reading in its direction has arrived for
    quiet_seconds, and its highest absolute speed is reported.
    """

    def __init__(self, quiet_seconds):
        self.quiet_seconds = quiet_seconds
        # direction sign -> {"speed": peak abs speed, "time": last reading}
        self.active = {}

    def feed(self, speed, now):
        """speed: signed mph above the minimum, or None for no reading.
        Returns a list of finished vehicles as (signed peak speed, time)."""
        if speed:
            sign = 1 if speed > 0 else -1
            current = self.active.get(sign)
            if current is None:
                self.active[sign] = {"speed": abs(speed), "time": now}
            else:
                current["speed"] = max(current["speed"], abs(speed))
                current["time"] = now
        finished = []
        for sign in list(self.active):
            vehicle = self.active[sign]
            if now - vehicle["time"] > self.quiet_seconds:
                finished.append((sign * vehicle["speed"], vehicle["time"]))
                del self.active[sign]
        return finished


def parse_reading(line, min_speed):
    """Parse one line from the radar. Returns signed rounded mph, or None if the
    line is not a speed or is at or below min_speed."""
    line = line.strip()
    if not line or line.startswith("{"):
        return None
    try:
        speed = round(float(line))
    except ValueError:
        log.debug("Ignoring non-numeric radar line: %r", line)
        return None
    if abs(speed) <= min_speed:
        return None
    return speed


# --------------------------------------------------------------------------
# Radar module health
# --------------------------------------------------------------------------
class RadarHealth:
    """Signs of life from the radar module, beyond "the serial port is open".

    - readings per second: the module streams a reading ~9-10 times a second, even
      with nothing in view ("0.0"). If lines stop arriving it is reopened.
    - responding: every QUERY_EVERY seconds the module is asked to identify itself
      ("??"); its reply includes a clock (seconds since it powered up), so a reset
      of the module is noticed too.
    - motion readings / max raw speed: how many readings in the last diagnostics
      interval were not zero, and the fastest one, before the MIN_SPEED filter.
      A radar outdoors sees something now and then (branches, people, cars);
      hours of nothing but zeros means it is blocked or aimed away from the street.
    """

    QUERY_EVERY = 300
    QUERY_TIMEOUT = 15
    STALL_SECONDS = 30
    MOTION_MIN = 0.1  # mph; the module's resolution is ~0.14 mph

    def __init__(self, clock=time.time):
        self._clock = clock
        self._lock = threading.Lock()
        self.last_line = None
        self.module_clock = None
        self.module_reboots = 0
        self.responding = None  # unknown until the first query is answered
        self.query_sent = None
        self.last_query = None
        self._reset_window()

    def _reset_window(self):
        self.readings = 0
        self.motion = 0
        self.max_speed = 0.0
        self.window_start = self._clock()

    def opened(self):
        """The radar was (re)opened: start the stall timer and query soon."""
        with self._lock:
            self.last_line = self._clock()
            self.query_sent = None
            self.last_query = None

    def line(self, raw):
        """Record one complete line from the radar (speed or JSON reply)."""
        now = self._clock()
        text = raw.strip()
        with self._lock:
            self.last_line = now
            if not text:
                return
            if text.startswith("{"):
                self._reply(text, now)
                return
            try:
                speed = abs(float(text))
            except ValueError:
                return
            self.readings += 1
            if speed >= self.MOTION_MIN:
                self.motion += 1
                self.max_speed = max(self.max_speed, speed)

    def _reply(self, text, now):
        try:
            data = json.loads(text)
        except ValueError:
            return
        if not isinstance(data, dict) or "Clock" not in data:
            return
        try:
            clock = float(data["Clock"])
        except (TypeError, ValueError):
            return
        if self.module_clock is not None and clock < self.module_clock:
            self.module_reboots += 1
            log.warning("Radar module restarted (its clock went from %s to %s s)",
                        int(self.module_clock), int(clock))
        if self.responding is False:
            log.info("Radar module is answering queries again")
        self.module_clock = clock
        self.responding = True
        self.query_sent = None

    def query_due(self):
        now = self._clock()
        with self._lock:
            if self.query_sent is not None:
                if now - self.query_sent > self.QUERY_TIMEOUT:
                    if self.responding is not False:
                        log.error("Radar module did not answer a status query")
                    self.responding = False
                    self.query_sent = None
                return False
            if self.last_query is None or now - self.last_query >= self.QUERY_EVERY:
                self.query_sent = self.last_query = now
                return True
            return False

    def stalled(self):
        with self._lock:
            return self.last_line is not None and self._clock() - self.last_line > self.STALL_SECONDS

    def snapshot(self):
        """Figures for the diagnostics message; starts a new counting window."""
        with self._lock:
            elapsed = max(self._clock() - self.window_start, 1e-6)
            data = {
                "readings_per_sec": round(self.readings / elapsed, 1),
                "motion_readings": self.motion,
                "max_raw_speed": round(self.max_speed, 1),
                "module_responding": self.responding,
                "module_uptime": int(self.module_clock) if self.module_clock is not None else None,
                "module_reboots": self.module_reboots,
            }
            self._reset_window()
            return data


# --------------------------------------------------------------------------
# Radar sources
# --------------------------------------------------------------------------
# OPS243-A setup commands (unchanged from the v1 AWS version).
RADAR_INIT_COMMANDS = [
    ("OZ", "Overlook buffer"),
    ("US", "Speed units: mph"),
    ("SX", "Sampling frequency"),
    ("PX", "Transmit power"),
    ("MX", "Threshold control"),
    ("BZ", "Blank reports as zero"),
]


def find_serial_port(configured):
    if configured != "auto":
        return configured
    candidates = sorted(glob.glob("/dev/serial/by-id/*OmniPreSense*")) or sorted(
        glob.glob("/dev/ttyACM*")
    )
    return candidates[0] if candidates else None


class SerialRadar:
    def __init__(self, port_setting):
        if serial is None:
            raise RuntimeError("pyserial is not installed")
        self.port_setting = port_setting
        self.ser = None

    def open(self):
        port = find_serial_port(self.port_setting)
        if port is None:
            raise OSError("radar not found (no /dev/ttyACM* device)")
        self.ser = serial.Serial(port=port, baudrate=9600, timeout=1, write_timeout=2)
        self.ser.reset_input_buffer()
        self.ser.reset_output_buffer()
        for command, description in RADAR_INIT_COMMANDS:
            self.ser.write(command.encode())
            # The module answers each command with a JSON line; read a few lines
            # so its reply is not mistaken for a speed.
            for _ in range(3):
                reply = self.ser.readline().decode(errors="replace").strip()
                if reply.startswith("{"):
                    break
            log.info("Radar %s (%s): %s", command, description, reply or "no reply")
        log.info("Radar ready on %s", port)

    def readline(self):
        return self.ser.readline().decode(errors="replace")

    def query(self):
        """Ask the module to describe itself; the JSON reply lines (one has its
        clock) come back in the normal stream."""
        self.ser.write(b"??")

    def close(self):
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
            self.ser = None


class SimulatedRadar:
    """Generates plausible readings, for testing without hardware."""

    def __init__(self):
        self.queue = []
        self.next_vehicle = time.time() + 3

    def open(self):
        log.info("Simulated radar ready")

    def readline(self):
        time.sleep(0.1)
        now = time.time()
        if not self.queue and now >= self.next_vehicle:
            peak = random.gauss(23, 5)
            sign = random.choice([1, -1])
            ramp = [peak * f for f in (0.6, 0.8, 0.95, 1.0, 0.97, 0.9)]
            self.queue = [f"{sign * s:.1f}\n" for s in ramp]
            self.next_vehicle = now + random.uniform(4, 15)
        if self.queue:
            return self.queue.pop(0)
        return "0.0\n"

    def query(self):
        self.queue.append('{"Clock":%d}\n' % int(time.monotonic()))

    def close(self):
        pass


# --------------------------------------------------------------------------
# Persistence
# --------------------------------------------------------------------------
class Store:
    """Lifetime totals (survive restarts) and a CSV archive of every vehicle."""

    def __init__(self, data_dir):
        os.makedirs(data_dir, exist_ok=True)
        self.totals_path = os.path.join(data_dir, "totals.json")
        self.archive_path = os.path.join(data_dir, "vehicles.csv")
        self.totals = {"vehicles": 0, "speeders": 0}
        try:
            with open(self.totals_path) as f:
                self.totals.update(json.load(f))
        except (OSError, ValueError):
            pass

    def record(self, vehicle, is_speeder):
        self.totals["vehicles"] += 1
        if is_speeder:
            self.totals["speeders"] += 1
        tmp = self.totals_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.totals, f)
        os.replace(tmp, self.totals_path)
        new_file = not os.path.exists(self.archive_path)
        with open(self.archive_path, "a", newline="") as f:
            writer = csv.writer(f)
            if new_file:
                writer.writerow(["time", "speed_mph", "direction"])
            writer.writerow([vehicle["time"], vehicle["speed"], vehicle["direction"]])


# --------------------------------------------------------------------------
# Diagnostics
# --------------------------------------------------------------------------
def read_first_line(path):
    try:
        with open(path) as f:
            return f.readline().strip()
    except OSError:
        return None


def diagnostics(radar_connected, health=None):
    data = {"radar_connected": radar_connected, "version": VERSION}
    if health is not None:
        data.update(health.snapshot())
    temp = read_first_line("/sys/class/thermal/thermal_zone0/temp")
    if temp:
        data["cpu_temp"] = round(int(temp) / 1000, 1)
    uptime = read_first_line("/proc/uptime")
    if uptime:
        data["uptime"] = int(float(uptime.split()[0]))
    try:
        with open("/proc/net/wireless") as f:
            for line in f.readlines()[2:]:
                fields = line.split()
                if fields and fields[0].startswith("wlan"):
                    data["wifi_rssi"] = int(float(fields[3]))
    except (OSError, IndexError, ValueError):
        pass
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("192.0.2.1", 9))  # no packets are sent; this only picks a route
        data["ip"] = s.getsockname()[0]
        s.close()
    except OSError:
        pass
    return data


# --------------------------------------------------------------------------
# MQTT and Home Assistant discovery
# --------------------------------------------------------------------------
class Publisher:
    def __init__(self, config):
        self.config = config
        base = config.device_id
        self.t_availability = f"{base}/availability"
        self.t_vehicle = f"{base}/vehicle"
        self.t_totals = f"{base}/totals"
        self.t_diagnostics = f"{base}/diagnostics"
        self.connected = threading.Event()

        client_id = f"{base}-{socket.gethostname()}"
        try:
            self.client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        except AttributeError:  # paho-mqtt 1.x
            self.client = mqtt.Client(client_id=client_id)
        if config.mqtt_user:
            self.client.username_pw_set(config.mqtt_user, config.mqtt_password)
        self.client.will_set(self.t_availability, "offline", qos=1, retain=True)
        self.client.reconnect_delay_set(min_delay=2, max_delay=60)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message
        self.last_totals = None

    def start(self):
        self.client.connect_async(self.config.mqtt_host, self.config.mqtt_port, keepalive=60)
        self.client.loop_start()

    def stop(self):
        self.client.publish(self.t_availability, "offline", qos=1, retain=True).wait_for_publish(3)
        self.client.disconnect()
        self.client.loop_stop()

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        if rc != 0:
            log.error("MQTT connection refused: %s", rc)
            return
        log.info("Connected to MQTT broker %s:%s", self.config.mqtt_host, self.config.mqtt_port)
        client.subscribe("homeassistant/status", qos=1)
        self.publish_discovery()
        client.publish(self.t_availability, "online", qos=1, retain=True)
        if self.last_totals is not None:
            self.publish_totals(self.last_totals)
        self.connected.set()

    def _on_disconnect(self, client, userdata, *args):
        self.connected.clear()
        log.info("Disconnected from MQTT broker (reconnects automatically)")

    def _on_message(self, client, userdata, message):
        # Home Assistant restarted: send discovery and current state again.
        if message.topic == "homeassistant/status" and message.payload == b"online":
            self.publish_discovery()
            client.publish(self.t_availability, "online", qos=1, retain=True)
            if self.last_totals is not None:
                self.publish_totals(self.last_totals)

    def publish_discovery(self):
        c = self.config
        device = {
            "identifiers": [c.device_id],
            "name": c.device_name,
            "manufacturer": "OmniPreSense / Raspberry Pi",
            "model": "OPS243-A Doppler radar",
            "sw_version": VERSION,
        }
        common = {
            "availability_topic": self.t_availability,
            "device": device,
        }
        entities = {
            ("sensor", "last_vehicle_speed"): {
                "name": "Last vehicle speed",
                "state_topic": self.t_vehicle,
                "value_template": "{{ value_json.speed }}",
                "json_attributes_topic": self.t_vehicle,
                "unit_of_measurement": "mph",
                "device_class": "speed",
                "state_class": "measurement",
                "force_update": True,  # record every vehicle, even at the same speed
                "icon": "mdi:car-speed-limiter",
            },
            ("sensor", "vehicles"): {
                "name": "Vehicles",
                "state_topic": self.t_totals,
                "value_template": "{{ value_json.vehicles }}",
                "state_class": "total_increasing",
                "icon": "mdi:car-multiple",
            },
            ("sensor", "speeders"): {
                "name": "Speeders",
                "state_topic": self.t_totals,
                "value_template": "{{ value_json.speeders }}",
                "state_class": "total_increasing",
                "icon": "mdi:car-emergency",
            },
            ("sensor", "speed_limit"): {
                "name": "Speed limit",
                "state_topic": self.t_totals,
                "value_template": "{{ value_json.speed_limit }}",
                "unit_of_measurement": "mph",
                "entity_category": "diagnostic",
                "icon": "mdi:speedometer",
            },
            ("binary_sensor", "radar_sensor"): {
                "name": "Radar sensor",
                "state_topic": self.t_diagnostics,
                "value_template": "{{ 'ON' if value_json.radar_connected else 'OFF' }}",
                "device_class": "connectivity",
                "entity_category": "diagnostic",
            },
            ("sensor", "readings_per_second"): {
                "name": "Radar readings per second",
                "state_topic": self.t_diagnostics,
                "value_template": "{{ value_json.readings_per_sec }}",
                "unit_of_measurement": "readings/s",
                "state_class": "measurement",
                "entity_category": "diagnostic",
                "icon": "mdi:pulse",
            },
            ("sensor", "motion_readings"): {
                "name": "Radar motion readings",
                "state_topic": self.t_diagnostics,
                "value_template": "{{ value_json.motion_readings }}",
                "unit_of_measurement": "readings",
                "state_class": "measurement",
                "entity_category": "diagnostic",
                "icon": "mdi:motion-sensor",
            },
            ("sensor", "max_raw_speed"): {
                "name": "Radar max raw speed",
                "state_topic": self.t_diagnostics,
                "value_template": "{{ value_json.max_raw_speed }}",
                "unit_of_measurement": "mph",
                "device_class": "speed",
                "state_class": "measurement",
                "entity_category": "diagnostic",
            },
            ("binary_sensor", "module_responding"): {
                "name": "Radar module responding",
                "state_topic": self.t_diagnostics,
                "value_template": "{{ 'None' if value_json.module_responding is none "
                                  "else ('ON' if value_json.module_responding else 'OFF') }}",
                "device_class": "connectivity",
                "entity_category": "diagnostic",
            },
            ("sensor", "module_uptime"): {
                "name": "Radar module uptime",
                "state_topic": self.t_diagnostics,
                "value_template": "{{ value_json.module_uptime }}",
                "unit_of_measurement": "s",
                "device_class": "duration",
                "entity_category": "diagnostic",
            },
            ("sensor", "cpu_temperature"): {
                "name": "CPU temperature",
                "state_topic": self.t_diagnostics,
                "value_template": "{{ value_json.cpu_temp }}",
                "unit_of_measurement": "°C",
                "device_class": "temperature",
                "state_class": "measurement",
                "entity_category": "diagnostic",
            },
            ("sensor", "wifi_signal"): {
                "name": "Wi-Fi signal",
                "state_topic": self.t_diagnostics,
                "value_template": "{{ value_json.wifi_rssi }}",
                "unit_of_measurement": "dBm",
                "device_class": "signal_strength",
                "state_class": "measurement",
                "entity_category": "diagnostic",
            },
            ("sensor", "uptime"): {
                "name": "Uptime",
                "state_topic": self.t_diagnostics,
                "value_template": "{{ value_json.uptime }}",
                "unit_of_measurement": "s",
                "device_class": "duration",
                "entity_category": "diagnostic",
            },
            ("sensor", "ip_address"): {
                "name": "IP address",
                "state_topic": self.t_diagnostics,
                "value_template": "{{ value_json.ip }}",
                "entity_category": "diagnostic",
                "icon": "mdi:ip-network",
            },
        }
        for (component, key), payload in entities.items():
            payload = dict(common, **payload)
            payload["unique_id"] = f"{c.device_id}_{key}"
            payload["default_entity_id"] = f"{component}.{c.device_id}_{key}"
            topic = f"homeassistant/{component}/{c.device_id}/{key}/config"
            self.client.publish(topic, json.dumps(payload), qos=1, retain=True)
        log.info("Published Home Assistant discovery for %d entities", len(entities))

    def publish_vehicle(self, vehicle):
        # Not retained: a retained message would be counted again whenever
        # Home Assistant restarts. QoS 1 messages are queued while disconnected.
        self.client.publish(self.t_vehicle, json.dumps(vehicle), qos=1, retain=False)

    def publish_totals(self, totals):
        self.last_totals = totals
        payload = dict(totals, speed_limit=self.config.speed_limit)
        self.client.publish(self.t_totals, json.dumps(payload), qos=1, retain=True)

    def publish_diagnostics(self, data):
        self.client.publish(self.t_diagnostics, json.dumps(data), qos=0, retain=True)


# --------------------------------------------------------------------------
# Main loop
# --------------------------------------------------------------------------
class SpeedRadar:
    def __init__(self, config):
        self.config = config
        self.stop_event = threading.Event()
        self.radar_connected = False
        self.store = Store(config.data_dir)
        self.publisher = Publisher(config)
        self.detector = VehicleDetector(config.quiet_seconds)
        self.health = RadarHealth()

    def run(self):
        c = self.config
        log.info(
            "Speed radar %s starting: min speed %s mph, speed limit %s mph, broker %s:%s%s",
            VERSION, c.min_speed, c.speed_limit, c.mqtt_host, c.mqtt_port,
            " (SIMULATED radar)" if c.simulate else "",
        )
        self.publisher.publish_totals(dict(self.store.totals))
        self.publisher.start()
        threading.Thread(target=self._diagnostics_loop, daemon=True).start()

        radar = SimulatedRadar() if c.simulate else SerialRadar(c.serial_port)
        last_error = None
        while not self.stop_event.is_set():
            try:
                radar.open()
                if last_error is not None:
                    log.info("Radar recovered")
                    last_error = None
                self.radar_connected = True
                self.health.opened()
                self._send_diagnostics()
                while not self.stop_event.is_set():
                    raw = radar.readline()
                    if raw.endswith("\n"):  # a whole line, not a 1 s read timeout
                        self.health.line(raw)
                    speed = parse_reading(raw, c.min_speed)
                    for signed_speed, when in self.detector.feed(speed, time.time()):
                        self._report(signed_speed, when)
                    if self.health.stalled():
                        raise OSError("radar stopped sending readings; reopening it")
                    if self.health.query_due():
                        radar.query()
            except Exception as e:  # serial unplugged, radar not found, etc.
                # Log each distinct problem once, not every 10 s retry.
                if str(e) != last_error:
                    log.error("Radar error: %s; retrying every 10 s", e)
                    last_error = str(e)
                self.radar_connected = False
                self._send_diagnostics()
                radar.close()
                self.stop_event.wait(10)
        radar.close()
        self.publisher.stop()
        log.info("Stopped")

    def _report(self, signed_speed, when):
        speed = abs(signed_speed)
        vehicle = {
            "speed": speed,
            # The OPS243 reports traffic moving toward the sensor as positive.
            "direction": "approaching" if signed_speed > 0 else "receding",
            "time": datetime.fromtimestamp(when, timezone.utc).isoformat(timespec="seconds"),
            "ts": round(when, 1),
            "speeding": speed > self.config.speed_limit,
        }
        log.info("Vehicle: %s mph %s", speed, vehicle["direction"])
        self.store.record(vehicle, vehicle["speeding"])
        self.publisher.publish_vehicle(vehicle)
        self.publisher.publish_totals(dict(self.store.totals))

    def _send_diagnostics(self):
        self.publisher.publish_diagnostics(diagnostics(self.radar_connected, self.health))

    def _diagnostics_loop(self):
        while not self.stop_event.wait(self.config.diagnostics_interval):
            self._send_diagnostics()

    def stop(self, *args):
        self.stop_event.set()


def main():
    logging.basicConfig(
        level=env("LOG_LEVEL", "INFO"),
        format="%(levelname)s %(message)s",  # journald adds timestamps
    )
    app = SpeedRadar(Config())
    signal.signal(signal.SIGTERM, app.stop)
    signal.signal(signal.SIGINT, app.stop)
    app.run()


if __name__ == "__main__":
    main()
