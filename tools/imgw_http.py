"""Bounded retries and streaming for the public IMGW weather products."""
import json
import os
from pathlib import Path
import time
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from common import log

CHUNK = 1024 * 1024


class SourcePaused(RuntimeError):
    """Stop the entire cycle when the server asks clients to wait."""


def _get(url, ua, read, timeout, delays):
    for attempt in range(len(delays) + 1):
        try:
            with urlopen(Request(url, headers={"User-Agent": ua}), timeout=timeout) as response:
                if response.status != 200:
                    raise ValueError(f"Unexpected IMGW status {response.status}")
                return read(response)
        except HTTPError as exc:
            exc.close()
            if exc.code == 429 or (exc.code == 503 and exc.headers and exc.headers.get("Retry-After")):
                raise SourcePaused(f"IMGW HTTP {exc.code}, defer to a later cycle") from exc
            if exc.code not in (408, 500, 502, 503, 504) or attempt == len(delays):
                raise
            reason = f"HTTP {exc.code}"
        except (URLError, TimeoutError, ConnectionError, IncompleteRead) as exc:
            if attempt == len(delays):
                raise
            reason = type(exc).__name__
        log(f"IMGW {reason}, retry {attempt+1}/{len(delays)} in {delays[attempt]} s")
        time.sleep(delays[attempt])


def listing(url, ua):
    def read(response):
        items = json.load(response)
        if not isinstance(items, list):
            raise ValueError("Invalid IMGW product list")
        return items
    return _get(url, ua, read, timeout=30, delays=(10, 35))


def download(url, path, ua, *, large=False):
    """Restart from zero on a short transfer. Only expose complete files to decoders."""
    target = Path(path)
    partial = target.with_name(target.name + ".part")

    def read(response):
        expected = response.headers.get("Content-Length")
        with partial.open("wb") as out:
            while chunk := response.read(CHUNK):
                out.write(chunk)
            size = out.tell()
        if not size or (expected is not None and size != int(expected)):
            raise IncompleteRead(b"")
        os.replace(partial, target)

    try:
        _get(url, ua, read, timeout=600 if large else 60, delays=(20, 65) if large else (10,))
    finally:
        partial.unlink(missing_ok=True)
