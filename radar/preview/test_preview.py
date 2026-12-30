import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import numpy as np

import icon
import publication
import storm

T = datetime(2026, 12, 31, 23, 55, tzinfo=timezone.utc)


def scans():
    result = []
    for i in range(4):
        a = np.ones((1024, 1024), np.uint8)
        a[510:513, 507+2*i:510+2*i] = 156
        result.append(a)
    return result


def flash(age=1):
    lon, lat = storm.PROJ.transform(2500, 500, direction="INVERSE")
    return dict(id=17, observedAt=storm.iso(T-timedelta(seconds=age)), lon=lon, lat=lat, filterScore=0)


class Tests(unittest.TestCase):
    def test_motion_and_tolerance(self):
        c, = storm.cells(scans(), [flash()], T, T+timedelta(seconds=2))
        self.assertEqual(c["motion"], dict(bearingDeg=90, speedKmh=24, spanSeconds=600))
        self.assertEqual((c["peakDbz"], c["areaKm2"]), (45, 9))

    def test_missing_radar_or_ambiguous_continuation_hides_arrow(self):
        a = scans()
        a[-1][509, 513] = 0
        self.assertIsNone(storm.cells(a, [flash()], T, T)[0]["motion"])
        a = scans()
        a[-2][514:517, 511:514] = 160
        self.assertIsNone(storm.cells(a, [flash()], T, T)[0]["motion"])

    def test_quality_window_duplicates_and_tie(self):
        bad = [flash(), flash(), dict(flash(), id=18, filterScore=1), dict(flash(0), id=19),
               dict(flash(601), id=20), dict(flash(150), id=21)]
        self.assertEqual(storm.cells(scans(), bad, T, T), [])
        for s in (-301, 3):
            with self.assertRaises(ValueError):
                storm.cells(scans(), [], T, T+timedelta(seconds=s))

    def test_noise_and_clear(self):
        a = scans()
        a[-1][510, 513] = 155
        self.assertEqual(storm.cells(a, [flash()], T, T), [])
        self.assertEqual(storm.cells(a, [], T, T), [])

    def test_freshness_is_rechecked_before_commit(self):
        for day in range(7):
            t = T+timedelta(days=day)
            with patch.object(storm, "now", return_value=t+timedelta(seconds=600)):
                storm.fresh(t, t-timedelta(seconds=300))
                with self.assertRaises(ValueError):
                    storm.fresh(t, t-timedelta(seconds=301))
            with patch.object(icon, "now", return_value=t+timedelta(seconds=23401)):
                with self.assertRaises(ValueError):
                    icon.check(dict(runTime=icon.iso(t)))

    def test_phase_speed_and_direction(self):
        z = np.zeros(3)
        v = np.array([4., 0, -1])
        fields = [v, v/2, z, z, v/2]
        c = dict(icon.codes([z]*5, fields, np.array([1., 0, 0]), z, z+3))
        self.assertEqual(c["total"].tolist(), [41, 1, 0])
        self.assertEqual(c["rain"].tolist(), [51, 0, 0])
        self.assertEqual(c["snow"].tolist(), [51, 0, 0])
        self.assertEqual(c["speed"].tolist(), [5, 1, 1])
        self.assertEqual(c["from"].tolist(), [181, 0, 0])
        self.assertEqual(c["gust"].tolist(), [13]*3)

    def test_wrong_grib(self):
        with self.assertRaises(ValueError):
            icon.decode(b"invalid", "U_10M", 1, T)

    def test_failed_verification_never_switches_index(self):
        class Broken:
            def verify(self, ref, files):
                raise ValueError("integrity")
        files = {}
        ref = publication.frame(b"data", "png", files)
        with self.assertRaisesRegex(ValueError, "integrity"):
            publication.publish(Broken(), dict(layers=[dict(frames=[ref])]), files, None, icon.check)
