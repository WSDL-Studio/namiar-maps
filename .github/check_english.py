"""Review added lines for likely Polish prose. Run with --staged or BASE HEAD."""
import argparse
import os
from pathlib import PurePosixPath
import re
import subprocess
import sys

CODE = {".kt", ".kts", ".java", ".swift", ".js", ".jsx", ".ts", ".tsx",
        ".mjs", ".cjs", ".go", ".c", ".cpp", ".h", ".rs", ".css"}
HASH = {".py", ".sh", ".bash", ".ps1", ".rb", ".toml", ".yml", ".yaml"}
# Detect common technical vocabulary even when accents have been omitted.
TERMS = set("""
pobierz pobieranie sprawdz sprawdzanie uruchom zbuduj budowanie budowa
aktualizacja aktualizuj publikacja publikuj zapisz zapisuje zapis dodaj
usun usuwanie popraw poprawka napraw zmiana zmiany zmien obsluga blad
testy wyslij wczytaj wczytuje zwraca zwroc tworzy utworz oblicz oblicza
""".split())
HINTS = set("""
nie jest gdy tylko jesli dla bez oraz albo przez przy tego ktory nasza
zawsze zamiast brak dalej juz tutaj wtedy poprzedni nowy stary dane
danych trasa trasy trase mapa mapy kafle kafli serwera plik pliku
plikow wynik wyniki serwer szlak szlaku punkty punktow godzin godziny
""".split())
ASCII = str.maketrans("ąćęłńóśźż", "acelnoszz")
ACCENT = re.compile(r"[ąćęłńóśźż]", re.I)
QUOTED = re.compile(r'''"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\x60[^\x60]*\x60''')
DECL = re.compile(
    r"\b(?:fun|class|object|interface|enum|val|var|let|const|def|function|struct|type)\s+([\w]+)"
)
NAME = re.compile(r"^\s*(?:-\s*)?name:\s*(.*)")
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)")


def suspect(text, identifier=False):
    words = re.findall(r"[^\W\d_]+", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text))
    lower = [word.lower().translate(ASCII) for word in words]
    if any(w in TERMS for w in lower) or sum(w in HINTS for w in lower) >= 2:
        return True
    # A capitalized place name in an English comment is common in map code.
    return any(ACCENT.search(w) and (identifier or not w.istitle()) for w in words)


def reason(path, line):
    file = PurePosixPath(path)
    ext = file.suffix.lower()
    workflow = path.startswith(".github/workflows/") and ext in {".yaml", ".yml"}
    if ext not in CODE | HASH and file.name != "Dockerfile":
        return None
    if workflow:
        name = NAME.match(line)
        if name and suspect(name[1]):
            return "workflow name"
    # Keep translated strings, quoted data and URLs out of comment detection.
    code = QUOTED.sub(" ", line)
    if ext in CODE:
        parts = re.split(r"//|/\*|^\s*\*(?!/)", code, maxsplit=1)
    else:
        parts = code.split("#", 1)
    if len(parts) == 2 and suspect(parts[1]):
        return "comment"
    if any(suspect(match[1], identifier=True) for match in DECL.finditer(parts[0])):
        return "declaration"
    return None


def additions(diff):
    path = None
    number = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path = number = None
        elif number is None and line.startswith("+++ b/"):
            path = line[6:].rstrip("\t")
        elif path and (match := HUNK.match(line)):
            number = int(match[1])
        elif path and number is not None and line.startswith("+"):
            yield path, number, line[1:]
            number += 1
        elif number is not None and line.startswith(" "):
            number += 1


def self_test():
    sample = "diff --git a/x.kt b/x.kt\n+++ b/x.kt\n@@ -5 +5,2 @@\n-// old\n+// new\n+val count = 0\n"
    assert list(additions(sample)) == [("x.kt", 5, "// new"), ("x.kt", 6, "val count = 0")]
    workflow = ".github/workflows/example.yml"
    assert reason("app.kt", "// Sprawd\u017a wynik") == "comment"
    assert reason("app.kt", " * Zwraca dane z serwera") == "comment"
    assert reason("app.kt", "fun pobierzMapy()") == "declaration"
    assert reason("app.kt", "val x = 1 // brak danych") == "comment"
    assert reason("tools/a.py", "# Aktualizacja map") == "comment"
    assert reason(workflow, '  - name: "Budowa map"') == "workflow name"
    assert not reason("app.kt", 'val label = "Pobierz mapy"')
    assert not reason("app.kt", '// Show the route to \u015anie\u017cka')
    assert not reason("app.kt", 'val url = "https://example.test/mapy"')
    assert not reason("values/strings.xml", '<string name="a">Pobierz mapy</string>')
    assert not reason("docs/guide.md", "# Aktualizacja map")
    assert not reason(workflow, "name: Publish vector tiles")
    print("Language checker tests passed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--staged", action="store_true")
    parser.add_argument("refs", nargs="*")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if (args.staged and args.refs) or (not args.staged and len(args.refs) != 2):
        parser.error("Pass --staged or two revisions.")
    revisions = ["--cached"] if args.staged else [
        subprocess.check_output(["git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
                                text=True).strip() for ref in args.refs
    ]
    diff = subprocess.check_output([
        "git", "-c", "core.quotePath=false", "diff", "--no-ext-diff", "--no-textconv",
        "--no-color", "--unified=0", "--find-renames", *revisions, "--",
    ]).decode("utf-8", errors="replace")
    errors = 0
    if suspect(os.getenv("PR_TITLE", "")):
        print("Review the pull request title. Use English.")
        errors += 1
    for path, number, line in additions(diff):
        problem = reason(path, line)
        if problem:
            if errors < 50:
                print(f"Review {path!r} line {number}: possible Polish {problem}. Use English.")
            errors += 1
    print(f"Potential language issues: {errors}. Review identifiers and prose manually as well.")
    return int(errors > 0)


if __name__ == "__main__":
    sys.exit(main())
