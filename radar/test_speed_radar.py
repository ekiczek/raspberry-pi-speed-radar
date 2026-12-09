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


if __name__ == "__main__":
    unittest.main()
