import unittest
from urllib.error import HTTPError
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
    def test_only_a_missing_new_directory_can_wait_for_the_next_poll(self):
        for status, age, minutes, expected in [
            (404, 5, 23, None), (404, None, 23, HTTPError), (404, 8, 23, ValueError),
            (404, 6, 60, HTTPError), (403, 5, 23, HTTPError), (503, 5, 23, HTTPError),
        ]:
            at = T.replace(hour=17, minute=0) + timedelta(minutes=minutes)
            old = {"runTime": icon.iso(at.replace(minute=0) - timedelta(hours=age))} if age else None
            error = HTTPError("directory", status, "unavailable", {}, None)
            with (self.subTest(status=status, age=age, minutes=minutes),
                  patch.object(icon, "Store") as store,
                  patch.object(icon, "now", return_value=at),
                  patch.object(icon, "current", return_value=(old, None)),
                  patch.object(icon, "get", side_effect=error),
                  patch.object(icon, "publish") as publish):
                if expected:
                    with self.assertRaises(expected):
                        icon.main()
                else:
                    icon.main()
                store.return_value.put.assert_not_called()
                publish.assert_not_called()

    def test_same_run_input_two_grids(self):
        import regional
        grids = []

        def write():
            grids.append((publication.ROOT, icon.GRID))
            self.assertEqual(icon.get("test"), b"verified input")

        with patch.object(icon, "get", return_value=b"verified input") as read:
            regional.dual(write, icon)
            read.assert_called_once()
        self.assertEqual(grids[0], ("dev/weather/", icon.GRID))
        root, grid = grids[1]
        self.assertEqual(root, "dev/weather/regional/")
        self.assertEqual((grid["width"], grid["height"]), (464, 480))
        self.assertAlmostEqual(grid["x0"] + 64 * grid["dx"], icon.GRID["x0"])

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

    def test_existing_icon_target_allows_retries_and_blocks_rollback(self):
        run = T.replace(hour=21, minute=0)
        with (patch.object(icon, "Store") as factory,
              patch.object(icon, "now", return_value=T),
              patch.object(icon, "get", return_value=b"PT024H00M.grib2"),
              patch.object(icon, "build", return_value=({}, {})) as build,
              patch.object(icon, "publish") as publish):
            store = factory.return_value
            store.prefix = "dev/weather/icon-eu/"
            for offset in (-3, 0, 3):
                with self.subTest(offset=offset):
                    store.reset_mock()
                    build.reset_mock()
                    publish.reset_mock()
                    previous = publication.encode({"runTime": icon.iso(run + offset * icon.HOUR)})
                    store.get.side_effect = [(None, None), (previous, "target-etag")]
                    if offset > 0:
                        with self.assertRaisesRegex(ValueError, "older target"):
                            icon.main()
                        store.put.assert_not_called()
                        build.assert_not_called()
                        publish.assert_not_called()
                    else:
                        icon.main()
                        store.put.assert_called_once_with(
                            "target.json", publication.encode({"runTime": icon.iso(run), "startedAt": icon.iso(T)}), "target-etag")
                        self.assertEqual(build.call_args.args[0], run)
                        publish.assert_called_once_with(store, {}, {}, None, icon.check)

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
