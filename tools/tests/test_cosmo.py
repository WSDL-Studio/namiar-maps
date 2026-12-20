"""COSMO point forecast (tools/cosmo.py): step list, file names, run choice, range points, file layout."""
import golden  # noqa: F401 – puts tools/ on sys.path
import cosmo as c


def test_steps():
    assert c.parse_steps("0-3,6-12/3") == [0, 1, 2, 3, 6, 9, 12]
    assert c.parse_steps("5") == [5]


def test_step_file_names():
    assert c.step_file("202612130000", 3) == "202612130000_202612130300_lfff00030000"
    assert c.step_file("202612121200", 36) == "202612121200_202612140000_lfff01120000"


def test_newest_complete_run():
    steps = [0, 1]
    full = [{"file": c.step_file("202612130000", h), "url": f"u{h}"} for h in steps]
    assert c.newest_complete_run({0: full}, steps) is None  # The grid file is still missing.
    full.append({"file": "202612130000_202612130000_lfff00000000c", "url": "grid"})
    partial = [{"file": c.step_file("202612130600", 0), "url": "x"}]
    older = [{"file": c.step_file("202612121800", h), "url": "y"} for h in steps]
    older.append({"file": "202612121800_202612121800_lfff00000000c", "url": "grid"})
    stamp, files = c.newest_complete_run({0: full, 6: partial, 18: older}, steps)
    assert stamp == "202612130000" and files[c.step_file(stamp, 1)] == "u1"
    assert c.newest_complete_run({6: partial}, steps) is None


def test_points_inside_ranges_only():
    maps = {"regions": [{"kind": "range", "bbox": [49.0, 19.0, 49.5, 20.0]},
                        {"kind": "country", "bbox": [40, 10, 60, 30]}]}
    boxes = c.range_boxes(maps)
    assert len(boxes) == 1
    lats, lons = [49.2, 49.2, 50.5, 49.02], [19.5, 21.0, 19.5, 18.96]
    assert c.select_points(lats, lons, boxes) == [0, 3]  # the last one is inside the margin


def test_rain_is_the_difference_of_the_accumulated_total():
    cur = {"2t": [273.15], "VMAX_10M": [10.0], "10u": [3.0], "10v": [4.0], "tp": [5.0], "tcc": [80.0], "CLCL": [20.0]}
    f = c.fields_for_step(cur, [3.5])
    assert f["t2"] == [0.0] and f["wind"] == [5.0] and abs(f["rain"][0] - 1.5) < 1e-9
    assert c.fields_for_step(cur, None)["rain"] == [0.0]


def test_pack_round_trip():
    pts, hh = [(49.24095, 19.98486), (50.73, 15.74)], [1583, 1300]
    steps = [{"t2": [-8.84, 1.0], "gust": [13.3, 60.0], "wind": [6.5, 0.0], "rain": [0.0, 80.0],
              "cloud": [100, 3], "low": [100, 0]},
             {"t2": [-9.0, 2.0], "gust": [14.0, 2.0], "wind": [7.0, 1.0], "rain": [0.4, 1.0],
              "cloud": [90, 0], "low": [50, 0]}]
    run, hours, p, h, s = c.unpack(c.pack(1765584000, [0, 3], pts, hh, steps))
    assert run == 1765584000 and hours == [0, 3] and h == hh
    assert abs(p[0][0] - 49.24095) < 1e-5 and abs(p[1][1] - 15.74) < 1e-5
    assert s[0]["t2"] == [-8.8, 1.0] and s[0]["gust"] == [13.5, 60.0] and s[0]["rain"] == [0.0, 51.0]
    assert s[1]["rain"] == [0.4, 1.0] and s[1]["low"] == [50, 0]


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("ok")
