"""The tendmem command line, end to end."""
import subprocess
import sys

from tendmemory.cli import main


def run(*args):
    return main(list(args))


def test_cli_flow(tmp_path, capsys):
    store = str(tmp_path / "mem")
    assert run("init", store, "--profile", "minimal") == 0
    assert run("--store", store, "capture", "--claim", "Run make test-fast for quick tests.",
               "--subject", "project/tests/fast", "--source", "session:a/turn-1",
               "--quote", "use make test-fast") == 0
    out = capsys.readouterr().out
    assert "captured record project-tests-fast" in out
    assert run("--store", store, "get", "project-tests-fast") == 0
    assert "claim: Run make test-fast" in capsys.readouterr().out
    # Same subject again: refused, existing id returned.
    assert run("--store", store, "capture", "--claim", "Other.", "--subject", "project/tests/fast",
               "--source", "session:b") == 1
    assert capsys.readouterr().out.strip() == "project-tests-fast"
    assert run("--store", store, "lint") == 0
    assert run("--store", store, "doctor") == 0
    assert run("--store", store, "get", "nope-nope") == 3


def test_cli_external_source_is_untrusted(tmp_path, capsys):
    store = str(tmp_path / "mem")
    run("init", store, "--profile", "minimal")
    assert run("--store", store, "capture", "--claim", "A page says the limit is 60 per minute.",
               "--subject", "vendor/x/limit", "--external-source", "notes/pasted.md") == 0
    run("--store", store, "get", "vendor-x-limit", "--json")
    out = capsys.readouterr().out
    assert '"authority": "untrusted"' in out and '"stance": "reported"' in out


def test_cli_config_loosening_and_confirm_refusal(tmp_path, capsys):
    store = str(tmp_path / "mem")
    run("init", store)
    capsys.readouterr()
    assert run("--store", store, "config", "set", "modules.subject-registry", "on") == 0
    assert "applied" in capsys.readouterr().out
    assert run("--store", store, "config", "profile", "minimal") == 0
    out = capsys.readouterr().out
    assert "pending, needs a person" in out
    req = out.split("request ", 1)[1].split(".", 1)[0]
    assert run("--store", store, "config", "get", "profile") == 0
    assert capsys.readouterr().out.strip() == "standard"
    # Under pytest stdin is not a terminal, so even the flag is not enough.
    assert run("--store", store, "config", "confirm", req, "--confirm-as-person") == 4
    assert run("--store", store, "config", "confirm", req) == 4
    run("--store", store, "config", "get", "profile")
    assert capsys.readouterr().out.strip() == "standard"
    assert run("--store", store, "config", "set", "modules.authority", "off") == 1


def test_console_script_entry_point(tmp_path):
    proc = subprocess.run([sys.executable, "-m", "tendmemory.cli", "--version"], capture_output=True, text=True)
    assert proc.returncode == 0 and "tendmem" in proc.stdout


def test_cli_with_a_relative_store_path(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert run("init", "mem") == 0
    assert run("--store", "mem", "capture", "--claim", "Run make test-fast.", "--subject", "project/tests/fast",
               "--source", "session:a", "--invalidated-if", "event:The target is renamed") == 0
    assert run("--store", "mem", "config", "set", "modules.sensitive-sidecar", "off") == 0
    assert run("--store", "mem", "get", "project-tests-fast") == 0
    status = subprocess.run(["git", "status", "--porcelain"], cwd=tmp_path / "mem", capture_output=True,
                            text=True, check=True).stdout
    assert status == ""
