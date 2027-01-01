"""Offline regression tests for expensive map triggers and interrupted uploads."""
import hashlib
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
ACTION = ROOT / ".github/actions/release-upload/changed.py"
spec = importlib.util.spec_from_file_location("map_upload", ACTION)
upload = importlib.util.module_from_spec(spec)
spec.loader.exec_module(upload)


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.files = [str(Path(folder.name) / name) for name in ("fatry.map.gz", "czechy.map.gz")]
        for path in self.files:
            Path(path).write_bytes(b"map")
        self.assets = {}
        self.sent = []
        self.failure = None

    def send(self, cmd):
        name = Path(cmd[-2]).name
        self.sent.append(name)
        if self.failure and self.failure(name):
            return SimpleNamespace(returncode=1)
        self.assets[name] = dict(name=name, state="uploaded", size=3,
                                 digest="sha256:" + hashlib.sha256(b"map").hexdigest())
        return SimpleNamespace(returncode=0)

    def publish(self, tag, paths):
        with (patch.object(upload, "listing", side_effect=lambda _: list(self.assets.values())),
              patch.object(upload.subprocess, "run", side_effect=self.send),
              patch.object(upload.time, "sleep")):
            upload.publish(tag, paths)

    def test_timeout_retries_only_the_missing_asset(self):
        self.failure = lambda name: name == "czechy.map.gz" and self.sent.count(name) == 1
        self.publish("maps-123", self.files)
        self.assertEqual(self.sent, ["fatry.map.gz", "czechy.map.gz", "czechy.map.gz"])
        self.publish("maps-123", self.files)
        self.assertEqual(len(self.sent), 3)

    def test_timeout_after_server_commit_does_not_replace_good_data(self):
        def late_timeout(cmd):
            self.send(cmd)
            return SimpleNamespace(returncode=1)

        with (patch.object(upload, "listing", side_effect=lambda _: list(self.assets.values())),
              patch.object(upload.subprocess, "run", side_effect=late_timeout)):
            upload.publish("maps-123", self.files)
        self.assertEqual(self.sent, ["fatry.map.gz", "czechy.map.gz"])

    def test_failed_data_never_replaces_catalogue(self):
        self.failure = lambda name: name == "czechy.map.gz"
        with self.assertRaisesRegex(RuntimeError, "czechy"):
            self.publish("latest", self.files + ["maps.json"])
        self.assertEqual(self.sent.count("czechy.map.gz"), 3)
        self.assertNotIn("maps.json", self.sent)

    def test_index_is_verified_separately_and_last(self):
        with patch.object(upload, "sync") as sync:
            upload.publish("latest", ["maps.json"] + self.files)
        self.assertEqual([call.args[1] for call in sync.call_args_list], [self.files, ["maps.json"]])

    def test_map_input_filter(self):
        workflow = (ROOT / ".github/workflows/maps.yml").read_text(encoding="utf-8")
        triggers = workflow.split("  push:", 1)[1].split("permissions:", 1)[0]
        paths = set(re.findall(r'^[ ]+- "([^"]+)"', triggers, re.M))
        jobs = workflow.split("jobs:", 1)[1]
        setup = (ROOT / ".github/actions/map-tools/action.yml").read_text(encoding="utf-8")
        commands = "\n".join(line.partition("#")[0] for line in (jobs + setup).splitlines())
        scripts = set(re.findall(r"(?:[.]github/actions/map-tools|(?<!-)tools)/[a-z_]+[.]py", commands))
        self.assertTrue(scripts | {"regions.json", "tools/common.py"} <= paths)
        self.assertIn(".github/actions/map-tools/writer.py", paths)
        self.assertFalse(any("*" in path for path in paths))
        self.assertNotIn(".github/actions/map-tools/action.yml", paths)
        self.assertNotIn(".github/actions/osm-download/action.yml", paths)
        self.assertNotIn(".github/workflows/maps.yml", paths)
        self.assertNotIn("tools/wiki_texts.py", paths)


if __name__ == "__main__":
    unittest.main()
