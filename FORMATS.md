# Formaty danych mudnav-maps ↔ aplikacja Namiar (MudNav)

> **Zasada: zmiana formatu = podniesienie wersji po obu stronach + nowy plik wzorcowy.**
> Każdy format poniżej pisze Python w tym repozytorium, a czyta Kotlin w `mudnavprod` (albo JavaScript strony namiaru).
> Zmianę robimy w jednym kroku po obu stronach: numer wersji w pliku i w czytniku, plik wzorcowy w `tools/tests/fixtures`
> zapisany na nowo (`python3 tools/tests/test_<x>.py --write`), test Kotlina czytający ten plik zaktualizowany.
> Nowe **opcjonalne** pole można dodać bez zmiany wersji tylko wtedy, gdy stary czytnik je pomija (`ignoreUnknownKeys`),
> a brak pola w starym pliku nie zmienia zachowania nowego czytnika. Bit flag, nowa wartość w słowniku, inna kolejność –
> to zmiana formatu.

Czas: ISO 8601 z przesunięciem strefy (`2026-11-27T20:00:00+01:00`). Współrzędne: `[lat, lon]` w stopniach, prostokąty
`[S, W, N, E]` (minLat, minLon, maxLat, maxLon) – wszędzie, także w `regions.json`.

| Format | Wersja | Plik, wydanie | Pisze | Czyta (mudnavprod) | Plik wzorcowy |
|---|---|---|---|---|---|
| Kafel grafu tras MNWT | 1 | `<N4900E01950>.mnwt`, `walk-tiles-<przebieg>` | `tools/walktiles.py: encode_tile` | `core/walk/WalkTile.kt: read` | `fixtures/N4900E01950.mnwt`, `N4950E01950.mnwt` |
| Katalog kafli | (bez pola) | `walk-tiles.json`, `walk-tiles` | `tools/walktiles.py: catalog` | `app/data/WalkTiles.kt: Catalog` | `fixtures/walk-tiles.json` |
| Komunikaty lawinowe | 1 | `conditions.json`, tylko testy poza repozytorium | `tools/conditions.py: bulletin, entry, main` | `core/avalanche/AvalancheZones.kt: ConditionsFile.parseResult` | `fixtures/conditions.json` |
| Granice regionów | 1 | `avalanche-regions.json`, tylko testy poza repozytorium | `tools/conditions.py: regions` | `core/avalanche/AvalancheZones.kt: RegionShapes.parse` | – (dane EAWS) |
| Granice powiatów | 1 | `powiaty.json`, `conditions` | `tools/powiaty.py` | `RegionShapes.parse` (ostrzeżenia IMGW) | `tools/tests/test_powiaty.py` |
| Bezpieczeństwo | (bez pola) | `safety.json`, tylko testy poza repozytorium | `tools/safety.py: main` | `core/safety/SafetyFeed.kt: parse` | – |
| Zamknięcia szlaków | (bez pola) | `closures.tsv`, `latest` | `poi-data` (kopia w `latest`) | `core/closures/Closures.kt: ClosureDataset.read` | `fixtures/closures.tsv` |
| Opisy z Wikipedii | 1 (`# namiar-wiki 1`) | `wiki.tsv.gz`, `wiki-texts` | `tools/wiki_texts.py: write` | `core/poi/WikiTexts.kt: parse` | – (test `test_wiki_texts.py`) |
| Katalog map | (bez pola) | `maps.json`, `latest` | `tools/manifest.py: main` | `core/maps/MapCatalog.kt: parse` | – |
| Komentarz „MudNav” w mapie | – | `*.map`, `maps-<przebieg>` + `latest` | `maps.yml` (osmosis `comment=`) | `app/map/OfflineMaps.kt: isMudNavMap` | – |
| Słownik znaczników mapy | – | `*.map` | `tools/tag_mapping.py`, `trails.py`, `contours.py`, `protected.py`, `extra_pois.py`, `water_labels.py` | `tools/map-style/gen_style.py`, `app/map/TrailsRenderTheme.kt` | – |
| Link namiaru | 2 | adres `namiar://n?…` i `…/namiar/#…` | `core/share/NamiarCode.kt` (aplikacja pisze) | `docs/namiar/index.html` (strona czyta), `NamiarCode.decode` | `tools/tests/namiar-vectors.json` |

Testy: `python3 -m pytest tools/tests -q` (albo każdy `python3 tools/tests/test_<x>.py` osobno) i `node tools/tests/test_namiar_page.js`.

---

## Kafel grafu tras MNWT (`*.mnwt`)

Graf dróg pieszych w kaflach 0,5° × 0,5° dla PL/CZ/SK. Nazwa kafla: `N4900E01950` = lewy dolny róg 49,00°N 19,50°E
(`WalkTile.name`, `walktiles.tile_name`). Plik w całości w gzip (nagłówek gzip z `mtime=0` – te same dane dają tę samą
sumę SHA-256). Liczby: `u16`/`i32` little-endian w nagłówku, dalej **varint** (bez znaku, 7 bitów na bajt, najmłodsze
najpierw) i **zz** (zigzag: `(v << 1) ^ (v >> 63)`) dla wartości ze znakiem.

```
'MNWT' u16 wersja=1 u16 0 | i32 latIdx i32 lonIdx       (lat = latIdx·0,5 − 90, lon = lonIdx·0,5 − 180)
varint liczbaWęzłów N, liczbaOdcinków M, liczbaBrzegowych B
N × węzeł:    zz Δlat, zz Δlon  [mikrostopnie; różnica od poprzedniego węzła, pierwszy od rogu kafla]
              varint wysokość+1000  (0 = brak wysokości)
M × odcinek:  varint a, zz (b − a), varint flagi, varint K (liczba punktów pośrednich),
              K × (zz Δlat, zz Δlon, zz Δwysokość) – różnice od poprzedniego punktu, zaczynając od węzła a;
              wysokość liczona od wysokości a (brak = 0; czytnik: 0 przy braku bazy = nadal brak)
B × brzegowy: varint węzeł, varint liczbaKafli, dla każdego zz ΔlatIdx, zz ΔlonIdx
```

Węzły to skrzyżowania, końce dróg i węzły leżące w kilku kaflach (brzegowe); kształt drogi między nimi to punkty
pośrednie. Odcinek OSM należy do kafla swojego **pierwszego** węzła; węzeł brzegowy ma w sąsiednim kaflu identyczne
współrzędne (po nich silnik łączy kafle). Wysokości z SRTM 1" (`tools/contours.py: tile`).

**Flagi odcinka** (`tools/common.py`, `tools/walkgraph.py` ↔ `core/walk/WalkGraph.kt`):

| bity | znaczenie | Python | Kotlin |
|---|---|---|---|
| 0–3 | klasa drogi: 0 ścieżka/chodnik, 1 schody, 2 droga gruntowa, 3 ulica osiedlowa/serwisowa, 4 lokalna, 5 wojewódzka, 6 krajowa, 7 via ferrata | `walkgraph.CLASS` | `WalkGraph.roadClass`, `PATH…VIA_FERRATA` |
| 4–6 | SAC T1–T6 (0 = brak) | `common.SAC` | `WalkGraph.sac` |
| 7–11 | kolory szlaków: czerwony, niebieski, zielony, żółty, czarny | `walkgraph.COLOR_BITS` | `WalkGraph.trailColors` |
| 12 | chodnik przy drodze | `walkgraph.Ways.way` | `WalkGraph.sidewalk` |
| 13 | tylko a → b (bit względem odcinka **w kaflu**, nie drogi OSM) | `common.ONEWAY_FWD` | `WalkGraph.ONEWAY_FWD` |
| 14 | tylko b → a | `common.ONEWAY_BWD` | `WalkGraph.ONEWAY_BWD` |
| 15 | droga prywatna (tylko start/cel trasy) | `common.PRIVATE` | `WalkGraph.PRIVATE` |

Bit 15 dodano bez podniesienia wersji (stare aplikacje go ignorują – dopuszczalne tylko dla bitów, których brak oznacza
„jak dotąd”). Kolejny bit lub inna interpretacja = wersja 2; czytnik `WalkTile.read` odrzuca nieznaną wersję, więc
aplikacja nie może wtedy wpaść w pętlę „usuń i pobierz” – najpierw czytnik, potem dane.

Stary format grafów pasm `MNWG` (`walkgraph.py: main`, `WalkGraph.read`) nie jest już publikowany.

## Katalog kafli `walk-tiles.json`

```json
{"generated": "2026-11-30", "tileSize": 0.5,
 "tiles": [{"name": "N4900E01950", "sizeBytes": 123456, "sha256": "…",
            "url": "https://github.com/WSDL-Studio/namiar-maps/releases/download/walk-tiles-57/N4900E01950.mnwt"}]}
```

Kafle leżą w niezmiennym wydaniu `walk-tiles-<numer przebiegu>`; w zmiennym `walk-tiles` jest **tylko** katalog.
Aplikacja woli `url`, a bez niego składa adres z `walk-tiles/<name>.mnwt` (stare katalogi). Pobrany kafel musi zgadzać
się z `sizeBytes` i `sha256`; nazwa musi pasować do `^[NS]\d{4}[EW]\d{5}$`, rozmiar ≤ 40 MB (`WalkTiles.kt`).
Zmiana `generated` czyści pamięć podręczną kafli w telefonie. Wersje starsze niż 14 dni są usuwane (dwie najnowsze zostają).

## Komunikaty lawinowe `conditions.json`

Od 19.12.2026 oba pliki lawinowe są prywatne. Nie pobieraj ich z GitHub Releases. Poniższe przykłady i wzorce są przeznaczone do testów formatu. Wydanie `conditions` zawiera wyłącznie `powiaty.json`.

```json
{"version": 1, "generatedAt": "…", "sources": {"topr": "ok", "slovakia": "error: …", "regions:SK": "ok"},
 "avalanche": [{
   "region": "PL-12", "publisher": "TOPR", "source": "TOPR", "url": "https://lawiny.topr.pl/",
   "name": "Tatry Wysokie i Tatry Zachodnie", "regions": ["PL-12"], "bbox": [49.15, 19.75, 49.32, 20.25], "treelineM": 1500,
   "publishedAt": "…", "validFrom": "…", "validUntil": "…", "tendency": "steady",
   "levels": [{"level": 3, "minM": 1500, "maxM": null}, {"level": 2, "minM": null, "maxM": 1500}],
   "problems": [{"type": "wind_slab", "name": "Deski śnieżne utworzone przez wiatr", "minM": 1500, "maxM": null,
                 "aspects": ["N", "NE", "E", "SE"]}],
   "summary": "tylko komunikaty opisowe GOPR (bez stopnia)"}]}
```

- `version` ≠ 1 → czytnik zwraca `UnsupportedVersion` („zaktualizuj aplikację”), nie pustą listę.
- `region` – id regionu EAWS albo złożenie `SK-01+SK-02` (HZS) albo kod GOPR bez poligonu (`RPLS`); `regions` – lista id
  EAWS, po których aplikacja bierze granice z `avalanche-regions.json`; bez pasującej granicy koloruje `bbox`.
- `bbox` **wymagany** (bez niego wpis jest odrzucany) – suma ramek regionów albo ramka ręczna (`GOPR_REGIONS`).
- `level` 1–5 wg `common.LEVELS` (`low`…`very_high`); `minM`/`maxM` w metrach, `null` = bez granicy; „treeline” z CAAML
  zamieniane na `treelineM` (`TREELINE` w `conditions.py`, domyślnie 1500 m).
- `country` – kod kraju (`PL`, `SK`, `CZ`) z identyfikatora regionu EAWS; aplikacja ogranicza nim cieniowanie stoków do kraju, gdy brak granic mikroregionów (od 30.11.2026).

- `aspects` – podzbiór `N NE E SE S SW W NW` w tej kolejności; `all` → wszystkie.
- `publisher` ∈ `TOPR`, `GOPR`, `HZS`, `HSCR` (funkcje aplikacji wymagają zgody każdego wydawcy osobno).
- `validUntil` po przekroczeniu → komunikat nieaktywny; `--keep` zachowuje ważne komunikaty regionów, których w tym
  przebiegu nie ma.
- `sources` (od 30.11.2026): stan źródeł w tym przebiegu – `topr`/`slovakia`/`gopr` i `regions:<kraj>` → `ok` albo
  `error: …`. Pole informacyjne, aplikacja je pomija.

## Granice regionów `avalanche-regions.json`

```json
{"version": 1, "license": "CC0-1.0 (EAWS micro-regions, regions.avalanches.org)",
 "regions": {"PL-12": {"rings": [[[lat, lon], …], …], "bbox": [S, W, N, E]}}}
```

Pierścienie (zewnętrzne i otwory) uproszczone Douglasem–Peuckerem do 0,0005° (~50 m), współrzędne do 5 miejsc.
Pobierane co przebieg z `regions.avalanches.org`; kraj, który nie odpowiedział, zostaje z poprzedniego pliku
(`--keep-regions`), a mniejszy zestaw niż poprzedni nie jest publikowany. Aplikacja odświeża plik raz na 7 dni.

## Granice powiatów `powiaty.json`

```json
{"version": 1, "generated": "2026-12-08T02:53Z", "source": "OpenStreetMap (ODbL)",
 "regions": {"1217": {"name": "powiat tatrzański", "rings": [[[lat, lon], …], …], "bbox": [S, W, N, E]}}}
```

Klucz – kod TERYT powiatu (4 cyfry, tag OSM `teryt:terc` na relacji boundary=administrative, admin_level=6; także
miasta na prawach powiatu). Ten sam kształt co `avalanche-regions.json` (czytnik `RegionShapes`). Pierścienie uproszczone
do 0,002° (ok. 150–220 m), współrzędne do 4 miejsc. Powiat chwilowo zepsuty w OSM zostaje z poprzedniego pliku; poniżej
370 powiatów plik nie jest publikowany. Do czego: ostrzeżenia meteorologiczne IMGW-PIB podają obszar jako listę kodów
TERYT – aplikacja sprawdza nimi, czy ostrzeżenie dotyczy trasy. Danych IMGW w pliku nie ma.

## Bezpieczeństwo `safety.json`

Format historyczny. Od 19.12.2026 wycofany z `latest`. Brak odpowiedzi albo kod 404 oznacza niedostępne dane. Do wydania trafiają nadal osobne zamknięcia szlaków z OSM.

```json
{"generated": "2026-11-30T03:17Z",
 "avalanche": [{"range": "VYSOKE_TATRY", "level": 2, "source": "HZS Słowacja", "url": "https://www.laviny.sk/", "date": "2026-11-30"}],
 "announcements": [{"source": "TPN", "title": "…", "url": "https://tpn.gov.pl/…", "bbox": [S, W, N, E]}],
 "closures": 123, "coverage": [[S, W, N, E], …]}
```

- `range` – nazwa z `AvalancheRange` w aplikacji (`SK_RANGES` w `safety.py`, `sources.json` dla TOPR/GOPR); nieznana
  nazwa = wpis pominięty. Stopień liczy się tylko z dnia `date` albo poprzedniego.
- `url` tylko `https://` do 500 znaków; `title` do 200, `source` do 60 znaków (dłuższe aplikacja ucina).
- `coverage` – prostokąty pasm, dla których `closures.tsv` jest dziś kompletny (tam aplikacja ufa tylko świeżym danym);
  `closures` – liczba wierszy (informacyjna).

## Zamknięcia szlaków `closures.tsv`

Jeden odcinek na wiersz, trzy pola rozdzielone tabulatorem, UTF-8, bez nagłówka:

```
reguła<TAB>nazwa<TAB>współrzędne
highway=path|foot=no	Orla Perć – odcinek zamknięty	4921909,2001639,-29,461,-48,771
```

- `reguła` – tagi `highway`, `access`, `foot`, `access:conditional`, `foot:conditional` (w tej kolejności, tylko
  obecne) jako `klucz=wartość` rozdzielone `|`; `|` w wartości zamieniony na `/`, tabulator na spację
  (`safety.encode_rule` ↔ `ClosureDataset.encodeRule/decodeRule`). Reguły bez znanego zamknięcia aplikacja pomija.
- `współrzędne` – `lat,lon` w jednostkach 1e-5° jako liczby całkowite, **przyrostowo** (każdy punkt różnicą od
  poprzedniego, pierwszy bezwzględnie) – `safety.encode_coords` ↔ `ClosureDataset.read`, `SCALE = 100000`.
- Przy awarii Overpass dla pasma zostają wczorajsze wiersze z tego pasma (`previous_closures`), a pasmo wypada
  z `coverage`. Pusty plik (brak zamknięć) nie jest publikowany – zostaje poprzedni.

## Katalog map `maps.json`

```json
{"generated": "2026-11-01", "baseUrl": "",
 "regions": [{"id": "tatry", "name": "Tatry (PL + SK)", "kind": "range", "file": "tatry.map", "sizeBytes": 1, "sha256": "…",
              "bbox": [49.05, 19.6, 49.4, 20.4], "date": "2026-11-01",
              "url": "https://github.com/WSDL-Studio/namiar-maps/releases/download/maps-123/tatry.map",
              "demFile": "tatry.dem.zip", "demSizeBytes": 1, "demSha256": "…", "demUrl": "…/maps-123/tatry.dem.zip"}]}
```

- `kind` ∈ `range` (pasmo), `country` (kraj); kolejność i pola `id`, `name`, `bbox` z `regions.json` – **`bbox` zawsze
  obecny** (bez niego aplikacja nie instaluje kafli tras dla mapy, audyt A2).
- `file` musi pasować do `^[A-Za-z0-9._-]+\.map$`; `url`/`demUrl` aplikacja przyjmuje tylko z `…/releases/download/maps-`
  i z nazwą pliku na końcu, inaczej składa adres z `latest`. Paczka wysokości (`dem*`) opcjonalna, ≤ 80 MB.
- `country` (od 30.11, tylko `kind: country`): kod ISO kraju (`PL`, `CZ`, `SK`) – części jednego kraju mają ten sam kod;
  aplikacja proponuje z nich „cały kraj ze szlakami” razem z pasmami leżącymi w całości wewnątrz.
- `gzFile`/`gzSizeBytes`/`gzSha256`/`gzUrl` (od 30.11): ta sama mapa spakowana gzip (−17–19 %). Aplikacja pobiera
  `.map.gz`, gdy pola są, sprawdza `gzSha256`, rozpakowuje i sprawdza `sha256`/`sizeBytes` pliku `.map`; bez tych pól
  pobiera `.map` jak dotąd. W wydaniach są oba pliki.
- Pola `walkFile`/`walkSizeBytes`/`walkSha256`/`walkUrl` (grafy pasm) nie są już pisane – aplikacja je toleruje.
- Przy częściowej publikacji (same pasma) wpisy niezbudowanych map przechodzą z poprzedniego katalogu.

## Komentarz „MudNav” w pliku mapy – pułapka zmiany nazwy

`maps.yml` zapisuje każdą mapę z `comment=MudNav - dane (c) OpenStreetMap, ODbL`. Aplikacja rozpoznaje własne mapy po
tym, że komentarz w nagłówku Mapsforge **zawiera „MudNav”** (`OfflineMaps.isMudNavMap`): tylko dla nich włącza styl
beta, podpisy miejsc i kafle tras; mapy innych wydawców (OpenAndroMaps) są rysowane domyślnie. Zmiana nazwy produktu
na „Namiar” w komentarzu bez zmiany `isMudNavMap` (i odwrotnie) wyłączy to wszystko po cichu – zmieniać razem i zostawić
w aplikacji rozpoznawanie **obu** napisów przez co najmniej jeden cykl map.

## Słownik znaczników mapy (dane → styl)

Znaczniki własne dopisywane do danych OSM przed `mapsforge-map-writer` (`tools/tag_mapping.py` dodaje je do
`tag-mapping.xml`, bez tego writer je pomija). Każdy klucz ma regułę w stylu beta `mudnavprod/tools/map-style/gen_style.py`
i – dla szlaków – w `app/map/TrailsRenderTheme.kt`:

| klucz | wartości | pisze | od zoomu |
|---|---|---|---|
| `trail_red` … `trail_black` | `yes` (stare mapy), pas `m4 m3 m2 m1 0 p1 p2 p3 p4` (półpasy od osi drogi) | `trails.py` (`LANES`, `trail_tags`) | 11 |
| `mn_contour` | `100`, `50`, `20`, `10` (najwyższa klasa wysokości), `name` = wysokość przy 100 | `contours.py` | 11/12/13/15 |
| `mn_protect` (linia), `mn_protect_label` (punkt) | `national_park`, `landscape_park`, `reserve`, `natura2000` | `protected.py` | 8/9/12/11 |
| `mn_dog` (punkt z `mn_protect_label`) | `zakaz_wstepu`, `na_smyczy`, `dozwolone` | `protected.py` | 9 |
| `mn_poi` | `monument`, `waterfall`, `source`, `shrine`, `tower` | `extra_pois.py` | 13/12/12/15/12 |
| `mn_water_label` | `huge`, `big`, `medium`, `small` | `water_labels.py` | 9/11/13/15 |
| `natural` (skały), `tourism=alpine_hut/wilderness_hut` jako linie, `tunnel=culvert`, `bridge=boardwalk/viaduct`, `natural=cave_entrance` | wartości OSM, których brak w domyślnym zestawie writera | `tag_mapping.py` | – |

Rozjazd do pilnowania: `gen_style.py` rysuje szlaki tylko dla wartości `yes`, pasy `m4…p4` zna `TrailsRenderTheme.kt`.
Reguły koloru szlaku (`trails.py: color`, ścieżki tematyczne, trasy parasolowe) mają odpowiednik w `core/trails/`
aplikacji – zmiana w jednym miejscu bez drugiego daje różne kolory na mapie i w planerze.

## Link namiaru (zapis zwięzły, wersja 2)

`namiar://n?` **albo** `https://wsdl-studio.github.io/namiar-maps/namiar/#`, dalej pola rozdzielone `~`,
puste – gdy brak, końcowe puste ucięte (`NamiarCode.query` ↔ `index.html`):

```
2 ~ lat,lon ~ wysokość[m] ~ dokładność GPS[m] ~ czas (epoch s, base36) ~ miejsce (pct) ~ imię (pct) ~ szlak ~ przebieg
```

- `szlak` – punkty `lat,lon,nazwa(pct)` rozdzielone `;` (A, B, C… planera); `przebieg` – tylko w adresie strony:
  uproszczona linia (≤ 80 punktów) jak Google Encoded Polyline (1e-5°, różnice, zigzag, 5 bitów na znak), ale
  z alfabetem `A–Z a–z 0–9 . -` (oryginalny ma `~`, `|`, `` ` ``, które psują link).
- `pct` – kodowanie procentowe (`RouteCode.pct`); `~` nigdy nie jest kodowane i nie występuje w liczbach.
- Zapis z nazwami pól (`v=1&la=…`) – stare linki, strona i aplikacja nadal czytają.
- Dopełniacz imienia („Namiar od Ani”) – te same reguły w tej samej kolejności w `NamiarCode.genitive` i `gen()` na stronie;
  wektory dla obu stron: `tools/tests/namiar-vectors.json` (`node tools/tests/test_namiar_page.js`).
- Po 4 h (`FRESH_HOURS`) namiar jest „stary” – strona i aplikacja ostrzegają zamiast prowadzić.

## Opisy z Wikipedii (`wiki.tsv.gz`)

Gzip, UTF-8, pierwszy wiersz `# namiar-wiki 1`, potem wiersze `klucz\tjęzyk\trodzaj\ttytuł\ttekst\thash` (posortowane).
`klucz` – wartość tagu `wikipedia` z bazy obiektów (`pl:Giewont`); `język` – pl/sk/cs/en; `rodzaj` – `n` (artykuł w tym
języku, `tytuł` = jego tytuł) albo `m` (tłumaczenie maszynowe; `hash` = `źródło:sha1` tekstu źródłowego, `tytuł` = artykuł
w języku `źródło`). Tekst: wstęp artykułu, jedna linia, do 700 znaków. Czytnik pomija nieznane kolumny i wiersze z `#`.
