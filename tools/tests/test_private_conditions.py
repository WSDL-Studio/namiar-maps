"""Keep unapproved sources out of the public publishing path."""
from pathlib import Path
import unittest


class IsolatedFeeds(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[2]

    def test_retired_shared_bucket_writer(self):
        self.assertFalse((self.ROOT / "tools/private_conditions.py").exists())

    def test_no_live_data_in_repository(self):
        for name in ("conditions.json", "avalanche-regions.json", "safety.json"):
            for folder in (self.ROOT, self.ROOT / "docs", self.ROOT / "tools"):
                self.assertFalse((folder / name).exists())

    def test_no_private_builders_in_actions(self):
        workflows = Path(__file__).resolve().parents[2] / ".github/workflows"
        for path in (*workflows.glob("*.yml"), *workflows.glob("*.yaml")):
            workflow = path.read_text(encoding="utf-8")
            for builder in ("conditions.py", "safety.py", "private_conditions.py"):
                self.assertNotRegex(workflow, rf"\bpython[\d.]*\s+(?:\./)?tools/{builder}", path)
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
