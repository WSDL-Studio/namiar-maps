from copy import deepcopy
from hashlib import md5
from io import BytesIO
import json
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile
import zlib

import h5py

import numpy as np

from test_decode import package, BODY
import inspect_clm as clm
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


class CloudInspectionTests(unittest.TestCase):
    def test_only_exact_explicit_inspection_can_use_clouds(self):
        with patch.object(p, "Weather", side_effect=AssertionError("unexpected storage access")), \
                patch.object(p, "discover", side_effect=AssertionError("unexpected discovery")), \
                patch.object(clm, "measure", return_value="measured") as measure:
            with patch.dict(p.os.environ, LI_INSPECT_PRODUCT="FCI-2-CLM"):
                self.assertEqual(p.run(["--inspect"]), "measured")
                with self.assertRaises(ValueError):
                    p.run([])
            for invalid in ("FCI-2-CLM ", "fci-2-clm", "FCI-2-CLM.zip"):
                with patch.dict(p.os.environ, LI_INSPECT_PRODUCT=invalid), self.assertRaises(ValueError):
                    p.run(["--inspect"])
            measure.assert_called_once_with(p.download)

    def test_catalog_rejects_stale_future_wrong_collection_and_bad_window(self):
        item = cloud_item(b"test")
        end = p.stamp(CLOUD_END)
        self.assertEqual(clm.latest([item], end + 1920)[2], item["id"])
        for now in (end - 1, end + 1921):
            with self.assertRaises(ValueError):
                clm.latest([item], now)
        for key, value in (("parentIdentifier", p.COLLECTION), ("date", CLOUD_END + "/" + CLOUD_END),
                           ("updated", "2026-12-30T13:30:00Z")):
            invalid = deepcopy(item)
            invalid["properties"][key] = value
            with self.assertRaises(ValueError):
                clm.latest([invalid], end + 500)

    def test_orientation_against_independent_projection(self):
        x = np.arange(1, clm.SIDE + 1) * -5.58877764e-5 + 0.155619517
        lat, lon = np.deg2rad([[49.29, 52.23, 54.35], [19.94, 21.01, 18.65]])
        row, col = clm.indexes(lon, lat, (x, -x), (6378137, 6356752, 35786400))
        self.assertEqual(row.tolist(), [5021, 5101, 5158])
        self.assertEqual(col.tolist(), [3448, 3435, 3335])

    def test_in_memory_scan_and_lossless_codes(self):
        raw = cloud_zip()
        item = cloud_item(raw)
        fetch = Mock(return_value=raw)
        report = json.loads(clm.measure(fetch, lambda: [item], lambda: p.stamp(CLOUD_END) + 600))
        fetch.assert_called_once_with(item["id"], collection=clm.COLLECTION)
        self.assertEqual(report["unknownClearCloud"], [0, 0, 160000])
        self.assertEqual(report["catalogLagSeconds"], 480)
        self.assertLess(report["pngBytes"], 524288)
        codes = np.tile(np.array([0, 1, 2, 1], dtype=np.uint8), (400, 100))
        png = clm.png(codes)
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(zlib.decompress(png[41:-16]), np.pad(codes, ((0, 0), (1, 0))).tobytes())

    def test_corruption_and_wrong_metadata_fail_closed(self):
        raw = cloud_zip()
        with self.assertRaisesRegex(ValueError, "checksum"):
            clm.unpack(raw, CLOUD_ID, "0" * 32)
        for kwargs in ({"wrong_time": True}, {"wrong_checksum": True}, {"quality": 2},
                       {"quality": 3}, {"state": 8}, {"wrong_axis": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                bad = cloud_zip(**kwargs)
                clm.measure(Mock(return_value=bad), lambda: [cloud_item(bad)], lambda: p.stamp(CLOUD_END) + 500)

    def test_unknowns_are_never_reported_as_clear(self):
        with h5py.File(BytesIO(), "w") as f:
            add_classes(f, 1, 1)
            f["cloud_state"][0, :10] = np.arange(10, dtype=np.int8)
            f["quality_overall_processing"][0, 10:13] = [0, 2, 3]
            v = clm.classes(f, np.zeros(13, dtype=int), np.arange(13))
            self.assertEqual(v.tolist(), [0, 1, 2, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0])


CLOUD_START = "2026-12-30T12:40:00Z"
CLOUD_END = "2026-12-30T12:50:00Z"
CLOUD_ID = ("W_XX-EUMETSAT-Darmstadt,IMG+SAT,MTI1+FCI-2-CLM--FD--x-x---x_C_EUMT_"
            "20261230125700_L2PF_OPE_20261230124000_20261230125000_N__O_0077_0000")


def cloud_item(raw):
    return {"id": CLOUD_ID, "properties": {
        "parentIdentifier": clm.COLLECTION, "date": CLOUD_START + "/" + CLOUD_END,
        "updated": "2026-12-30T12:58:00Z", "extraInformation": {"md5": md5(raw, usedforsecurity=False).hexdigest()}}}


def add_classes(f, state, quality):
    dims = [f.create_dataset(k, (clm.SIDE,)) for k in ("number_of_rows", "number_of_columns")]
    for d in dims:
        d.make_scale()
    for name, labels, fill in (("cloud_state", clm.CLOUD, state),
                               ("quality_overall_processing", clm.QUALITY, quality)):
        enum = h5py.enum_dtype({f"{label} ({i})": i for i, label in enumerate(labels)}, basetype="i1")
        layer = f.create_dataset(name, clm.SHAPE, dtype=enum, chunks=(47, clm.SIDE), fillvalue=fill)
        layer.attrs["grid_mapping"] = np.bytes_("mtg_geos_projection")
        for i, dim in enumerate(dims):
            layer.dims[i].attach_scale(dim)


def cloud_zip(state=3, quality=1, wrong_time=False, wrong_checksum=False, wrong_axis=False):
    data = BytesIO()
    with h5py.File(data, "w") as f:
        f.attrs["product_id"] = np.bytes_("FCI2CLMFDHSI")
        f.attrs["platform"] = np.bytes_("MTI1")
        f.attrs["time_coverage_start"] = np.bytes_("20261230124000")
        pr = f.create_dataset("mtg_geos_projection", data=0)
        pr.attrs.update(grid_mapping_name=np.bytes_("geostationary"), sweep_angle_axis=np.bytes_("y"),
                        latitude_of_projection_origin=0, longitude_of_projection_origin=0,
                        semi_major_axis=6378137, semi_minor_axis=6356752, perspective_point_height=35786400)
        for name, sign in (("x", -1), ("y", -1 if wrong_axis else 1)):
            axis = f.create_dataset(name, data=np.arange(1, clm.SIDE + 1, dtype=np.int16))
            axis.attrs.update(unit=np.bytes_("radian"), scale_factor=sign * 5.58877764e-5,
                              add_offset=-sign * 0.155619517)
        add_classes(f, state, quality)
    body = data.getvalue()
    digest = "0" * 32 if wrong_checksum else md5(body, usedforsecurity=False).hexdigest()
    name = CLOUD_ID.replace("x-x---x", "----NC4E") + ".nc"
    out = BytesIO()
    with ZipFile(out, "w") as z:
        z.writestr(name, body)
        z.writestr("EOPMetadata.xml", f"""<root><identifier>{CLOUD_ID}</identifier>
          <phenomenonTime><TimePeriod><beginPosition>{CLOUD_START}</beginPosition>
          <endPosition>{CLOUD_START if wrong_time else CLOUD_END}</endPosition></TimePeriod></phenomenonTime></root>""")
        z.writestr("manifest.xml", f"""<root><dataSection><dataObject ID="{name}">
          <format>NetCDF</format><path>{name}</path><size>{len(body)}</size>
          <checksum algorithm="md5">{digest}</checksum></dataObject></dataSection></root>""")
    return out.getvalue()
