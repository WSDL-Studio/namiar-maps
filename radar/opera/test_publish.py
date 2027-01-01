"""Network-free tests of the OPERA DEV publisher and its storage boundary."""
import datetime as dt
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, quote, unquote, urlsplit
from xml.sax.saxutils import escape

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

    def test_coverage_outage_warns_after_first_failure_then_recovers_with_gaps(self):
        def put(key, data, mime, etag):
            self.assertEqual(self.store.read(key)[1], etag)
            (self.store.path / key).parent.mkdir(exist_ok=True)
            (self.store.path / key).write_bytes(data)

        self.store.put = Mock(side_effect=put)
        self.run_batch([NOW])
        before = self.store.read(p.INDEX)
        now = NOW + 6 * STEP
        scans = {now - i * STEP: ("scan", TAG) for i in range(6)}

        def convert(path, product, when):
            if when == now + STEP:
                return b"recovered"
            raise p.c.NoCoverage("regional gap")

        with patch.object(p, "fetch", return_value=b"hdf5"), patch.object(p.c, "convert", convert), \
                patch.object(p, "utcnow", return_value=now), \
                patch.dict(p.os.environ, GITHUB_STEP_SUMMARY=""):
            with self.assertRaisesRegex(RuntimeError, "no regional coverage"):
                p.scheduled(self.store, scans, now, {})
            metrics = {}
            self.assertIn("repeat", p.scheduled(self.store, scans, now, metrics))
            self.assertEqual(metrics["source_status"], "no_coverage")
            self.assertEqual(metrics["no_coverage"], 3)
            self.assertFalse(metrics["published"])
            self.assertEqual(self.store.read(p.INDEX), before)
            self.store.put.assert_called_once()
            scans[now + STEP] = ("recovered", TAG)
            with patch.object(p, "utcnow", return_value=now + STEP):
                metrics = {}
                p.scheduled(self.store, scans, now + STEP, metrics)
                self.assertEqual(metrics["converted"], 1)
                self.assertEqual(metrics["no_coverage"], 2)
                self.assertEqual(list(p.previous(self.index(), now + STEP)), [NOW, now + STEP])
                saved = self.store.read(p.INDEX)
                self.assertEqual(p.scheduled(self.store, scans, now + STEP, {}), "unchanged")
                self.assertEqual(self.store.read(p.INDEX), saved)
            scans[now + 2 * STEP] = ("next", TAG)
            with self.assertRaisesRegex(RuntimeError, "no regional coverage"):
                p.scheduled(self.store, scans, now + 2 * STEP, {})
            self.assertEqual(self.store.put.call_count, 2)

    def test_only_covered_observations_can_set_the_latest_time(self):
        def convert(when, source):
            if when == NOW:
                raise p.c.NoCoverage("gap")
            return b"valid"

        scans = {NOW: ("bad", TAG), NOW - STEP: ("good", TAG)}
        metrics = {}
        p.publish(self.store, NOW, lambda _: scans, convert, metrics=metrics)
        self.assertEqual(list(p.previous(self.index(), NOW)), [NOW - STEP])
        self.assertEqual(metrics["scan_age_at_commit_s"] // 1, 300)
        saved = self.store.read(p.INDEX)
        with self.assertRaises(p.c.NoCoverage):
            p.publish(self.store, NOW, lambda _: {NOW: ("bad", TAG), NOW - 3 * STEP: ("old", TAG)}, convert)
        self.assertEqual(self.store.read(p.INDEX), saved)
        with self.assertRaisesRegex(ValueError, "projection"):
            p.publish(self.store, NOW, lambda _: scans, Mock(side_effect=ValueError("projection")))
        self.assertEqual(self.store.read(p.INDEX), saved)

    def test_recheck_covered_time_before_commit_after_missing_latest(self):
        def convert(when, source):
            if when == NOW:
                raise p.c.NoCoverage("gap")
            return b"valid"

        scans = {NOW: ("bad", TAG), NOW - 2 * STEP: ("good", TAG)}
        with self.assertRaisesRegex(ValueError, "stale before commit"):
            p.publish(self.store, NOW, lambda _: scans, convert, clock=lambda: NOW + dt.timedelta(seconds=1))
        self.assertIsNone(self.store.read(p.INDEX)[0])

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


class OrdServer:
    """Synthetic ORD ListObjectsV2 pages: (day prefix, continuation token or None) -> XML. Records every request."""

    def __init__(self):
        self.pages = {}
        self.urls = []
        self.fail = set()

    ABSENT = object()

    def add(self, prefix, keys, token=None, next_token=None, truncated=None, tag=TAG):
        """truncated=None derives the flag from next_token; ABSENT leaves the element out."""
        flag = ("true" if next_token is not None else "false") if truncated is None else truncated
        body = "".join(f'<Contents><Key>{prefix}{k}</Key><ETag>"{tag}"</ETag></Contents>' for k in keys)
        nxt = "" if next_token is None else f"<NextContinuationToken>{escape(next_token)}</NextContinuationToken>"
        flag_xml = "" if flag is self.ABSENT else f"<IsTruncated>{flag}</IsTruncated>"
        self.pages[(prefix, token)] = (
            f'<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/">{flag_xml}{body}{nxt}'
            f'</ListBucketResult>').encode()

    def __call__(self, url):
        self.urls.append(url)
        self.assert_fixed_origin(url)
        query = parse_qs(urlsplit(url).query, keep_blank_values=True)
        prefix = query["prefix"][0]
        token = query["continuation-token"][0] if "continuation-token" in query else None
        if (prefix, token) in self.fail:
            raise OSError("ORD unavailable")
        return self.pages[(prefix, token)]

    @staticmethod
    def assert_fixed_origin(url):
        if not url.startswith(p.ORD + "?list-type=2&prefix="):
            raise AssertionError("request left the fixed ORD listing")


def scans(day, start, end, product="DBZH"):
    """File names of five-minute composites from start to end (HH:MM, inclusive) on day (YYYYMMDD)."""
    t = dt.datetime.strptime(day + start, "%Y%m%d%H:%M")
    stop = dt.datetime.strptime(day + end, "%Y%m%d%H:%M")
    out = []
    while t <= stop:
        out.append(f"OPERA@{t:%Y%m%dT%H%M}@0@{product}.h5")
        t += STEP
    return out


def utc(text):
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M").replace(tzinfo=dt.UTC)


D20 = "2026/12/20/OPERA/COMP/"
D21 = "2026/12/21/OPERA/COMP/"


class OrdPagination(unittest.TestCase):
    """ListObjectsV2 pagination of the ORD index (scheduled run 50714171684 failed on a two-page day)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = p.Local(Path(tmp.name) / "output")
        self.ord = OrdServer()

    def day_20(self, token="1Abc/+=="):
        """The 2026-12-20 shape: 928 keys on page one (DBZH up to 23:35), 13 on page two (DBZH 23:40-23:55)."""
        first = scans("20261220", "00:00", "23:35") + scans("20261220", "00:00", "23:35", "RATE")
        first += [f"OPERA@20261220T{i:04d}@0@ACRR.h5" for i in range(928 - len(first))]
        second = scans("20261220", "23:40", "23:55") + scans("20261220", "23:40", "23:55", "RATE")
        second += [f"OPERA@20261220T23{i:02d}@0@ACRR.h5" for i in range(13 - len(second))]
        self.assertEqual((len(first), len(second)), (928, 13))
        self.ord.add(D20, first, next_token=token)
        self.ord.add(D20, second, token=token)

    def snapshot(self):
        return sorted((f.relative_to(self.store.path).as_posix(), f.read_bytes()) for f in self.store.path.rglob("*")
                      if f.is_file())

    def publish(self, now):
        return p.publish(self.store, now, lambda at: p.discover(at, self.ord), lambda t, _: t.isoformat().encode(),
                         batch=36)

    def test_one_page(self):
        self.ord.add(D20, scans("20261220", "21:00", "23:55"))
        found = p.discover(utc("2026-12-20T23:59"), self.ord)
        self.assertEqual(max(found), utc("2026-12-20T23:55"))
        self.assertEqual(len(self.ord.urls), 1)
        self.assertNotIn("continuation-token", self.ord.urls[0])

    def test_newest_scans_on_the_second_page_are_published(self):
        self.day_20()
        now = utc("2026-12-20T23:59")
        found = p.discover(now, self.ord)
        self.assertEqual(len(self.ord.urls), 2)
        for t in ["23:40", "23:45", "23:50", "23:55"]:
            self.assertIn(utc("2026-12-20T" + t), found)
        self.assertEqual(found[utc("2026-12-20T23:55")][0], D20 + "OPERA@20261220T2355@0@DBZH.h5")
        self.ord.urls.clear()
        self.assertIn("latest=2026-12-20T23:55:00Z", self.publish(now))
        self.assertEqual(len(p.previous(json.loads(self.store.read(p.INDEX)[0]), now)), 36)

    def test_midnight_window_spans_both_paginated_days(self):
        self.day_20()
        self.ord.add(D21, scans("20261221", "00:00", "00:00"), next_token="day21")
        self.ord.add(D21, scans("20261221", "00:05", "00:05"), token="day21")
        now = utc("2026-12-21T00:07")
        found = p.discover(now, self.ord)
        self.assertEqual(max(found), utc("2026-12-21T00:05"))
        self.assertIn(utc("2026-12-20T23:55"), found)
        self.assertEqual(min(found), utc("2026-12-20T21:00"))
        self.assertEqual([parse_qs(urlsplit(u).query)["prefix"][0] for u in self.ord.urls], [D21, D21, D20, D20])

    def test_token_is_opaque_and_encoded_exactly_once(self):
        token = "a+b/c=d&e%20f g?h#i\u00e9"
        self.day_20(token)
        p.discover(utc("2026-12-20T23:59"), self.ord)
        second = self.ord.urls[1]
        self.assertEqual(second, p.ORD + "?list-type=2&prefix=" + D20 + "&continuation-token=" + quote(token, safe=""))
        self.assertEqual(unquote(second.split("&continuation-token=")[1]), token)
        for raw in "+/=& ?#":
            self.assertNotIn(raw, second.split("&continuation-token=")[1])

    def test_missing_empty_and_repeated_tokens_fail_the_whole_listing(self):
        cases = {
            "missing": dict(truncated="true"),
            "empty": dict(next_token=""),
        }
        for name, page in cases.items():
            with self.subTest(name):
                self.ord = OrdServer()
                self.ord.add(D20, scans("20261220", "20:30", "23:35"), **page)
                with self.assertRaisesRegex(ValueError, "continuation token"):
                    p.discover(utc("2026-12-20T23:59"), self.ord)
        self.ord = OrdServer()
        self.ord.add(D20, scans("20261220", "20:30", "23:35"), next_token="same")
        self.ord.add(D20, scans("20261220", "23:40", "23:55"), token="same", next_token="same")
        with self.assertRaisesRegex(ValueError, "continuation token") as caught:
            p.discover(utc("2026-12-20T23:59"), self.ord)
        self.assertNotIn("same", str(caught.exception))
        self.assertEqual(len(self.ord.urls), 2)

    def test_invalid_truncation_flag_and_malformed_page(self):
        for flag in ["TRUE", "1", "", OrdServer.ABSENT]:
            with self.subTest(flag=flag):
                self.ord = OrdServer()
                self.ord.add(D20, scans("20261220", "23:00", "23:55"), truncated=flag)
                with self.assertRaisesRegex(ValueError, "truncation flag"):
                    p.discover(utc("2026-12-20T23:59"), self.ord)
        for body in [b"<ListBucketResult><IsTruncated>false", b"<Error><Code>AccessDenied</Code></Error>"]:
            with self.subTest(body=body):
                with self.assertRaisesRegex(ValueError, "malformed ORD page"):
                    p.discover(utc("2026-12-20T23:59"), lambda _: body)

    def test_page_limit(self):
        for i in range(p.PAGES + 1):
            self.ord.add(D20, [], token=None if i == 0 else f"t{i}", next_token=f"t{i + 1}")
        with self.assertRaisesRegex(ValueError, "page limit"):
            p.discover(utc("2026-12-20T23:59"), self.ord)
        self.assertEqual(len(self.ord.urls), p.PAGES)

    def test_duplicate_key_across_pages(self):
        self.ord.add(D20, scans("20261220", "23:00", "23:35"), next_token="next")
        self.ord.add(D20, scans("20261220", "23:35", "23:55"), token="next", tag=TAG2)
        with self.assertRaisesRegex(ValueError, "duplicate ORD key"):
            p.discover(utc("2026-12-20T23:59"), self.ord)

    def test_incomplete_listings_change_no_frame_or_manifest(self):
        cases = {
            "failed later fetch": lambda: self.ord.fail.add((D20, "next")),
            "missing token": lambda: self.ord.add(D20, scans("20261220", "20:00", "23:35"), truncated="true"),
            "repeated token": lambda: self.ord.add(D20, scans("20261220", "23:40", "23:55"), token="next",
                                                   next_token="next"),
            "page limit": lambda: [self.ord.add(D20, [], token=t, next_token=n) for t, n in
                                   [("next", "n2"), ("n2", "n3"), ("n3", "n4"), ("n4", "n5")]],
        }
        for name, damage in cases.items():
            with self.subTest(name):
                self.setUp()
                self.ord.add(D20, scans("20261220", "20:00", "23:35"), next_token="next")
                self.ord.add(D20, scans("20261220", "23:40", "23:55"), token="next")
                self.publish(utc("2026-12-20T23:39"))
                before = self.snapshot()
                damage()
                with self.assertRaises((ValueError, OSError)) as caught:
                    self.publish(utc("2026-12-20T23:59"))
                self.assertNotIn("next", str(caught.exception))
                self.assertEqual(before, self.snapshot(), "no frame or manifest may change on an incomplete listing")

    def test_complete_but_stale_listing_still_fails(self):
        """2026-12-21: a complete listing whose newest DBZH is 05:30 must not publish at 10:03 (09:03 UTC)."""
        self.ord.add(D21, scans("20261221", "00:00", "05:30") + scans("20261221", "00:00", "09:00", "RATE"),
                     next_token="p2")
        self.ord.add(D21, scans("20261221", "09:05", "09:00", "RATE"), token="p2")
        with self.assertRaisesRegex(ValueError, "no recent DBZH"):
            self.publish(utc("2026-12-21T09:03"))
        self.assertIsNone(self.store.read(p.INDEX)[0])
        # Within reach of the window, the old scan is refused by the freshness check, not hidden.
        self.assertEqual(max(p.discover(utc("2026-12-21T05:45"), self.ord)), utc("2026-12-21T05:30"))
        with self.assertRaisesRegex(ValueError, "freshness window"):
            self.publish(utc("2026-12-21T05:41"))


S3 = "http://s3.amazonaws.com/doc/2006-03-01/"
VALID_FIRST = (f'<ListBucketResult xmlns="{S3}"><Prefix>{D20}</Prefix><KeyCount>1</KeyCount>'
               f'<IsTruncated>true</IsTruncated><Contents><Key>{D20}OPERA@20261220T2350@0@DBZH.h5</Key>'
               f'<ETag>"{TAG}"</ETag></Contents><NextContinuationToken>tok/1+=</NextContinuationToken>'
               f'</ListBucketResult>').encode()
MALFORMED = {
    "empty key count": b"<ListBucketResult><IsTruncated>false</IsTruncated><KeyCount/></ListBucketResult>",
    "empty prefix": b"<ListBucketResult><IsTruncated>false</IsTruncated><Prefix/></ListBucketResult>",
    # The four pages of the review reproduction.
    "other root name": b"<OtherListBucketResult><IsTruncated>false</IsTruncated></OtherListBucketResult>",
    "contents without key": b"<ListBucketResult><IsTruncated>false</IsTruncated><Contents/></ListBucketResult>",
    "two truncation flags":
        b"<ListBucketResult><IsTruncated>false</IsTruncated><IsTruncated>true</IsTruncated></ListBucketResult>",
    "key count without entries":
        b"<ListBucketResult><IsTruncated>false</IsTruncated><KeyCount>2</KeyCount></ListBucketResult>",
    # Further shapes of the same kind.
    "foreign namespace": b'<ListBucketResult xmlns="urn:other"><IsTruncated>false</IsTruncated></ListBucketResult>',
    "missing truncation flag": b"<ListBucketResult></ListBucketResult>",
    "blank key": b"<ListBucketResult><IsTruncated>false</IsTruncated><Contents><Key> </Key></Contents>"
                 b"</ListBucketResult>",
    "two keys in one entry": f"<ListBucketResult><IsTruncated>false</IsTruncated><Contents><Key>{D20}a</Key>"
                             f"<Key>{D20}b</Key></Contents></ListBucketResult>".encode(),
    "key count too small": f"<ListBucketResult><IsTruncated>false</IsTruncated><KeyCount>0</KeyCount>"
                           f"<Contents><Key>{D20}a</Key></Contents></ListBucketResult>".encode(),
    "key count not a number": b"<ListBucketResult><IsTruncated>false</IsTruncated><KeyCount>x</KeyCount>"
                              b"</ListBucketResult>",
    "two key counts": b"<ListBucketResult><IsTruncated>false</IsTruncated><KeyCount>0</KeyCount>"
                      b"<KeyCount>0</KeyCount></ListBucketResult>",
    "other prefix": b"<ListBucketResult><Prefix>2026/12/19/OPERA/COMP/</Prefix><IsTruncated>false</IsTruncated>"
                    b"</ListBucketResult>",
    "common prefixes": b"<ListBucketResult><IsTruncated>false</IsTruncated><CommonPrefixes><Prefix>x/</Prefix>"
                       b"</CommonPrefixes></ListBucketResult>",
    "truncated without token": b"<ListBucketResult><IsTruncated>true</IsTruncated></ListBucketResult>",
    "truncated with blank token": b"<ListBucketResult><IsTruncated>true</IsTruncated>"
                                  b"<NextContinuationToken>  </NextContinuationToken></ListBucketResult>",
    "truncated with two tokens": b"<ListBucketResult><IsTruncated>true</IsTruncated><NextContinuationToken>a"
                                 b"</NextContinuationToken><NextContinuationToken>b</NextContinuationToken>"
                                 b"</ListBucketResult>",
}


class OrdPageValidation(unittest.TestCase):
    """Every ListObjectsV2 page must be well formed before a listing counts as complete."""

    NOW = utc("2026-12-20T23:59")

    def pages(self, first, second=None):
        def get(url):
            query = parse_qs(urlsplit(url).query)
            if "continuation-token" not in query:
                return first
            if query["continuation-token"] != ["tok/1+="]:
                raise AssertionError("a page was requested with a token no valid page handed out")
            return second
        return get

    def test_malformed_pages_are_rejected_first_and_after_a_valid_page(self):
        for name, page in MALFORMED.items():
            for position, get in [("first", self.pages(page)), ("second", self.pages(VALID_FIRST, page))]:
                with self.subTest(name, page=position), self.assertRaises(ValueError) as caught:
                    p.discover(self.NOW, get)
                self.assertNotIn("tok/1", str(caught.exception))

    def test_valid_page_shapes(self):
        final = f"<ListBucketResult><IsTruncated>false</IsTruncated></ListBucketResult>".encode()
        empty_s3 = f'<ListBucketResult xmlns="{S3}"><Prefix>{D20}</Prefix><KeyCount>0</KeyCount>' \
                   f'<IsTruncated>false</IsTruncated></ListBucketResult>'.encode()
        rate = f'<ListBucketResult xmlns="{S3}"><KeyCount>2</KeyCount><IsTruncated>false</IsTruncated>' \
               f'<Contents><Key>{D20}OPERA@20261220T2355@0@RATE.h5</Key><ETag>"{TAG}"</ETag></Contents>' \
               f'<Contents><Key>{D20}OPERA@20261220T2355@0@DBZH.h5</Key><ETag>"{TAG}"</ETag></Contents>' \
               f'</ListBucketResult>'.encode()
        self.assertEqual(p.discover(self.NOW, self.pages(empty_s3)), {}, "a legitimately empty day")
        self.assertEqual(list(p.discover(self.NOW, self.pages(rate))), [utc("2026-12-20T23:55")], "RATE excluded")
        self.assertEqual(list(p.discover(self.NOW, self.pages(VALID_FIRST, final))), [utc("2026-12-20T23:50")])

    def test_key_counts_of_the_real_two_page_day(self):
        """928 entries on a truncated page and 13 on the last: fewer than 1000 never means complete."""
        first = scans("20261220", "00:00", "23:35") + scans("20261220", "00:00", "23:35", "RATE")
        first += [f"OPERA@20261220T{i:04d}@0@ACRR.h5" for i in range(928 - len(first))]
        second = scans("20261220", "23:40", "23:55") + scans("20261220", "23:40", "23:55", "RATE")
        second += [f"OPERA@20261220T23{i:02d}@0@ACRR.h5" for i in range(13 - len(second))]

        def page(keys, truncated, token=""):
            body = "".join(f'<Contents><Key>{D20}{k}</Key><ETag>"{TAG}"</ETag></Contents>' for k in keys)
            nxt = f"<NextContinuationToken>{token}</NextContinuationToken>" if token else ""
            return (f'<ListBucketResult xmlns="{S3}"><Prefix>{D20}</Prefix><KeyCount>{len(keys)}</KeyCount>'
                    f'<MaxKeys>1000</MaxKeys><IsTruncated>{truncated}</IsTruncated>{body}{nxt}'
                    f'</ListBucketResult>').encode()

        found = p.discover(self.NOW, self.pages(page(first, "true", "tok/1+="), page(second, "false")))
        self.assertEqual(max(found), utc("2026-12-20T23:55"))
        with self.assertRaisesRegex(ValueError, "truncation"):
            p.discover(self.NOW, self.pages(page(first, "false").replace(b"false", b"FALSE")))


class ScheduledDiscovery(unittest.TestCase):
    """Discovery through the scheduled DEV path (await_scan, then scheduled) with the #47 local store pattern."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = p.Local(self.root / "output")

        def put(key, data, mime, etag):
            self.assertEqual(self.store.read(key)[1], etag)
            (self.store.path / key).parent.mkdir(exist_ok=True)
            (self.store.path / key).write_bytes(data)

        self.store.put = Mock(side_effect=put)
        self.ord = OrdServer()
        patcher = patch.dict(p.os.environ, GITHUB_STEP_SUMMARY=str(self.root / "summary"))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.listings = 0

    def attempt(self, now, get=None):
        """One scheduled run at a fixed clock: await_scan with real discovery, then scheduled()."""
        get = get or self.ord

        def listing(at):
            self.listings += 1
            return p.discover(at, get)

        def offline_fetch(url, etag=None):
            # publish() binds render() as its default converter; render() downloads through the module's fetch.
            self.assertTrue(url.startswith(p.ORD + D20) and etag == TAG)
            return b"hdf5"

        with patch.object(p, "utcnow", lambda: now), patch.object(p, "fetch", offline_fetch), \
                patch.object(p.c, "convert", lambda _path, _product, when: when.isoformat().encode()), \
                patch("builtins.print") as output:
            scans = p.await_scan(listing=listing, clock=lambda: now, sleep=lambda _: None)
            result = p.scheduled(self.store, scans, now, {})
        self.output = [call.args[0] for call in output.call_args_list if call.args]
        return result

    def snapshot(self):
        return sorted((f.relative_to(self.store.path).as_posix(), f.read_bytes())
                      for f in self.store.path.rglob("*") if f.is_file())

    def serve(self, last):
        """A complete two-page day with DBZH every five minutes from 21:00 up to last (HH:MM)."""
        self.ord = OrdServer()
        self.ord.add(D20, scans("20261220", "21:00", "22:00"), next_token="opaque/token+1")
        self.ord.add(D20, scans("20261220", "22:05", last) + scans("20261220", "22:05", last, "RATE"),
                     token="opaque/token+1")

    def test_invalid_listings_are_errors_on_every_attempt_without_state_changes(self):
        self.serve("23:00")
        self.attempt(utc("2026-12-20T23:04"))
        for outage in [False, True]:
            if outage:
                self.serve("23:00")
                with self.assertRaisesRegex(RuntimeError, "upstream stale"):
                    self.attempt(utc("2026-12-20T23:20"))
            before = self.snapshot()
            self.assertEqual(any(name == p.INCIDENT for name, _ in before), outage)
            for name, page in MALFORMED.items():
                for attempt in range(2):
                    with self.subTest(name, outage=outage, attempt=attempt):
                        with self.assertRaises(ValueError) as caught:
                            self.attempt(utc("2026-12-20T23:30"), OrdPageValidation().pages(VALID_FIRST, page))
                        self.assertNotIn("tok/1", str(caught.exception))
                        self.assertFalse(any("tok/1" in line or "opaque/token" in line for line in self.output))
                        self.assertEqual(before, self.snapshot())

    def test_stale_reports_once_and_a_fresh_recovery_publishes_and_rearms(self):
        self.serve("23:00")
        self.attempt(utc("2026-12-20T23:04"))
        published = self.store.read(p.INDEX)[0]
        with self.assertRaisesRegex(RuntimeError, "upstream stale"):
            self.attempt(utc("2026-12-20T23:20"))
        self.assertIn("repeat", self.attempt(utc("2026-12-20T23:30")))
        self.assertTrue(any(line.startswith("::warning::") for line in self.output))
        self.assertEqual(published, self.store.read(p.INDEX)[0])
        self.assertEqual(self.store.put.call_count, 1)
        # The source recovers: the newest scan is on the second page, published within 600 s.
        self.serve("23:35")
        self.assertIn("latest=2026-12-20T23:35:00Z", self.attempt(utc("2026-12-20T23:39")))
        self.assertNotEqual(published, self.store.read(p.INDEX)[0])
        with self.assertRaisesRegex(RuntimeError, "upstream stale"):
            self.attempt(utc("2026-12-20T23:50"))
        self.assertEqual(self.store.put.call_count, 2)
        self.assertFalse(any("opaque/token" in line for line in self.output))


class Arrival(unittest.TestCase):
    def simulate(self, start, available, latency=0, lag=None):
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
            previous = {scan - lag: ('old', 'tag')} if lag else {}
            return {scan: ('dbzh', 'tag')} if ready else previous

        with patch("builtins.print"):
            data = p.await_scan(listing, clock, advance)
        self.assertEqual(scan in data, probes[-1] >= available)
        return probes

    def test_on_time(self):
        self.assertEqual(self.simulate(353, 260), [353])

    def test_delayed_crosses_midnight(self):
        self.assertEqual(self.simulate(350, 399), [350, 390, 450])

    def test_single_late_scan_gets_one_last_probe(self):
        self.assertEqual(self.simulate(344, 460, lag=STEP), [344, 390, 450, 470])
        self.assertEqual(self.simulate(346, 999, lag=STEP), [346, 390, 450, 470])
        self.assertEqual(self.simulate(344, 999, lag=2 * STEP), [344, 390, 450])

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
