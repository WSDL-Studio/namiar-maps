"""Network-free tests of the OPERA DEV publisher and its storage boundary."""
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import publish as p
from test_convert import fixture, NOW

STEP = dt.timedelta(minutes=5)
TAG = "a" * 32
TAG2 = "b" * 32


class PublishTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = p.Local(self.root / "output")

    def run_batch(self, times, now=NOW, **kwargs):
        return p.publish(self.store, now, lambda _: {t: ("key", TAG) for t in times},
                         lambda t, _: t.isoformat().encode(), **kwargs)

    def index(self):
        return json.loads(self.store.read(p.INDEX)[0])

    def test_stale_incident_reports_once_per_verified_manifest(self):
        def put(key, data, mime, etag):
            self.assertEqual(self.store.read(key)[1], etag)
            (self.store.path / key).parent.mkdir(exist_ok=True)
            (self.store.path / key).write_bytes(data)

        self.store.put = Mock(side_effect=put)
        self.run_batch([NOW])
        raw = self.store.read(p.INDEX)
        now = NOW + 3 * STEP
        metrics = {}
        with patch.dict(p.os.environ, GITHUB_STEP_SUMMARY=str(self.root / "summary")):
            with self.assertRaisesRegex(RuntimeError, "upstream stale"):
                p.scheduled(self.store, {NOW: ("key", TAG)}, now, metrics)
            with patch("builtins.print") as output:
                for _ in range(10):
                    self.assertIn("repeat", p.scheduled(self.store, {}, now, metrics))
                self.assertTrue(output.call_args.args[0].startswith("::warning::"))
            self.assertIn("No update published", (self.root / "summary").read_text())
        self.store.put.assert_called_once()
        self.assertFalse(metrics["published"])
        self.assertEqual(self.store.read(p.INDEX), raw)
        self.assertEqual(len(list((self.store.path / "frames").iterdir())), 1)
        self.run_batch([now], now)
        with self.assertRaisesRegex(RuntimeError, "upstream stale"):
            p.scheduled(self.store, {}, now + 3 * STEP, {})
        self.assertEqual(self.store.put.call_count, 2)

    def test_stale_handling_does_not_hide_failures_or_change_cutoff(self):
        self.run_batch([NOW])
        with self.assertRaisesRegex(ValueError, "rollback"):
            p.scheduled(self.store, {NOW - STEP: ("key", TAG)}, NOW + 3 * STEP, {})
        with patch.object(p, "publish", side_effect=OSError("upload")):
            with self.assertRaisesRegex(OSError, "upload"):
                p.scheduled(self.store, {NOW: ("key", TAG)}, NOW + 2 * STEP, {})
        self.store.put = Mock(side_effect=OSError("storage"))
        with self.assertRaisesRegex(OSError, "storage"):
            p.scheduled(self.store, {}, NOW + 3 * STEP, {})
        (self.store.path / p.INDEX).write_bytes(b"invalid")
        with self.assertRaises(ValueError):
            p.scheduled(self.store, {}, NOW + 3 * STEP, {})

    def test_timings_do_not_change_manifest_or_expose_keys(self):
        metrics = {}
        self.run_batch([NOW], metrics=metrics)
        self.assertEqual(metrics["converted"], 1)
        self.assertEqual(set(metrics), {"index_read_ms", "conversion_ms", "upload_ms", "verify_ms",
                                        "commit_ms", "scan_age_at_commit_s", "converted"})
        self.assertTrue(all(isinstance(v, (int, float)) and v >= 0 for v in metrics.values()))
        self.assertFalse(set(metrics).intersection(self.index()))
        unchanged = {}
        self.assertEqual(self.run_batch([NOW], metrics=unchanged), "unchanged")
        self.assertFalse(unchanged)

    def test_listing_telemetry_needs_no_additional_requests(self):
        now = NOW + dt.timedelta(seconds=330)
        listing = Mock(return_value={NOW: ("key", TAG)})
        metrics = {}
        p.await_scan(listing=listing, clock=lambda: now, metrics=metrics)
        listing.assert_called_once_with(now)
        self.assertEqual(metrics, {"first_listing_age_s": 330, "last_listing_age_s": 330, "listings": 1})

    def test_real_conversion(self):
        data = fixture(self.root).read_bytes()
        with patch.object(p, "fetch", return_value=data):
            p.publish(self.store, NOW, lambda _: {NOW: ("key", TAG)})
        doc = self.index()
        f = p.previous(doc, NOW)[NOW]
        self.assertEqual(p.c.png_grey_read(self.store.read(f["path"])[0])[:2], (1024, 1024))
        self.assertEqual(doc["layers"][0]["unit"], "dBZ")
        self.assertIs(doc["previewOnly"], True)

    def test_incremental_newest_first_and_noop(self):
        times = [NOW - STEP*i for i in range(5)]
        self.run_batch(times)
        self.assertEqual(list(p.previous(self.index(), NOW)), sorted(times[:3]))
        self.run_batch(times)
        before = self.index()
        self.assertEqual(len(p.previous(before, NOW)), 5)
        self.assertEqual(self.run_batch(times), "unchanged")
        self.assertEqual(self.index(), before)

    def test_three_hours_relative_to_latest_scan_not_wall_clock(self):
        times = [NOW - STEP*i for i in range(38)]
        self.run_batch(times, NOW + STEP, batch=36)
        frames = p.previous(self.index(), NOW + STEP)
        self.assertEqual(len(frames), 36)
        self.assertEqual(min(frames), NOW - STEP*35)
        self.assertEqual(self.run_batch(times, NOW + STEP), "unchanged")

    def test_retention_and_gap(self):
        self.run_batch([NOW - STEP*i for i in range(36)], batch=36)
        self.run_batch([NOW + 2*STEP], NOW + 2*STEP)
        times = p.previous(self.index(), NOW + 2*STEP)
        self.assertEqual(len(times), 35)
        self.assertNotIn(NOW+STEP, times)
        self.assertEqual(min(times), NOW-33*STEP)

    def test_correction_same_time_and_duplicate_png(self):
        self.run_batch([NOW])
        old = self.index()
        p.publish(self.store, NOW, lambda _: {NOW: ('x', TAG2), NOW-STEP: ('y', TAG)},
                  lambda *_: b"corrected")
        self.assertNotEqual(self.index()["revision"], old["revision"])
        frames = p.previous(self.index(), NOW)
        self.assertEqual(frames[NOW]["path"], frames[NOW-STEP]["path"])
        self.assertEqual(frames[NOW]["sourceETag"], TAG2)

    def test_reject_rollback_empty_future_delayed_stale_and_off_cadence(self):
        self.run_batch([NOW])
        before = self.index()
        for times, at in [([], NOW), ([NOW-STEP], NOW), ([NOW+STEP], NOW),
                          ([NOW], NOW+dt.timedelta(seconds=601)), ([NOW+dt.timedelta(seconds=1)], NOW+STEP)]:
            with self.subTest(times=times), self.assertRaises(ValueError):
                self.run_batch(times, at)
        with self.assertRaisesRegex(ValueError, "stale before commit"):
            self.run_batch([NOW+STEP], NOW+STEP, clock=lambda: NOW+STEP*4)
        self.assertEqual(before, self.index())

    def test_exact_freshness_boundary(self):
        self.run_batch([NOW], NOW+2*STEP)
        self.assertEqual(self.index()["generatedAt"], "2026-12-16T11:10:00Z")

    def test_bad_frame_interrupt_and_corrupt_reused_frame_preserve_index(self):
        self.run_batch([NOW])
        before = self.index()
        with patch.object(self.store, "ensure", side_effect=OSError), self.assertRaises(OSError):
            self.run_batch([NOW+STEP], NOW+STEP)
        self.assertEqual(before, self.index())
        frame = p.previous(before, NOW)[NOW]
        (self.store.path / frame["path"]).write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "corrupt frame"):
            self.run_batch([NOW+STEP], NOW+STEP)
        self.assertEqual(before, self.index())

    def test_no_upload_when_conversion_fails(self):
        def convert(t, _):
            if t < NOW:
                raise ValueError("broken hdf5")
            return b"data"
        with self.assertRaisesRegex(ValueError, "broken hdf5"):
            p.publish(self.store, NOW, lambda _: {t: ('x', TAG) for t in [NOW, NOW-STEP]}, convert)
        self.assertFalse(list((self.store.path/"frames").iterdir()))
        self.assertIsNone(self.store.read(p.INDEX)[0])

    def test_concurrent_writer_and_malformed_index(self):
        self.run_batch([NOW])
        with self.assertRaisesRegex(ValueError, "changed"):
            self.store.commit(b"garbage", None)
        doc = self.index()
        doc["layers"][0]["frames"][0]["path"] = "../bad"
        with self.assertRaises(ValueError):
            p.previous(doc, NOW)

    def test_midnight_and_truncated_listing(self):
        midnight = NOW.replace(hour=0)
        def xml(url):
            day = '20261215T2355' if '/15/' in url else '20261216T0000'
            prefix = url.split('prefix=')[1]
            return f"""<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">
                <IsTruncated>false</IsTruncated>
                <Contents><Key>{prefix}OPERA@{day}@0@DBZH.h5</Key><ETag>"{TAG}"</ETag></Contents>
                <Contents><Key>{prefix}OPERA@{day}@0@RATE.h5</Key></Contents>
                <Contents><Key>{prefix}OPERA@20261216T0005@0@DBZH.h5</Key></Contents>
                </ListBucketResult>""".encode()
        self.assertEqual(set(p.discover(midnight, xml)), {midnight, midnight-STEP})
        with self.assertRaises(ValueError):
            p.discover(midnight, lambda url: xml(url).replace(b'false', b'true'))

    def test_r2_conditions_and_namespace(self):
        store = object.__new__(p.Weather)
        store.s3 = Mock()
        store.commit(b"first", None)
        store.commit(b"next", '"old"')
        store.ensure("frames/" + "f"*64 + ".png", b"frame")
        first, second, frame = [c.kwargs for c in store.s3.put_object.call_args_list]
        for obj in [first, second, frame]:
            self.assertEqual(obj["Bucket"], "namiar-weather-public")
            self.assertTrue(obj["Key"].startswith("dev/weather/opera/"))
        self.assertEqual(first["IfNoneMatch"], "*")
        self.assertEqual(second["IfMatch"], '"old"')
        self.assertEqual(frame["IfNoneMatch"], "*")


class Arrival(unittest.TestCase):
    def simulate(self, start, available, latency=0):
        scan = dt.datetime(2026, 12, 18, 23, 55, tzinfo=dt.UTC)
        elapsed = start
        probes = []

        def clock():
            return scan + dt.timedelta(seconds=elapsed)

        def advance(n):
            nonlocal elapsed
            self.assertGreaterEqual(n, 0)
            elapsed += n

        def listing(now):
            probes.append(elapsed)
            ready = elapsed >= available
            advance(latency)
            return {scan: ('dbzh', 'tag')} if ready else {}

        with patch("builtins.print"):
            data = p.await_scan(listing, clock, advance)
        self.assertEqual(bool(data), probes[-1] >= available)
        return probes

    def test_on_time(self):
        self.assertEqual(self.simulate(353, 260), [353])

    def test_delayed_crosses_midnight(self):
        self.assertEqual(self.simulate(350, 399), [350, 390, 450])

    def test_bounded_outage(self):
        self.assertEqual(self.simulate(244, 999), [260, 270, 285, 300, 330, 390, 450])
        self.assertEqual(self.simulate(469, 999), [469])

    def test_early_runner_and_slow_listing(self):
        self.assertEqual(self.simulate(244, 266), [260, 270])
        self.assertEqual(self.simulate(260, 288, 27), [260, 300])

    def test_failed_listing_is_not_retried(self):
        def fail(_):
            raise OSError("ORD unavailable")
        with self.assertRaises(OSError):
            p.await_scan(fail, lambda: dt.datetime(2026, 1, 1, tzinfo=dt.UTC), lambda _: None)


if __name__ == "__main__":
    unittest.main()
