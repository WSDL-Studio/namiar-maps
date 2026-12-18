# Ważność komunikatów lawinowych w conditions.json

Wersja 1 zachowuje pole `avalanche` dla aplikacji, która sprawdza jedynie koniec ważności. Po zmianie publikator umieszcza w nim komunikaty obowiązujące w chwili `generatedAt`. Dodatkowe pole `upcomingAvalanche` zawiera najbliższą znaną zapowiedź dla danego obszaru. Oba pola mają ten sam format wpisu. Brak danych nie oznacza braku zagrożenia. Nie przedłużamy ważności po awarii źródła.

## Aplikacja

1. Czytaj obie tablice. Przy braku `upcomingAvalanche` użyj pustej listy. Porównuj daty ze strefami jako chwile UTC.
2. Dla mapy użyj bieżącego czasu, dla odprawy czasu przejścia przez dany obszar. Wybieraj wpisy z `validFrom <= czas < validUntil`. Gdy brakuje początku, użyj `publishedAt`. Odrzuć nieprawidłowe przedziały. W razie nakładania okresów wybierz najnowszą publikację dla wydawcy i każdego mikroregionu. Przelicz widok po przekroczeniu granicy czasu również offline.
3. Dla wspólnego komunikatu TOPR zachowujemy `region=PL-12`. Pole `regions` może zawierać obie części Tatr, `PL-12-01` i `PL-12-02`. Pobierz ponownie granice, gdy w pamięci telefonu brakuje identyfikatorów. Sam prostokąt nie wyznacza strefy.
4. Starszy klient zobaczy nowy komunikat dopiero po kolejnej publikacji i odświeżeniu. Nie ukrywaj braku aktualnych danych. Podaj czas wydania i odsyłacz do źródła.

## Publikacja i kontrola

- `--keep` wczytuje obie listy poprzedniego wydania. Filtr ważności działa również dla świeżej odpowiedzi źródła. RSSN, RPLS i RPPN mogą wrócić, gdy GOPR opublikuje ważny komunikat.
- Jeśli najnowszy plik HZS wyprzedza chwilę odczytu, sprawdzamy [archiwum EAWS](https://static.avalanche.report/eaws_bulletins/) dla dnia w strefie Europe/Bratislava. Zachowujemy tylko ważne wpisy. Wartość `sources` opisuje wynik pobrania, sama nie potwierdza pokrycia.
- Weryfikuj świeżość `generatedAt` osobno od ważności każdego wpisu oraz pokrycia geometrycznego. Sprawdzaj `bbox` i obecność każdego identyfikatora w `avalanche-regions.json`. Alarm przy braku aktualizacji przez 30 minut wymaga częstszego wyzwalania niż cron godzinowy.
- Zalecany niezależny zegar w sezonie od listopada do maja uruchamia istniejący `workflow_dispatch` dla `conditions.yml` na `main` co 15 minut. Przed uruchomieniem sprawdza wiek pliku i trwający przebieg. Po publikacji kontroluje rzeczywisty wynik. 30 minut to cel obejmujący także kolejkę, pobranie danych i publikację. Sam cron nie zapewnia dotrzymania tego czasu. Nie ustawiaj równolegle drugiego zegara, jeśli istnieje już zewnętrzny wyzwalacz.
- Test lokalny to `python3 tools/tests/test_conditions.py` z oryginalnymi plikami wzorcowymi LF. Po publikacji zweryfikuj [plik warunków](https://github.com/WSDL-Studio/namiar-maps/releases/download/conditions/conditions.json) oraz [granice](https://github.com/WSDL-Studio/namiar-maps/releases/download/conditions/avalanche-regions.json).
