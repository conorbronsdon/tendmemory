"""A session cue names eligible local evidence changes, never fresh facts."""
from __future__ import annotations

import io
import json
import re
from datetime import timedelta

import pytest

from conftest import REGISTER, basic_input, commit_files, git, hand_write, selected_input, write_files
from tendmemory import adapters, checking, checks, hotset, reader, session, sidecar_capture
from tendmemory.cli import main
from tendmemory.restore import marker_path
from tendmemory.store import Store
from test_remote_readers import at_terminal, freeze_value, results, rstore  # noqa: F401

REF = "ops/approvals.md"
CHANGED = {REF: REGISTER.replace("Pending", "Approved")}
PREFIX = "[source check | "


@pytest.fixture(autouse=True)
def enable(monkeypatch):
    monkeypatch.delenv("TENDMEM_SESSION_CHECK", raising=False)


def mark(store):
    return store.root / ".derived" / "session-start"


def cue(store, capsys):
    assert adapters.session_start(store) == 0
    out = capsys.readouterr().out
    assert out.startswith("# tendmem hot set")
    lines = [line for line in out.splitlines() if line.startswith(PREFIX)]
    assert len(lines) <= 1
    return lines[0] if lines else ""


def test_change_only_on_commit_inside_selection(sstore, src, capsys):
    rid = sstore.capture(selected_input()).id  # outside the hot set
    head = git(sstore.root, "rev-parse", "HEAD")
    assert "baseline saved" in cue(sstore, capsys)
    baseline = mark(sstore).read_text(encoding="ascii")
    assert re.fullmatch("[0-9a-f]{64} " + git(src, "rev-parse", "HEAD").strip() + "\n", baseline)
    assert not cue(sstore, capsys)
    write_files(src, CHANGED)
    assert not cue(sstore, capsys)  # working-tree edits are a recall's job
    commit_files(src, {REF: REGISTER.replace("Nimbrel Analytics", "Other Vendor")})
    assert not cue(sstore, capsys)
    commit_files(src, CHANGED)
    assert hotset.load(sstore).ok  # plain hot loads leave the baseline alone
    line = cue(sstore, capsys)
    assert rid in line and "recall --resolve" in line
    assert REF not in line and "Approved" not in line and "Hosting" not in line
    assert not cue(sstore, capsys)
    assert git(sstore.root, "rev-parse", "HEAD") == head
    assert git(sstore.root, "status", "--porcelain") == ""
    assert not (sstore.root / ".derived" / "checks.json").exists()
    assert not (sstore.root / ".derived" / "queue" / "source-changed.json").exists()


def test_one_scan_and_no_ineligible_ids(sstore, src, clock, monkeypatch, capsys):
    expired = sstore.capture(selected_input()).id
    clock.state["now"] += timedelta(days=100)
    assert not sstore.get(expired).record
    current = sstore.capture(selected_input(subject="vendor/current/approval")).id
    duplicate = sstore.capture(selected_input(subject="vendor/duplicate/approval")).id
    _, record, _ = sstore.load(duplicate)
    hand_write(sstore, "history", record)
    external = "vendor-external-report"
    for source in record["sources"]:
        source["authority"] = "untrusted"
    hand_write(sstore, "records", dict(record, id=external, subject="vendor/external",
                                      authority="untrusted", stance="reported"))
    assert sstore.get(external).authority == "untrusted"
    cue(sstore, capsys)
    commit_files(src, CHANGED)
    scans = []
    original = type(sstore).judge_record_files

    def judge(self, **kwargs):
        scans.append(kwargs)
        return original(self, **kwargs)

    monkeypatch.setattr(type(sstore), "judge_record_files", judge)
    monkeypatch.setattr(checking, "active_records", lambda *a: pytest.fail("unfiltered second scan"))
    line = cue(sstore, capsys)
    assert scans == [{"include_sensitive": False}]
    assert current in line
    for rid in (expired, duplicate, external):
        assert rid not in line
    assert "more" not in line


def test_neither_hot_load_nor_cue_opens_sidecars(sstore, src, monkeypatch, capsys):
    private = sstore.capture(selected_input(sensitive=True)).id
    ordinary = sstore.capture(selected_input(subject="vendor/public/approval")).id
    assert sstore.get(private).record
    monkeypatch.setattr(sidecar_capture, "hydrate", lambda *a: pytest.fail("opened a sensitive stub"))
    assert hotset.load(sstore).ok
    cue(sstore, capsys)
    commit_files(src, CHANGED)
    line = cue(sstore, capsys)
    assert ordinary in line and private not in line


def test_git_read_and_output_limits_prioritize_hot(sstore, src, monkeypatch, capsys):
    for key in ("a", "b", "c", "d", "z"):
        sstore.capture(selected_input(id="item-" + key, subject="vendor/" + key, hot=key == "z"))
    cue(sstore, capsys)
    commit_files(src, CHANGED)
    reads = []
    read = reader.SourceRoot.read_at

    def count(root, commit, ref):
        reads.append((commit, ref))
        return read(root, commit, ref)

    monkeypatch.setattr(reader.SourceRoot, "read_at", count)
    monkeypatch.setattr(adapters, "MAX_SOURCE_READS", 6)
    monkeypatch.setattr(adapters, "MAX_IDS", 2)
    line = cue(sstore, capsys)
    # Three comparisons fit, but the register is opened once per commit.
    assert len(reads) == 2 and len(set(reads)) == 2
    assert "item-z, item-a and 1 more" in line and "partial check" in line
    assert "item-b" not in line and "item-c" not in line and "item-d" not in line
    assert not cue(sstore, capsys)


def test_capture_off_does_not_write_session_state(sstore, src, capsys, monkeypatch):
    rid = sstore.capture(selected_input()).id
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    assert not cue(sstore, capsys)
    assert not mark(sstore).exists()
    monkeypatch.delenv("TENDMEM_CAPTURE")
    cue(sstore, capsys)
    before = mark(sstore).read_bytes()
    session.turn_off(sstore)
    commit_files(src, CHANGED)
    assert rid in cue(sstore, capsys)
    assert mark(sstore).read_bytes() == before


def test_eval_control_skips_comparison_and_marker(sstore, src, capsys, monkeypatch):
    rid = sstore.capture(selected_input(hot=True)).id
    monkeypatch.setenv("TENDMEM_SESSION_CHECK", "off")
    monkeypatch.setattr(reader, "resolve_commit", lambda *a: pytest.fail("ran Git check"))
    assert adapters.session_start(sstore) == 0
    out = capsys.readouterr().out
    assert rid in out and PREFIX not in out
    assert not mark(sstore).exists()


def test_unreadable_endpoint_is_reported_without_source_text(sstore, src, capsys):
    rid = sstore.capture(selected_input()).id
    cue(sstore, capsys)
    commit_files(src, {REF: b"\xff"})
    line = cue(sstore, capsys)
    assert "changed or unavailable" in line and rid in line
    assert REF not in line and "utf" not in line


def test_missing_history_establishes_new_baseline(sstore, src, capsys):
    sstore.capture(selected_input())
    cue(sstore, capsys)
    key = mark(sstore).read_bytes().split()[0]
    mark(sstore).write_bytes(key + b" " + b"0" * 40 + b"\n")
    assert "baseline reset" in cue(sstore, capsys)
    assert not cue(sstore, capsys)
    mark(sstore).write_bytes(b"0" * 64 + b" " + b"0" * 40 + b"\n")
    assert "baseline reset" in cue(sstore, capsys)


@pytest.mark.parametrize("kind", ["tracked", "malformed", "link", "directory"])
def test_bad_baselines_are_never_used_or_replaced(kind, sstore, src, tmp_path, capsys):
    sstore.capture(selected_input())
    cue(sstore, capsys)
    commit_files(src, CHANGED)
    path = mark(sstore)
    original = path.read_bytes()
    path.unlink()
    if kind == "link":
        target = tmp_path / "elsewhere"
        target.write_bytes(original)
        try:
            path.symlink_to(target)
        except OSError:
            pytest.skip("requires symlink support")
    elif kind == "directory":
        path.mkdir()
    elif kind == "tracked":
        path.write_bytes(original)
        git(sstore.root, "add", "-f", ".derived/session-start")
    else:
        original = b"private-canary\n" * 500
        path.write_bytes(original)
    line = cue(sstore, capsys)
    assert "comparison unavailable" in line and "private-canary" not in line
    if kind == "directory":
        assert path.is_dir()
    else:
        assert path.read_bytes() == original
        assert path.is_symlink() == (kind == "link")


def test_restore_during_comparison_refuses_prefix_and_checkpoint(sstore, src, monkeypatch, capsys):
    rid = sstore.capture(selected_input(hot=True)).id
    cue(sstore, capsys)
    before = mark(sstore).read_bytes()
    commit_files(src, CHANGED)
    original = checking.diff_records

    def interrupted(*args, **kwargs):
        report = original(*args, **kwargs)
        marker_path(sstore.root).write_text("{}", encoding="utf-8")
        return report

    monkeypatch.setattr(checking, "diff_records", interrupted)
    assert adapters.session_start(sstore) == 1
    result = capsys.readouterr()
    assert not result.out and "nothing loaded" in result.err and rid not in result.err
    assert mark(sstore).read_bytes() == before


def test_unconfigured_store_loads_normally(standard, capsys):
    standard.capture(basic_input(hot=True))
    assert not cue(standard, capsys)
    assert not mark(standard).exists()


def test_cli_and_claude_hook_share_baseline_without_extra_receipts(sstore, src, monkeypatch, capsys):
    rid = sstore.capture(selected_input()).id
    hot = sstore.capture(basic_input(hot=True)).id
    monkeypatch.setenv("TENDMEM_STORE", str(sstore.root))
    assert main(["adapter", "session-start"]) == 0
    assert "baseline saved" in capsys.readouterr().out
    commit_files(src, CHANGED)
    monkeypatch.setattr("sys.stdin", io.StringIO('{"session_id": "hook-session"}'))
    assert main(["adapter", "claude-code-start"]) == 0
    result = capsys.readouterr().out
    line, = [x for x in result.splitlines() if x.startswith(PREFIX)]
    assert rid in line and "capture: on" in result and hot in result
    receipt = sstore.root / ".local" / "reads" / "hook-session.jsonl"
    assert [json.loads(row)["id"] for row in receipt.read_text(encoding="utf-8").splitlines()] == [hot]
    assert "hook-session" not in mark(sstore).read_text(encoding="ascii")


def test_session_load_does_not_fetch_approved_remote_evidence(rstore, capsys):
    rstore.capture(freeze_value(hot=True))
    spy = rstore.remote.github
    reads = len(spy.reads)
    cue(rstore, capsys)
    commit_files(rstore.source_root().root, {"README.md": "changed\n"})
    assert not cue(rstore, capsys)
    assert len(spy.reads) == reads
    assert rstore.source_root().remote is rstore.remote


def test_checkpoint_failure_does_not_discard_hot_set_or_expose_details(sstore, capsys, monkeypatch):
    rid = sstore.capture(selected_input(hot=True)).id

    def denied(*args):
        raise OSError("private-canary")

    monkeypatch.setattr(adapters, "replace_file", denied)
    assert adapters.session_start(sstore) == 0
    result = capsys.readouterr()
    assert rid in result.out and "comparison unavailable" in result.out
    assert "private-canary" not in result.out + result.err and not mark(sstore).exists()


def test_capture_off_during_comparison_preserves_checkpoint(sstore, src, monkeypatch, capsys):
    rid = sstore.capture(selected_input()).id
    cue(sstore, capsys)
    before = mark(sstore).read_bytes()
    commit_files(src, CHANGED)
    original = checking.diff_records

    def switch(*args, **kwargs):
        report = original(*args, **kwargs)
        session.turn_off(sstore)
        return report

    monkeypatch.setattr(checking, "diff_records", switch)
    assert rid in cue(sstore, capsys)
    assert mark(sstore).read_bytes() == before


def test_hook_does_not_echo_another_sessions_opt_out_id(sstore, monkeypatch, capsys):
    monkeypatch.setenv("TENDMEM_STORE", str(sstore.root))
    monkeypatch.setenv("TENDMEM_SESSION", "private-session-id")
    session.turn_off(sstore)
    monkeypatch.delenv("TENDMEM_SESSION")
    monkeypatch.setattr("sys.stdin", io.StringIO('{"session_id": "new-session"}'))
    assert main(["adapter", "claude-code-start"]) == 0
    out = capsys.readouterr().out
    assert "capture: off" in out and "private-session-id" not in out
    assert not mark(sstore).exists()


def test_budget_skips_whole_compares_and_keeps_smaller_ones(sstore, src, monkeypatch, capsys):
    other = "ops/second-register.md"
    commit_files(src, {other: REGISTER})
    first = selected_input(hot=True)
    second = selected_input().sources[0]
    second.ref = other
    first.sources.append(second)
    expensive = sstore.capture(first).id
    cheap = sstore.capture(selected_input(subject="vendor/single/source")).id
    cue(sstore, capsys)
    commit_files(src, CHANGED)
    monkeypatch.setattr(adapters, "MAX_SOURCE_READS", 2)
    line = cue(sstore, capsys)
    assert "partial check" in line and expensive not in line and cheap in line


@pytest.mark.parametrize("layout", ["repositories", "plain"])
def test_a_source_root_that_is_not_one_repository_says_why(tmp_path, clock, monkeypatch, capsys, layout):
    root = tmp_path / "mirrors"
    for name in ("one", "two"):
        write_files(root / name, {REF: REGISTER})
        if layout == "repositories":
            git(root / name, "init", "-q")
    several, _ = Store.init(tmp_path / "several", source_root=str(root), clock=clock)
    source = selected_input().sources[0]
    source.ref = "one/" + REF
    rid = several.capture(selected_input(sources=[source])).id
    ran = []
    real = reader._git_bytes
    monkeypatch.setattr(reader, "_git_bytes", lambda repo, *args: ran.append(repo) or real(repo, *args))
    line = cue(several, capsys)
    if layout == "repositories":
        assert "looks like a folder of Git checkouts" in line and "recall --resolve" in line
        assert "one" not in line.split() and str(root) not in line
    else:
        assert line == PREFIX + "source Git history unavailable]"
    assert not mark(several).exists() and set(ran) <= {root.resolve()}
    # The layout the message names still reads each record's own source.
    write_files(root / "one", CHANGED)
    assert checking.check_all(several).states[rid].state == checks.CHANGED
