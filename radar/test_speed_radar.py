import os
import sys
import tempfile
import unittest
from unittest import mock

sys.modules.setdefault("paho", mock.MagicMock())
sys.modules.setdefault("paho.mqtt", mock.MagicMock())
sys.modules.setdefault("paho.mqtt.client", mock.MagicMock())

import speed_radar as sr  # noqa: E402


class ParseReadingTest(unittest.TestCase):
    def test_speeds(self):
        self.assertEqual(sr.parse_reading("23.6\r\n", 10), 24)
        self.assertEqual(sr.parse_reading("-31.2\n", 10), -31)

    def test_at_or_below_minimum_ignored(self):
        self.assertIsNone(sr.parse_reading("10.4\n", 10))
        self.assertIsNone(sr.parse_reading("-9\n", 10))
        self.assertIsNone(sr.parse_reading("0\n", 10))

    def test_non_speed_lines_ignored(self):
        self.assertIsNone(sr.parse_reading("", 10))
        self.assertIsNone(sr.parse_reading("\n", 10))
        self.assertIsNone(sr.parse_reading('{"Units":"mph"}\n', 10))
        self.assertIsNone(sr.parse_reading("garbage\n", 10))


class VehicleDetectorTest(unittest.TestCase):
    def test_reports_peak_after_quiet_gap(self):
        d = sr.VehicleDetector(1.5)
        self.assertEqual(d.feed(15, 0.0), [])
        self.assertEqual(d.feed(22, 0.2), [])
        self.assertEqual(d.feed(19, 0.4), [])
        self.assertEqual(d.feed(None, 1.0), [])
        self.assertEqual(d.feed(None, 2.0), [(22, 0.4)])
        self.assertEqual(d.feed(None, 3.0), [])

    def test_directions_tracked_separately(self):
        d = sr.VehicleDetector(1.5)
        d.feed(20, 0.0)
        d.feed(-30, 0.1)
        d.feed(-35, 0.3)
        finished = sorted(d.feed(None, 2.0))
        self.assertEqual(finished, [(-35, 0.3), (20, 0.0)])

    def test_continuous_readings_are_one_vehicle(self):
        d = sr.VehicleDetector(1.5)
        out = []
        for i in range(20):  # 2 seconds of readings, 0.1 s apart
            out += d.feed(18 + (i % 3), i / 10)
        self.assertEqual(out, [])
        self.assertEqual(d.feed(None, 4.0), [(20, 1.9)])

    def test_two_vehicles_in_a_row(self):
        d = sr.VehicleDetector(1.5)
        d.feed(20, 0.0)
        self.assertEqual(d.feed(None, 1.6), [(20, 0.0)])
        d.feed(27, 5.0)
        self.assertEqual(d.feed(None, 7.0), [(27, 5.0)])


class StoreTest(unittest.TestCase):
    def test_totals_persist_and_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = sr.Store(tmp)
            store.record({"time": "t1", "speed": 20, "direction": "approaching"}, False)
            store.record({"time": "t2", "speed": 31, "direction": "receding"}, True)
            again = sr.Store(tmp)
            self.assertEqual(again.totals, {"vehicles": 2, "speeders": 1})
            with open(os.path.join(tmp, "vehicles.csv")) as f:
                lines = f.read().splitlines()
            self.assertEqual(lines[0], "time,speed_mph,direction")
            self.assertEqual(len(lines), 3)


class FakeClock:
    def __init__(self, t=1000.0):
        self.t = t

    def __call__(self):
        return self.t


class RadarHealthTest(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.h = sr.RadarHealth(clock=self.clock)
        self.h.opened()

    def test_counts_readings_and_motion(self):
        for line in ["0.0\r\n"] * 7 + ["-0.14\r\n", "12.3\r\n", "{\"Units\":\"mph\"}\r\n"]:
            self.h.line(line)
        self.clock.t += 2
        snap = self.h.snapshot()
        self.assertEqual(snap["readings_per_sec"], 4.5)  # 9 speed lines / 2 s
        self.assertEqual(snap["motion_readings"], 2)
        self.assertEqual(snap["max_raw_speed"], 12.3)
        # a new window starts after each snapshot
        self.clock.t += 1
        self.assertEqual(self.h.snapshot()["readings_per_sec"], 0.0)

    def test_stall_after_silence(self):
        self.clock.t += 29
        self.assertFalse(self.h.stalled())
        self.clock.t += 2
        self.assertTrue(self.h.stalled())
        self.h.line("0.0\n")
        self.assertFalse(self.h.stalled())

    def test_query_answered(self):
        self.assertIsNone(self.h.snapshot()["module_responding"])
        self.assertTrue(self.h.query_due())  # first query right after opening
        self.assertFalse(self.h.query_due())  # waiting for the reply
        self.h.line('{"Clock":275513}\r\n')
        snap = self.h.snapshot()
        self.assertTrue(snap["module_responding"])
        self.assertEqual(snap["module_uptime"], 275513)
        self.assertFalse(self.h.query_due())
        self.clock.t += sr.RadarHealth.QUERY_EVERY
        self.assertTrue(self.h.query_due())

    def test_query_not_answered(self):
        self.assertTrue(self.h.query_due())
        self.clock.t += sr.RadarHealth.QUERY_TIMEOUT + 1
        self.assertFalse(self.h.query_due())
        self.assertFalse(self.h.snapshot()["module_responding"])
        self.clock.t += sr.RadarHealth.QUERY_EVERY
        self.assertTrue(self.h.query_due())  # tries again later

    def test_module_restart_detected(self):
        self.h.line('{"Clock":5000}\n')
        self.h.line('{"Clock":12}\n')
        self.assertEqual(self.h.snapshot()["module_reboots"], 1)

    def test_bad_replies_ignored(self):
        for line in ['{"Clock":"x"}\n', "{broken\n", "[1,2]\n", "garbage\n", "\n"]:
            self.h.line(line)
        snap = self.h.snapshot()
        self.assertIsNone(snap["module_responding"])
        self.assertEqual(snap["readings_per_sec"], 0.0)


class DiagnosticsTest(unittest.TestCase):
    def test_includes_health(self):
        h = sr.RadarHealth(clock=FakeClock())
        data = sr.diagnostics(True, h)
        for key in ("radar_connected", "readings_per_sec", "motion_readings",
                    "max_raw_speed", "module_responding", "module_uptime"):
            self.assertIn(key, data)


class ParseReadingNoMinimumTest(unittest.TestCase):
    def test_min_speed_zero(self):
        self.assertIsNone(sr.parse_reading("0.0\n", 0))
        self.assertIsNone(sr.parse_reading("0.27\n", 0))  # rounds to 0
        self.assertEqual(sr.parse_reading("-3.4\n", 0), -3)


if __name__ == "__main__":
    unittest.main()
