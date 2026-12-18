# Publikacja map do R2 w DEV

[Publikator](../.github/workflows/maps-r2.yml) czyta wyłącznie wydanie `vector-tiles` z tego repozytorium. Zakres stanowi 20 zestawów w [planie](../tools/map-sets.json), w tym 5 zestawów krajowych Z14, 9 pasm i 6 stref wspólnych Z15. Przy zmianie podziału danych aktualizuj plan razem z generatorem. Próby `vector-tiles-test` i Planetiler pozostają oddzielne.

## Włączenie przez właściciela

1. W Cloudflare R2 utwórz klucz S3 o uprawnieniach Object Read & Write wyłącznie do `namiar-maps-public`. Dostęp obejmuje cały zasobnik. Bez kluczy pogody, dostępu do Premium i publicznego r2.dev.
2. W Settings → Secrets and variables → Actions ustaw sekrety repozytorium `MAPS_R2_ACCESS_KEY_ID` i `MAPS_R2_SECRET_ACCESS_KEY`. Zmienne to istniejące `R2_ACCOUNT_ID` i `MAPS_R2_DEV=true`. Kod nie potrzebuje tokena do wdrażania Workera.
3. Po scaleniu pliku `.github/workflows/maps-r2.yml` do main, gdy flaga jest aktywna, rusza import istniejącego wydania. Można go też uruchomić w Actions → Publish maps to DEV R2 → Run workflow → main. Publikacja ponownie wykorzystuje całe, niezmienione zestawy. Nie buduje map.
4. Kolejne automatyczne publikacje wykonuje ostatnie zadanie `Vector tiles`, gdy wszystkie budowy i katalog zakończyły się sukcesem, obie gałęzie mają nazwę main i wybrano `vector-tiles`. Zmiana flagi na false wyłącza kolejne zapisy. Nie cofa opublikowanych plików.
5. Oczekuj w logach `Published DEV maps` albo `Already published`. Sprawdź zgodność rewizji z [katalogiem DEV](https://namiar-dev.ws-digitallab-studio.workers.dev/v1/maps/catalog.json) po odświeżeniu cache. Sam kod HTTP 200 może oznaczać wcześniejsze wydanie Tatr. Uruchom w repo aplikacji `node tools/cloudflare/namiar-dev/check-maps.mjs --live`.

## Spójność i rozmiar

- Walidacja wymaga dokładnego planu zależności, rodzaju, zoomu, nazw, sum i rozmiarów plików. Przy starszej dacie budowy publikacja zatrzymuje się. Dla zmienionego zestawu konwersja MBTiles → PMTiles porównuje każdą skompresowaną klatkę MVT po przeliczeniu TMS na XYZ. Każdy przesłany plik ma kontrolę Content-MD5 i rozmiaru. Dla obiektów już obecnych pod nazwą SHA-256 sprawdzane jest istnienie i rozmiar.
- Obiekty w katalogu głównym to `{sha256}.pmtiles` i `{sha256}.png`. Po ponownym odczycie źródła i porównaniu katalogu publikator zapisuje `dev/maps/v1/revisions/{revision}.json`. Następnie warunkowo zmienia `dev/maps/v1/current.json` przy zgodnym ETag albo braku poprzedniego pliku. Indeks zawiera również identyfikator poprzedniej wersji.
- Wszystkie zmienione zestawy przechodzą konwersję na dysku tymczasowym przed pierwszym zapisem danych map do R2. Na dysku potrzebne są nowe archiwa, cieniowania i jeden rozpakowany zestaw roboczy. Publikator liczy unikalne brakujące pliki, dodaje zajętość całego zasobnika i rezerwę 1 MB. Ostrzega od 8 i 12 GB, zatrzymuje import powyżej 15 GB. To próg aplikacyjny w bajtach dziesiętnych. Opłaty obejmują całe konto i mogą wystąpić wcześniej.
- Przy rozmiarze wydania z 16.12 (4,287 GB) dwa pełne wydania i pierwotne Tatry to ok. 8,65 GB, trzy ok. 12,94 GB. Współdzielone pliki obniżają tę wartość. Kolejna pełna wymiana może wymagać sprzątania. Niedokończony transfer zostawia pliki możliwe do ponownego użycia. Katalog przełącza się dopiero po weryfikacji nowego i ustępującego wydania oraz ponownym sprawdzeniu źródła.
- Najpierw wdróż Worker z obsługą `retained`. Dotychczasowy Worker odczyta katalog, ale obsłuży tylko bieżącą i poprzednią rewizję oraz pierwotne Tatry. Po wyjściu z pozycji poprzednika każda rewizja ma dodatkowe 72 h ochrony. Pole `until` zawiera czas UTC w ms od epoki. Katalog publiczny pozostaje w wersji 1.

## Obsługa awarii i retencja

Komendy wymagają tych samych uprawnień R2 co publikacja. Uruchamiaj je poza trwającą publikacją. Nie zapisuj plików ręcznie podczas pracy publikatora.

1. `python tools/maps_r2.py --audit` sprawdza indeksy oraz liczy rozmiar wygasłych plików do odzyskania. Nie zapisuje danych.
2. Po sprawdzeniu wyniku `python tools/maps_r2.py --prune` powtarza kontrolę i usuwa wyłącznie pliki wskazane przez wygasłe, zweryfikowane indeksy. Chroni bieżące, poprzednie i nadal ważne wydania, współdzielone zasoby i pierwotne Tatry. Pozostawia małe historyczne indeksy i pliki spoza ewidencji. Zwykła publikacja niczego nie usuwa. Skontroluj miejsce przed czwartą pełną przebudową. Przy 256 rekordach historii wymagane jest sprzątanie.
3. Przy błędzie odczytu po potwierdzonym przełączeniu skrypt próbuje przywrócić poprzedni katalog z ETag własnego zapisu. Przy niejednoznacznym wyniku zapisu sprawdź `current.json`. Aby cofnąć ostatnie wydanie, zatrzymaj automatyczną publikację, wykonaj `python tools/maps_r2.py --rollback AKTYWNA_REWIZJA` i sprawdź katalog po wygaśnięciu cache. Przed wznowieniem popraw źródło, aby kolejny import nie przywrócił błędnej wersji.
4. Blokada `dev/maps/v1/writer.json` chroni operacje zapisu. Po przymusowym przerwaniu procesu sprawdź, czy wszystkie procesy zapisujące zakończyły pracę. Tylko wtedy ustaw `busy` na `false` warunkowo z odczytanym ETag blokady. Nie używaj starego publikatora równolegle. Zmiana katalogu używa dodatkowej kontroli ETag.

## Testy bez dostępu do R2

```sh
python -m pip install pmtiles==3.8.2
python tools/test_maps_r2.py
```

Testy używają lokalnego pliku SQLite oraz zasobnika w pamięci. Sprawdzają powtórzenie importu, niekompletne zależności, błędne metadane, uszkodzony plik, spóźnione wydanie, wyczerpanie budżetu i równoległą zmianę katalogu.
