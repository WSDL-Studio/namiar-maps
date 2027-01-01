import io
import struct
import unittest
from datetime import datetime, timezone

import numpy as np
from PIL import Image

import icon
import snow_limit as snow
from publication import iso

BASE = datetime(2027, 1, 1, 18, tzinfo=timezone.utc)
H = icon.HOUR


def group(offset, leads, segment="hourly"):
    run = BASE+offset*H
    frames = [dict(runTime=iso(run), validTime=iso(run+h*H)) for h in leads]
    return dict(segment=segment, runTime=iso(run), layers=[dict(frames=frames)])


def sample(count=2):
    sections = []
    for n, length in [(1, 21), (3, 35), (4, 34), (5, 25), (6, 96082), (7, 5)]:
        data = bytearray(length)
        data[:5] = length.to_bytes(4) + bytes([n])
        if n == 1:
            data[6] = 78
            data[12:19] = icon.clock(BASE)
        if n == 3:
            data[:] = bytes.fromhex("000000230300000bba60000000650600003e01832c1507fbc73eb384139890094d2c60")
        if n == 4:
            data[9:11] = bytes([1, 204])
            data[21], data[22], data[28] = 60, 4, 101
        if n == 5:
            data[5:] = struct.pack(">IHfHHBBBBH", count, 42, -25, 0, 0, 0, 0, 14, 32, 128)
        if n == 6:
            data[6], data[-1] = 128, 1
        sections.append(data)
    tail = b"".join(sections)+b"7777"
    return b"GRIB"+bytes([0, 0, 0, 2])+(16+len(tail)).to_bytes(8)+tail


class SnowLimitTest(unittest.TestCase):
    def test_bitmap(self):
        field = icon.decode(sample(), "SNOWLMT", 1, BASE)
        self.assertEqual(list(field[[0, -1]]), [-25, -25])
        self.assertTrue(np.isnan(field[1:-1]).all())
        with self.assertRaisesRegex(ValueError, "bitmap count"):
            icon.decode(sample(3), "SNOWLMT", 1, BASE)

    def test_null_and_sea_level(self):
        image = snow.png(np.array([[np.nan, -501, -500, 0, 1500, 5850, 5851]]))
        self.assertEqual(np.asarray(Image.open(io.BytesIO(image)))[0].tolist(), [0, 0, 1, 21, 81, 255, 0])

    def test_timeline_and_cache(self):
        doc = dict(schemaVersion=3, runTime=iso(BASE), revision="a"*64,
                   runs=[group(-3, range(1, 8)), group(0, range(3, 49)), group(0, range(51, 73, 3), "extended")])
        wanted = snow.terms(doc, BASE+3*H)
        self.assertEqual(len(wanted), 57)
        self.assertEqual(wanted[0], (BASE-3*H, BASE))
        self.assertEqual(wanted[3], (BASE, BASE+3*H))
        self.assertEqual(wanted[-1], (BASE, BASE+72*H))
        frames = {k: b"png" for k in wanted}
        data = snow.pack(doc, frames)
        self.assertEqual(snow.previous(data, BASE), frames)
        with self.assertRaises(ValueError):
            snow.previous(data[:-1], BASE)
        with self.assertRaises(ValueError):
            snow.previous(data, BASE-3*H)
        with self.assertRaises(ValueError):
            snow.terms(doc, BASE+7*H)
