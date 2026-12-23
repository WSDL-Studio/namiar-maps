"""Offline contract and projection checks. No external files or credentials."""
import datetime as dt
import hashlib
from pathlib import Path
import tempfile
import unittest

import h5py
import numpy as np

import convert as c
from radar import encode_rate, png_grey_read

NOW = dt.datetime(2026, 12, 16, 11, 0, tzinfo=dt.UTC)
MARKERS = dict(nodata=-9999000., undetect=-8888000., gain=1., offset=0.)


def fixture(root, kind="DBZH", time="1100", empty=False):
    path = root / f"OPERA@20261216T{time}@0@{kind}.h5"
    step = 1000 if kind == "DBZH" else 2000
    height, width = 4400000 // step, 3800000 // step
    with h5py.File(path, "w") as f:
        f.create_group("what").attrs.update(object="COMP", source="ORG:247",
                                             date="20261216", time=time + "00")
        f.create_group("where").attrs.update(projdef=c.NATIVE, xscale=step, yscale=step,
             xsize=width, ysize=height, UL_lon=-39.5357864125, UL_lat=67.0228327624)
        group = f.create_group("dataset1")
        group.create_group("what").attrs["product"] = "MAX" if kind == "DBZH" else "PPI"
        layer = group.create_group("data1")
        layer.create_group("what").attrs.update(**MARKERS, quantity=kind)
        data = layer.create_dataset("data", (height, width), chunks=(64, 64),
                                    dtype="f4", fillvalue=MARKERS["nodata"] if empty else MARKERS["undetect"])
        if kind == "DBZH" and not empty:
            # Expected ODIM row/column for three output pixel centres across the crop.
            data[2480, 2507] = 0.
            data[2312, 2235] = 30.5
            data[2812, 2795] = MARKERS["nodata"]
    return path


class OperaTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.out = self.root / "sample"

    def test_dbz_markers_are_distinct_from_zero_and_negative_echo(self):
        raw = np.array([MARKERS["nodata"], MARKERS["undetect"], -40, -1, 0, 30.5, 95, np.nan])
        self.assertEqual(c.encode(raw, MARKERS, "DBZH").tolist(), [0, 1, 2, 64, 66, 127, 255, 0])

    def test_scale_does_not_change_raw_markers(self):
        md = dict(MARKERS, gain=.5, offset=-32.)
        raw = np.array([MARKERS["nodata"], MARKERS["undetect"], 1., 64.])
        self.assertEqual(c.encode(raw, md, "DBZH").tolist(), [0, 1, 3, 66])

    def test_rate_matches_existing_encoder(self):
        values = [0., .001, .01, .1, 1., 3.5, 12., 51., 100., 500.]
        self.assertEqual(c.encode(np.array(values), MARKERS, "RATE").tolist(),
                         [encode_rate(x) for x in values])
        with self.assertRaises(ValueError):
            c.encode(np.array([-2.]), MARKERS, "RATE")

    def test_projection_and_bundle(self):
        db, rate = fixture(self.root), fixture(self.root, "RATE")
        first = fixture(self.root, time="1050")
        result = c.export([rate, db, first], self.out, NOW)
        echo, rain = result["layers"]
        self.assertTrue(result["previewOnly"])
        self.assertEqual([echo["unit"], rain["unit"]], ["dBZ", "mm/h"])
        self.assertEqual(rain["grid"]["encoding"], "log-rate-v1")
        self.assertEqual(echo["grid"]["encoding"], "linear-dbz-v1")
        self.assertEqual([f["observedAt"] for f in echo["frames"]],
                         ["2026-12-16T10:50:00Z", "2026-12-16T11:00:00Z"])
        self.assertEqual(len(list((self.out / "frames").iterdir())), 2)
        frame = echo["frames"][0]
        png = (self.out / frame["path"]).read_bytes()
        self.assertEqual(len(png), frame["size"])
        self.assertEqual(hashlib.sha256(png).hexdigest(), frame["sha256"])
        w, h, raw = png_grey_read(png)
        self.assertEqual((w, h), (1024, 1024))
        self.assertEqual([raw[y*w+x] for x, y in [(512,512), (261,315), (762,874), (0,0)]],
                         [66, 127, 0, 1])
        with self.assertRaisesRegex(ValueError, "new output"):
            c.export([db], self.out, NOW)

    def test_refuse_bad_inputs_without_leaving_partial_output(self):
        db = fixture(self.root)
        rate = fixture(self.root, "RATE")
        with h5py.File(rate, "r+") as f:
            f["dataset1/data1/what"].attrs["quantity"] = "DBZH"
        with self.assertRaisesRegex(ValueError, "product mismatch"):
            c.export([db, rate], self.out, NOW)
        self.assertFalse(self.out.exists())

    def test_time_guards(self):
        db = fixture(self.root)
        for items in ([db, db], [fixture(self.root, time="1105")],
                      [fixture(self.root, time="1059")], [db, fixture(self.root, time="0800")]):
            with self.assertRaises(ValueError):
                c.export(items, self.out, NOW)
        with h5py.File(db, "r+") as f:
            f["what"].attrs["time"] = "105500"
        with self.assertRaisesRegex(ValueError, "observation time mismatch"):
            c.export([db], self.out, NOW)

    def test_empty_coverage_and_shifted_origin(self):
        db = fixture(self.root, empty=True)
        with self.assertRaisesRegex(c.NoCoverage, "no coverage"):
            c.export([db], self.out, NOW)
        with h5py.File(db, "r+") as f:
            f["where"].attrs["UL_lon"] = 0.
        with self.assertRaisesRegex(ValueError, "origin"):
            c.export([db], self.out, NOW)


if __name__ == "__main__":
    unittest.main()
