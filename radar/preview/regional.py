"""Produce a second DEV view without a second DWD download or a second Actions job."""
import hashlib
from pathlib import Path
import tempfile

import publication


def dual(main, model):
    # Both calls are synchronous, including the last readback. The primary publisher always goes first.
    original = model.get
    original_grid = model.GRID
    root = publication.ROOT
    with tempfile.TemporaryDirectory() as work:
        def cached(url):
            file = Path(work) / hashlib.sha256(url.encode()).hexdigest()
            if file.is_file():
                return file.read_bytes()
            data = original(url)
            file.write_bytes(data)
            return data

        try:
            model.get = cached
            main()
            model.GRID = dict(original_grid, x0=-609521.356, width=464, height=480)
            publication.ROOT = root + "regional/"
            print("Publishing the PL/CZ/SK grid")
            main()
        finally:
            publication.ROOT = root
            model.GRID = original_grid
            model.get = original
