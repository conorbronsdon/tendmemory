"""The optional support output can only contain a small, fixed vocabulary."""
import json
import os
from pathlib import Path
import sys

import pytest
import yaml

from conftest import basic_input, git
from tendmemory import __version__, cli, support
from tendmemory.store import GITIGNORE_ENTRIES, LAYOUT

CANARY = "privatepilotcanary"


def run(capsys, *args, status=1):
    assert cli.main([*args, "doctor", "--support"]) == status
    output = capsys.readouterr()
    assert output.err == ""
    assert CANARY not in output.out
    report = json.loads(output.out)
    assert set(report) == {"schema_version", "installation", "checks", "result", "next_steps"}
    assert report["schema_version"] == 1
    assert set(report["installation"]) == {"os", "python", "tendmemory", "git_on_path", "explorer_assets_present"}
    assert set(report["checks"]) == {"configuration", "missing_directories", "git_directory",
                                     "missing_ignore_entries", "module_dependency_errors"}
    assert report["result"] == ("attention" if status else "basic_checks_passed")
    assert report["next_steps"]
    return report


def test_support_does_not_open_store_or_run_normal_doctor(standard, monkeypatch, capsys):
    standard.capture(basic_input(id=CANARY, claim=CANARY, subject="private/" + CANARY))
    git(standard.root, "remote", "add", CANARY, "https://example.invalid/" + CANARY)
    before = git(standard.root, "rev-parse", "HEAD")
    ledger = standard.root / "remotes.jsonl"
    previous = ledger.read_bytes() if ledger.exists() else None
    monkeypatch.setenv("TENDMEM_STORE", str(standard.root))
    for key in ("TENDMEM_RUNTIME", "TENDMEM_KEY_DIR", "GIT_AUTHOR_NAME", "GH_TOKEN", "TENDMEM_SESSION"):
        monkeypatch.setenv(key, CANARY)

    def forbidden(*args, **kwargs):
        pytest.fail("support must not open stores, call Git or read records or remote sources")

    with monkeypatch.context() as patch:
        patch.setattr(cli, "_store", forbidden)
        patch.setattr(cli.remote, "live", forbidden)
        patch.setattr(cli.Store, "__init__", forbidden)
        patch.setattr("subprocess.run", forbidden)
        patch.setattr("tendmemory.sidecar.key_store", forbidden)
        report = run(capsys, "--runtime", CANARY, status=0)
    assert report["checks"] == {"configuration": "valid_shape", "missing_directories": 0,
                                 "git_directory": True, "missing_ignore_entries": 0, "module_dependency_errors": 0}
    assert before == git(standard.root, "rev-parse", "HEAD")
    assert (ledger.read_bytes() if ledger.exists() else None) == previous
    assert not git(standard.root, "status", "--porcelain")


def test_missing_store_keeps_install_details(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TENDMEM_STORE", str(tmp_path / CANARY))
    report = run(capsys)
    install = report["installation"]
    assert install["os"] in ("linux", "windows", "macos", "other")
    assert install["python"] == ".".join(map(str, sys.version_info[:3]))
    assert install["tendmemory"] == __version__
    assert install["explorer_assets_present"] == 3 and install["git_on_path"] is True
    assert report["checks"]["configuration"] == "not_found"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("raw", [
    b"privatepilotcanary: [", b"privatepilotcanary: \xff",
    b"profile: privatepilotcanary\n", b"[" * 6000, b"privatepilotcanary" * 10000,
])
def test_malformed_config_has_no_diagnostics(tmp_path, capsys, raw):
    root = tmp_path / CANARY
    root.mkdir()
    (root / "config.yaml").write_bytes(raw)
    report = run(capsys, "--store", str(root))
    assert report["checks"]["configuration"] in ("invalid", "unavailable")
    assert report["checks"]["missing_directories"] == len(LAYOUT)
    assert report["checks"]["git_directory"] is False


def test_well_shaped_config_and_ignore_rules_only_give_counts(standard, capsys):
    root = standard.root
    config = dict(standard.config, principal=CANARY, source_root="https://example.invalid/" + CANARY)
    (root / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    (root / ".gitignore").write_text(CANARY, encoding="utf-8")
    report = run(capsys, "--store", str(root))
    assert report["checks"]["configuration"] == "valid_shape"
    assert report["checks"]["missing_ignore_entries"] == len(GITIGNORE_ENTRIES)


def test_linked_config_is_never_opened(tmp_path, monkeypatch, capsys):
    target = tmp_path / CANARY
    target.write_text(CANARY)
    try:
        (tmp_path / "config.yaml").symlink_to(target)
    except OSError:
        pytest.skip("symlinks unavailable")
    monkeypatch.setattr(Path, "open", lambda *a, **k: pytest.fail("unexpected read"))
    assert run(capsys, "--store", str(tmp_path))["checks"]["configuration"] == "unavailable"


def test_unknown_metadata_is_withheld(standard, monkeypatch, capsys):
    monkeypatch.setattr(support, "__version__", "1.2.3+" + CANARY)
    monkeypatch.setattr(support.shutil, "which", lambda name: None)
    report = run(capsys, "--store", str(standard.root))
    assert report["installation"]["tendmemory"] == "unknown"
    assert report["installation"]["git_on_path"] is False


def test_plain_doctor_remains_text(standard, capsys):
    assert cli.main(["--store", str(standard.root), "doctor"]) == 0
    out = capsys.readouterr().out
    assert "doctor: 0 errors" in out and "schema_version" not in out


def test_parser_diagnostics_cannot_escape(standard, monkeypatch, capsys):
    import warnings

    def broken(*args):
        warnings.warn(CANARY, RuntimeWarning)
        raise RuntimeError(CANARY)

    monkeypatch.setattr(support.yaml, "safe_load", broken)
    assert run(capsys, "--store", str(standard.root))["checks"]["configuration"] == "invalid"


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires named pipes")
def test_pipe_config_is_never_opened(tmp_path, monkeypatch, capsys):
    os.mkfifo(tmp_path / "config.yaml")
    monkeypatch.setattr(Path, "open", lambda *a, **k: pytest.fail("unexpected read"))
    assert run(capsys, "--store", str(tmp_path))["checks"]["configuration"] == "unavailable"
