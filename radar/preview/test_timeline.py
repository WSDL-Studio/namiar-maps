import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import numpy as np
import icon
import timeline as tl
from publication import encode, iso, timestamp

T = datetime(2026, 12, 31, tzinfo=timezone.utc)
H = icon.HOUR


def part(hour, start=1, stop=24):
    run = T + hour*H
    layers = [dict(id=k, frames=[dict(runTime=iso(run), validTime=iso(run+h*H))
              for h in range(start, stop+1, 3 if start == 51 else 1)]) for k in icon.FIELDS]
    return tl.group(dict(runTime=iso(run), layers=layers), "extended" if start == 51 else "hourly",
                    iso(run + 3*H + H/6))


class Timeline(unittest.TestCase):
    def test_week_of_rotations(self):
        groups = []
        for hour in range(-48, 168):
            run = hour - 4
            if run % 3 == 0:
                groups.extend([part(run), part(run, 25, 48)])
                if run % 6 == 0:
                    groups.append(part(run, 51, 72))
            groups = tl.select(groups, T+hour*H)
            if hour < 0:
                continue
            terms = {}
            for g in groups:
                for f in g["layers"][0]["frames"]:
                    t = (timestamp(f["validTime"])-T)//H
                    self.assertLessEqual(timestamp(g["publishedAt"]), T+t*H)
                    if g["segment"] == "hourly":
                        self.assertNotIn(t, terms)
                        terms[t] = t-(timestamp(g["runTime"])-T)//H
            self.assertEqual(sorted(t for t in terms if t < hour), list(range(hour-24, hour)))
            self.assertTrue(all(terms[t] in (4, 5, 6) for t in range(hour-24, hour)))
            self.assertEqual(max(terms), run-run%3+48)
            self.assertFalse(tl.missing(groups, T+(run-run%6)*H, 72))
            self.assertLessEqual(len(groups), 32)

    def test_gap_and_no_backfill(self):
        a = tl.select([part(0)], T+7*H)
        self.assertEqual(a[0]["layers"][0]["frames"][0]["validTime"], iso(T+4*H))
        b = tl.select([part(-3), part(0)], T+7*H)
        self.assertEqual(b[0]["layers"][0]["frames"][-1]["validTime"], iso(T+3*H))
        self.assertEqual(tl.select([part(0, 51, 72)], T+10*H), [])
        with self.assertRaises(ValueError):
            tl.select([part(3)], T+5*H)

    def test_base_reused_and_conditional_write(self):
        g = part(0)
        base = dict(runTime=g["runTime"], generatedAt=g["publishedAt"], revision="a"*64, layers=g["layers"])
        class Bucket:
            prefix = "icon-eu/"
            writes = 0

            def put(self, key, data, tag):
                assert key == tl.KEY and tag == "existing"
                self.data = data
                self.writes += 1

            def get(self, key):
                return (encode(base), "base") if key.endswith("manifest.json") else (self.data, "v3")
        b = Bucket()
        with patch.object(tl, "now", return_value=T+4*H), patch.object(icon, "now", return_value=T+4*H):
            doc, tag = tl.commit(b, base, None, "existing", [g])
            tl.commit(b, base, doc, tag, [g])
            self.assertEqual(b.writes, 1)
            self.assertEqual(json.loads(b.data)["schemaVersion"], 3)

    def test_three_hour_gust_and_accumulation(self):
        def read(k, h):
            v = (9 if h == 49 else 2) if k == "VMAX_10M" else h if k in ("TOT_PREC", "RAIN_GSP") else 0
            return np.full((2, 2), v, np.float32)
        with (patch.object(icon, "target", return_value=np.s_[:]),
              patch.object(icon, "decode", side_effect=lambda raw, *_: raw)):
            doc, files = icon.build(T, read, 48, 72)
        for layer in doc["layers"]:
            self.assertEqual(len(layer["frames"]), 8)
            start, end = layer["frames"][0], layer["frames"][-1]
            self.assertEqual(end["validTime"], iso(T+72*H))
            if layer["id"] in ("total", "gust"):
                self.assertEqual(start["intervalStart"], iso(T+48*H))
                with icon.Image.open(icon.io.BytesIO(files[start["path"]])) as image:
                    self.assertEqual(image.getpixel((0, 0)), 37 if layer["id"] == "gust" else 36)
