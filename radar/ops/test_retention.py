import datetime as dt
import unittest
from unittest.mock import Mock, patch

import retention as r

NOW = dt.datetime(2026, 12, 31, tzinfo=dt.UTC)


def frame(n, ext="png"):
    sha = f"{n:064x}"
    return dict(path=f"frames/{sha}.{ext}", sha256=sha, runTime="run", validTime=str(n))


def opera(n=1):
    return dict(schemaVersion=2, previewOnly=True, layers=[dict(id="opera-dbzh", frames=[frame(n)])])


def icon(n, timeline=False):
    group = dict(runTime="run", segment="hourly",
                 layers=[dict(id=k, frames=[frame(n+j) for j in range(24)]) for k in r.FIELDS])
    return dict(schemaVersion=3 if timeline else 2, previewOnly=True, model="ICON-EU",
                **({"runs": [group]} if timeline else group))


class Inventory:
    def __init__(self, source="opera"):
        self.root = r.ROOTS[source]
        self.docs = {"manifest.json": opera()}
        self.rows = []
        self.batches = []

    def add(self, path, hours=96):
        self.rows.append(dict(Key=self.root+path, ETag="etag", Size=10,
                              LastModified=(NOW-dt.timedelta(hours=hours)).isoformat()))

    def pointer(self, name):
        return self.docs[name.removeprefix(self.root)], "tag"

    def list(self, prefix):
        assert prefix == self.root + "frames/"
        return self.rows

    def delete(self, keys):
        self.batches.append(keys)


class Retention(unittest.TestCase):
    def setUp(self):
        self.store = Inventory()
        for i in range(1, 5):
            self.store.add(frame(i)["path"], [0, 100, 100, 72, 71][i])
        self.store.add("frames/unknown")
        self.store.add("frames/../" + frame(5)["path"])
        self.prev = r.protect("opera", opera(2))

    def test_apply_and_audit(self):
        report = r.sweep(self.store, "opera", NOW, self.prev)
        self.assertEqual((report["eligible"], report["ignored"], report["deleted"]), (1, 2, 0))
        self.assertFalse(self.store.batches)
        r.sweep(self.store, "opera", NOW, self.prev, True)
        self.assertEqual(self.store.batches, [[self.store.root+frame(3)["path"]]])

    def test_malformed_or_partial(self):
        for bad in [opera(45), opera(), opera() | {"unexpected": frame(4)}, {"schemaVersion": 3}]:
            if bad == opera():
                bad["layers"][0]["frames"][0]["path"] = "../current.json"
            self.store.docs["manifest.json"] = bad
            with self.assertRaises((KeyError, ValueError)):
                r.sweep(self.store, "opera", NOW, self.prev, True)
        self.assertFalse(self.store.batches)

    def test_reject_outside_prefix_and_duplicates(self):
        for key in ["dev/maps/frames/file.png", "dev/weather/other/test", self.store.rows[0]["Key"]]:
            self.store.rows[-1]["Key"] = key
            with self.assertRaises(ValueError):
                r.sweep(self.store, "opera", NOW, self.prev, True)
        self.assertFalse(self.store.batches)

    def test_rechecks(self):
        with patch.object(self.store, "pointer", side_effect=[(opera(), "a"), (opera(), "a"), (opera(), "b")]):
            with self.assertRaises(ValueError):
                r.sweep(self.store, "opera", NOW, self.prev, True)
        with patch.object(self.store, "list", side_effect=[self.store.rows, self.store.rows[:2]]):
            with self.assertRaises(ValueError):
                r.sweep(self.store, "opera", NOW, self.prev, True)
        with self.assertRaises(ValueError):
            r.sweep(self.store, "opera", NOW, apply=True)
        self.assertFalse(self.store.batches)

    def test_batch_cap(self):
        for i in range(10, 1020):
            self.store.add(frame(i)["path"])
        self.assertEqual(r.sweep(self.store, "opera", NOW, self.prev, True)["deleted"], r.MAX_KEYS)

    def test_icon_union_and_incomplete_timeline(self):
        store = Inventory("icon")
        store.docs = {"manifest.json": icon(0), "timeline.json": icon(24, True)}
        for i in range(50):
            store.add(frame(i)["path"])
        r.sweep(store, "icon", NOW, {frame(48)["path"]}, True)
        self.assertEqual(store.batches, [[store.root+frame(49)["path"]]])
        store.docs["timeline.json"]["runs"][0]["layers"].pop()
        with self.assertRaises(ValueError):
            r.sweep(store, "icon", NOW, self.prev, True)
        self.assertEqual(len(store.batches), 1)

    def test_all_independent_roots(self):
        ref = frame(3, "json")
        self.assertEqual(r.protect("li", dict(schemaVersion=1, previewOnly=True, source="EO:EUM:DAT:0691",
                                                frames=[ref])), {ref["path"]})
        for source, (layer, _) in r.LAYERS.items():
            f = ref if source == "cells" else frame(3)
            doc = dict(schemaVersion=2, previewOnly=True, layers=[dict(id=layer, frames=[f])])
            self.assertEqual(r.protect(source, doc), {f["path"]})
        doc = dict(schemaVersion=1, region="pl", revision="a"*64, layers=[
            dict(id="radar", frames=[dict(url="/v1/weather/pl/radar/"+frame(1)["path"])]),
            dict(id="radar-sum", frameCount=1, frames=[dict(url="/v1/weather/pl/radar/"+frame(2)["path"])])])
        self.assertEqual(r.protect("imgw", doc), {frame(1)["path"], frame(2)["path"]})
        self.assertFalse(r.valid("imgw", "revisions/"+"b"*64+".json"))
        self.assertFalse(r.valid("cells", frame(1)["path"]))
        self.assertNotIn("maps", r.ROOTS)
