"""Radar frames (tools/radar.py): value encoding, grid from ODIM corners, PNG writer, frame selection, manifest."""
import datetime as dt
import zlib
from urllib.error import HTTPError

import golden  # noqa: F401 – puts tools/ on sys.path
import radar as r


def test_encoding():
    assert r.encode_rate(-2.0) == 0          # outside coverage
    assert r.encode_rate(-1.0) == 1          # covered, dry
    assert r.encode_rate(0.005) == 1         # below the smallest step counts as dry
    assert r.encode_rate(0.01) == 2
    assert r.encode_rate(1000.0) == 255
    for rate in (0.1, 1.0, 5.0, 30.0):
        v = r.encode_rate(rate)
        assert abs(r.decode_rate(v) / rate - 1) < 0.02, (rate, v)


def test_grid_is_centred_on_the_projection_origin():
    where = {"projdef": "+proj=aeqd +lon_0=19.0926 +lat_0=52.3469 +ellps=sphere", "xsize": 800, "ysize": 800,
             "UL_lat": 56.3, "UL_lon": 11.6, "LR_lat": 48.0, "LR_lon": 25.3}
    g = r.grid_from_where(where)
    assert g["projection"] == "aeqd" and g["width"] == 800 and g["encoding"] == r.ENCODING
    assert abs(g["x0"] + 461758) < 5 and abs(g["y0"] - 463927) < 5
    assert 1100 < g["dx"] < 1200 and 1100 < g["dy"] < 1200
    # The origin maps to the middle of the grid.
    assert abs(-g["x0"] / g["dx"] - 400) < 1 and abs(g["y0"] / g["dy"] - 400) < 1


def test_png_roundtrip():
    png = r.png_grey(3, 2, bytes([0, 1, 2, 100, 200, 255]))
    assert png.startswith(b"\x89PNG")
    idat = png[png.index(b"IDAT") + 4:png.index(b"IEND") - 8]
    raw = zlib.decompress(idat)
    assert raw == b"\x00" + bytes([0, 1, 2]) + b"\x00" + bytes([100, 200, 255])


def test_wanted_stamps_last_hours_only():
    files = []
    for m in range(0, 300, 5):
        t = dt.datetime(2026, 12, 13, 10, 0) + dt.timedelta(minutes=m)
        s = t.strftime("%Y%m%d%H%M") + "0000dBR.sri"
        files += [{"file": s, "url": "u/" + s}, {"file": s + ".h5", "url": "u/" + s + ".h5"}, {"file": s + ".png", "url": "x"}]
    got = r.wanted_stamps(files, 1)
    assert len(got) == 12 and got[-1][0] == "202612131455" and got[0][0] == "202612131400"
    assert all(u.endswith(".h5") for _, u in got)
    assert r.wanted_stamps([], 3) == []


def test_manifest_shape():
    m = r.manifest([("202612131400", "radar-202612131400.png")], {"width": 1}, "https://x/rel/", "2026-12-13T14:07:00Z")
    layer = m["layers"][0]
    assert layer["kind"] == "radar_precipitation" and layer["status"] == "ok"
    assert layer["frames"][0] == {"url": "https://x/rel/radar-202612131400.png", "observedAt": "2026-12-13T14:00:00Z"}
    assert "Instytut Meteorologii" in layer["attribution"] and m["revision"] == "202612131400"
    off = r.manifest([], {}, "https://x", "t", "unavailable", "down")
    assert off["layers"][0]["status"] == "unavailable" and off["layers"][0]["reason"] == "down"



def test_png_read_back():
    pixels = bytes([0, 1, 2, 100, 200, 255])
    assert r.png_grey_read(r.png_grey(3, 2, pixels)) == (3, 2, pixels)


def test_sum_of_frames():
    two = r.encode_rate(2.0)                          # 2 mm/h for 5 minutes = 1/6 mm
    frames = [bytes([two, 1, two, 0]), bytes([two, 1, 1, two])] * 6   # 12 frames = 1 hour
    out = r.accumulate(frames)
    assert abs(r.decode_rate(out[0]) - 2.0) < 0.05     # 2 mm/h for the whole hour
    assert out[1] == 1                                 # covered all the time, dry
    assert abs(r.decode_rate(out[2]) - 1.0) < 0.03     # raining half the time
    assert out[3] == 0                                 # one frame without coverage: unknown, not dry


def test_manifest_with_sum():
    frames = [("202612131400", "radar-202612131400.png"), ("202612131405", "radar-202612131405.png")]
    m = r.manifest(frames, {"width": 1}, "https://x/rel/", "t", summed=("radar-sum-202612131405.png", 2), hours=3)
    s = m["layers"][1]
    assert s["id"] == r.SUM_LAYER_ID and s["kind"] == "radar_precipitation_sum"
    assert s["frameCount"] == 2 and s["expectedFrames"] == 36 and s["windowSeconds"] == 10800
    assert s["frames"] == [{"url": "https://x/rel/radar-sum-202612131405.png", "observedAt": "2026-12-13T14:05:00Z"}]


def test_despeckle_removes_clutter_and_keeps_showers():
    w = h = 6
    g = [1] * (w * h)
    g[1 * w + 1] = 200                    # lone strong echo: clutter
    for y in (3, 4):                      # a 2x3 shower
        for x in (2, 3, 4):
            g[y * w + x] = 120
    g[4 * w + 3] = 230                    # a spike inside the shower
    g[0] = 0                              # nodata stays
    out = r.despeckle(bytes(g), w, h)
    assert out[1 * w + 1] == 1
    assert out[3 * w + 2] == 120 and out[3 * w + 4] == 120
    assert out[4 * w + 3] == 120
    assert out[0] == 0

def test_delayed_catalogue_uses_verified_files_across_midnight():
    now = dt.datetime(2026, 12, 21, 0, 5, 30, tzinfo=dt.timezone.utc)
    stamp = "202612201725"
    url = r.composite_url(stamp)
    calls = []

    def fetch(t, source):
        calls.append(t)
        assert source == r.composite_url(t)
        return "verified"

    window, scan = r.current_window([{"file": url.split("/")[-1], "url": url}], 3, now, stamp, fetch)
    assert scan == "verified" and calls == ["202612210000"]
    assert len(window) == 36 and window[0][0] == "202612202105" and window[-1][0] == calls[0]
    assert all(url == r.composite_url(t) for t, url in window)


def test_late_scan_keeps_the_previous_window_and_honours_backoff():
    now = dt.datetime(2026, 12, 20, 22, 10, 30, tzinfo=dt.timezone.utc)
    url = r.composite_url("202612201725")
    listing = [{"file": url.split("/")[-1], "url": url}]
    calls = []

    def missing(t, source):
        calls.append(t)
        raise HTTPError(source, 404, "late", {}, None)

    assert r.current_window(listing, 3, now, "202612202200", missing) == ([], None)
    assert calls == ["202612202205"]
    calls.clear()
    assert r.current_window(listing, 3, now, "", missing) == ([], None)
    assert calls == ["202612202205", "202612202200", "202612202155"]

    def paused(t, source):
        raise r.imgw_http.SourcePaused("wait")

    try:
        r.current_window(listing, 3, now, "", paused)
        assert False, "Source backoff must stop all requests"
    except r.imgw_http.SourcePaused:
        pass
    assert r.current_window([], 3, now, "", paused) == ([], None)
    ready = r.composite_url("202612202205")
    window, scan = r.current_window([{"file": ready.split("/")[-1], "url": ready}], 3, now, "", paused)
    assert window == [("202612202205", ready)] and scan is None


def test_wrong_product_or_time_cannot_refresh_a_scan():
    header = dict(date="20261220", time="220500", object="COMP")
    dataset = dict(enddate="20261220", endtime="220500", quantity="RATE")
    r.validate_scan(header, dataset, "202612202205")
    for h, d in (
        (dict(header, time="172500"), dataset),
        (header, dict(dataset, enddate="20261219")),
        (header, dict(dataset, quantity="DBZH")),
        (dict(header, object="SCAN"), dataset),
    ):
        try:
            r.validate_scan(h, d, "202612202205")
            assert False, "Unexpected product accepted"
        except ValueError:
            pass


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
    print("ok")
