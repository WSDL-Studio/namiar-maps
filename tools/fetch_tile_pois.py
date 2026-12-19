"""Download the public POI snapshot for the tile generator without app credentials."""
import hashlib
import json
from pathlib import Path
import sys
import time
from urllib.request import urlopen

BASE = "https://github.com/WSDL-Studio/namiar-maps/releases/download/poi-data/"
FILE = "pois.tsv.gz"
LIMIT = 128 * 1024 * 1024


def fetch():
    with urlopen(BASE + "poi-data.json", timeout=30) as response:
        meta = json.loads(response.read(1024 * 1024))["files"][FILE]
    if not 0 < meta["size"] <= LIMIT:
        raise ValueError("Unexpected POI size")
    with urlopen(BASE + FILE, timeout=90) as response:
        data = response.read(meta["size"] + 1)
    if len(data) != meta["size"] or hashlib.sha256(data).hexdigest() != meta["sha256"]:
        raise ValueError("POI release does not match its manifest")
    if data[:2] != b"\x1f\x8b":
        raise ValueError("Invalid gzip header")
    return data


def main(destination):
    for delay in (0, 10, 30):
        time.sleep(delay)
        try:
            data = fetch()
        except (OSError, ValueError, KeyError) as error:
            if delay == 30:
                raise
            print("Retry public POI snapshot:", type(error).__name__)
        else:
            destination.parent.mkdir(exist_ok=True, parents=True)
            destination.write_bytes(data)
            print("Verified public POI snapshot:", len(data), "bytes")
            return


if __name__ == "__main__":
    main(Path(sys.argv[1]))
