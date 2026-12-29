"""Keep tile builds independent of the private app checkout and Gradle."""
from pathlib import Path
import unittest


class RuntimeIsolation(unittest.TestCase):
    def test_isolated_builders(self):
        actions = Path(__file__).resolve().parents[2] / ".github/workflows"
        for path in ("vector-tiles.yml", "planetiler-trial.yml"):
            content = (actions / path).read_text(encoding="utf-8")
            self.assertNotIn("secrets.NAMIAR_APP_", content)
            self.assertNotIn("repository: WSDL-Studio/", content)
            self.assertNotIn("gradlew", content)
            self.assertNotIn("setup-gradle@", content)
            self.assertIn("environment: map-tools", content)
            self.assertIn("tools/fetch_map_runtime.py", content)
            self.assertIn("tools/fetch_tile_pois.py", content)
            self.assertIn("github.ref == 'refs/heads/main'", content)
            for line in content.splitlines():
                if "MAP_TOOLS_READ" in line:
                    self.assertEqual(line.strip(), "GH_TOKEN: ${{ secrets.MAP_TOOLS_READ }}")
        vector = (actions / "vector-tiles.yml").read_text(encoding="utf-8")
        self.assertEqual(vector.count("RUNTIME_DIGEST: ${{ needs.plan.outputs.digest }}"), 2)


if __name__ == "__main__":
    unittest.main()
