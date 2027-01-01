"""Motion-compensated DEV visualization between consecutive hourly ICON-EU frames."""
import io

import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter, map_coordinates
from scipy.signal import fftconvolve


def flow(first, second):
    """Match overlapping patches at half resolution, one vector per 40 grid cells.

    Normalized correlation discounts intensity changes. Weak, ambiguous or textureless
    patches have low weight. Fit smooth displacements at the midpoint of the motion.
    """
    step, half, search = 20, 20, 20
    h, w = first.shape
    y, x = np.mgrid[0:h//2:step, 0:w//2:step]
    centres = list(zip(y.flat, x.flat))

    def windows(field, radius):
        small = gaussian_filter(field.astype(np.float32), 1)[::2, ::2]
        padded = np.pad(small, radius, mode="edge")
        return np.stack([padded[i:i+2*radius, j:j+2*radius] for i, j in centres])

    a = windows(first, half)
    b = windows(second, half+search)
    length = 2*half
    a -= a.mean((1, 2), keepdims=True)

    def sums(v):
        s = np.pad(v, ((0, 0), (1, 0), (1, 0))).cumsum(1, dtype=float).cumsum(2)
        return s[:, length:, length:] - s[:, :-length, length:] - s[:, length:, :-length] + s[:, :-length, :-length]

    energy = sums(b*b) - sums(b)**2 / (length*length)
    norm = np.sqrt(np.maximum(energy, 0) * (a*a).sum((1, 2), keepdims=True))
    cov = fftconvolve(b, a[:, ::-1, ::-1], mode="valid", axes=(1, 2))
    corr = np.divide(cov, norm, out=np.zeros_like(cov), where=norm > 1)
    yy, xx = np.mgrid[-search:search+1, -search:search+1]
    corr -= 0.00015*(xx*xx + yy*yy)
    n = len(centres)
    iy, ix = np.unravel_index(corr.reshape(n, -1).argmax(1), corr.shape[1:])
    peak = corr[np.arange(n), iy, ix]
    shifts = np.stack((iy-search, ix-search))
    dist = (yy[None]-shifts[0, :, None, None])**2 + (xx[None]-shifts[1, :, None, None])**2
    rival = np.where(dist > 16, corr, -1).max((1, 2))
    weights = np.clip((peak-.35)*2, 0, 1) * np.clip((peak-rival)*10, 0, 1)
    # Scatter onto a coarse lattice, then interpolate the confidence-weighted vectors.
    mid = (np.array(centres).T + shifts/2)/step + 1
    lo = np.floor(mid).astype(int)
    rem = mid-lo
    grid = np.zeros((3, y.shape[0]+3, y.shape[1]+3))
    for i, j in ((0, 0), (0, 1), (1, 0), (1, 1)):
        weight = weights * abs(1-i-rem[0]) * abs(1-j-rem[1])
        np.add.at(grid, (slice(None), lo[0]+i, lo[1]+j), np.vstack((2*shifts, np.ones(n)))*weight)
    grid = gaussian_filter(grid, (0, .65, .65))
    pos = np.indices(first.shape, dtype=np.float32)/(2*step)+1
    return np.stack([map_coordinates(v, pos, order=1) for v in grid[:2]/np.maximum(.05, grid[2])]).astype(np.float32)


def png(pixels):
    buf = io.BytesIO()
    Image.fromarray(pixels.astype(np.uint8)).save(buf, format="PNG", compress_level=3)
    return buf.getvalue()


def moved(a, b, steps):
    """Transport water amounts and their phase masses, never categorical pixel codes."""
    coords = np.indices(a["total"].shape, dtype=np.float32)
    rain_motion = flow(a["total"], b["total"])
    cloud_motion = flow(a["cloudCover"], b["cloudCover"])

    def water(row):
        total = np.square((row["total"].astype(np.float32)-1)/20)
        valid = row["total"] > 0
        parts = [total]
        for field in ("rain", "snow"):
            share = row[field]
            parts.append(np.where(share > 0, total*(share.astype(np.float32)-1)/100, 0))
            parts.append(np.where(share > 0, total, 0))
        return [np.where(valid, p, np.nan) for p in parts]

    left, right = water(a), water(b)
    for k in range(1, steps):
        f = k/steps

        def blend(x, y, motion):
            p = map_coordinates(x, coords-f*motion, order=1, mode="nearest")
            q = map_coordinates(y, coords+(1-f)*motion, order=1, mode="nearest")
            return p*(1-f) + q*f

        mm = blend(left[0], right[0], rain_motion)
        out = {"total": png(np.nan_to_num(1 + np.clip(np.rint(np.sqrt(mm)*20), 0, 254)))}
        for field, offset in (("rain", 1), ("snow", 3)):
            mass = blend(left[offset], right[offset], rain_motion)
            known = blend(left[offset+1], right[offset+1], rain_motion)
            pct = np.clip(np.rint(100*mass/np.maximum(known, .00001)), 0, 100)
            out[field] = png(np.where((mm >= .1) & (known > 0), 1+pct, 0))
        for field in ("cloudCover", "cloudDepth"):
            if field in a and field in b:
                x, y = (np.where(r[field] > 0, r[field].astype(np.float32), np.nan) for r in (a, b))
                out[field] = png(np.nan_to_num(np.rint(blend(x, y, cloud_motion))))
        yield k*60//steps, out
