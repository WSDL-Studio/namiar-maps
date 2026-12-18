# Namiar · echo radarowe OPERA

## Publikacja testowa CIRRUS

`publish.py` przetwarza tylko CIRRUS DBZH (dBZ). W lokalnej próbie 16–18.12.2026 świeże echo z pokryciem wystąpiło przez 2815 z 2880 minut w każdym z 11 punktów PL, CZ i SK. NIMBUS RATE nie zmieścił się w 600 s ani razu. IMGW SRI pozostaje w osobnym API v1. Echo nie oznacza natężenia opadu przy ziemi, burzy ani wyładowania.

W katalogu `radar/opera` użyj Pythona 3.12. Pierwsze dwa polecenia przygotowują zależności i uruchamiają testy bez dostępu do R2. Trzecie pobiera do trzech nowych skanów ORD do lokalnego katalogu. Powtórzenie uzupełnia historię. Opcja `--loop` sprawdza indeks co minutę do przerwania procesu.

```sh
python -m pip install --only-binary=:all: -r requirements.txt
python -m unittest -v test_convert test_publish
python publish.py --out ./local-opera
```

Manifest obejmuje okno (ostatni skan − 3 h, ostatni skan], maksymalnie 36 znaczników UTC co 300 s. Nowe skany mają pierwszeństwo, potem korekty ETag i braki. Przy starcie od zera historia narasta. Nie uzupełniaj luk interpolacją. Zmiana treści zmienia rewizję. Nie zmieniaj `previewOnly=true` w DEV. `changes=crop-reproject-8bit` oznacza wycięcie obszaru, zmianę odwzorowania i kwantyzację. Wartość `sourceETag` służy wyłącznie do odświeżania źródła i Worker usuwa ją przed odpowiedzią.

### R2 i zegar

- Zapis tylko do `namiar-weather-public/dev/weather/opera/`. Osobne klucze `frames/<sha256>.png` i `manifest.json`. Nie zmieniamy v1. Poprawne PNG trafiają przed indeksem, a publikator weryfikuje sumy całego okna po odczycie z R2. Zapis warunkowy wykrywa konkurencyjny przebieg. Błąd może zostawić niepodpiętą klatkę. Poprzedni manifest pozostaje, a API wylicza jego wiek na bieżąco.
- Do ręcznego testu po scaleniu potrzebne są zmienne Actions `OPERA_R2_DEV=true`, `R2_ACCOUNT_ID` i istniejące sekrety pogodowe `RADAR_R2_ACCESS_KEY_ID`, `RADAR_R2_SECRET_ACCESS_KEY`. Uruchomienie **OPERA CIRRUS DEV snapshot** z main wykonuje jeden przebieg. Flaga aplikacji i aktywacja API są niezależne. Ten workflow nie zapewnia ciągłego odświeżania.
- Do stałego odświeżania potrzebny jest jeden nadzorowany proces Linux z tymi samymi zależnościami oraz `boto3==1.45.1`. Dostarcz przez menedżer sekretów `AWS_ACCESS_KEY_ID` i `AWS_SECRET_ACCESS_KEY` ograniczone do zasobnika pogodowego oraz `OPERA_R2_DEV=true` i `R2_ACCOUNT_ID`. Uruchom `python publish.py --r2-dev --loop`. Nie polegaj na punktualności harmonogramu GitHub Actions. Błąd w pętli zostaje w logu, ponowna próba nastąpi w kolejnym cyklu. Monitoruj status HTTP niezależnie od procesu.
- Przed pracą ciągłą ogranicz retencję regułą R2 tylko dla `dev/weather/opera/frames/` (np. 7 dni). W przypadku awarii dłuższej niż retencja klatki mogą zniknąć, choć pozostanie archiwalny manifest. Nie stosuj reguły do całego zasobnika. Przybliżenie dla 180 kB na skan i 288 skanów dziennie to 363 MB na tydzień, plus poprawki. Zatrzymanie procesu i wyłączenie flagi Actions blokuje kolejne zapisy. Bez kasowania danych można wrócić do poprzedniego Workera.
- Test HTTP i ścieżki klienta opisano w [CLOUDFLARE.md](https://github.com/WSDL-Studio/Namiar/blob/main/docs/infra/CLOUDFLARE.md). Test źródła nie mierzy czasu do wyświetlenia na telefonie.

## Lokalny konwerter próbek


To narzędzie lokalne dla programistów. Tworzy próbki dla mapy PL/CZ/SK. Nie korzysta z kluczy ani sieci. Nie podmienia IMGW, nie aktualizuje R2 i nie zmienia formatu v1. Konwersja do regionalnego PNG pomija resztę Europy i większość metadanych. Wartości są kwantowane, więc to format wizualizacji, nie bezstratne archiwum.

## Gotowa paczka dla Claude Code

[Pobierz Namiar-OPERA-DEV.zip](fixtures/Namiar-OPERA-DEV.zip?raw=true) lub po pobraniu repozytorium otwórz plik `radar/opera/fixtures/Namiar-OPERA-DEV.zip`. Rozpakuj go w osobnym katalogu i zacznij od `Claude-Code.md`. Plik `KONTRAKT.md` opisuje dekodowanie. W paczce są też `manifest.json`, sześć klatek PNG i `pixel-checks.json` z 18 przypadkami kontrolnymi. To historyczne kompozyty EUMETNET OPERA z 16.12.2026 do testów offline. Źródło i warunki użycia podano poniżej.

SHA-256 pliku ZIP `9b6dc9cd88a8e2f976100e6424161780a08414c546f3e80ed892a91cc9ca1949`.

## Uruchomienie

Z katalogu głównego namiar-maps w środowisku Python 3.12 wykonaj

```sh
python -m pip install --only-binary=:all: -r radar/opera/requirements.txt
python radar/opera/test_convert.py
python radar/opera/convert.py katalog-h5 nowy-katalog-wynikowy
```

Używaj zaufanych kompozytów ODIM HDF5 pobranych z [publicznego zasobu ORD](https://eumetnet.github.io/openradardata-documentation/2-ORD-API-discovering-and-accessing-data/). Zachowaj nazwy `OPERA@YYYYMMDDTHHMM@0@DBZH.h5` i `OPERA@YYYYMMDDTHHMM@0@RATE.h5` w UTC. Katalog wejściowy powinien zawierać tylko te produkty. Dla każdej serii oddzielnie obowiązuje okno (ostatni pomiar − 3 h, ostatni pomiar]. Luki pozostają widoczne. Konwerter nie dorysowuje klatek ani nie przenosi pomiaru na inną godzinę. Wykrycie błędnego pliku przerywa tworzenie całej nowej paczki. Każdy przebieg wymaga nowego katalogu docelowego.

## Kontrakt lokalny dla Claude Code

- Obsłuż `schemaVersion=2` z `previewOnly=true` wyłącznie w teście. To propozycja struktury. Nie dopisuj tych ścieżek do listy dozwolonych adresów radaru v1 i nie podłączaj ich do wydania sklepowego.
- Każda seria ma własne `quantity`, `unit`, `grid.encoding`, siatkę i czasy UTC. Wybieraj po identyfikatorze i sprawdzaj całą kombinację. Nie zakładaj kolejności ani obecności obu serii.
- Sprawdź dokładną lokalną ścieżkę `frames/{sha256}.png`, liczbę bajtów, SHA-256 i zgodność rozmiarów siatki z PNG. Jedna próbka to jeden bajt bez znaku. PNG jest jednokanałowy, 8-bitowy, bez palety. Nie zmieniaj jasności ani gammy. Klatki o tej samej zawartości mogą wskazywać wspólny plik.
- Kod 0 oznacza brak pomiaru, 1 oznacza brak wykrywalnego echa lub natężenia. Oba zachowaj oddzielnie. Wartość 0 dBZ jest poprawnym pomiarem i ma kod 66.
- Warstwa `opera-dbzh` ma CIRRUS, DBZH, dBZ, `linear-dbz-v1`, 1024 × 1024, 1 km. Dla kodu 2–255 odczyt to `(kod - 2) / 2.0 - 32.0` dBZ, z nasyceniem na krańcach od −32 do 94,5 dBZ. Użyj osobnego typu i legendy echa. Obecny dekoder deszczu powinien nadal odrzucać ten format. Nie wykorzystuj dBZ do sumy opadów, rozpoznawania wyładowań ani automatycznego ostrzegania o burzy.
- Warstwa `opera-rate` ma NIMBUS, RATE, mm/h, `log-rate-v1`, 512 × 512, 2 km. Obowiązuje dotychczasowe dekodowanie `0.01 * 10^((kod - 2) / 63.25)` dla kodu 2–255. Natężenie poniżej 0,01 mm/h otrzymuje kod 1. Krok czasu wynosi 15 minut. Nie używaj algorytmu sumy dla 36 klatek IMGW.
- Geometria obu warstw odpowiada sposobowi próbkowania z [RadarGrid.kt](https://github.com/WSDL-Studio/Namiar/blob/main/core/src/commonMain/kotlin/pl/mudnav/core/weather/RadarGrid.kt). Użyj parametrów AEQD z manifestu, w tym promienia sfery i środka właściwego dla tej paczki. Parametry IMGW nie pasują. Początek siatki jest północno-zachodnim narożnikiem. Wiersze biegną na południe. Konwerter próbuje środek każdego piksela w źródłowej siatce LAEA, bez interpolacji. Poza siatką zwracaj brak pokrycia.
- Wiek licz od `observedAt` przy odczycie, także po wznowieniu aplikacji. Przedział 0–600 s dotyczy obu produktów. Pozostałe oznacz jako historyczne lub odrzuć przy dacie z przyszłości. Przykładowe pliki nie są aktualnym radarem. Nie przyjmuj, że NIMBUS spełni próg świeżości.

## Źródło i licencja

Kompozyty [EUMETNET OPERA](https://eumetnet.github.io/openradardata-documentation/1-ORD-API-overview/) udostępniane są na licencji [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Namiar wyciął region, zmienił odwzorowanie i zakodował wartości w skali 8-bitowej. Przy wyświetlaniu zachowaj informację o źródle, zmianach i odnośnik do licencji. Wersja lokalna nie zawiera prognozy ani danych o wyładowaniach.
