"""Exercise cloud publication offline with a synthetic full-disk product."""
from hashlib import sha256
import json
import unittest
from unittest.mock import Mock, patch

import publish_clm as c
import publish_li as li
from test_publish_li import CLOUD_END, Memory, cloud_item, cloud_zip


class Store(Memory):
    def put(self, name, data, previous=None, *, content_type="application/json"):
        if not name.startswith(c.PREFIX) or name.endswith(".png") != (content_type == "image/png"):
            raise AssertionError("unexpected cloud write")
        super().put(name, data, previous)


class Clouds(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.store.items[li.INDEX] = b"lightning"
        self.raw = cloud_zip()
        self.end = li.stamp(CLOUD_END)

    def tearDown(self):
        self.assertEqual(self.store.items[li.INDEX], b"lightning")

    def send(self, age=600):
        return c.publish(self.store, lambda: [cloud_item(self.raw)], lambda *a, **k: self.raw,
                         lambda: self.end + age)

    def test_two_independent_grids_one_download(self):
        raw = self.raw
        catalog = Mock(return_value=[cloud_item(raw)])
        with patch.object(c, "download", return_value=raw) as fetch:
            c.dual(self.store, lambda *a, **k: c.publish(*a, **k, clock=lambda: self.end + 600), catalog)
            self.assertEqual(fetch.call_count, 1)
            catalog.assert_called_once()
        for root, dims in ((c.PREFIX, (400, 400)), ("dev/weather/regional/clouds/fci/", (464, 480))):
            layer, = json.loads(self.store.items[root + "manifest.json"])["layers"]
            self.assertEqual((layer["grid"]["width"], layer["grid"]["height"]), dims)
            frame, = layer["frames"]
            for field in (frame, frame["detail"]):
                png = self.store.items[root + field["path"]]
                self.assertEqual((int.from_bytes(png[16:20]), int.from_bytes(png[20:24])), dims)

    def test_roundtrip_and_duplicate(self):
        self.assertIn("CLM verified", self.send())
        doc = json.loads(self.store.items[c.INDEX])
        layer, = doc["layers"]
        frame, = layer["frames"]
        self.assertTrue(layer["fresh"])
        self.assertEqual(doc["translations"]["en"]["attribution"], doc["attribution"])
        self.assertEqual(frame["sha256"], sha256(self.store.items[c.PREFIX + frame["path"]]).hexdigest())
        self.assertEqual(frame["observedAt"], c.iso(self.end))
        detail = frame["detail"]
        self.assertEqual(detail["sha256"], sha256(self.store.items[c.PREFIX + detail["path"]]).hexdigest())
        before = self.store.items.copy()
        self.assertIn("unchanged", c.publish(self.store, lambda: [cloud_item(self.raw)],
                                            Mock(side_effect=AssertionError), lambda: self.end + 900))
        self.assertEqual(before, self.store.items)

    def test_stale_boundary_and_expiry(self):
        self.send(1321)
        self.assertFalse(json.loads(self.store.items[c.INDEX])["layers"][0]["fresh"])
        before = self.store.items.copy()
        with self.assertRaises(ValueError):
            self.send(1921)
        self.assertEqual(before, self.store.items)

    def test_bad_frame_never_advances_index(self):
        with patch.object(self.store, "get", side_effect=[(None, None)] * 3 + [(b"bad", "etag")]):
            with self.assertRaises(ValueError):
                self.send()
        self.assertNotIn(c.INDEX, self.store.items)

    def test_reject_invalid_archive(self):
        self.raw = cloud_zip(wrong_checksum=True)
        with self.assertRaises(ValueError):
            self.send()
        self.assertEqual(list(self.store.items), [li.INDEX])

    def test_history_drops_expired_frames_and_keeps_gaps(self):
        self.send()
        doc = json.loads(self.store.items[c.INDEX])
        template = doc["layers"][0]["frames"][0]
        ends = [self.end - 10800, self.end - 1200]
        frames = [dict(template, windowStart=c.iso(t - 600), observedAt=c.iso(t), windowEnd=c.iso(t)) for t in ends]
        self.store.items[c.INDEX] = c.manifest(frames, ends[-1], ends[-1] + 440, ends[-1] + 600)
        self.send()
        history, _ = c.previous_index(self.store.items[c.INDEX])
        self.assertEqual([f["windowEnd"] for f in history], [c.iso(ends[-1]), c.iso(self.end)])

    def test_publication_requires_main_and_both_switches(self):
        env = dict(GITHUB_REPOSITORY="WSDL-Studio/namiar-maps", GITHUB_REF="refs/heads/main",
                   GITHUB_EVENT_NAME="workflow_dispatch", FCI_CLM_DEV="true", LI_DEV="true")
        self.assertTrue(c.enabled(env))
        for name in env:
            self.assertFalse(c.enabled({**env, name: ""}))
        self.assertFalse(c.enabled(dict(env, LI_INSPECT_PRODUCT="FCI-2-CLM")))
