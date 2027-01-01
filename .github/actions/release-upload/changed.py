"""Resume offline map releases and verify all data before publishing the catalogue."""
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path


def expected(path):
    with Path(path).open("rb") as stream:
        return (Path(path).stat().st_size, "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest())


def changed(paths, assets, verified=None):
    remote = {asset["name"]: asset for asset in assets}
    for path in paths:
        asset = remote.get(Path(path).name, {})
        local = verified[path] if verified is not None else expected(path)
        if asset.get("state") != "uploaded" or (asset.get("size"), asset.get("digest")) != local:
            yield path


def listing(tag):
    # Use the API directly so the hash is available even with older CLI versions.
    return json.loads(subprocess.check_output([
        "gh", "api", "repos/{owner}/{repo}/releases/tags/" + tag, "--jq", ".assets"
    ]))


def sync(tag, files):
    verified = {path: expected(path) for path in files}
    remaining = list(changed(files, listing(tag), verified))
    for delay in (0, 5, 15):
        if not remaining:
            return
        if delay:
            time.sleep(delay)
        for path in remaining:
            print(f"Uploading {path}", flush=True)
            result = subprocess.run(["gh", "release", "upload", tag, path, "--clobber"])
            if result.returncode:
                # A timeout may happen after GitHub has stored the file.
                print(f"::warning::Upload failed for {path}. Checking remote files.", flush=True)
        remaining = list(changed(files, listing(tag), verified))
    if remaining:
        raise RuntimeError(f"Unverified release files on {tag}: {remaining}")


def publish(tag, paths):
    data = [path for path in paths if path != "maps.json"]
    if not data:
        raise ValueError("No map data")
    sync(tag, data)
    if "maps.json" in paths:
        sync(tag, ["maps.json"])


if __name__ == "__main__":
    publish(sys.argv[1], sys.argv[2:])
