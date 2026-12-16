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
- Ustawiony w publikatorze próg 8 GB dotyczy tylko tego zasobnika i rezerwuje 1 MB na indeks. Nie jest limitem opłat na koncie. Przy kolejnym pełnym wydaniu może zabraknąć miejsca. Przerwane zadanie może pozostawić nieużywane obiekty. Skrypt nie usuwa danych. Przed sprzątaniem porównaj wszystkie pliki z bieżącym i poprzednim indeksem, zachowaj także pierwotne Tatry używane przez Workera.
- Gdy publikacja się nie uda, sprawdź stan `current.json`, zwłaszcza jeśli błąd wystąpił podczas odczytu po zapisie. Po usunięciu przyczyny ponów import. Jeśli trzeba wycofać błędne wydanie, wyłącz flagę, sprawdź pliki poprzedniej rewizji i przywróć jej indeks warunkowo z ETag bieżącego obiektu. Nie obniżaj progu daty w publikatorze. W awaryjnej sytuacji można wrócić do Workera `5ab3f98c` z samymi Tatrami.

## Testy bez dostępu do R2

```sh
python -m pip install pmtiles==3.8.2
python tools/test_maps_r2.py
```

Testy używają lokalnego pliku SQLite oraz zasobnika w pamięci. Sprawdzają powtórzenie importu, niekompletne zależności, błędne metadane, uszkodzony plik, spóźnione wydanie, wyczerpanie budżetu i równoległą zmianę katalogu.
