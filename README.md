# mudnav-maps – dane dla aplikacji Namiar (MudNav)

Potok danych aplikacji Namiar (nawigacja górska offline, repozytorium `mudnavprod`): mapy offline, kafle grafu tras,
komunikaty lawinowe, codzienny checker bezpieczeństwa, trasy wzorcowe i strona odbiorcy namiaru. Wszystko buduje
GitHub Actions z danych OpenStreetMap i publicznych źródeł; aplikacja pobiera publiczne wyniki z wydań tego repozytorium. Dane lawinowe są wyłącznie do prywatnych testów.

**Formaty plików i ich odpowiedniki w aplikacji: [FORMATS.md](FORMATS.md)** (zasada: zmiana formatu = podniesienie wersji
po obu stronach + nowy plik wzorcowy).

## Co powstaje i gdzie leży

| Co | Workflow | Kiedy | Wydanie | Pliki |
|---|---|---|---|---|
| Mapy offline Mapsforge: pasma górskie (małe pliki) i kraje – Polska w trzech pasach (południe, środek, północ), Czechy, Słowacja; paczki wysokości do cieniowania | `maps.yml` → `publish.yml` | 1. dnia miesiąca w nocy, po zmianie `regions.json`/narzędzi na `main`, ręcznie | `maps-<przebieg>` (niezmienne adresy, sprzątane po 7 dniach) + `latest` | `*.map`, `*.dem.zip`, katalog `maps.json` |
| Kafle grafu dróg pieszych dla silnika tras (0,5°, PL/CZ/SK) | `walktiles.yml` | co tydzień (wtorek), ręcznie | `walk-tiles-<przebieg>` (sprzątane po 14 dniach, dwa najnowsze zostają) + katalog w `walk-tiles` | `*.mnwt`, `walk-tiles.json` |
| Kafle wektorowe regionów dla nowej mapy (MapLibre, próba) | `vector-tiles.yml` | tylko ręcznie (`regions`: identyfikatory z `maps.json` albo stref „styk-…”, `ranges` = wszystkie pasma ze strefami wspólnymi, `countries` = kraje; plan zestawów liczy `tools/mapa-proba/regiony.py` w repozytorium aplikacji) | `vector-tiles` | `<region>.mbtiles`, `<region>.shade.png`, `<region>.shade-noc.png`, `region-<region>.json`, katalog `vector-tiles.json`. Budowa korzysta z kodu prywatnego repozytorium aplikacji – wymaga sekretu `NAMIAR_APP_READ` (token „Contents: Read-only” do `WSDL-Studio/namiar`) |
| Komunikaty lawinowe i granice regionów | `conditions.yml` | co 15 minut w sezonie (listopad–maj UTC), także ręcznie z main | prywatne R2, brak publicznego wydania | `conditions.json`, `avalanche-regions.json` |
| Radar opadów IMGW (kompozyt POLCOMP, natężenie opadu co 5 min, ostatnie 3 h) jako klatki z wartościami do kolorowania w telefonie | `weather-radar.yml` | co godzinę (17. minuta UTC), ręcznie | `weather-radar` | `weather-radar.json`, `radar-<czas>.png` |
| Prognoza IMGW COSMO 2,8 km dla punktów siatki w pasmach górskich (temperatura, porywy, wiatr, opad, chmury, 48 h) | `cosmo.yml` | ręcznie | `weather-cosmo` | `cosmo-forecast.bin.gz` |
| Granice powiatów z OSM (do dopasowania ostrzeżeń IMGW do trasy; bez danych IMGW) | `powiaty.yml` | 5. dnia miesiąca, ręcznie | `conditions` | `powiaty.json` |
| Komunikaty parków oraz kopia zamknięć szlaków, bez danych lawinowych | `safety.yml` | co 2 godziny | `latest` | `safety.json`, `closures.tsv` |
| Baza obiektów (szczyty, schroniska, drogowskazy…) – lustro z prywatnego repozytorium aplikacji | `poi-data.yml` w `mudnavprod` | codziennie w nocy | `poi-data` | `pois.tsv.gz`, `trails.tsv.gz`, `poi-data.json` |
| Opisy z Wikipedii w 4 językach (pl, sk, cs, en): artykuł w danym języku albo tłumaczenie maszynowe Argos Translate (offline, z pamięcią tłumaczeń) | `wiki-texts.yml` | co tydzień (wtorek, po poi-data), ręcznie | `wiki-texts` | `wiki.tsv.gz`, `wiki-texts.json` |
| Trasy wzorcowe BRoutera do porównania z silnikiem tras | `reference.yml` | po zmianie `routing-reference.json`, ręcznie | `routing` | `brouter-reference.zip` |
| Strona odbiorcy namiaru (mapa w przeglądarce, przycisk „Zainstaluj”) | GitHub Pages z `docs/` | przy każdym push na `main` | – | `docs/namiar/index.html` |
| Diagnostyka: znaczniki OSM w prostokącie / ubezpieczenia na szlakach | `probe.yml` (pole `kind`) | ręcznie | – | podsumowanie przebiegu |

Regiony map (pasma i kraje, z ramkami): `regions.json` – jedno źródło dla `maps.yml`, `tools/manifest.py` i `safety.py`.
Źródła checkera: `sources.json`. Ręczne zbudowanie: Actions → wybrany workflow → Run workflow.

## Narzędzia (`tools/`)

Python 3, zależności przypięte w `tools/requirements.txt` (akcje: `pip install -r tools/requirements.txt`); wspólne
funkcje i stałe formatów w `tools/common.py`. Uruchamiamy z katalogu repozytorium: `python3 tools/<narzędzie>.py …`.

| Narzędzie | Rola |
|---|---|
| `trails.py` | szlaki z relacji OSM jako osobne linie `trail_<kolor>=<pas>` (Mapsforge nie zna relacji) |
| `contours.py` | poziomice z SRTM 1" (`mn_contour`) i odchudzone kafle HGT do cieniowania |
| `protected.py`, `extra_pois.py`, `water_labels.py`, `buildings.py`, `areas.py` | obszary chronione, pomniki/wodospady/kapliczki, podpisy jezior, odchudzenie budynków i obszarów |
| `tag_mapping.py` | tag-mapping writera z własnymi znacznikami (patrz FORMATS.md, słownik znaczników) |
| `manifest.py` | katalog `maps.json` |
| `walkgraph.py`, `walktiles.py` | graf dróg pieszych z OSM i jego zapis w kaflach MNWT + katalog `walk-tiles.json` |
| `powiaty.py` | granice powiatów (TERYT) z wyciągu OSM → `powiaty.json` |
| `radar.py` | radar opadów IMGW (ODIM HDF5) → klatki PNG z zakodowanym natężeniem, klatka sumy opadu z całego okna + `weather-radar.json` |
| `cosmo.py` | prognoza IMGW COSMO 2,8 km (GRIB) → punkty siatki w pasmach górskich z `maps.json`: temperatura, porywy, wiatr, opad, chmury; `cosmo-forecast.bin.gz` (workflow „COSMO forecast”, wydanie `weather-cosmo`) |
| `conditions.py` | komunikaty lawinowe (CAAML) → `conditions.json`, granice regionów → `avalanche-regions.json` |
| `border_snap.py` | granice regionów dociągnięte do granicy państwa z OSM (wołane przez `conditions.py`; pole `border` w `avalanche-regions.json`) |
| `safety.py` | `safety.json` + `closures.tsv` |
| `brouter_ref.py`, `hazards_probe.py` | trasy wzorcowe z brouter.de; podgląd znaczników ubezpieczeń |

Akcje złożone w `.github/actions/`: `osm-download` (wyciąg Geofabrik jako artefakt, pobierany raz na przebieg),
`map-tools` (osmium, osmosis + mapsforge-map-writer, biblioteki Pythona), `release-upload` (wydanie + pliki z `--clobber`).

## Testy

```
python3 -m pytest tools/tests -q          # albo: for t in tools/tests/test_*.py; do python3 "$t"; done
node tools/tests/test_namiar_page.js      # strona namiaru: polyline i dopełniacz na wspólnych wektorach
```

Testy budują pliki prawdziwymi koderami i porównują z plikami wzorcowymi w `tools/tests/fixtures` (kafel MNWT,
`walk-tiles.json`, `conditions.json`, `closures.tsv`). Te same pliki czytają testy Kotlina w `mudnavprod`.
Po świadomej zmianie formatu: `python3 tools/tests/test_<x>.py --write` i podniesienie wersji po obu stronach.

## Jak budowane są mapy

Dane OSM z [Geofabrik](https://download.geofabrik.de) (zapasowo openstreetmap.fr) pobierane raz na przebieg. Mapy
krajów z odchudzonych danych (osmium `tags-filter`): bez samych adresów, zwykłe domy jako obrys bez drobnicy, budynki
z nazwą lub funkcją (schroniska, kościoły, sklepy) z pełnymi tagami; granice obszarów i obrysy uproszczone o kilka
metrów. Najpierw w pamięci (`type=ram`), gdy się nie zmieści – na dysku (`type=hd`). Polska w trzech pasach z zakładką
ok. 10 km, bo w całości nie mieściła się w pamięci. Pasma górskie mają pełne dane, poziomice i publikują się od razu
po zbudowaniu, nie czekając na kraje. Każda mapa ma komentarz „MudNav” – po nim aplikacja rozpoznaje własne mapy
(FORMATS.md: pułapka zmiany nazwy).

## Licencja danych

Dane © współtwórcy OpenStreetMap, [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/) – mapy, kafle grafu
i zamknięcia są bazą pochodną OSM i podlegają tej samej licencji. Wysokości: SRTM (Terrain Tiles na AWS). Granice
regionów lawinowych: EAWS, CC0. Komunikaty lawinowe pozostają prywatne do czasu uzgodnienia zasad z wydawcami.
Nie publikuj ich jako załączników, artefaktów, w logach ani w podsumowaniach zadań. Radar opadów: dane publiczne IMGW-PIB (przetworzone), z formułą źródła w `weather-radar.json`.
