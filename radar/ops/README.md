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

Retencja działa wewnątrz istniejącej grupy współbieżności każdego publikatora na main, po udanej publikacji lub weryfikacji. Wymaga poprzedniego indeksu, standardowego AWS CLI v2 na runnerze i dotychczasowych kluczy pogody. Okno 02:00–02:09 UTC może dać dwie kontrole lub zero w razie awarii. Sprawdź w podsumowaniu Actions wpis R2 retention. Brak wpisu oznacza brak potwierdzenia audytu.

1. Pozostaw oba wpisy w retention.json jako audit do przeglądu raportów. Sprawdź objects, bytes, eligible, eligibleBytes i deleted. Ten tryb nie usuwa plików.
2. Po zgodzie na usuwanie osobny przegląd zmiany na apply dla konkretnego źródła. Zakres obejmuje wyłącznie frames/{sha256}.png pod danym prefiksem oraz revisions/{sha256}.json dla IMGW, starsze lub równe 72 h od zapisu obiektu. Nie jest to gwarancja archiwum wszystkich historycznych rewizji. Bieżące i wejściowe indeksy przebiegu chronią powiązane dane również podczas długiej awarii. Wymagane są pełna lista, obecność bieżących plików i niezmieniony ETag indeksu. Bez równoległych ręcznych zapisów w tych prefiksach. Limit 800 kluczy na przebieg.
3. Po błędzie sprawdź stan bieżącego indeksu, bo publikacja następuje przed retencją. Wróć do audit i sprawdź następny raport. Wyłączenie dalszego kasowania nie przywróci usuniętych obiektów.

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
