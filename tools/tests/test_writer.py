"""Exercise the pinned writer download without external requests."""
from io import BytesIO
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / ".github/actions/map-tools"))
import writer


def limited(after="7"):
    return HTTPError(writer.URL, 429, "Too Many Requests", {"Retry-After": after}, None)


class WriterTest(unittest.TestCase):
    def test_wait_then_use_pinned_bytes(self):
        opener = Mock(side_effect=[limited(), BytesIO(b"ok")])
        sleep, dest = Mock(), Mock()
        with patch.object(writer, "SHA256", writer.hashlib.sha256(b"ok").hexdigest()):
            writer.fetch(dest, opener, sleep)
        self.assertGreaterEqual(sleep.call_args.args[0], 7)
        dest.write_bytes.assert_called_once_with(b"ok")

    def test_long_delay_switches_hosts_without_retrying_early(self):
        opener = Mock(side_effect=[limited("120"), BytesIO(b"bad")])
        sleep, dest = Mock(), Mock()
        with self.assertRaises(ValueError):
            writer.fetch(dest, opener, sleep)
        self.assertEqual(opener.call_args.args[0], writer.MIRROR)
        sleep.assert_not_called()
        dest.write_bytes.assert_not_called()

    def test_all_rate_limited(self):
        opener = Mock(side_effect=[limited()] * 6)
        dest = Mock()
        with self.assertRaises(HTTPError):
            writer.fetch(dest, opener, Mock())
        self.assertEqual(opener.call_count, 6)
        dest.write_bytes.assert_not_called()

    def test_permanent_failure_and_invalid_cache(self):
        with self.assertRaises(ValueError):
            writer.verify(b"not a plugin")
        opener = Mock(side_effect=HTTPError(writer.URL, 404, "Missing", {}, None))
        with self.assertRaises(HTTPError):
            writer.fetch(Mock(), opener, Mock())
        self.assertEqual(opener.call_count, 1)


if __name__ == "__main__":
    unittest.main()
