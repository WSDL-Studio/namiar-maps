import gzip
from pathlib import Path
import struct
import tempfile
import unittest

from check_cosmo import check, HOURS

RUN = 1767225600


def sample(path, run=RUN):
    header = struct.pack('<4sqih', b'NMC1', run, 1, len(HOURS))
    hours = struct.pack(f'<{len(HOURS)}h', *HOURS)
    path.write_bytes(gzip.compress(header + hours + bytes(10+7*len(HOURS))))


class Release(unittest.TestCase):
    def test_release(self):
        with tempfile.TemporaryDirectory() as tmp:
            old, new = Path(tmp)/'old', Path(tmp)/'new'
            sample(old)
            self.assertIn('candidate=False', check(old, new, RUN))
            with self.assertRaises(ValueError):
                check(old, new, RUN+48*3600)
            for run in [RUN-21600, RUN, RUN+43200]:
                sample(new, run)
                with self.assertRaises(ValueError):
                    check(old,new,RUN+21600)
            sample(new, RUN+21600)
            self.assertIn('candidate=True', check(old,new,RUN+21600))
            new.write_bytes(gzip.compress(gzip.decompress(new.read_bytes())[:-1]))
            with self.assertRaises(ValueError):
                check(old,new,RUN+21600)
