"""The tendmem command line, end to end."""
import subprocess
import sys
from datetime import datetime, timezone

import pytest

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


@pytest.mark.parametrize("profile, given, flags", [
    ("standard", [], ["--invalidated-if", "event:The make target is renamed."]),
    ("standard", ["--type", "episodic", "--invalidated-if", "event:The trial ends."], ["--event-stage", "done"]),
    ("standard", ["--mode", "pointer", "--invalidated-if", "event:The file moves."],
     ["--pointer", "https://example.com/limits", "--pointer-select", '{"kind": "heading", "heading": "Limits"}']),
    ("strict", ["--invalidated-if", "event:The limit changes."], ["--reader", "team"]),
])
def test_a_refused_capture_names_the_flag_to_pass(tmp_path, capsys, profile, given, flags):
    store = str(tmp_path / "mem")
    extra = ["--principal", "alice"] if profile == "strict" else []
    assert run("init", store, "--profile", profile, *extra) == 0
    command = ["--store", store, "capture", "--claim", "The limit is written down.", "--subject", "vendor/x/limit",
               "--source", "session:a", *given]
    capsys.readouterr()
    assert run(*command) == 1
    err = capsys.readouterr().err
    assert ("is missing" in err or "needs" in err) and all(f in err for f in flags if f.startswith("--")), err
    if not given:
        assert ' '.join([flags[0], '"%s"' % flags[1]]) in err
    # Following the message works.
    assert run(*command, *flags) == 0, capsys.readouterr().err


def test_a_cited_span_is_offered_source_changed(tmp_path, capsys):
    """Only a source with a selector is compared, so only it gets that condition as the example."""
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "limits.md").write_text("Limit: 60\n", encoding="utf-8")
    store = str(tmp_path / "mem")
    assert run("init", store, "--source-root", str(tmp_path / "src")) == 0
    command = ["--store", store, "capture", "--claim", "The limit is 60.", "--subject", "vendor/x/limit",
               "--source", "limits.md"]
    capsys.readouterr()
    assert run(*command) == 1
    assert "source_changed" not in capsys.readouterr().err
    command += ["--select", '{"kind": "lines", "from": 1, "to": 1}']
    assert run(*command) == 1
    assert '--invalidated-if "source_changed:The cited span changes."' in capsys.readouterr().err
    assert run(*command, "--invalidated-if", "source_changed:The cited span changes.") == 0
    assert "warning" not in capsys.readouterr().err


def test_a_format_left_in_the_environment_names_both_variables(tmp_path, capsys, monkeypatch):
    store = str(tmp_path / "mem")
    assert run("init", store, "--profile", "minimal") == 0
    command = ["--store", store, "capture", "--claim", "Run the tests.", "--subject", "project/tests",
               "--source", "session:a"]
    monkeypatch.delenv("TENDMEM_TRANSCRIPT", raising=False)
    monkeypatch.setenv("TENDMEM_TRANSCRIPT_FORMAT", "claude-code")
    capsys.readouterr()
    assert run(*command) == 1
    err = capsys.readouterr().err
    assert "TENDMEM_TRANSCRIPT_FORMAT is set without TENDMEM_TRANSCRIPT." in err and "unset both" in err
    # Codex finds its own transcript, so its refusals differ. Each names the variable too.
    monkeypatch.setenv("TENDMEM_TRANSCRIPT_FORMAT", "codex")
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    for thread in (None, "00000000-0000-0000-0000-000000000000"):
        monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
        if thread:
            monkeypatch.setenv("CODEX_THREAD_ID", thread)
        assert run(*command) == 1
        assert "unset TENDMEM_TRANSCRIPT_FORMAT" in capsys.readouterr().err
    # The flag still names the flag it needs.
    monkeypatch.delenv("TENDMEM_TRANSCRIPT_FORMAT")
    assert run(*command, "--transcript-format", "claude-code") == 1
    assert "--transcript-format claude-code needs --transcript FILE" in capsys.readouterr().err
    assert run(*command) == 0
    assert run(*command, "--pointer", "https://example.com/limits") == 1
    assert "--pointer needs --mode pointer" in capsys.readouterr().err


def test_a_missing_store_says_how_to_make_choose_or_try_one(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TENDMEM_STORE", raising=False)
    assert run("recall", "deploy") == 1
    err = capsys.readouterr().err
    assert "refused: no tendmemory store at" in err and "(no config.yaml)" in err
    assert all(s in err for s in ("tendmem init", "tendmem --store PATH", "tendmem ui --demo"))


@pytest.mark.parametrize("typed, said", [("recal", "Did you mean 'recall'?"), ("xyzzy", "Run tendmem --help")])
def test_a_mistyped_command_names_the_closest_one(capsys, typed, said):
    with pytest.raises(SystemExit) as stop:
        run(typed, "deploy")
    err = capsys.readouterr().err
    assert stop.value.code == 2 and "unknown command '%s'. %s" % (typed, said) in err and "choose from" not in err


@pytest.mark.parametrize("command", ["why", "history"])
@pytest.mark.parametrize("given", ["project-tests-slow", "Which tests?"])
def test_an_unknown_id_says_where_ids_are_shown(tmp_path, capsys, command, given):
    store = str(tmp_path / "mem")
    assert run("init", store, "--profile", "minimal") == 0
    assert run("--store", store, "capture", "--claim", "Run make test-fast.", "--subject", "project/tests/fast",
               "--source", "session:a") == 0
    capsys.readouterr()
    assert run("--store", store, command, given) == 1
    out, err = capsys.readouterr()
    assert not out and "refused: " in err and "tendmem recall WORDS shows each current one in brackets" in err
    assert "--believed-at DATE" in err and ("--valid-at DATE" in err) == (command == "history")
    assert "project-tests-fast" not in err      # never guesses or names a record
    # Following the hint works.
    assert run("--store", store, "recall", "make") == 0
    assert "project-tests-fast" in capsys.readouterr().out
    assert run("--store", store, command, "project-tests-fast") == 0
    if command == "history":
        today = datetime.now(timezone.utc).date().isoformat()
        capsys.readouterr()
        assert run("--store", store, "history", "--believed-at", today) == 0
        assert "[history project-tests-fast" in capsys.readouterr().out
        # With a date, a mistyped ID is refused too, never answered with "no records".
        for when in ("--valid-at", "--believed-at"):
            assert run("--store", store, "history", given, when, today) == 1
            assert "in brackets" in capsys.readouterr().err
            assert run("--store", store, "history", "project-tests-fast", when, today) == 0


def test_doctor_mentions_contradiction_checks_in_a_large_store(tmp_path, capsys, monkeypatch):
    from tendmemory import store as store_module

    store = str(tmp_path / "mem")
    assert run("init", store) == 0
    assert run("--store", store, "capture", "--claim", "Run make test-fast.", "--subject", "project/tests/fast",
               "--source", "session:a", "--invalidated-if", "event:The target is renamed") == 0
    capsys.readouterr()
    assert store_module.MANY_RECORDS == 100
    assert run("--store", store, "doctor") == 0
    assert "contradiction" not in capsys.readouterr().out
    monkeypatch.setattr(store_module, "MANY_RECORDS", 1)
    assert run("--store", store, "doctor") == 0
    out = capsys.readouterr().out
    assert "contradiction checks are off, with 1 records held" in out
    on, plan = out.split("on with tendmem ")[1].splitlines()[0].split(", then give your agent the plan from tendmem ")
    # As printed, from the directory it names.
    assert "from the store directory" in out
    other = str(tmp_path / "other")
    assert run("init", other) == 0
    before = (tmp_path / "other" / "config.yaml").read_bytes()
    monkeypatch.setenv("TENDMEM_STORE", other)
    monkeypatch.chdir(store)
    assert run(*on.split()) == 0 and run(*plan.split()) == 0
    assert (tmp_path / "other" / "config.yaml").read_bytes() == before
    capsys.readouterr()
    assert run("--store", store, "doctor") == 0
    assert "contradiction checks are off" not in capsys.readouterr().out
