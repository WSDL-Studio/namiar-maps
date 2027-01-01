"""Motion interpolation must preserve nulls, phase and the original hourly axis."""
from datetime import datetime, timezone
from io import BytesIO
import json
import unittest
from unittest.mock import patch

import numpy as np
from PIL import Image

import motion
import motion_pack as pack
from publication import digest, iso

T = datetime(2026, 12, 31, tzinfo=timezone.utc)
H = pack.HOUR


def patch_at(col):
    y, x = np.indices((160, 200))
    spot = (100*np.exp(-((y-80)**2+(x-col)**2)/150)).astype(np.uint8)
    return dict(total=1+spot, rain=np.full_like(spot, 31), snow=np.full_like(spot, 71),
                cloudCover=1+spot, cloudDepth=1+spot)


def decode(raw):
    return np.array(Image.open(BytesIO(raw)))


class MotionTest(unittest.TestCase):
    def test_motion_and_phase(self):
        for minute, images in motion.moved(patch_at(70), patch_at(94), 4):
            expected = 70+minute*.4
            for key in ("total", "cloudCover", "cloudDepth"):
                pixels = decode(images[key])
                self.assertLessEqual(abs(pixels[80].argmax()-expected), 2)
                self.assertGreater(pixels.max(), 90)
            self.assertEqual(decode(images["rain"])[80, int(expected)], 31)
            self.assertEqual(decode(images["snow"])[80, int(expected)], 71)
            self.assertEqual(decode(images["snow"])[0, 0], 0)

    def test_no_data_and_stationary(self):
        a = patch_at(80)
        a["total"][20, 20] = 0
        a.pop("cloudDepth")
        (minute, images), = motion.moved(a, a, 2)
        self.assertEqual(minute, 30)
        self.assertEqual(decode(images["total"])[20, 20], 0)
        self.assertNotIn("cloudDepth", images)
        self.assertEqual(decode(images["total"])[80, 80], 101)
        self.assertEqual(decode(images["cloudCover"])[0, 0], 1)

    def test_amount_weighted_phase(self):
        a, b = patch_at(80), patch_at(80)
        for row, total, snow in ((a, 21, 101), (b, 61, 1)):
            row["total"].fill(total)
            row["snow"].fill(snow)
            row["rain"].fill(102-snow)
        (_, images), = motion.moved(a, b, 2)
        self.assertEqual(decode(images["total"])[0, 0], 46)
        self.assertEqual(decode(images["snow"])[0, 0], 11)
        self.assertEqual(decode(images["rain"])[0, 0], 91)

    def test_limit_and_sharing(self):
        def fake(a, b, steps):
            for i in range(1, steps):
                yield 60*i//steps, {"total": b"test"}

        sky = dict(runTime=iso(T), revision="b"*64, timelineRevision="a"*64)
        with patch.object(motion, "moved", fake):
            raw = pack.pack(sky, [(T+i*H, {}) for i in range(27)], T, None)
            meta = json.loads(raw[:pack.HEADER])
            self.assertEqual(len(meta["terms"]), 48)
            self.assertEqual(meta["terms"][0][0], iso(T+H/4))
            self.assertEqual(meta["terms"][36][0], iso(T+12.5*H))
            self.assertEqual(meta["terms"][-1][0], iso(T+23.5*H))
            self.assertEqual(meta["terms"][-1][1]["total"], [pack.HEADER, 4, digest(b"test")])
            self.assertEqual(raw[pack.HEADER:], b"test")
            with self.assertRaises(ValueError):
                pack.pack(sky, [(T, {}), (T+2*H, {})], T, None)

    def test_exclude_mixed_runs_and_missing_sky(self):
        times = [iso(T+i*H) for i in (4, 5, 6)]
        layers = [dict(id=k, frames=[dict(validTime=t) for t in times]) for k in ("total", "rain", "snow")]
        doc = dict(revision="a"*64, runTime=iso(T), runs=[dict(runTime=iso(T), segment="hourly", layers=layers)])
        sky = dict(timeline=doc, runTime=iso(T), timelineRevision=doc["revision"],
                   terms=[dict(validTime=times[0], runTime=iso(T), cloudCover={}),
                          dict(validTime=times[1], runTime=iso(T-3*H), cloudCover={})])
        self.assertEqual([t for t, _ in pack.sources(sky, T+3*H)], [T+4*H])
        with self.assertRaises(ValueError):
            pack.sources(sky, T+7*H)
