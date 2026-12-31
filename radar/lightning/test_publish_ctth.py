"""Offline CTTH contracts. All fixtures are synthetic."""
from io import BytesIO
import json
import unittest
from unittest.mock import patch

import h5py
import numpy as np

import publish_ctth as ct
from test_publish_li import CLOUD_END, CLOUD_ID, Memory, cloud_item, cloud_zip


class Store(Memory):
    def put(self, name, data, previous=None, content_type=None):
        super().put(name, data, previous)


PRODUCT = CLOUD_ID.replace("CLM", "CTTH")


def sample():
    raw = cloud_zip()
    body = BytesIO(ct.clm.unpack(raw, CLOUD_ID, cloud_item(raw)["properties"]["extraInformation"]["md5"]))
    with h5py.File(body, "r+") as f:
        f.attrs["product_id"] = np.bytes_("FCI2CTTH")
        del f["quality_overall_processing"]
        for name, value, label in [
            ("cloud_top_height", 1250, None),
            ("quality_status", 3, "Cloudy and successful"),
            ("quality_overall_processing", 2, "Good quality (high confidence)"),
        ]:
            dtype = h5py.enum_dtype({label: value}, basetype="i1") if label else "u2"
            d = f.create_dataset(name, ct.clm.SHAPE, dtype=dtype, chunks=(2, 5568), fillvalue=value)
            for i, key in enumerate(("number_of_rows", "number_of_columns")):
                d.dims[i].attach_scale(f[key])
            d.attrs["grid_mapping"] = np.bytes_("mtg_geos_projection")
        f["cloud_top_height"].attrs.update(unit=np.bytes_("metres"), _FillValue=65535,
                                            scale_factor=1, valid_range=[0, 20000])
    return body.getvalue()


class Tops(unittest.TestCase):
    def setUp(self):
        self.st = Store()
        self.now = lambda: ct.stamp(CLOUD_END) + 540
        raw = cloud_zip()
        ct.mask.publish(self.st, lambda: [cloud_item(raw)], lambda *a, **k: raw, self.now)
        self.item = cloud_item(raw)
        self.item["id"] = PRODUCT
        self.item["properties"]["parentIdentifier"] = ct.COLLECTION

    def publish(self):
        ct.publish(self.st, lambda: [self.item], self.now)

    def test_quality(self):
        with h5py.File(BytesIO(sample()), "r+") as f:
            f["cloud_top_height"][0, :3] = [65535, 20001, 20000]
            f["quality_status"][0, 3:6] = [2, 1, 1]
            f["quality_overall_processing"][0, 6] = 1
            classes = np.array([2, 2, 2, 2, 1, 2, 2, 0, 2])
            with patch.object(ct.clm, "grid", return_value=(np.zeros(9, int), np.arange(9))):
                self.assertEqual(ct.heights(f, PRODUCT, classes).tolist(), [0, 0, 202, 0, 1, 0, 0, 0, 15])
                with self.assertRaises(ValueError):
                    ct.heights(f, PRODUCT.replace("124000", "123000"), classes)

    def test_publication(self):
        original = dict(self.st.items)
        with patch.object(ct, "scan", return_value=sample()) as scan:
            self.publish()
            self.publish()
            scan.assert_called_once()
        doc = json.loads(self.st.items[ct.PREFIX+"manifest.json"])
        frame, = doc["layers"][0]["frames"]
        self.assertEqual(frame["maskSha256"], ct.mask.previous_index(original[ct.mask.INDEX])[0][0]["sha256"])
        self.assertEqual(ct.stamp(frame["windowEnd"]), ct.stamp(CLOUD_END))
        self.assertEqual(self.st.items[ct.PREFIX+frame["path"]], ct.clm.png(np.full((400, 400), 15, np.uint8)))
        self.assertTrue(original.items() <= self.st.items.items())

    def test_wrong_platform_or_corrupted_mask(self):
        with patch.object(ct, "scan") as scan:
            self.item["id"] = PRODUCT.replace("MTI1", "MTI2")
            self.publish()
            self.item["id"] = PRODUCT
            self.st.items[next(k for k in self.st.items if k.endswith(".png"))] = b"wrong"
            with self.assertRaises(ValueError):
                self.publish()
            scan.assert_not_called()
        self.assertNotIn(ct.PREFIX+"manifest.json", self.st.items)
