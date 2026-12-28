import hashlib
from io import BytesIO
from pathlib import Path
import tarfile
import tempfile
import unittest

import golden  # add tools to the import path
import fetch_map_runtime as runtime


class BundleTest(unittest.TestCase):
    def attempt(self, extra=None, bad_digest=False):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            path = folder / "test.tar.gz"
            names = ["lib/map-generator.jar", "app/src/main/assets/cities.tsv",
                     "app/src/main/assets/mudnav-theme/mudnav.xml",
                     "app/src/main/assets/mudnav-theme/mudnav-patterns.xml"]
            names += ["tools/mapa-proba/" + name for name in sorted(runtime.SCRIPTS)]
            with tarfile.open(path, "w:gz") as tar:
                for name in names:
                    info = tarfile.TarInfo(name)
                    info.size = 2
                    tar.addfile(info, BytesIO(b"ok"))
                if extra:
                    tar.addfile(extra)
            sha = hashlib.sha256(path.read_bytes()).hexdigest()
            runtime.install(path, "f" * 64 if bad_digest else sha, folder / "out")
            self.assertEqual((folder / "out/lib/map-generator.jar").read_bytes(), b"ok")

    def test_allowed(self):
        self.attempt()

    def test_only_known_scripts_are_accepted(self):
        self.attempt(tarfile.TarInfo("tools/mapa-proba/trails.py"))
        with self.assertRaises(ValueError):
            self.attempt(tarfile.TarInfo("tools/mapa-proba/other.py"))

    def test_bad_archive(self):
        with self.assertRaises(ValueError):
            self.attempt(bad_digest=True)
        for name in ("../escape", "/absolute", "lib/map-generator.jar", "app.apk",
                     "lib/../../secret.jar", "app/src/main/assets/mudnav-theme/../bad.xml"):
            with self.assertRaises(ValueError):
                self.attempt(tarfile.TarInfo(name))
        link = tarfile.TarInfo("lib/unexpected.jar")
        link.type = tarfile.SYMTYPE
        link.linkname = "/outside"
        with self.assertRaises(ValueError):
            self.attempt(link)


if __name__ == "__main__":
    unittest.main()
