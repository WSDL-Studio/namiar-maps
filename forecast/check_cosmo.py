"""Validate NMC1 releases. Never upload an older, expired or truncated forecast."""
import gzip
import os
from pathlib import Path
import struct
import sys
import time
from datetime import datetime, timezone

HOURS = [*range(31), *range(33, 49, 3)]


def inspect(path):
    with gzip.open(path, 'rb') as f:
        data = f.read(16 * 1024 * 1024 + 1)
    magic, run, n, steps = struct.unpack_from('<4sqih', data)
    if magic != b'NMC1' or not 1 <= n <= 50000 or steps != len(HOURS) or run % 21600:
        raise ValueError('bad COSMO header')
    hours = list(struct.unpack_from(f'<{steps}h', data, 18))
    if hours != HOURS or len(data) != 18 + steps * 2 + n * (10 + 7 * steps):
        raise ValueError('bad forecast window or length')
    return run, n


def check(old, output, now):
    previous, _ = inspect(old)
    publishing = output.is_file()
    run, points = inspect(output if publishing else old)
    end = run + 3600 * HOURS[-1]
    if publishing and run <= previous:
        raise ValueError('COSMO rollback or duplicate')
    if not run <= now < end:
        raise ValueError('expired or future forecast')
    if end - now < 12 * 3600:
        print('::warning::Less than 12 hours of COSMO coverage remain')
    iso = lambda t: datetime.fromtimestamp(t, timezone.utc).isoformat()
    line = f'COSMO candidate={publishing} points={points} start={iso(run)} end={iso(end)}'
    print(line)
    return line


if __name__ == '__main__':
    line = check(Path(sys.argv[1]), Path(sys.argv[2]), time.time())
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as f:
            print(line, file=f)
