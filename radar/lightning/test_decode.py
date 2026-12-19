"""Synthetic LFL ARC fixtures. No account or real data required."""
from hashlib import md5
from io import BytesIO
import unittest
from zipfile import ZipFile

import h5py
import numpy as np

from decode import decode, WARNINGS

BODY = "test-LI-2-LFL--FD--CHK-BODY.nc"
TRAILER = "test-LI-2-LFL--FD--CHK-TRAIL.nc"


def package(change=None, corrupt=False):
    archive = BytesIO()
    entries = []
    with ZipFile(archive, "w") as z:
        for name in (BODY, TRAILER):
            buf = BytesIO()
            with h5py.File(buf, "w") as f:
                for key, value in dict(product_id="LI-2-LFL-x-FD", platform="MTI1", environment="OPE",
                                       time_coverage_start="20261218223003", time_coverage_end="20261218224003",
                                       repeat_cycle_in_day="0136", date_created="20261218224017").items():
                    f.attrs[key] = np.bytes_(value)
                if name == TRAILER:
                    f["available_body_chunks"] = [BODY.encode()]
                else:
                    for key in WARNINGS:
                        f[key] = np.int8(0)
                    f["truncated_flashes"] = np.array([], "u2")
                    f["flash_id"] = np.array([3, 5, 7], "u4")
                    f["flash_time"] = np.array([850948207.125, 850948202.727, 850948207.125], "f8")
                    f["flash_time"].attrs["units"] = np.bytes_("seconds since 2000-01-01 00:00:00.0")
                    f["flash_time"].attrs["time_standard"] = np.bytes_("UTC")
                    for key, raw, unit in (("latitude", [19000, 18500, 17000], "degrees_north"),
                                           ("longitude", [6500, 7000, 5000], "degrees_east")):
                        f[key] = np.array(raw, "i2")
                        f[key].attrs["units"] = np.bytes_(unit)
                        f[key].attrs["scale_factor"] = np.array([0.0027], "f4")
                        f[key].attrs["add_offset"] = 0.
                        f[key].attrs["_FillValue"] = -32767
                    f["flash_filter_confidence"] = np.array([250, 0, 13], "u1")
                    f["flash_filter_confidence"].attrs["scale_factor"] = np.float32(.004)
                    f["flash_filter_confidence"].attrs["add_offset"] = 0.
                    f["flash_filter_confidence"].attrs["_FillValue"] = 255
                if change:
                    change(f, name)
            raw = buf.getvalue()
            digest = md5(raw, usedforsecurity=False).hexdigest()
            z.writestr(name, raw)
            entries.append(f"<dataObject><format>NetCDF</format><path>{name}</path><size>{len(raw)}</size>"
                           f'<checksum algorithm="md5">{0 if corrupt else digest}</checksum></dataObject>')
        z.writestr("manifest.xml", '<root xmlns="urn:test"><dataSection>' +
                   "".join(entries) + "</dataSection></root>")
    archive.seek(0)
    return archive


class TestLightning(unittest.TestCase):
    def test_times_selection_score_and_order(self):
        doc = decode(package())
        self.assertTrue(doc["previewOnly"])
        self.assertEqual(doc["sourceCount"], 3)
        self.assertEqual(doc["state"], "detections")
        a, b = doc["flashes"]
        self.assertEqual([a["id"], b["id"]], [5, 3])
        self.assertEqual(a["observedAt"], "2026-12-18T22:30:02.727Z")
        self.assertEqual(b["observedAt"], "2026-12-18T22:30:07.125Z")
        self.assertEqual((a["filterScore"], b["filterScore"]), (0, 1))
        self.assertAlmostEqual(a["lat"], 49.95, places=5)
        self.assertAlmostEqual(a["lon"], 18.9, places=5)

    def test_identical_timestamps_are_distinct(self):
        rows = decode(package(), (-180, -90, 180, 90))["flashes"]
        self.assertEqual([x["id"] for x in rows], [5, 3, 7])
        self.assertEqual(rows[2]["filterScore"], .052)

    def test_empty_selection_does_not_certify_coverage(self):
        d = decode(package(), (1, 1, 2, 2))
        self.assertEqual(d["state"], "no_detections")
        self.assertFalse(d["coverageVerified"])
        self.assertEqual(d["flashes"], [])

    def test_warning_overrides_empty_region(self):
        for key in WARNINGS:
            def flag(f, name):
                if name == BODY:
                    f[key][()] = 1
            doc = decode(package(flag), (1, 1, 2, 2))
            self.assertEqual(doc["state"], "degraded")
            self.assertEqual(doc["warnings"], [key])

    def test_bad_values_are_not_silently_removed(self):
        for key, value in [("latitude", -32767), ("longitude", -32767), ("flash_filter_confidence", 255),
                           ("flash_time", float("nan")), ("flash_time", 0), ("flash_id", 5)]:
            def replace(f, name):
                if name == BODY:
                    f[key][0] = value
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                decode(package(replace))

    def test_mismatch_and_wrong_product(self):
        for key in ["product_id", "platform", "time_coverage_start", "time_coverage_end"]:
            def replace(f, name):
                if name == TRAILER:
                    f.attrs[key] = np.bytes_("other")
            with self.subTest(key=key), self.assertRaises(ValueError):
                decode(package(replace))

    def test_checksum(self):
        with self.assertRaisesRegex(ValueError, "checksum"):
            decode(package(corrupt=True))

    def test_time_ties_after_millisecond_rounding(self):
        def near(f, name):
            if name == BODY:
                f["flash_time"][2] -= .0002
        rows = decode(package(near), (-180, -90, 180, 90))["flashes"]
        self.assertEqual(rows[1]["observedAt"], rows[2]["observedAt"])
        self.assertEqual([x["id"] for x in rows], [5, 3, 7])

    def test_bad_bounds(self):
        with self.assertRaisesRegex(ValueError, "bounding"):
            decode(package(), (10, 0, 2, 3))

    def test_missing_body_reference(self):
        def replace(f, name):
            if name == TRAILER:
                f["available_body_chunks"][0] = b"other"
        with self.assertRaisesRegex(ValueError, "body missing"):
            decode(package(replace))


if __name__ == "__main__":
    unittest.main()
