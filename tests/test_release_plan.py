"""ci/release_plan.py decides what the release workflow publishes."""
import importlib.util
import sys
from pathlib import Path

import pytest

if sys.version_info < (3, 11):
    pytest.skip("release_plan.py needs tomllib", allow_module_level=True)

SCRIPT = Path(__file__).resolve().parents[1] / "ci" / "release_plan.py"
spec = importlib.util.spec_from_file_location("release_plan", SCRIPT)
release_plan = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release_plan)

LOG = "# Changelog\n\n## 0.2.0b1 (2027-02-01)\n\nNew.\n\n### Fixed\n\n- A bug.\n\n## 0.1.0 (2027-01-01)\n\nOld.\n"


def project(tmp_path, version, log=LOG):
    (tmp_path / "pyproject.toml").write_text(f'[project]\nversion = "{version}"\n', encoding="utf-8")
    (tmp_path / "CHANGELOG.md").write_text(log, encoding="utf-8")
    return release_plan.plan(tmp_path)


def test_a_dated_version_is_released_with_only_its_own_notes(tmp_path):
    assert project(tmp_path, "0.2.0b1") == (
        "0.2.0b1",
        "New.\n\n### Fixed\n\n- A bug.\n\n[All changes since 0.1.0]"
        "(https://github.com/conorbronsdon/tendmemory/compare/v0.1.0...v0.2.0b1)")


def test_the_compare_link_skips_a_version_that_was_not_released(tmp_path):
    log = LOG.replace("## 0.2.0b1 (2027-02-01)", "## 0.3.0 (2027-03-01)\n\nNewer.\n\n## 0.2.0b1")
    assert project(tmp_path, "0.3.0", log) == (
        "0.3.0",
        "Newer.\n\n[All changes since 0.1.0]"
        "(https://github.com/conorbronsdon/tendmemory/compare/v0.1.0...v0.3.0)")


def test_the_oldest_version_has_no_compare_link(tmp_path):
    assert project(tmp_path, "0.1.0") == ("0.1.0", "Old.")


@pytest.mark.parametrize("version, log, reason", [
    ("0.2.0.dev0", LOG, "not a release version"),
    ("0.3.0", LOG, "no entry for 0.3.0"),
    ("0.2.0", LOG, "no entry for 0.2.0"),
    ("0.3.0", "## 0.3.0\n\nSoon.\n" + LOG, "no date for 0.3.0"),
    ("0.3.0", LOG.replace("## 0.2.0b1", "## 0.3.0 (2027-03-01)\n\n## 0.2.0b1"), "says nothing about 0.3.0"),
])
def test_anything_else_is_not_released(tmp_path, version, log, reason):
    released, detail = project(tmp_path, version, log)
    assert released == ""
    assert reason in detail
