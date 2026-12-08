"""Tests for npm/check_version.py. Run with: python npm/test_check_version.py"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_version  # noqa: E402


def make_root(tmp: Path, *, pyproject="0.1.0.dev0", init='__version__ = "0.1.0.dev0"\n',
              pin="0.1.0.dev0", npm="0.1.0-dev.0") -> Path:
    (tmp / "src" / "tendmemory").mkdir(parents=True)
    (tmp / "npm").mkdir()
    (tmp / "pyproject.toml").write_text(
        f'[project]\nname = "tendmemory"\nversion = "{pyproject}"\n', encoding="utf-8"
    )
    (tmp / "src" / "tendmemory" / "__init__.py").write_text(init, encoding="utf-8")
    (tmp / "npm" / "package.json").write_text(
        json.dumps({"version": npm, "tendmemory": {"pythonVersion": pin}}), encoding="utf-8"
    )
    return tmp


class CheckVersion(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_matching_versions_pass(self):
        self.assertEqual(check_version.check(make_root(self.tmp)), [])

    def test_the_real_repository_passes(self):
        self.assertEqual(check_version.check(check_version.ROOT), [])

    def test_concatenated_version_is_caught(self):
        root = make_root(self.tmp, init='__version__ = "0.1.0.dev0" + "x"\n')
        errors = check_version.check(root)
        self.assertTrue(any("0.1.0.dev0x" in e for e in errors), errors)

    def test_version_reassigned_later_is_caught(self):
        root = make_root(self.tmp, init='__version__ = "0.1.0.dev0"\n__version__ = "9.9.9"\n')
        errors = check_version.check(root)
        self.assertTrue(any("9.9.9" in e for e in errors), errors)

    def test_computed_version_is_caught(self):
        root = make_root(self.tmp, init='__version__ = ".".join(["0", "2", "0"])\n')
        errors = check_version.check(root)
        self.assertTrue(any("0.2.0" in e for e in errors), errors)

    def test_pin_mismatch_is_caught(self):
        errors = check_version.check(make_root(self.tmp, pin="0.1.0.dev1"))
        self.assertTrue(any("pythonVersion" in e for e in errors), errors)

    def test_npm_version_mismatch_is_caught(self):
        errors = check_version.check(make_root(self.tmp, npm="0.1.0"))
        self.assertTrue(any("expected '0.1.0-dev.0'" in e for e in errors), errors)

    def test_semver_mapping(self):
        cases = {
            "0.1.0": "0.1.0",
            "0.1.0rc2": "0.1.0-rc.2",
            "0.1.0.dev0": "0.1.0-dev.0",
            "0.1.0b1.dev3": "0.1.0-beta.1.dev.3",
            "1.2.3a4": "1.2.3-alpha.4",
        }
        for pep, semver in cases.items():
            self.assertEqual(check_version.to_semver(pep), semver)
        for bad in ("1.0", "1.0.0.post1", "1.0.0+local", "v1.0.0"):
            with self.assertRaises(ValueError):
                check_version.to_semver(bad)


if __name__ == "__main__":
    unittest.main(verbosity=2)
