"""The workflows must run only code that is fixed by a hash (no network, no packages needed)."""
import hashlib
import re
import runpy
import tempfile
import unittest
from pathlib import Path

GITHUB = Path(__file__).resolve().parents[2] / ".github"
FILES = sorted([*GITHUB.glob("workflows/*.yml"), *GITHUB.glob("actions/*/action.yml")])


def pins(path):
    return {m[1].lower(): m[2] for m in re.finditer(r"^([A-Za-z0-9_.-]+)==([^\s\\]+)", path.read_text(encoding="utf-8"), re.M)}


class WorkflowPins(unittest.TestCase):
    def test_skip_only_verified_unchanged_files(self):
        changed = runpy.run_path(str(GITHUB / "actions/release-upload/changed.py"))["changed"]
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "region.map"
            file.write_bytes(b"map")
            remote = dict(name=file.name, state="uploaded", size=3, digest="sha256:" + hashlib.sha256(b"map").hexdigest())
            self.assertEqual(list(changed([file], [remote])), [])
            for overrides in (dict(size=4), dict(state="starter"), dict(digest=None), dict(name="other")):
                self.assertEqual(list(changed([file], [dict(remote, **overrides)])), [file])
            file.write_bytes(b"new")
            self.assertEqual(list(changed([file], [remote])), [file])
            self.assertEqual(list(changed([file], [])), [file])

    def test_actions_are_pinned_to_a_commit(self):
        for f in FILES:
            for ref in re.findall(r"^\s*(?:- )?uses:\s*(\S+)", f.read_text(encoding="utf-8"), re.M):
                if not ref.startswith("./"):
                    self.assertRegex(ref, r"@[0-9a-f]{40}$", f"{f.name}: {ref}")

    def test_packages_are_installed_from_hash_locked_files(self):
        # Pull request tests hold no secrets and only read the repository.
        tests = {"tests.yml", "test-radar-opera.yml"}
        for f in FILES:
            for line in re.findall(r"^.*\bpip3? install\b.*$", f.read_text(encoding="utf-8"), re.M):
                if f.name not in tests:
                    self.assertIn("--require-hashes", line, f.name)
                    lock = re.search(r"-r \S*?(\.github/requirements/\S+\.txt)", line)
                    self.assertTrue(lock and (GITHUB.parent / lock[1]).is_file(), f"{f.name}: {line.strip()}")

    def test_run_scripts_take_inputs_through_the_environment(self):
        for f in FILES:
            script = None
            for line in f.read_text(encoding="utf-8").splitlines():
                indent = len(line) - len(line.lstrip())
                if script is not None and line.strip() and indent <= script:
                    script = None
                start = re.match(r"\s*(?:- )?run:", line)
                if start:
                    script = indent
                if script is not None:
                    self.assertNotRegex(line, r"\$\{\{\s*(inputs|matrix|github\.event|github\.head_ref|github\.ref_name)\b", f.name)

    def test_one_line_scripts_are_valid_yaml(self):
        # ": " ends a plain YAML value, so a line with "--only-binary=:all: -r" has to be quoted.
        for f in FILES:
            for line in re.findall(r"^\s*(?:- )?run: (?![|>'\"]).*$", f.read_text(encoding="utf-8"), re.M):
                self.assertNotIn(": ", line.split("run: ", 1)[1], f.name)

    def test_locks_follow_the_requirements_files(self):
        root = GITHUB.parent
        for lock, source in (("map-tools", "tools"), ("opera", "radar/opera"), ("lightning", "radar/lightning")):
            want = pins(root / source / "requirements.txt")
            have = pins(GITHUB / "requirements" / f"{lock}.txt")
            self.assertTrue(want)
            self.assertEqual(want, {k: have.get(k) for k in want}, f"run .github/requirements/lock.sh ({lock})")


if __name__ == "__main__":
    unittest.main()
