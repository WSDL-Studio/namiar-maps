"""Select assets to upload. Missing or unsupported remote digests always trigger an upload."""
import hashlib
import json
import os
import sys
from pathlib import Path


def changed(paths, assets):
    remote = {asset["name"]: asset for asset in assets}
    for path in paths:
        file = Path(path)
        asset = remote.get(file.name, {})
        digest = asset.get("digest") or ""
        if (asset.get("state") == "uploaded" and asset.get("size") == file.stat().st_size
                and digest.startswith("sha256:")):
            with file.open("rb") as stream:
                if digest == "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest():
                    continue
        yield path


if __name__ == "__main__":
    with open(sys.argv[1], encoding="utf-8") as handle:
        for path in changed(sys.argv[2:], json.load(handle)["assets"]):
            sys.stdout.buffer.write(os.fsencode(path) + b"\0")
