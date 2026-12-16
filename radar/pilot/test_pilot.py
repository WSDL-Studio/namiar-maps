"""Synthetic ODIM fixtures only. No requests, deployment or R2 credentials."""
import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import h5py
import pilot

NOW = pilot.stamp("202612160905")


def fixture(kind="DBZH", quantity=None):
    raw = io.BytesIO()
    with h5py.File(raw, "w") as f:
        def attrs(key, **data):
            a = f.require_group(key).attrs
            for k, v in data.items():
                a[k] = pilot.np.bytes_(v) if isinstance(v, str) else v
        attrs("what", object="COMP", date="20261216", time="090500")
        sri = kind == "SRI"
        shape = (800, 800) if sri else (4400, 3800)
        attrs("where", xsize=shape[1], ysize=shape[0], UL_lon=19., UL_lat=50.,
              xscale=1000., yscale=1000.,
              projdef=("+proj=aeqd" if sri else "+proj=laea") + " +lon_0=19 +lat_0=50 +ellps=WGS84")
        attrs("dataset1/what" if sri else "dataset1/data1/what",
              quantity=quantity or ("RATE" if sri else "DBZH"), nodata=-2, undetect=-1,
              offset=-2., gain=0.5)
        grid = f.create_dataset("dataset1/data1/data", shape=shape, chunks=(16, 16),
                                dtype="i2", fillvalue=-2)
        grid[0, :3] = [-1, 0, 20]
    return raw.getvalue()


class Pilot(unittest.TestCase):
    def test_sri_and_dbzh_nodata_undetect_zero(self):
        points = {"dry": (19.001, 49.999), "zero": (19.02, 49.999), "echo": (19.033, 49.999),
                  "hole": (19.05, 49.999), "outside": (18., 49.)}
        for product in ("DBZH", "SRI"):
            with patch.object(pilot, "POINTS", points):
                self.assertEqual(pilot.decode(fixture(product), product, NOW),
                                 {"dry": "undetect", "zero": -2., "echo": 8.})

    def test_wrong_units_and_bad_time(self):
        with self.assertRaisesRegex(ValueError, "quantity"):
            pilot.decode(fixture(quantity="RATE"), "DBZH", NOW)
        with self.assertRaisesRegex(ValueError, "timestamp"):
            pilot.decode(fixture(), "DBZH", NOW + 300)

    def test_freshness_and_units(self):
        frames = {k: {"time": NOW, "points": {"p": "undetect"}} for k in pilot.PRODUCTS}
        self.assertEqual(pilot.pick(frames, "p", NOW + 600), {"rate": "SRI", "echo": "DBZH"})
        for t in (NOW + 601, NOW - 1):
            self.assertEqual(pilot.pick(frames, "p", t), {"rate": None, "echo": None})
        frames["SRI"]["points"].clear()
        self.assertEqual(pilot.pick(frames, "p", NOW)["rate"], "RATE")
        frames["RATE"]["time"] -= 720
        self.assertEqual(pilot.pick(frames, "p", NOW), {"echo": "DBZH", "rate": None})

    def test_failed_or_older_scan_does_not_replace_valid_frame(self):
        frames = {"DBZH": {"time": NOW, "etag": "1"}}
        with patch.object(pilot, "get", return_value=b"broken") as request:
            pilot.update(frames, "DBZH", (NOW - 1, "url", "2"))
            pilot.update(frames, "DBZH", (NOW, "url", "1"))
            request.assert_not_called()
            with self.assertRaises(OSError):
                pilot.update(frames, "DBZH", (NOW, "url", "2"))
            request.assert_called_once()
            self.assertEqual(frames["DBZH"]["etag"], "1")

    def test_midnight_and_future(self):
        now = pilot.stamp("202612160001")
        def listing(url):
            day = "2026/12/16" if "/16/" in url else "2026/12/15"
            t = "20261216T0005" if "/16/" in url else "20261215T2355"
            return (f'<ListBucketResult xmlns="urn:s3"><IsTruncated>false</IsTruncated>'
                    f'<Contents><Key>{day}/OPERA/COMP/OPERA@{t}@0@DBZH.h5</Key></Contents>'
                    '</ListBucketResult>').encode()
        with patch.object(pilot, "get", side_effect=listing):
            self.assertEqual(pilot.opera(now)["DBZH"][0], now - 360)

    def test_imgw_server_controls_names_only(self):
        names = ["2026121609050000dBR.sri.h5", "2026121609100000dBR.sri.h5", "../file.h5"]
        with patch.object(pilot, "get", return_value=json.dumps([
                {"file": n, "url": "https://example.org"} for n in names])):
            self.assertEqual(pilot.imgw(NOW), (NOW, pilot.IMGW + pilot.SRI_PATH + names[0], None))

    def test_isolated_failures_and_backoff(self):
        state = {"next": {}, "frames": {}}
        limited = HTTPError("url", 429, "", {"Retry-After": "1200"}, None)
        with patch.object(pilot, "opera", side_effect=limited) as op, \
                patch.object(pilot, "imgw", return_value=(NOW, "url", None)), \
                patch.object(pilot, "get", return_value=fixture("SRI")), \
                patch.object(pilot.time, "time", return_value=NOW):
            row = pilot.sample(state, NOW)
            self.assertIn("SRI", row["frames"])
            self.assertIn("opera", row["errors"])
            self.assertIn("DEV", row["errors"])
            pilot.sample(state, NOW + 600)
            op.assert_called_once()


if __name__ == "__main__":
    unittest.main()
