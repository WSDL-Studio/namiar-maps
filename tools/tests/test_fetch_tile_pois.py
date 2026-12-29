"""Public POI intake for both tile workflows."""
from hashlib import sha256
from io import BytesIO
import json
from unittest.mock import patch

import golden  # add tools to the import path
import fetch_tile_pois as pois


def test_snapshot_integrity():
    payload = b"\x1f\x8bexample"
    manifest = json.dumps({"files": {pois.FILE: {"size": len(payload),
                                      "sha256": sha256(payload).hexdigest()}}}).encode()
    for data in (payload, payload[:-1], payload + b"x", payload[:-1] + b"!"):
        with patch.object(pois, "urlopen", side_effect=[BytesIO(manifest), BytesIO(data)]):
            if data == payload:
                assert pois.fetch() == data
            else:
                try:
                    pois.fetch()
                except ValueError:
                    continue
                raise AssertionError("Corrupt or inconsistent snapshot was accepted")


if __name__ == '__main__':
    import sys
    golden.run_module(sys.modules[__name__])
