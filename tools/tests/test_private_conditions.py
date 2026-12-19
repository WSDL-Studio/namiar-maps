"""Exercise private publication without cloud credentials or live observations."""
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import private_conditions as pc


class Store:
    class exceptions:
        class NoSuchKey(Exception):
            pass

    def __init__(self):
        self.items = {}
        self.writes = []

    def get_object(self, Bucket, Key):
        if Key not in self.items:
            raise self.exceptions.NoSuchKey()
        return dict(Body=BytesIO(self.items[Key]), ETag="etag")

    def put_object(self, **args):
        self.writes.append(args)
        self.items[args["Key"]] = args["Body"]


class PrivateConditions(unittest.TestCase):
    def setUp(self):
        self.store = Store()
        self.body = b'{"version":1,"generatedAt":"2026-01-01T00:00:00Z","avalanche":[],"upcomingAvalanche":[]}'
        self.regions = b'{"version":1,"regions":{"synthetic":{}}}'

    def build(self, args, **opts):
        self.assertIs(opts["stdout"], subprocess.DEVNULL)
        self.assertIs(opts["stderr"], subprocess.DEVNULL)
        self.assertTrue(opts["check"])
        self.assertNotIn("AWS_SECRET_ACCESS_KEY", opts["env"])
        self.assertFalse(any("https:" in x for x in args))
        if self.store.items:
            for flag, name in zip(("--keep-regions", "--keep"), pc.FILES):
                self.assertEqual(Path(args[args.index(flag)+1]).read_bytes(), self.store.items[pc.PREFIX+name])
        Path(args[args.index("--regions")+1]).write_bytes(self.regions)
        Path(args[-1]).write_bytes(self.body)

    @patch.dict("os.environ", {"AWS_SECRET_ACCESS_KEY": "test-only"})
    def test_scoped_verified_writes_and_private_fallback(self):
        pc.refresh(self.store, self.build)
        self.assertEqual(set(self.store.items), {"private/avalanche/v1/conditions.json",
                                                "private/avalanche/v1/avalanche-regions.json"})
        for obj in self.store.writes:
            self.assertEqual(obj["IfNoneMatch"], "*")
            self.assertEqual(obj["CacheControl"], "private, no-store")
        pc.refresh(self.store, self.build)
        self.assertEqual(len(self.store.writes), 2)
        self.body += b" "
        pc.refresh(self.store, self.build)
        self.assertEqual(self.store.writes[-1]["IfMatch"], "etag")

    def test_bad_output_does_not_replace_previous_data(self):
        pc.refresh(self.store, self.build)
        self.regions += b" "
        self.body = b"{}"
        with self.assertRaises(ValueError):
            pc.refresh(self.store, self.build)
        self.assertEqual(len(self.store.writes), 2)

    def test_no_private_builders_in_actions(self):
        workflows = Path(__file__).resolve().parents[2] / ".github/workflows"
        for path in workflows.glob("*.yml"):
            workflow = path.read_text(encoding="utf-8")
            for builder in ("conditions.py", "safety.py", "private_conditions.py"):
                self.assertNotRegex(workflow, rf"(?m)^\s*(?:run:\s*)?python[\d.]*\s+tools/{builder}", path)
        for name in ("conditions", "safety"):
            workflow = (workflows / f"{name}.yml").read_text(encoding="utf-8")
            for forbidden in ("secrets.", "R2_", "GITHUB_STEP_SUMMARY", "upload-artifact",
                              "tools/", "checkout@", "release-upload"):
                self.assertNotIn(forbidden, workflow)
        check = (workflows / "conditions.yml").read_text(encoding="utf-8")
        self.assertIn("contents: read", check)
        self.assertNotIn("write", check)
        for asset in ("conditions.json", "avalanche-regions.json", "safety.json"):
            self.assertIn(asset, check)
        osm = (workflows / "safety.yml").read_text(encoding="utf-8")
        self.assertIn("gh release upload latest closures.tsv --clobber", osm)
        self.assertNotIn(".json", osm)


if __name__ == "__main__":
    unittest.main()
