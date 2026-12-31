import datetime as dt
import unittest
import os
import tempfile
from unittest.mock import Mock, patch

import retention as r

NOW = dt.datetime(2026, 12, 31, tzinfo=dt.UTC)


def frame(n, ext="png"):
    sha = f"{n:064x}"
    return dict(path=f"frames/{sha}.{ext}", sha256=sha, runTime=NOW.isoformat(), validTime=str(n), observedAt=NOW.isoformat())


def opera(n=1):
    return dict(schemaVersion=2, previewOnly=True, layers=[dict(id="opera-dbzh", frames=[frame(n)])])


def icon(n, timeline=False):
    group = dict(runTime=NOW.isoformat(), segment="hourly",
                 layers=[dict(id=k, frames=[frame(n+j) for j in range(24)]) for k in r.FIELDS])
    return dict(schemaVersion=3 if timeline else 2, previewOnly=True, model="ICON-EU", revision="a"*64,
                **({"baseRevision": "a"*64, "runTime": NOW.isoformat()} if timeline else {}),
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
        self.rows = [row for row in self.rows if row["Key"] not in keys]


class Retention(unittest.TestCase):
    def test_grid_isolation(self):
        from types import SimpleNamespace
        store = SimpleNamespace(regional=True)
        for source in ("mask", "tops", "icon", "sky"):
            root = r.location(store, source)
            self.assertTrue(root.startswith("dev/weather/regional/"))
            self.assertFalse(root.startswith(r.ROOTS[source]))
        for source in ("li", "imgw", "opera", "cells"):
            with self.assertRaises(ValueError):
                r.location(store, source)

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
        store.docs = {"manifest.json": icon(0), "timeline.json": icon(24, True),
                      "sky/manifest.json": dict(timelineRevision="a"*64, timeline=icon(25, True))}
        for i in range(50):
            store.add(frame(i)["path"])
        r.sweep(store, "icon", NOW, {frame(1)["path"]}, True)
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

    def test_expired_or_inconsistent(self):
        self.store.docs["manifest.json"]["layers"][0]["frames"][0]["observedAt"] = (NOW-dt.timedelta(days=1)).isoformat()
        with self.assertRaises(ValueError):
            r.sweep(self.store, "opera", NOW, self.prev, True)
        store = Inventory("icon")
        store.docs = {"manifest.json": icon(0), "timeline.json": icon(24, True) | {"baseRevision": "b"*64}}
        with self.assertRaises(ValueError):
            r.pointers(store, "icon", NOW)
        self.assertFalse(self.store.batches)

    def test_post_delete_readback(self):
        with patch.object(self.store, "delete"):
            with self.assertRaises(ValueError):
                r.sweep(self.store, "opera", NOW, self.prev, True)

    def test_serialized_writer_and_kill_switch(self):
        repo = "WSDL-Studio/namiar-maps"
        now = NOW.replace(hour=9, minute=31)
        store = Inventory("imgw")
        def pointer(n):
            return dict(schemaVersion=1, region="pl", revision="a"*64, layers=[
                dict(id="radar", frames=[dict(url="/v1/weather/pl/radar/"+frame(n)["path"], observedAt=now.isoformat())]),
                dict(id="radar-sum", frameCount=1, frames=[dict(url="/v1/weather/pl/radar/"+frame(2)["path"])])])
        store.docs = {"current.json": pointer(1)}
        for i in range(1, 5):
            store.add(frame(i)["path"])
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
            "GITHUB_WORKFLOW_REF": repo+"/.github/workflows/weather-radar.yml@refs/heads/main",
            "GITHUB_RUN_ID": "37", "GITHUB_RUN_ATTEMPT": "1", "GITHUB_SHA": "abc", "RUNNER_TEMP": tmp,
            "GITHUB_EVENT_NAME": "workflow_dispatch", "GITHUB_REF": "refs/heads/main",
            "GITHUB_REPOSITORY": repo}, clear=True), patch.object(r, "Remote", return_value=store), \
                patch.object(r, "emit") as emit:
            r.run("after", now)
            emit.assert_not_called()
            r.run("before", now)
            store.docs["current.json"] = pointer(3)
            os.environ["WEATHER_RETENTION"] = "off"
            r.run("after", now)
            emit.assert_not_called()
            os.environ["WEATHER_RETENTION"] = "audit"
            r.run("after", now)
            self.assertEqual(emit.call_args.args[0]["eligible"], 1)
            self.assertFalse(store.batches)
            os.environ["WEATHER_RETENTION"] = "apply"
            with patch.object(r, "enabled", return_value=True):
                r.run("after", now)
            self.assertEqual(store.batches, [[store.root+frame(4)["path"]]])
            os.environ["GITHUB_REF"] = "refs/heads/other"
            with self.assertRaises(ValueError):
                r.run("before", now)

    def test_refuse_partial_and_truncated_s3_inventories(self):
        client = object.__new__(r.Remote)
        for page in [dict(IsTruncated=False, Contents=[{}], KeyCount=2),
                     dict(Contents=[{}], NextToken="cli-cursor"),
                     dict(Contents=[{}]*50000),
                     dict(IsTruncated=True, Contents=[{}], NextContinuationToken="same"),
                     dict(IsTruncated=False, Contents=[], NextContinuationToken="unexpected")]:
            client.aws = Mock(return_value=page)
            with self.assertRaises(ValueError):
                list(client.list("frames/"))

    def test_one_process_per_complete_inventory(self):
        client = object.__new__(r.Remote)
        rows = [dict(Key=str(i)) for i in range(6413)]
        client.aws = Mock(return_value=dict(Contents=rows, Prefix="frames/"))
        self.assertEqual(list(client.list("frames/")), rows)
        client.aws.assert_called_once_with("list-objects-v2", "--prefix", "frames/", "--page-size", "1000",
                                           "--max-items", "50000")

    def test_batch_acknowledgement(self):
        client = object.__new__(r.Remote)
        client.aws = Mock(return_value=dict(Deleted=[dict(Key="one")]))
        client.delete(["one"])
        with self.assertRaises(ValueError):
            client.delete(["one", "two"])
        client.aws.return_value["Errors"] = [dict(Key="one")]
        with self.assertRaises(ValueError):
            client.delete(["one"])

    def test_detail_and_legacy_mask_protected(self):
        doc = dict(schemaVersion=2, previewOnly=True, layers=[dict(id="fci-clm",
                   frames=[frame(1), dict(frame(2), detail=frame(3))])])
        self.assertEqual(r.protect("mask", doc), {frame(i)["path"] for i in [1, 2, 3]})

    def test_sky_index_protects_both_products(self):
        doc = dict(schemaVersion=1, model="ICON-EU", synthetic=False, previewOnly=True,
                   timelineRevision="a"*64, revision="b"*64,
                   terms=[dict(validTime=NOW.isoformat(), cloudCover=frame(1), weatherCode=frame(2))])
        self.assertEqual(r.protect("sky", doc), {frame(1)["path"], frame(2)["path"]})
        doc["terms"][0]["cloudDepth"] = frame(3)
        doc["timeline"] = icon(24, True)
        self.assertEqual(r.protect("sky", doc), {frame(i)["path"] for i in [1, 2, 3]})
        doc["terms"][0]["weatherCode"]["path"] = "../frames/"+"c"*64+".png"
        with self.assertRaises(ValueError):
            r.protect("sky", doc)

    def test_schedule(self):
        self.assertTrue(r.due("lightning-dev", NOW.replace(hour=21, minute=39)))
        self.assertFalse(r.due("opera-dev", NOW.replace(hour=1, minute=39)))
        self.assertTrue(r.due("icon-eu-dev", NOW))
        self.assertFalse(r.enabled("icon", "audit"))
