from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import numpy as np

from test_decode import package, BODY
import publish_li as p

END = p.stamp("2026-12-18T22:40:03Z")
NOW = END + 50
PID = ("W_XX-EUMETSAT-Darmstadt,IMG+SAT,MTI1+LI-2-LFL--FD--x-x--ARC-x_C_EUMT_"
       "20261218224017_L2PF_OPE_20261218223003_20261218224003_N__O_0136_0000")
ITEM = {"id": PID, "properties": {"parentIdentifier": p.COLLECTION, "updated": p.iso(END+38),
                                  "date": p.iso(END-600)+"/"+p.iso(END)}}


class Memory:
    def __init__(self):
        self.items = {}

    def get(self, name):
        body = self.items.get(name)
        return body, hash(body) if body else None

    def put(self, name, data, previous=None):
        if self.get(name)[1] != previous:
            raise RuntimeError("concurrent write")
        self.items[name] = data


class Publish(unittest.TestCase):
    def setUp(self):
        self.store = Memory()
        self.cycle = p.select([ITEM], NOW)

    def publish(self, raw=None, when=NOW):
        return p.publish(self.store, self.cycle, lambda _: raw or package().getvalue(), lambda: when)

    def test_roundtrip_duplicate_and_rollback(self):
        self.publish()
        doc = json.loads(self.store.items[p.INDEX])
        self.assertEqual(len(doc["frames"]), 1)
        frame = doc["frames"][0]
        self.assertEqual(frame["count"], 2)
        self.assertEqual(p.key(self.store.items[p.PREFIX+frame["path"]]), frame["path"])
        for offset in (0, -600):
            p.publish(self.store, (END+offset, END+38, PID), lambda _: self.fail("duplicate"))
        self.assertEqual(len(self.store.items), 2)

    def test_retry_or_skip_partial(self):
        partial = deepcopy(ITEM)
        partial["properties"]["date"] = p.iso(END-410)+"/"+p.iso(END)
        partial["id"] = PID.replace("223003", "223313")
        self.assertIsNone(p.select([partial], NOW))
        items = iter([[partial], [], [ITEM]])
        waits = []
        self.assertEqual(p.discover(lambda: NOW, lambda: next(items), waits.append), self.cycle)
        self.assertEqual(waits, [30, 30])
        waits.clear()
        with self.assertRaises(RuntimeError):
            p.discover(lambda: NOW, lambda: [], waits.append)
        self.assertEqual(waits, [30, 30, 30])

    def test_ready_or_rate_limited_never_sleeps(self):
        waits = []
        self.assertEqual(p.discover(lambda: NOW, lambda: [ITEM], waits.append), self.cycle)
        def limited():
            raise p.HTTPError(p.CATALOG, 429, "slow down", {}, None)
        with self.assertRaisesRegex(RuntimeError, "rate limited"):
            p.discover(lambda: NOW, limited, waits.append)
        self.assertEqual(waits, [])

    def test_source_mismatch_and_old(self):
        self.assertIsNone(p.select([ITEM], END+901))
        for name in ("bad", PID.replace("224003_", "224004_")):
            with self.assertRaises(ValueError):
                p.select([dict(ITEM, id=name)], NOW)
        with self.assertRaises(ValueError):
            self.publish(when=END+901)
        self.assertNotIn(p.INDEX, self.store.items)

    def test_bad_quality(self):
        def warn(f, name):
            if name == BODY:
                f["l1b_missing_warning"][()] = 1
        with self.assertRaisesRegex(ValueError, "degraded input"):
            self.publish(package(warn).getvalue())
        self.assertFalse(self.store.items)

    def test_flagged_successor_does_not_change_previous_frame_or_index(self):
        self.publish()
        original = self.store.items.copy()
        for flag in (*p.WARNINGS, "truncated_flashes"):
            def warn(f, name):
                if name != BODY:
                    return
                if flag == "truncated_flashes":
                    del f[flag]
                    f[flag] = [1]
                else:
                    f[flag][()] = 1

            with self.subTest(flag=flag), self.assertRaises(p.QualityError) as rejected:
                p.publish(self.store, (END, END+41, PID), lambda _: package(warn).getvalue(), lambda: NOW)
            suffix = " scope=unknown" if flag == "truncated_flashes" else ""
            self.assertEqual(rejected.exception.reasons, flag + suffix)
            self.assertEqual(rejected.exception.window, p.iso(END))
            self.assertEqual(self.store.items, original)

    @staticmethod
    def truncated(values=(2,), dtype="u2", local=(0,), extra=None):
        def change(f, name):
            if name != BODY:
                return
            del f["truncated_flashes"]
            f["truncated_flashes"] = np.array(values, dtype)
            data = f["truncated_flashes"]
            data.attrs["long_name"] = np.bytes_("Truncated flash indices")
            f["latitude"][:] = [19000 if i in local else 10000 for i in range(3)]
            if extra:
                extra(f)
        return package(change).getvalue()

    def test_inspection_is_strict_and_reports_scope_even_with_rollout_enabled(self):
        raw = self.truncated()
        with patch.dict(p.os.environ, LI_REGIONAL_TRUNCATION_DEV="true"):
            report = p.inspect_product(PID, lambda _: raw)
        self.assertIn("flags=truncated_flashes scope=outside", report)
        with self.assertRaises(p.QualityError):
            self.publish(raw)
        self.assertFalse(self.store.items)

    def test_regional_opt_in_keeps_selected_rows_and_schema(self):
        for local in ((0,), ()):
            raw = self.truncated(local=local)
            strict = p.decode(p.BytesIO(raw))
            self.assertEqual(strict["warnings"], ["truncated_flashes"])
            self.assertEqual(strict["state"], "degraded")
            store = Memory()
            p.publish(store, self.cycle, lambda _: raw, lambda: NOW, allow_outside=True)
            index = json.loads(store.items[p.INDEX])
            self.assertEqual(index["state"], "detections" if local else "no_detections")
            self.assertFalse(index["coverageVerified"])
            self.assertNotIn("truncationScope", index)
            self.assertEqual(index["warnings"], [])
            frame = json.loads(store.items[p.PREFIX + index["frames"][0]["path"]])
            self.assertEqual(frame["flashes"], strict["flashes"])

    def test_either_index_convention_can_block_publication(self):
        self.publish()
        previous = self.store.items.copy()
        for local in ((1,), (2,), (0, 1, 2)):
            raw = self.truncated(local=local)
            with self.subTest(local=local), self.assertRaises(p.QualityError) as rejected:
                p.publish(self.store, (END, END+40, PID), lambda _: raw, lambda: NOW, allow_outside=True)
            self.assertIn("scope=possible_regional", rejected.exception.reasons)
            self.assertEqual(previous, self.store.items)

    def test_malformed_indices_and_l1b_flags_still_block_regional_mode(self):
        cases = [dict(values=v) for v in ((0,), (3,), (65535,), (2, 2), (2, 2, 2, 2))]
        cases.extend(dict(dtype=d) for d in ("i2", "u4", "f4"))
        cases.append(dict(extra=lambda f: f["truncated_flashes"].attrs.update(_FillValue=2)))
        cases.append(dict(extra=lambda f: f["truncated_flashes"].attrs.update(scale_factor=0.5)))
        for flag in p.WARNINGS:
            cases.append(dict(extra=lambda f, key=flag: f[key].__setitem__((), 1)))
        for options in cases:
            raw = self.truncated(**options)
            with self.subTest(options=options), self.assertRaises(p.QualityError):
                p.publish(self.store, self.cycle, lambda _: raw, lambda: NOW, allow_outside=True)
            self.assertFalse(self.store.items)

    def test_outside_exception_cannot_waive_an_unknown_warning(self):
        doc = p.decode(p.BytesIO(self.truncated()), assess_truncation=True)
        doc["warnings"].append("future_flag")
        with patch.object(p, "decode", return_value=doc), self.assertRaises(p.QualityError):
            p.publish(self.store, self.cycle, lambda _: b"", lambda: NOW, allow_outside=True)
        self.assertFalse(self.store.items)

    def test_regional_policy_requires_explicit_opt_in(self):
        for value in ("", "false", "1", "TRUE", "true"):
            with patch.dict(p.os.environ, LI_INSPECT_PRODUCT="", LI_REGIONAL_TRUNCATION_DEV=value), \
                    patch.object(p, "Weather"), patch.object(p, "discover"), patch.object(p, "publish") as send:
                p.run([])
                self.assertEqual(send.call_args.kwargs["allow_outside"], value == "true")

    def test_quality_message_is_allowlisted(self):
        error = p.QualityError(["l1b_missing_warning", "unsafe\n::error::text"], END)
        self.assertEqual(error.reasons, "l1b_missing_warning,unknown_flag")

    def test_invalid_scope_and_state_are_not_classified_as_source_warnings(self):
        for change in (dict(previewOnly=False), dict(bbox=[]), dict(state="degraded")):
            doc = p.decode(package())
            doc.update(change)
            with self.subTest(change=change), patch.object(p, "decode", return_value=doc):
                with self.assertRaisesRegex(ValueError, "invalid preview"):
                    self.publish()
            self.assertFalse(self.store.items)

    def test_failed_readback_preserves_index(self):
        with patch.object(self.store, "get", return_value=(None, None)):
            with self.assertRaisesRegex(ValueError, "readback"):
                self.publish()
        self.assertNotIn(p.INDEX, self.store.items)

    def test_gap_and_replacement(self):
        self.publish()
        doc = json.loads(self.store.items[p.INDEX])
        self.cycle = END, END+48, PID
        self.publish()
        self.assertEqual(len(json.loads(self.store.items[p.INDEX])["frames"]), 1)
        with patch.object(p, "decode", return_value=dict(doc, windowEnd=p.iso(END+1200),
                          windowStart=p.iso(END+600), flashes=[], state="no_detections")):
            self.cycle = END+1200, END+1230, PID
            self.publish(when=NOW+1200)
        self.assertEqual(json.loads(self.store.items[p.INDEX])["gapsBefore"], [p.iso(END+600)])

    def test_inspection_is_read_only_even_on_missing_or_malformed_input(self):
        with patch.object(p, "Weather", side_effect=AssertionError("unexpected R2 access")), \
                patch.object(p, "discover", side_effect=AssertionError("unexpected discovery")):
            for bad in ("", "other", PID + ".zip", PID + "\n", PID.replace("224003_", "224004_")):
                with self.subTest(bad=bad), patch.dict(p.os.environ, LI_INSPECT_PRODUCT=bad):
                    with self.assertRaises(ValueError):
                        p.run(["--inspect"])
            with patch.dict(p.os.environ, LI_INSPECT_PRODUCT=PID):
                with self.assertRaisesRegex(ValueError, "invalid mode"):
                    p.run([])
                with patch.object(p, "inspect_product", return_value="checked") as inspect:
                    self.assertEqual(p.run(["--inspect"]), "checked")
                    inspect.assert_called_once_with(PID)

    def test_inspection_reports_only_safe_metadata(self):
        def warn(f, name):
            if name == BODY:
                f["l1b_radiometric_warning"][()] = 1

        clean = p.inspect_product(PID, lambda _: package().getvalue())
        self.assertIn("passed quality checks", clean)
        self.assertEqual(p.inspect_product(PID, lambda _: package(warn).getvalue()),
                         f"::warning title=LI inspection::Rejected {p.iso(END)} "
                         "flags=l1b_radiometric_warning. Read-only.")
        with self.assertRaisesRegex(ValueError, "checksum"):
            p.inspect_product(PID, lambda _: package(corrupt=True).getvalue())

    def test_sdk_v2(self):
        from eumdac import DataStore
        from eumdac.token import OAuth2Token
        from eumdac.auth import Creds
        token = OAuth2Token().set_credentials(Creds("test", "test"))
        ds = DataStore(token)
        self.assertIn("/2.0.0/", ds.urls.get("datastore", "download product",
                                             vars={"collection_id": p.COLLECTION, "product_id": PID}))
        self.assertTrue(callable(ds.get_product(p.COLLECTION, PID).open))
