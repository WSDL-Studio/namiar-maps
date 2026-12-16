# Pilot radaru IMGW i EUMETNET OPERA

Celem jest sprawdzenie, przez jaką część 48 godzin w każdym z 11 punktów można pokazać obraz radarowy o wieku do 600 s. Badamy osobno dostępność echa i pomiaru natężenia opadów. Pilot działa na jednym hoście, tylko do odczytu. Nie publikuje plików do R2, nie wywołuje GitHub Releases, nie zmienia API v1 i nie potrzebuje sekretów.

## Uruchomienie

Z katalogu `radar/pilot`, w środowisku Python 3.12. Użyj osobnego katalogu wyników poza repozytorium i jednego procesu dla danego pomiaru.

```sh
python -m pip install --only-binary=:all: -r requirements.txt
python -m unittest -v test_pilot
python pilot.py collect /path/to/experiment
python pilot.py report /path/to/experiment
```

Raport można uruchomić w drugim terminalu podczas pomiaru. Domyślna próba obejmuje 2 880 minut zegarowych. Do testu użyj `--minutes 5` przy pierwszym uruchomieniu w nowym katalogu. Zatrzymanie przez Ctrl+C lub pusty plik `STOP` w katalogu pomiaru. Aby wznowić, usuń znacznik STOP i ponownie uruchom collect z tym samym katalogiem po zakończeniu poprzedniego procesu. Koniec próby wynika z pierwotnego run.json. Uśpienie komputera i przerwy w sieci mogą zmniejszyć liczbę próbek lub dostępność. Po restarcie hosta proces wymaga wznowienia.

Na hoście potrzebne jest stałe połączenie. Pilot pobiera całe nowe kompozyty ODIM, ale zachowuje tylko metadane i wybrane piksele. Przy typowych rozmiarach plików zaplanuj kilka GB pobierania na 48 godzin. Rzeczywista ilość zależy m.in. od pogody. Nie uruchamiaj go na każdym telefonie ani w cyklicznym zadaniu CI. Testy w GitHub Actions używają wyłącznie małych syntetycznych plików.

## Co i jak mierzymy

| Dane | Kontrola | Wybór |
|---|---|---|
| OPERA CIRRUS DBZH | Lista S3 co minutę, H5 po zmianie czasu lub ETag | Echo w dBZ. Nie wyprowadzać z niego wyładowań ani wartości mm/h. |
| OPERA NIMBUS RATE | Ta sama lista | Natężenie w mm/h. Tylko przy aktualnym pomiarze i pokryciu. |
| IMGW SRI | Indeks co 5 minut, H5 przy nowym skanie | Pierwszeństwo dla aktualnego natężenia w ramach dostępnego pokrycia. |
| Namiar DEV v1 | status.json co 5 minut | Punkt odniesienia. Błąd 503 może nieść prawidłową informację o starym pomiarze. |

Każda linia w `samples.jsonl` zawiera numer minuty, czas odczytu UTC, ostatnie zweryfikowane klatki, słownik błędów, ostatni odczyt stanu DEV oraz wybór źródeł dla poszczególnych punktów. Licz wiek od observedAt, nie od receivedAt ani readAt. Wartość undetect oznacza pokrycie bez wykrytego echa. Brak punktu oznacza brak pomiaru. Pierwszy odczyt może być już stary. Zachowanie ostatniego skanu po awarii nie przedłuża jego ważności.

Zegar lokalny powinien być zsynchronizowany. Odrzucamy przyszłe obserwacje i weryfikujemy czas wewnątrz HDF5. Nie cofamy skanu przy regresji źródła. IMGW nie udostępnia ETag w używanej liście, więc pilot nie wykrywa korekt o niezmienionej nazwie polskiego pliku. Zmiana projekcji, rozdzielczości lub schematu wymaga ponownego sprawdzenia dekodera. Przy przekroczeniu rozmiaru pojedynczej odpowiedzi 16 MiB albo niepełnej liście S3 pilot zgłasza błąd. Odczyty wykonuje kolejno, więc wolne połączenie może opóźniać kolejną kontrolę. Puste wyniki nie są dowodem braku deszczu.

## Kryteria decyzji

- Policz osobno dla każdego punktu udział minut z dostępnym echem w dBZ oraz udział minut z dostępnym natężeniem w mm/h. Mianownikiem są minuty od początku próby, łącznie z lukami. Po 48 h cel 95% oznacza co najmniej 2 736 minut dla danego punktu. Oddzielnie podaj kompletność pomiaru, aby luki hosta nie zostały przypisane dostawcy.
- Wynik dotyczy dostępności danych na hoście. Potrzebny będzie osobny pomiar całego toru przez R2, API, cache i telefon. 11 punktów nie wystarcza do potwierdzenia ciągłego pokrycia trzech krajów.
- Jeśli CIRRUS spełni cel, przygotuj osobny produkt echa w DEV z własną legendą i osią czasu. Dotychczasowy klient v1 oczekuje log-rate-v1. Nigdy nie podstawiaj DBZH pod RATE. NIMBUS z opóźnieniem ponad 10 minut może być przydatny jako historia z czasem pomiaru. Nie podwyższaj progu świeżości w celu poprawienia wyniku.
- Przed dystrybucją sprawdź oznaczenia źródeł, testy na granicach, kontrolę jednostek i zasięgu, poprzedni manifest na wypadek awarii oraz koszt przechowywania. Nie ma automatycznego uruchomienia produkcji po zakończeniu pilota.

## Źródła

- [Kompozyty EUMETNET OPERA](https://eumetnet.github.io/openradardata-documentation/1-ORD-API-overview/) i [sposób pobierania](https://eumetnet.github.io/openradardata-documentation/2-ORD-API-discovering-and-accessing-data/). Przetwarzanie w pilocie obejmuje wybór punktów i przeliczenie wartości pikseli. Obowiązuje [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) dla kompozytów.
- [IMGW SRI](https://danepubliczne.imgw.pl/api/data/product/id/COMPO_SRI.comp.sri) i [warunki](https://danepubliczne.imgw.pl/pl/apiinfo). Źródłem pochodzenia danych jest Instytut Meteorologii i Gospodarki Wodnej – Państwowy Instytut Badawczy. Dane Instytutu Meteorologii i Gospodarki Wodnej – Państwowego Instytutu Badawczego zostały przetworzone.
- [Namiar DEV](https://namiar-dev.ws-digitallab-studio.workers.dev/v1/weather/pl/radar/status.json) i [bieżący workflow v1](../../.github/workflows/weather-radar.yml).
