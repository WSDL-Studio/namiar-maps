"""Fetch the pinned Mapsforge plugin once and validate it again on each runner."""
import argparse
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
from http.client import IncompleteRead
from pathlib import Path
import random
import time
from urllib.error import HTTPError, URLError
from urllib.request import urlopen

SHA256 = "8e23b591fd7c61ca2fec5500c3b2406c5aba5cca2148a9e7fb59dabe0b46d687"
MAVEN_PATH = ("org/mapsforge/mapsforge-map-writer/0.21.0/"
              "mapsforge-map-writer-0.21.0-jar-with-dependencies.jar")
URL = "https://repo.maven.apache.org/maven2/" + MAVEN_PATH
MIRROR = "https://maven-central.storage-download.googleapis.com/maven2/" + MAVEN_PATH
LIMIT = 8 * 1024 * 1024


def verify(data):
    if hashlib.sha256(data).hexdigest() != SHA256:
        raise ValueError("Unexpected Mapsforge writer digest")


def delay(header):
    if not header:
        return 0
    try:
        return max(0, int(header))
    except ValueError:
        try:
            return max(0, (parsedate_to_datetime(header) - datetime.now(timezone.utc)).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return 0


def fetch(target, opener=urlopen, sleep=time.sleep):
    for url in (URL, MIRROR):
        for attempt in range(3):
            try:
                with opener(url, timeout=25) as response:
                    data = response.read(LIMIT + 1)
            except (URLError, TimeoutError, ConnectionError, IncompleteRead) as error:
                wait = 0
                if isinstance(error, HTTPError):
                    error.close()
                    if error.code not in (408, 429, 500, 502, 503, 504):
                        raise
                    wait = delay(error.headers.get("Retry-After"))
                print(f"Writer download failed ({type(error).__name__}, attempt {attempt + 1})")
                if attempt == 2 or wait > 30:
                    if url == MIRROR:
                        raise
                    break
                sleep(max(wait, 2 ** (attempt + 1)) + random.random())
                continue
            verify(data)
            target.write_bytes(data)
            return


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--source", default=URL)
    args = parser.parse_args()
    if args.source not in (URL, "https://repo1.maven.org/maven2/" + MAVEN_PATH):
        parser.error("Update the pinned version and digest before changing the source")
    if args.verify:
        verify(args.target.read_bytes())
    else:
        fetch(args.target)
