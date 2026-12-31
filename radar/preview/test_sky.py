from datetime import datetime, timezone
from io import BytesIO
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import sky
from publication import iso

T = datetime(2026, 12, 31, tzinfo=timezone.utc)
H = sky.icon.HOUR


def sample(base):
    def group(run, segment, leads):
        frames = [dict(validTime=iso(run+h*H)) for h in leads]
        return dict(runTime=iso(run), segment=segment, layers=[dict(frames=frames)])
    return dict(schemaVersion=3, runTime=iso(base), runs=[
        group(base-3*H, "hourly", range(1, 4)),
        group(base, "hourly", range(4, 49)),
        group(base-base.hour%6*H, "extended", range(51, 73, 3))])


class Sky(unittest.TestCase):
    def test_week_of_aligned_cycles(self):
        for h in range(0, 168, 3):
            run = T+h*H
            rows = sky.terms(sample(run), run+3*H)
            targets = [r+i*H for r, i in rows]
            self.assertEqual(len(targets), len(set(targets)))
            self.assertEqual(targets[:45], [run+i*H for i in range(4, 49)])
            self.assertEqual(targets[-1], run+(72-run.hour%6)*H)
            with self.assertRaises(ValueError):
                sky.terms(sample(run), run+7*H)

    def test_cloud_and_categorical_encoding(self):
        for k, values in [("cloudCover", [0, 10.1, 100]), ("weatherCode", [0, 95, 96])]:
            array = np.zeros((400, 400), dtype=float)
            array[0, :3] = values
            with Image.open(BytesIO(sky.raster(k, array))) as tile:
                self.assertEqual(tile.mode, "L")
                self.assertEqual(np.array(tile)[0, :3].tolist(), [round(v)+1 for v in values])
            for bad in [np.nan, -1, 101, 95.1 if k == "weatherCode" else 105]:
                array[0, 0] = bad
                with self.assertRaises(ValueError):
                    sky.raster(k, array)

    def test_depth_range_and_missing_field(self):
        a = np.zeros((400, 400))
        a[0, :3] = [0, .35, 1]
        with Image.open(BytesIO(sky.raster("cloudDepth", a))) as tile:
            self.assertEqual(list(np.asarray(tile)[0, :3]), [1, 36, 101])
        with self.assertRaises(ValueError):
            sky.raster("cloudDepth", a*1.1)

        def read(run, name, lead):
            if name == "CLDEPTH":
                raise ValueError("unavailable")
            return a*0

        with patch.object(sky.icon, "decode", side_effect=lambda raw, *_: raw), patch.object(
                sky.icon, "target", return_value=np.s_[:]):
            rows, _ = sky.build(sample(T), T+3*H, read)
        self.assertEqual(len(rows), 53)
        self.assertTrue(all("cloudCover" in r and "weatherCode" in r and "cloudDepth" not in r for r in rows))

    def test_only_identical_cycles_can_reuse_a_frame(self):
        doc = sample(T)
        doc["runs"] = [doc["runs"][1]]
        doc["runs"][0]["layers"][0]["frames"] = [dict(validTime=iso(T+6*H))]
        prior = dict(terms=[dict(runTime=iso(T-3*H), validTime=iso(T+6*H))])
        with patch.object(sky.icon, "decode", side_effect=lambda raw, *_: raw), \
                patch.object(sky.icon, "target", return_value=np.s_[:]):
            rows, files = sky.build(doc, T+3*H, lambda *_: np.zeros((400, 400)), prior)
        self.assertEqual(rows[0]["runTime"], iso(T))
        self.assertTrue(files)
        self.assertEqual(sky.build(doc, T+3*H, None, dict(terms=rows)), (rows, {}))
