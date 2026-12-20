"""Offline regression tests for IMGW transfers and publication boundaries."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

import golden  # noqa: F401
import cosmo
import imgw_http as http
import radar

URL = "https://example.invalid/product"


class Response(io.BytesIO):
    def __init__(self, data, size=None, status=200):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data) if size is None else size)}
        self.status = status


def error(code, headers=None):
    return HTTPError(URL, code, "test error", headers or {}, None)


class WeatherTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.fetch = self.enterContext(patch.object(http, "urlopen"))
        self.sleep = self.enterContext(patch.object(http.time, "sleep"))
        self.target = self.root / "sample"
        self.target.write_bytes(b"old")

    def test_listing_recovers(self):
        self.fetch.side_effect = [error(500), TimeoutError(), Response(b"[]")]
        self.assertEqual(http.listing(URL, "test"), [])
        self.assertEqual([call.args[0] for call in self.sleep.call_args_list], [10, 35])

    def test_radar_outage_keeps_publication(self):
        self.fetch.side_effect = [error(500) for _ in range(3)]
        manifest = self.root / "weather-radar.json"
        manifest.write_bytes(b"previous")
        self.assertEqual(radar.main(["--out", str(self.root), "--base-url", URL]), 1)
        self.assertEqual(manifest.read_bytes(), b"previous")
        self.assertEqual(self.fetch.call_count, 3)

    def test_empty_radar_window_keeps_manifest(self):
        manifest = self.root / "weather-radar.json"
        manifest.write_bytes(b"previous")
        self.fetch.side_effect = [Response(b"[]")]
        self.assertEqual(radar.main(["--out", str(self.root), "--base-url", URL]), 1)
        self.assertEqual(manifest.read_bytes(), b"previous")
        self.assertFalse((self.root / "keep.txt").exists())

    def test_no_retry_for_access_denied(self):
        self.fetch.side_effect = error(403)
        with self.assertRaises(HTTPError):
            http.listing(URL, "test")
        self.sleep.assert_not_called()

    def test_invalid_listing(self):
        self.fetch.side_effect = [Response(b"{}")]
        with self.assertRaises(ValueError):
            http.listing(URL, "test")

    def test_restarts_short_file_from_zero(self):
        payload = b"x" * (http.CHUNK + 5)
        self.fetch.side_effect = [Response(b"incomplete", 100), Response(payload)]
        cosmo.download(URL, self.target)
        self.assertEqual(self.target.read_bytes(), payload)
        self.assertFalse((self.root / "sample.part").exists())
        self.sleep.assert_called_once_with(20)

    def test_exhaustion_preserves_previous_file(self):
        self.fetch.side_effect = [Response(b"bad", 200), Response(b"")]
        with self.assertRaises(http.IncompleteRead):
            http.download(URL, self.target, "test")
        self.assertEqual(self.target.read_bytes(), b"old")
        self.assertFalse((self.root / "sample.part").exists())

    def test_unexpected_partial_response(self):
        self.fetch.side_effect = [Response(b"short", status=206)]
        with self.assertRaises(ValueError):
            http.download(URL, self.target, "test")
        self.assertEqual(self.target.read_bytes(), b"old")

    def forecast(self):
        maps = self.root / "maps.json"
        maps.write_text(json.dumps({"regions": [{"kind": "range", "bbox": [49, 19, 50, 20]}]}))
        return cosmo.main(["--maps", str(maps), "--out", str(self.root),
                           "--steps", "0", "--previous", str(self.target)])

    def test_pause_stops_all_cycles(self):
        for exc in (error(429), error(503, {"Retry-After": "90"})):
            self.fetch.reset_mock()
            self.fetch.side_effect = exc
            with self.assertRaises(http.SourcePaused):
                self.forecast()
            self.assertEqual(self.fetch.call_count, 1)
            self.sleep.assert_not_called()

    def test_older_and_equal_runs_skip_all_grib_downloads(self):
        stamp = "202612190000"
        items = [{"file": cosmo.step_file(stamp, 0), "url": URL},
                 {"file": f"{stamp}_{stamp}_lfff00000000c", "url": URL}]
        with patch.object(http, "listing", return_value=items), patch.object(cosmo, "download") as download:
            with patch.object(cosmo, "previous_run", return_value="202612190600"):
                self.assertEqual(self.forecast(), 1)
            with patch.object(cosmo, "previous_run", return_value=stamp):
                self.assertEqual(self.forecast(), 0)
            download.assert_not_called()


if __name__ == "__main__":
    unittest.main()
