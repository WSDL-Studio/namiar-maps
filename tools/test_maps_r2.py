import gzip
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import maps_r2 as m


class Memory:
    def __init__(self):
        self.items = {}
        self.log = []
        self.remaining = 100000000

    def get(self, name, head=False):
        data = self.items.get(name)
        return None if data is None else dict(Body=io.BytesIO(data), ETag=hashlib.sha256(data).hexdigest())

    def exists(self, key, size):
        if key not in self.items:
            return False
        m.require(len(self.items[key]) == size, "conflict")
        return True

    def budget(self):
        return self.remaining

    def put(self, name, payload, mime, etag=None):
        m.require((self.get(name) or {}).get("ETag") == etag, "conflict")
        self.log.append(name)
        self.items[name] = payload.read_bytes() if isinstance(payload, Path) else payload
        return self.get(name)["ETag"]

    def delete(self, key):
        self.items.pop(key, None)


class Checks(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.file = Path(tmp.name) / "country.mbtiles"
        db = sqlite3.connect(self.file)
        db.executescript("create table metadata(name,value); create table tiles(zoom_level,tile_column,tile_row,tile_data);")
        db.executemany("insert into metadata values (?,?)", dict(format="pbf", name="test",minzoom="8",
            maxzoom="14",bounds="19,49,20,50",center="19.5,49.5,8",json='{"vector_layers":[]}').items())
        db.execute("insert into tiles values (8,142,168,?)", [gzip.compress(b"test", mtime=0)])
        db.commit()
        db.close()
        self.data = self.file.read_bytes()
        self.plan = {"country": ["country", []]}
        self.regions = {"country": dict(id="country", kind="country", built="2026-12-10T01:00Z",
            bbox=[19,49,20,50], minzoom=8, maxzoom=14, files={"country.mbtiles": dict(
                size=len(self.data), sha256=hashlib.sha256(self.data).hexdigest())})}
        self.store = Memory()

    def run_job(self, read=None):
        m.publish(self.store, read or (lambda: self.regions), self.fetch, self.plan)

    def fetch(self, folder, names):
        (folder / names[0]).write_bytes(self.data)

    def test_idempotent_and_previous(self):
        self.run_job()
        self.assertEqual(self.store.log[-1], m.CURRENT)
        old = json.loads(self.store.items[m.CURRENT])
        self.store.log.clear()
        with patch.object(self,"fetch",side_effect=AssertionError):
            self.run_job()
        self.assertEqual(self.store.log, [])
        self.regions["country"]["built"] = "2026-12-11T01:00Z"
        self.run_job()
        self.assertEqual(json.loads(self.store.items[m.CURRENT])["previous"], old["revision"])

    def test_invalid_input_and_rollback(self):
        self.run_job()
        old = self.store.items[m.CURRENT]
        for field,value in [("includes", ["missing"]),("id","../escape"),("kind","range"),
                            ("maxzoom",15),("built","2026-12-01T10:00Z"),("files",{})]:
            with patch.dict(self.regions["country"], {field:value}), self.assertRaises(ValueError):
                self.run_job()
        self.regions["country"]["built"] = "2026-12-12T10:00Z"
        self.data = b"bad"
        with self.assertRaises(ValueError):
            self.run_job()
        self.assertEqual(old, self.store.items[m.CURRENT])

    def test_budget_and_race(self):
        self.store.remaining = 0
        with self.assertRaises(ValueError):
            self.run_job()
        self.store.remaining = 1000000
        values = iter([self.regions, {}])
        with self.assertRaises(ValueError):
            self.run_job(lambda: next(values))
        self.assertNotIn(m.CURRENT, self.store.items)
        def concurrent(folder, names):
            self.store.items[m.CURRENT] = b"newer"
            (folder / names[0]).write_bytes(self.data)
        self.fetch = concurrent
        with self.assertRaises(ValueError):
            self.run_job()
        self.assertEqual(self.store.items[m.CURRENT], b"newer")

    def advance(self, day, value=b"test"):
        with sqlite3.connect(self.file) as db:
            db.execute("update tiles set tile_data=?", [gzip.compress(value, mtime=0)])
        db.close()
        self.data = self.file.read_bytes()
        self.regions["country"].update(built=f"2026-12-{day}T01:00Z",
            files={"country.mbtiles": dict(size=len(self.data), sha256=hashlib.sha256(self.data).hexdigest())})
        self.run_job()
        return json.loads(self.store.items[m.CURRENT])

    def test_preflight_all_assets_before_upload(self):
        import copy
        other = copy.deepcopy(self.regions["country"])
        other["id"] = "other"
        other["files"]["other.mbtiles"] = other["files"].pop("country.mbtiles")
        self.regions["other"] = other
        self.plan["other"] = ["country", []]
        real = m.convert
        def convert(folder, entry):
            spec, assets = real(folder, entry)
            blob = next(iter(assets.values()))
            blob.write_bytes(entry["id"].encode() * 100)
            sha = m.digest(blob).hex()
            spec["archive"] = dict(sha256=sha, size=blob.stat().st_size)
            return spec, {sha+".pmtiles": blob}
        self.store.remaining = 800
        with patch.object(m, "convert", convert), self.assertRaisesRegex(ValueError, "budget"):
            self.run_job()
        self.assertEqual(self.store.log, [])

    def test_rollback_and_invalid_snapshot(self):
        first = self.advance(10)
        second = self.advance(11, b"other")
        with self.assertRaises(ValueError):
            m.rollback(self.store, first["revision"])
        key = m.revision_key(first["revision"])
        with patch.dict(self.store.items, {key:b"{}"}), self.assertRaises((ValueError, KeyError)):
            m.rollback(self.store, second["revision"])
        m.rollback(self.store, second["revision"])
        result = json.loads(self.store.items[m.CURRENT])
        self.assertEqual((result["revision"], result["previous"]), (first["revision"], second["revision"]))

    def test_readback_failure_restores_old_unless_replaced(self):
        self.run_job()
        old = self.store.items[m.CURRENT]
        real = self.store.get
        for newer in (False, True):
            def get(name, head=False):
                if name == m.CURRENT and self.store.items[name] not in (old, b"newer"):
                    if newer:
                        self.store.items[name] = b"newer"
                    return dict(Body=io.BytesIO(b"bad"))
                return real(name, head)
            # Trigger once, so the rollback itself can inspect the ETag.
            fired = False
            def once(name, head=False):
                nonlocal fired
                if not fired and name == m.CURRENT and self.store.items[name] != old:
                    fired = True
                    return get(name, head)
                return real(name, head)
            def put(name, payload, mime, etag=None):
                m.require((real(name) or {}).get("ETag") == etag, "conflict")
                self.store.items[name] = payload.read_bytes() if isinstance(payload, Path) else payload
                return real(name)["ETag"]
            with patch.object(self.store, "get", once), patch.object(self.store, "put", put), self.assertRaises(ValueError):
                self.advance(11, b"changed")
            self.assertEqual(self.store.items[m.CURRENT], b"newer" if newer else old)

    def test_retirement_clock_and_cleanup(self):
        with patch.object(m.time, "time", return_value=1700000000):
            first = self.advance(10)
            second = self.advance(11, b"b")
            third = self.advance(12, b"c")
            self.assertEqual(third["retained"][0]["revision"], first["revision"])
            self.assertEqual(m.prune(self.store, True), 0)
        old = next(iter(m.objects(first["regions"])))
        self.store.items["unknown"] = b"keep"
        with patch.object(m, "PINNED", {old}):
            self.assertEqual(m.prune(self.store), 0)
        with patch.object(m.time, "time", return_value=1700000000+72*3600):
            self.assertGreater(m.prune(self.store), 0)
            self.assertIn(old, self.store.items)
            m.prune(self.store, True)
            self.assertNotIn(old, self.store.items)
            self.assertIn("unknown", self.store.items)
            for data in (second, third):
                m.verify(self.store, data["regions"])
            self.assertEqual(m.prune(self.store), 0)

    def test_shared_blob_and_lock(self):
        with m.writer(self.store):
            with self.assertRaisesRegex(ValueError, "locked"), m.writer(self.store):
                self.fail()
        with m.writer(self.store), patch.object(m.time, "time", return_value=1700000000):
            first = self.advance(10)
            self.advance(11)
            self.advance(12, b"c")
        self.assertEqual(m.prune(self.store, True), 0)
        m.verify(self.store, first["regions"])

    def test_incomplete(self):
        with self.assertRaises(ValueError):
            m.validate({}, self.plan)
        self.assertEqual(len(m.PLAN),20)
        for _,deps in m.PLAN.values():
            self.assertTrue(set(deps) <= m.PLAN.keys())


if __name__ == "__main__":
    unittest.main()
