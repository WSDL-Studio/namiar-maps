"""Granice powiatów (tools/powiaty.py): wybór relacji, otwory, uproszczenie, zapas z poprzedniego pliku, format."""
import json
import os
import tempfile

import golden  # noqa: F401 – ścieżka do tools
import powiaty as p


def square(lat, lon, d, n=40):
    """Kwadrat z gęstymi punktami na bokach (uproszczenie ma co usuwać), zamknięty."""
    pts = []
    for i in range(n):
        pts.append((lat, lon + d * i / n))
    for i in range(n):
        pts.append((lat + d * i / n, lon + d))
    for i in range(n):
        pts.append((lat + d, lon + d - d * i / n))
    for i in range(n):
        pts.append((lat + d - d * i / n, lon))
    pts.append(pts[0])
    return pts


def test_shape_upraszcza_i_liczy_ramke():
    s = p.shape("powiat testowy", [square(49.2, 19.9, 0.1)], 0.002)
    assert s["name"] == "powiat testowy"
    assert len(s["rings"]) == 1 and 4 <= len(s["rings"][0]) <= 8, len(s["rings"][0])
    assert s["bbox"] == [49.2, 19.9, 49.3, 20.0]
    assert p.shape("x", [[(1, 1), (1, 2), (1, 1)]], 0.002) is None


def test_zapas_z_poprzedniego():
    found = {"1217": {"name": "a", "rings": [], "bbox": []}}
    prev = {"1217": {"name": "stary", "rings": [], "bbox": []}, "1211": {"name": "b", "rings": [], "bbox": []}}
    out = p.merge_previous(found, prev)
    assert out["1217"]["name"] == "a" and out["1211"]["name"] == "b"


def osm_xml():
    """Dwa powiaty (jeden z otworem – miasto na prawach powiatu w środku), gmina i powiat bez kodu TERYT."""
    nodes, ways, rels = [], [], []
    nid = [0]

    def way(wid, pts):
        refs = []
        for la, lo in pts[:-1]:
            nid[0] += 1
            nodes.append(f'<node id="{nid[0]}" version="1" lat="{la}" lon="{lo}"/>')
            refs.append(nid[0])
        refs.append(refs[0])
        ways.append(f'<way id="{wid}" version="1">' + "".join(f'<nd ref="{r}"/>' for r in refs) + "</way>")

    def rel(rid, members, tags):
        m = "".join(f'<member type="way" ref="{w}" role="{role}"/>' for w, role in members)
        t = "".join(f'<tag k="{k}" v="{v}"/>' for k, v in tags.items())
        rels.append(f'<relation id="{rid}" version="1">{m}<tag k="type" v="boundary"/>{t}</relation>')

    adm6 = {"boundary": "administrative", "admin_level": "6"}
    way(1, square(49.0, 19.0, 0.4, 8))
    way(2, square(49.1, 19.1, 0.1, 8))
    way(3, square(50.0, 20.0, 0.2, 8))
    way(4, square(51.0, 21.0, 0.2, 8))
    rel(10, [(1, "outer"), (2, "inner")], {**adm6, "name": "powiat ziemski", "teryt:terc": "1201"})
    rel(11, [(2, "outer")], {**adm6, "name": "Miasto", "teryt:terc": "1261"})
    rel(12, [(3, "outer")], {"boundary": "administrative", "admin_level": "7", "name": "gmina", "teryt:terc": "1201011"})
    rel(13, [(4, "outer")], {**adm6, "name": "bez kodu"})
    return '<?xml version="1.0" encoding="UTF-8"?><osm version="0.6">' + "".join(nodes + ways + rels) + "</osm>"


def test_relacje_z_osm():
    try:
        import osmium  # noqa: F401,PLC0415 – w „Testy narzędzi” nie ma pyosmium; pełny test w workflow powiaty
    except ImportError:
        print("pominięto: brak pyosmium")
        return
    try:
        import osmium  # noqa: F401
    except ImportError:
        print("  (pyosmium niedostępny – pomijam)")
        return
    d = tempfile.mkdtemp()
    src = os.path.join(d, "a.osm")
    with open(src, "w", encoding="utf-8") as f:
        f.write(osm_xml())
    got = p.collect(src, 0.002)
    assert sorted(got) == ["1201", "1261"], sorted(got)
    assert len(got["1201"]["rings"]) == 2  # zewnętrzny + otwór (miasto)
    assert got["1261"]["name"] == "Miasto"
    # Format pliku (czytnik RegionShapes w aplikacji): regions → id → rings [[lat, lon]] i bbox [S, W, N, E].
    big = {f"9{i:03d}": got["1201"] for i in range(p.MIN_OK)}
    prev = os.path.join(d, "prev.json")
    with open(prev, "w", encoding="utf-8") as f:
        json.dump({"regions": big}, f)
    out = os.path.join(d, "powiaty.json")
    p.main([src, out, "--previous", prev])
    doc = json.load(open(out, encoding="utf-8"))
    assert doc["version"] == 1 and "1201" in doc["regions"] and len(doc["regions"]) == p.MIN_OK + 2
    r = doc["regions"]["1261"]
    assert r["bbox"] == [49.1, 19.1, 49.2, 19.2] and all(len(pt) == 2 for pt in r["rings"][0])
    # Za mało powiatów i brak zapasu – bez pliku.
    try:
        p.main([src, os.path.join(d, "x.json")])
        raise AssertionError("powinno odmówić")
    except SystemExit:
        pass


if __name__ == "__main__":
    for n, f in list(globals().items()):
        if n.startswith("test_"):
            f(); print("ok", n)
