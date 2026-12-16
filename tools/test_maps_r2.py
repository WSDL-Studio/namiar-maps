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

    def test_incomplete(self):
        with self.assertRaises(ValueError):
            m.validate({}, self.plan)
        self.assertEqual(len(m.PLAN),20)
        for _,deps in m.PLAN.values():
            self.assertTrue(set(deps) <= m.PLAN.keys())


if __name__ == "__main__":
    unittest.main()
