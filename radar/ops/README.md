# Namiar Operations · DEV

## Prywatny raport 48 h

Uruchom w dwóch terminalach z katalogu repozytorium (Python 3.12). Wybierz pusty katalog poza repozytorium. Obie komendy przyjmują tę samą ścieżkę. Uruchom drugą po utworzeniu window.json.

```sh
python radar/ops/observe.py ../obs-48h
python radar/ops/dashboard.py ../obs-48h --watch
```

Otwórz lokalnie `../obs-48h/index.html`. Raport może zawierać nazwy prywatnych workflow. Nie publikuj folderu w publicznym repozytorium ani na workers.dev. Skrypty nie uruchamiają serwera. Opcjonalny zapis z panelu R2 w lokalnym services.json ma klucz storage z polami at (Unix s), maps, weather, mapObjects, weatherObjects, a, b, period i billing. Bez tego zapisu panel pokazuje rozmiar źródeł z katalogu, a nie zajętość R2.

- Jeden pomiar na minutę przez 2880 minut, dwie równoległe próby publicznych statusów. Łącznie do 5760 zapytań plus kontrola /health i katalogu co pięć minut. Pomiary kończą się po 48 godzinach od startu UTC. Ponowne uruchomienie z tym samym katalogiem wznawia okno, bez dopisywania sztucznych pomiarów po uśpieniu. Używaj jednego procesu każdego rodzaju. Po zakończeniu polecenie dashboard.py bez --watch przelicza wyniki.
- Świeży indeks oznacza HTTP 200, fresh=true oraz wiek 0–600 s. Starsza obserwacja z 503 nadal jest pomiarem. `either` oznacza świeżość co najmniej jednego indeksu. IMGW SRI i OPERA DBZH mają różne znaczenie fizyczne. Monitor nie ocenia pikseli, wyładowań ani wartości opadu. Zapisany czas odpowiedzi obejmuje połączenie z tego komputera.
- `summary.json` zawiera stany minutowe, liczbę błędów, liczbę brakujących próbek, najdłuższy ciąg minut bez aktualnego źródła, wiek i czas odpowiedzi (mediana i p95). Brak próbki przerywa ciąg. Błąd sieci może mieć źródło lokalne. Stan bieżącej minuty może jeszcze nie być zapisany.
- Usługi i aktywne komunikaty TOPR, GOPR i HZS są sprawdzane co 5 min. Wymagamy czasu ważności, czteroelementowego bbox i poprawnego stanu źródła. Ostrzeżenie w panelu po 45 minutach dotyczy wieku publikacji w czasie sezonowego harmonogramu. To diagnostyka, nie ocena zagrożenia na szlaku.
- Co 2 h pobieramy do 100 workflow na repozytorium i po jednym ostatnim uruchomieniu, a co 5 min aktualizujemy z 50 najnowszych uruchomień wszystkich gałęzi. Dla prywatnego repo wymagany zalogowany lokalny GitHub CLI z dostępem do odczytu Actions. Brak uprawnień lub przerwanie odświeżenia jest pokazane w raporcie. Nigdy nie przekazuj tokena z Workera ani poświadczeń R2 do przeglądarki.

## Weryfikacja publikacji i retencja

W przypadku IMGW porównuj lokalny SHA-256 z digest zasobu GitHub. Nowe pliki i zasoby bez digest nadal sprawdzaj bajt po bajcie. Pobieranie na etapie przygotowania danych do sumy 3 h pozostaje. Gdy kompletna kopia indeksu jest identyczna i ostatni audyt ma mniej niż 30 min, zachowaj checkedAt i pomiń ponowną weryfikację R2. Każda zmiana indeksu przechodzi pełną kontrolę. OPERA nadal weryfikuje sumy wszystkich unikalnych PNG przed przełączeniem, najwyżej cztery odczyty naraz.

Retencja działa w istniejących grupach współbieżności publikatorów na main. Nie uruchamia dodatkowego workflow, Workera ani harmonogramu. Dotyczy wyłącznie ośmiu katalogów klatek w `namiar-weather-public/dev/weather/` z listy `ROOTS` w `retention.py`. Nigdy nie zapisuj równolegle do tych prefiksów z pominięciem blokady właściwego publikatora.

- Dla IMGW, OPERA, komórek, LI, CLM i CTTH kontrola przypada na przebiegi rozpoczynające kontrolę w godzinach 09:30–09:41 oraz 21:30–21:41 UTC. Dla ICON-EU kontrola towarzyszy każdej udanej aktualizacji osi czasu. Opóźnienia i błędy mogą przesunąć sprzątanie do następnego okna. Kroki mają osobne limity 12 i 40 s. Publikacja nie wymaga powodzenia sprzątania.
- `retention.json` wybiera `audit` (tylko raport) lub `apply` osobno dla każdego źródła. Zmienna repozytorium Actions `WEATHER_RETENTION=off` wyłącza kolejne kontrole. Wartość `audit` wymusza raport bez kasowania. Zmienna nie może włączyć kasowania dla źródła ustawionego na `audit`. Nie zmienia trwających zadań.
- Usuwamy najwyżej 800 najstarszych plików `frames/{sha256}.png` (LI i komórki używają `.json`) na źródło i przebieg, co najmniej 72 h od zapisu w R2. Indeksy i pliki rewizji zostają. Nie gwarantuje to dostępności każdej dawnej rewizji. Chronione są klatki z indeksów przed i po publikacji, w tym historia i prognoza `timeline.json` oraz `manifest.json` ICON-EU. Klatki prognozy zachmurzenia i kodów pogody mają własny indeks `icon-eu/sky/manifest.json` i osobną kontrolę.
- Wymagamy m.in. świeżego indeksu po publikacji, obecności wszystkich chronionych klatek, niezmienionych indeksów i zgodności dwóch odczytów kandydatów. Po usunięciu sprawdzamy odpowiedź R2 i ponawiamy kontrolę. Brak uprawnień, błąd lub przekroczenie czasu oznaczają brak potwierdzenia. Po wysłaniu żądania część operacji mogła się już wykonać.
- W podsumowaniu Actions sprawdź wpisy `R2 retention` dla poszczególnych źródeł. `objects` i `bytes` opisują stan przed usunięciem, `eligible` i `eligibleBytes` wszystkich kandydatów, `deleted` i `deletedBytes` potwierdzoną partię. W razie ostrzeżenia ustaw `audit`, sprawdź indeks i kolejny raport. Wyłączenie nie przywraca usuniętych obiektów.

Mapy mają niezależną blokadę, poprzednie wydanie i pierwotne Tatry. Obowiązuje [procedura map](../../docs/MAPS_R2_DEV.md). Nie stosuj globalnego wygaszania obiektów po wieku.

## Testy bez zapisu w chmurze

```sh
cd radar/ops
python -m unittest test_dashboard test_retention
cd ../opera
python -m unittest test_convert test_publish
cd ../..
node tools/tests/test-publish-radar.mjs
python tools/tests/test_radar.py
```
