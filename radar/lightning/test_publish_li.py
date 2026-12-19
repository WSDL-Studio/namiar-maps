from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from test_decode import package, BODY
import publish_li as p

END = p.stamp("2026-12-18T22:40:03Z")
NOW = END + 50
PID = ("W_XX-EUMETSAT-Darmstadt,IMG+SAT,MTI1+LI-2-LFL--FD--x-x--ARC-x_C_EUMT_"
       "20261218224017_L2PF_OPE_20261218223003_20261218224003_N__O_0136_0000")
ITEM = {"id": PID, "properties": {"parentIdentifier": p.COLLECTION, "updated": p.iso(END+38),
                                  "date": p.iso(END-600)+"/"+p.iso(END)}}


class Memory:
    def __init__(self):
        self.items = {}

    def get(self, name):
        body = self.items.get(name)
        return body, hash(body) if body else None

    def put(self, name, data, previous=None):
        if self.get(name)[1] != previous:
            raise RuntimeError("concurrent write")
        self.items[name] = data


class Publish(unittest.TestCase):
    def setUp(self):
        self.store = Memory()
        self.cycle = p.select([ITEM], NOW)

    def publish(self, raw=None, when=NOW):
        return p.publish(self.store, self.cycle, lambda _: raw or package().getvalue(), lambda: when)

    def test_roundtrip_duplicate_and_rollback(self):
        self.publish()
        doc = json.loads(self.store.items[p.INDEX])
        self.assertEqual(len(doc["frames"]), 1)
        frame = doc["frames"][0]
        self.assertEqual(frame["count"], 2)
        self.assertEqual(p.key(self.store.items[p.PREFIX+frame["path"]]), frame["path"])
        for offset in (0, -600):
            p.publish(self.store, (END+offset, END+38, PID), lambda _: self.fail("duplicate"))
        self.assertEqual(len(self.store.items), 2)

    def test_retry_or_skip_partial(self):
        partial = deepcopy(ITEM)
        partial["properties"]["date"] = p.iso(END-410)+"/"+p.iso(END)
        partial["id"] = PID.replace("223003", "223313")
        self.assertIsNone(p.select([partial], NOW))
        items = iter([[partial], [], [ITEM]])
        waits = []
        self.assertEqual(p.discover(lambda: NOW, lambda: next(items), waits.append), self.cycle)
        self.assertEqual(waits, [30, 30])
        waits.clear()
        with self.assertRaises(RuntimeError):
            p.discover(lambda: NOW, lambda: [], waits.append)
        self.assertEqual(waits, [30, 30, 30])

    def test_ready_or_rate_limited_never_sleeps(self):
        waits = []
        self.assertEqual(p.discover(lambda: NOW, lambda: [ITEM], waits.append), self.cycle)
        def limited():
            raise p.HTTPError(p.CATALOG, 429, "slow down", {}, None)
        with self.assertRaisesRegex(RuntimeError, "rate limited"):
            p.discover(lambda: NOW, limited, waits.append)
        self.assertEqual(waits, [])

    def test_source_mismatch_and_old(self):
        self.assertIsNone(p.select([ITEM], END+901))
        for name in ("bad", PID.replace("224003_", "224004_")):
            with self.assertRaises(ValueError):
                p.select([dict(ITEM, id=name)], NOW)
        with self.assertRaises(ValueError):
            self.publish(when=END+901)
        self.assertNotIn(p.INDEX, self.store.items)

    def test_bad_quality(self):
        def warn(f, name):
            if name == BODY:
                f["l1b_missing_warning"][()] = 1
        with self.assertRaisesRegex(ValueError, "degraded input"):
            self.publish(package(warn).getvalue())
        self.assertFalse(self.store.items)

    def test_failed_readback_preserves_index(self):
        with patch.object(self.store, "get", return_value=(None, None)):
            with self.assertRaisesRegex(ValueError, "readback"):
                self.publish()
        self.assertNotIn(p.INDEX, self.store.items)

    def test_gap_and_replacement(self):
        self.publish()
        doc = json.loads(self.store.items[p.INDEX])
        self.cycle = END, END+48, PID
        self.publish()
        self.assertEqual(len(json.loads(self.store.items[p.INDEX])["frames"]), 1)
        with patch.object(p, "decode", return_value=dict(doc, windowEnd=p.iso(END+1200),
                          windowStart=p.iso(END+600), flashes=[])):
            self.cycle = END+1200, END+1230, PID
            self.publish(when=NOW+1200)
        self.assertEqual(json.loads(self.store.items[p.INDEX])["gapsBefore"], [p.iso(END+600)])

    def test_sdk_v2(self):
        from eumdac import DataStore
        from eumdac.token import OAuth2Token
        from eumdac.auth import Creds
        token = OAuth2Token().set_credentials(Creds("test", "test"))
        ds = DataStore(token)
        self.assertIn("/2.0.0/", ds.urls.get("datastore", "download product",
                                             vars={"collection_id": p.COLLECTION, "product_id": PID}))
        self.assertTrue(callable(ds.get_product(p.COLLECTION, PID).open))
