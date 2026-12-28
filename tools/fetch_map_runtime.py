"""Install one private generator snapshot on a fresh runner. No checkout of app code."""
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import time

REPO = "WSDL-Studio/namiar-map-tools"
DIGEST = re.compile(r"[0-9a-f]{64}")
SCRIPTS = {"region.sh", "buduj.sh", "regiony.py", "sea.py", "kafle.py", "styl.py", "shade.py"}
# Accepted but not required: packages made before Namiar #125 do not have it.
OPTIONAL_SCRIPTS = {"trails.py"}


def allowed(name):
    parts = name.split("/")
    if any(p in {"", ".", ".."} or "\\" in p or ":" in p for p in parts):
        return False
    if parts[:-1] == ["lib"]:
        return parts[-1].endswith(".jar")
    if parts[:-1] == ["tools", "mapa-proba"]:
        return parts[-1] in SCRIPTS | OPTIONAL_SCRIPTS
    assets = "app/src/main/assets/"
    if name == assets + "cities.tsv":
        return True
    return name.startswith(assets + "mudnav-theme/") and name.endswith((".svg", ".xml"))


def install(path, digest, target):
    if not DIGEST.fullmatch(digest) or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise ValueError("Generator digest mismatch")
    target.mkdir()
    with tarfile.open(path, "r:gz") as archive:
        seen = set()
        total = 0
        for item in archive:
            total += item.size
            if (not item.isfile() or not allowed(item.name) or item.name in seen
                    or total > 128 * 1024 * 1024 or len(seen) >= 5000):
                raise ValueError("Unexpected generator archive entry")
            seen.add(item.name)
            dest = target / item.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(item) as source, dest.open("xb") as out:
                out.write(source.read())
            dest.chmod(0o755 if dest.suffix == ".sh" else 0o644)
        required = {"lib/map-generator.jar", "app/src/main/assets/cities.tsv",
                    "app/src/main/assets/mudnav-theme/mudnav.xml",
                    "app/src/main/assets/mudnav-theme/mudnav-patterns.xml"}
        required.update("tools/mapa-proba/" + name for name in SCRIPTS)
        if not required <= seen:
            raise ValueError("Incomplete map runtime")


def download(name, directory):
    subprocess.run(["gh", "release", "download", "runtime-v1", "--repo", REPO,
                    "--pattern", name, "--dir", str(directory), "--clobber"],
                   check=True, timeout=90)
    return directory / name


def main():
    if not os.environ.get("GH_TOKEN"):
        raise SystemExit("Missing MAP_TOOLS_READ in the map-tools environment")
    with tempfile.TemporaryDirectory() as work:
        root = Path(work)
        digest = os.environ.get("RUNTIME_DIGEST", "")
        if not digest:
            channel = hashlib.sha256(os.environ["TOOL_REF"].encode()).hexdigest() + ".txt"
            for attempt in range(3):
                try:
                    digest = download(channel, root).read_text("ascii").strip()
                    break
                except subprocess.CalledProcessError:
                    if attempt == 2:
                        raise SystemExit("No generator channel. Package this app_ref privately first.")
                    time.sleep(5)
        if not DIGEST.fullmatch(digest):
            raise ValueError("Invalid generator channel")
        archive = download(digest + ".tar.gz", root)
        os.environ.pop("GH_TOKEN", None)
        install(archive, digest, Path("map-runtime"))
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print("digest=" + digest, file=out)
        print("Verified map generator", digest[:12])


if __name__ == "__main__":
    main()
