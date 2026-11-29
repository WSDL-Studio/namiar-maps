"""Pliki wzorcowe (tools/tests/fixtures): test buduje plik prawdziwym koderem i porównuje z zapisanym.

Uruchomienie testu z `--write` (albo zmienną MUDNAV_WRITE_FIXTURES=1) zapisuje pliki na nowo – robimy to świadomie,
po zmianie formatu, razem z podniesieniem wersji po obu stronach (FORMATS.md). Testy Kotlina w MudNavProd czytają te same
pliki, więc zmiana bez podniesienia wersji wyjdzie tam na czerwono.
"""
import os
import sys

TOOLS = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if TOOLS not in sys.path:
    sys.path.insert(0, TOOLS)
FIXTURES = os.path.join(TOOLS, 'tests', 'fixtures')
WRITE = '--write' in sys.argv or os.environ.get('MUDNAV_WRITE_FIXTURES') == '1'


def golden(name, data):
    """Porównuje `data` (bytes albo str) z plikiem wzorcowym `name`; z --write zapisuje go."""
    if isinstance(data, str):
        data = data.encode('utf-8')
    path = os.path.join(FIXTURES, name)
    if WRITE:
        os.makedirs(FIXTURES, exist_ok=True)
        open(path, 'wb').write(data)
        print('zapisano', path, len(data), 'B')
        return
    want = open(path, 'rb').read()
    assert data == want, f'{name}: wynik różni się od pliku wzorcowego ({len(data)} B vs {len(want)} B) – zmiana formatu? FORMATS.md'


def run_module(mod):
    """Uruchomienie bez pytest: python3 tools/tests/test_x.py [--write]."""
    tests = [v for k, v in sorted(vars(mod).items()) if k.startswith('test_') and callable(v)]
    for t in tests:
        t()
        print('OK', t.__name__)
    print(f'{len(tests)} testów zaliczonych')
