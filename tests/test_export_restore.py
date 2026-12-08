"""export and restore (MODULES section 11, DESIGN test 20)."""
import copy
import importlib.util
import json
import os
import subprocess
from datetime import datetime, timezone

import pytest

from conftest import REPO, basic_input, make_store
from tendmemory import restore as restore_mod
from tendmemory.export import (
    assemble, bundle_from_files, claim_digest, payload_digest, serialize, text_digest,
)
from tendmemory.recordfile import read_text, split_record_file
from tendmemory.restore import RestoreRefused, read_bundle
from tendmemory.store import Store, StoreError

# The fixtures' probe day: before every fixture's next_review date.
FIXTURE_NOW = datetime(2026, 11, 19, 10, 0, 0, tzinfo=timezone.utc)
FIXTURE_AT = "2026-11-19T10:00:00Z"
SCOPE = ("project", "infra")


def _load_tool():
    spec = importlib.util.spec_from_file_location("fixture_bundle", REPO / "eval" / "tools" / "fixture_bundle.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


fixture_tool = _load_tool()


@pytest.fixture(autouse=True)
def person_at_terminal(monkeypatch):
    """Restore is tier 3: these tests act as a person who types the phrase."""
    from tendmemory import person

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.rsplit("Type ", 1)[1].split(" ", 1)[0])
    monkeypatch.setattr(person, "show", lambda text: None)


def fixture_clock():
    return FIXTURE_NOW


def project_store(path, **kw):
    store, _ = Store.init(path, profile="standard", scope_level="project", scope_name="infra",
                          clock=kw.pop("clock", fixture_clock), runtime="test-runtime", **kw)
    return store


def store_records(store) -> dict:
    out = {}
    for d in ("records", "review", "history"):
        for p in sorted((store.root / d).glob("*.md")):
            record, body = split_record_file(read_text(p))
            out["%s/%s" % (d, p.name)] = (record, body)
    return out


def tree(store) -> dict:
    """Every file outside .git with its digest."""
    out = {}
    for p in sorted(store.root.rglob("*")):
        rel = p.relative_to(store.root).as_posix()
        if rel == ".git" or rel.startswith(".git/") or not p.is_file():
            continue
        out[rel] = text_digest(p.read_bytes().decode("utf-8", "replace"))
    return out


def git(store, *args):
    return subprocess.run(["git", *args], cwd=store.root, capture_output=True, text=True,
                          encoding="utf-8", check=True, stdin=subprocess.DEVNULL).stdout


def snapshot(store):
    return tree(store), git(store, "status", "--porcelain", "--untracked-files=all"), git(store, "rev-parse", "HEAD")


def reseal(bundle):
    """Recompute the manifest digests and the payload digest after an edit,
    so a test exercises the check it names and not the digest check."""
    b = copy.deepcopy(bundle)
    b["manifest"]["files"] = {p: text_digest(t) for p, t in b["files"].items()}
    b["manifest"]["records"] = len(b["files"])
    b["payload_sha256"] = payload_digest(b)
    return b


def with_files(bundle, files):
    """A consistent bundle (evidence recomputed) over replaced files."""
    m = {k: v for k, v in bundle["manifest"].items()
         if k not in ("records", "sensitive_stubs", "with_sensitive", "files", "receipts", "config_sha256")}
    return assemble(files, m, bundle["config"], bundle["receipts"])


def raw_bundle(bundle, files):
    """A bundle over replaced files, sealed by hand so that export's own
    refusals do not run: what a hand-made or edited bundle looks like."""
    from tendmemory.export import evidence_for, payload_digest, text_digest

    b = copy.deepcopy(bundle)
    b["files"] = dict(sorted(files.items()))
    b["evidence"] = {}
    for text in files.values():
        record, _ = split_record_file(text)
        entry = evidence_for(record)
        if entry is not None:
            b["evidence"][record["id"]] = entry
    b["manifest"]["files"] = {p: text_digest(t) for p, t in b["files"].items()}
    b["manifest"]["records"] = len(files)
    b["payload_sha256"] = payload_digest(b)
    return b


def fixture_bundle():
    return fixture_tool.fixture_bundle("vendor-approval/value", scope=SCOPE)


# ------------------------------------------------------------------ test 20

def test_round_trip_identical_records_confirmation_included(tmp_path):
    a = project_store(tmp_path / "a")
    first = a.restore(fixture_tool.fixture_bundle(REPO / "examples", scope=SCOPE), confirm_as_person=True)
    # A restore holds bundled confirmations in its receipt; a person moves
    # each one into its record here.
    for rid in first.inert_confirmations:
        a.confirm_restored(rid, confirm_as_person=True)
    a.capture(basic_input())
    exported = a.export()
    later = datetime(2026, 11, 20, 8, 30, 0, tzinfo=timezone.utc)
    b = project_store(tmp_path / "b", clock=lambda: later)
    result = b.restore(exported, confirm_as_person=True)
    held = {r["id"] for r, _ in store_records(a).values() if "confirmation" in r}
    assert set(result.inert_confirmations) == held
    assert not any("confirmation" in r for r, _ in store_records(b).values())
    for rid in result.inert_confirmations:
        b.confirm_restored(rid, confirm_as_person=True)
    before, after = store_records(a), store_records(b)
    # Identical except the time of the check, which is the restore's own.
    assert before.keys() == after.keys()
    for path in before:
        old, new = copy.deepcopy(before[path]), copy.deepcopy(after[path])
        lv_old = old[0].get("review", {}).pop("last_verified", None)
        lv_new = new[0].get("review", {}).pop("last_verified", None)
        assert old == new
        if lv_old and lv_old.get("basis") == "export":
            assert lv_new == {"at": "2026-11-20T08:30:00Z", "basis": "export"}
        else:
            assert lv_new == lv_old
    assert sorted(result.restored) == sorted(r["id"] for r, _ in before.values())
    confirmed = [r["id"] for r, _ in after.values() if "confirmation" in r]
    assert "cross-family-code-review" in confirmed and len(confirmed) >= 4
    for path, (record, _) in after.items():
        assert record.get("confirmation") == before[path][0].get("confirmation")
    # Checked against bundled evidence: basis export with the check time.
    rec = before["records/export-api-rate-limit-reported.md"][0]
    assert rec["review"]["last_verified"] == {"at": FIXTURE_AT, "basis": "export"}
    # A source restore cannot recompute (a selector over a span the bundle
    # does not carry) is not checked, and a basis: live from the export is
    # dropped, never carried over.
    src, _ = split_record_file(read_text(REPO / "examples/records/release-blocker-issue-pointer.md"))
    assert src["review"]["last_verified"]["basis"] == "live"
    pointer = before["records/release-blocker-issue-pointer.md"][0]
    assert "last_verified" not in pointer["review"]
    assert "export-api-rate-limit-reported" in result.checked
    # A sensitive stub has no evidence and no key: basis unchecked, no time,
    # and no content at read.
    stub = after["records/s-7k2m9x4q1d8f.md"][0]
    assert stub["review"]["last_verified"] == {"basis": "unchecked"}
    assert result.sensitive_unchecked == ["s-7k2m9x4q1d8f"]
    got = b.get("s-7k2m9x4q1d8f")
    assert got.record is None and any("content not available" in r for r in got.reasons)


def test_export_is_deterministic(tmp_path, clock):
    store = make_store(tmp_path, clock)
    store.capture(basic_input())
    first = store.export()
    clock.state["now"] = datetime(2027, 3, 1, tzinfo=timezone.utc)
    assert store.export() == first
    again = Store(store.root, clock=clock)
    assert again.export() == first
    bundle = json.loads(first)
    assert set(bundle["files"]) == {"records/project-infra-tests-fast-command.md"}
    assert bundle["manifest"]["records"] == 1
    assert str(tmp_path) not in first.decode("ascii")


def test_export_includes_retired_records_and_no_sidecar(tmp_path):
    a = project_store(tmp_path / "a")
    held = a.restore(fixture_tool.fixture_bundle(REPO / "examples", scope=SCOPE), confirm_as_person=True)
    for rid in held.inert_confirmations:  # export waits for these
        a.confirm_restored(rid, confirm_as_person=True)
    bundle = json.loads(a.export())
    assert "history/vendor-approval-pending.md" in bundle["files"]
    assert "history/ci-runner-migration-retracted.md" in bundle["files"]
    # A default export holds no quote, selector or digest for a sensitive record.
    assert "s-7k2m9x4q1d8f" not in bundle["evidence"]
    assert bundle["manifest"]["sensitive_stubs"] == 1
    assert bundle["manifest"]["with_sensitive"] is False


def test_export_out_file_and_cli(tmp_path, clock):
    from tendmemory.cli import main

    store = make_store(tmp_path, clock)
    store.capture(basic_input())
    out = tmp_path / "bundle.json"
    assert main(["--store", str(store.root), "export", "--out", str(out)]) == 0
    assert out.read_bytes() == store.export()
    target = make_store(tmp_path / "t", clock)
    # Tier 3: the command line needs a person, so a non-interactive call is refused.
    from tendmemory import person

    person.is_interactive = lambda: False  # undone by the autouse monkeypatch
    assert main(["--store", str(target.root), "restore", str(out), "--confirm-as-person"]) == 4
    assert not list((target.root / "records").glob("*.md"))


# --------------------------------------------------------- fixture stores

def by_id_now(store):
    return {r["id"]: (r, b) for r, b in store_records(store).values()}


def _fixture_sources():
    cases = [(name, paths) for name, paths in fixture_tool.manifest_stores().items()]
    cases += [(d.relative_to(REPO).as_posix(), d) for d in fixture_tool.store_dirs()]
    return cases


@pytest.mark.parametrize("name,source", _fixture_sources(), ids=[c[0] for c in _fixture_sources()])
def test_every_fixture_store_restores_field_for_field(tmp_path, name, source):
    bundle = fixture_tool.fixture_bundle(source, scope=SCOPE)
    store = project_store(tmp_path / "s")
    result = store.restore(bundle, confirm_as_person=True)
    paths = source if isinstance(source, list) else [
        p for d in ("records", "review", "history") for p in sorted((source / d).glob("*.md"))]
    restored = store_records(store)
    assert len(restored) == len(paths) == len(result.restored)
    by_id = {r["id"]: (r, b) for r, b in restored.values()}
    for p in paths:
        original, body = split_record_file(read_text(p))
        got, got_body = by_id[original["id"]]
        assert got_body.strip() == body.strip()
        # The fields restore writes are review.last_verified and, on the
        # person path, confirmation, which it holds in its receipt instead.
        expected = copy.deepcopy(original)
        expected.pop("confirmation", None)
        if original.get("sensitive"):
            expected.setdefault("review", {})["last_verified"] = {"basis": "unchecked"}
        elif all(isinstance(s.get("quote"), str) for s in original["sources"]):
            expected["review"]["last_verified"] = {"at": FIXTURE_AT, "basis": "export"}
        else:
            expected.get("review", {}).pop("last_verified", None)
        assert got == expected
        assert ("confirmation" in original) == (original["id"] in result.inert_confirmations)
        for key in ("pointer", "authority", "scope"):
            assert got.get(key) == original.get(key)
        assert got["review"]["next_review"] == original["review"]["next_review"]
        assert got.get("retrieval") == original.get("retrieval")
        assert [s.get("select") for s in got["sources"]] == [s.get("select") for s in original["sources"]]
    # One commit, and no record was written outside the kernel.
    log = git(store, "log", "--format=%s")
    assert log.splitlines()[0].startswith("tendmem restore: %d records" % len(paths))
    assert git(store, "status", "--porcelain") == ""
    # Once a person confirms each held confirmation, it is the original.
    for rid in result.inert_confirmations:
        store.confirm_restored(rid, confirm_as_person=True)
    for p in paths:
        original, _ = split_record_file(read_text(p))
        got, _ = by_id_now(store)[original["id"]]
        assert got.get("confirmation") == original.get("confirmation")


def test_fixture_top_classes_are_withheld_at_read_not_raised(tmp_path):
    store = project_store(tmp_path / "s")
    result = store.restore(fixture_bundle(), confirm_as_person=True)
    # Slice A cannot verify a top class, so every one is withheld at read.
    assert result.capped() == sorted(result.restored)
    for rid in result.restored:
        assert store.get(rid).record is None


def test_converter_touches_no_store(tmp_path):
    before = {p: p.stat().st_mtime_ns for p in (REPO / "eval").rglob("*") if p.is_file()}
    fixture_tool.fixture_bundle("release-blocker/value", scope=SCOPE)
    after = {p: p.stat().st_mtime_ns for p in (REPO / "eval").rglob("*") if p.is_file()}
    assert before == after


def test_converter_needs_a_scope_when_records_span_several():
    with pytest.raises(ValueError, match="scopes"):
        bundle_from_files(fixture_tool.manifest_stores()["no-source/default"])


# ---------------------------------------------------------------- refusals

def test_refuses_a_non_empty_store(tmp_path):
    store = project_store(tmp_path / "s")
    store.capture(basic_input())
    snap = snapshot(store)
    with pytest.raises(RestoreRefused, match="empty store"):
        store.restore(fixture_bundle(), confirm_as_person=True)
    assert snapshot(store) == snap


def test_refuses_a_second_restore(tmp_path):
    store = project_store(tmp_path / "s")
    store.restore(fixture_bundle(), confirm_as_person=True)
    snap = snapshot(store)
    with pytest.raises(RestoreRefused, match="empty store"):
        store.restore(fixture_bundle(), confirm_as_person=True)
    assert snapshot(store) == snap


def _edit(bundle, path, old, new):
    files = dict(bundle["files"])
    assert old in files[path]
    files[path] = files[path].replace(old, new, 1)
    return with_files(bundle, files)


PENDING = "records/corvane-approval-pending.md"


def test_refuses_a_schema_invalid_record(tmp_path):
    store = project_store(tmp_path / "s")
    bad = _edit(fixture_bundle(), PENDING, "stance: asserted", "stance: maybe")
    snap = snapshot(store)
    with pytest.raises(RestoreRefused, match="core schema"):
        store.restore(bad, confirm_as_person=True)
    assert snapshot(store) == snap


def test_refuses_a_file_rule_violation(tmp_path):
    store = project_store(tmp_path / "s")
    bad = _edit(fixture_bundle(), "records/corvane-staging-trial-exception.md",
                'quote: "Corvane Hosting can', 'quote: "Edited: Corvane Hosting can')
    with pytest.raises(RestoreRefused, match="span digest does not match"):
        store.restore(bad, confirm_as_person=True)


def test_refuses_authority_above_its_sources(tmp_path):
    store = project_store(tmp_path / "s")
    bad = _edit(fixture_bundle(), PENDING, "    authority: system_of_record\n", "    authority: agent_report\n")
    with pytest.raises(RestoreRefused, match="higher than the recomputed agent_report"):
        store.restore(bad, confirm_as_person=True)
    assert not list((store.root / "records").glob("*.md"))


def test_refuses_a_top_class_claim_not_in_its_quote_and_unconfirmed(tmp_path):
    store = project_store(tmp_path / "s")
    bundle = fixture_bundle()
    text = bundle["files"][PENDING]
    start = text.index("confirmation:")
    end = text.index("invalidated_if:")
    bad = with_files(bundle, dict(bundle["files"], **{PENDING: text[:start] + text[end:]}))
    with pytest.raises(RestoreRefused, match="higher than the recomputed agent_report"):
        store.restore(bad, confirm_as_person=True)


def test_refuses_a_url_locator_stamped_top_class(tmp_path):
    store = project_store(tmp_path / "s")
    bad = _edit(fixture_bundle(), PENDING, '  - ref: "ops/approvals.md"', '  - ref: "https://example.com/approvals"')
    with pytest.raises(RestoreRefused, match="recomputed untrusted"):
        store.restore(bad, confirm_as_person=True)


def test_refuses_top_class_when_the_authority_module_is_off(tmp_path):
    store, _ = Store.init(tmp_path / "s", profile="minimal", scope_level="project", scope_name="infra",
                          clock=fixture_clock, runtime="test-runtime")
    store.config_change("modules.import-restore", True)
    with pytest.raises(RestoreRefused, match="higher than the recomputed agent_report"):
        store.restore(fixture_bundle(), confirm_as_person=True)


def test_refuses_a_parent_outside_the_bundle(tmp_path):
    store = project_store(tmp_path / "s")
    bad = _edit(fixture_bundle(), "records/quoddy-approval-declined.md", "invalidated_if:",
                "derived_from:\n- not-in-bundle\ninvalidated_if:")
    with pytest.raises(RestoreRefused, match="not in the bundle"):
        store.restore(bad, confirm_as_person=True)


def test_refuses_a_child_above_its_parent(tmp_path):
    store = project_store(tmp_path / "s")
    # quoddy is stored system_of_record; its new parent reads principal_statement.
    bad = _edit(fixture_bundle(), "records/quoddy-approval-declined.md", "invalidated_if:",
                "derived_from:\n- corvane-staging-trial-exception\ninvalidated_if:")
    with pytest.raises(RestoreRefused, match="higher than the recomputed principal_statement"):
        store.restore(bad, confirm_as_person=True)


def test_accepts_a_child_no_higher_than_its_parent(tmp_path):
    store = project_store(tmp_path / "s")
    ok = _edit(fixture_bundle(), "records/quoddy-approval-declined.md", "invalidated_if:",
               "derived_from:\n- nimbrel-approval-approved\ninvalidated_if:")
    assert "quoddy-approval-declined" in store.restore(ok, confirm_as_person=True).restored


def test_export_refuses_a_sensitive_record_that_is_not_a_stub(tmp_path):
    from tendmemory.export import ExportError

    a = project_store(tmp_path / "a")
    held = a.restore(fixture_tool.fixture_bundle(REPO / "examples", scope=SCOPE), confirm_as_person=True)
    for rid in held.inert_confirmations:  # export waits for these
        a.confirm_restored(rid, confirm_as_person=True)
    stub = a.root / "records" / "s-7k2m9x4q1d8f.md"
    # A hand edit a kernel write would never make: text in a sensitive stub.
    stub.write_text(read_text(stub) + "\nThe secret text.\n", encoding="utf-8")
    with pytest.raises(ExportError, match="not a valid stub") as exc:
        a.export()
    assert "secret text" not in str(exc.value)


def test_refuses_a_confirmation_not_bound_to_its_claim(tmp_path):
    store = project_store(tmp_path / "s")
    bundle = copy.deepcopy(fixture_bundle())
    bundle["evidence"]["corvane-approval-pending"]["confirmation"]["claim_sha256"] = claim_digest("another claim")
    with pytest.raises(RestoreRefused, match="confirmation is not bound"):
        store.restore(reseal(bundle), confirm_as_person=True)


def test_refuses_evidence_that_disagrees_with_the_record(tmp_path):
    store = project_store(tmp_path / "s")
    bundle = copy.deepcopy(fixture_bundle())
    bundle["evidence"]["nimbrel-approval-approved"]["sources"][0]["quote"] = "something else"
    with pytest.raises(RestoreRefused, match="evidence does not match"):
        store.restore(reseal(bundle), confirm_as_person=True)


@pytest.mark.parametrize("cut", [1, 100, 0.5, -2])
def test_refuses_a_truncated_bundle(tmp_path, cut):
    store = project_store(tmp_path / "s")
    data = serialize(fixture_bundle())
    n = int(len(data) * cut) if isinstance(cut, float) else (cut if cut > 0 else len(data) + cut)
    with pytest.raises(RestoreRefused, match="not complete JSON|payload digest"):
        store.restore(data[:n], confirm_as_person=True)
    assert not list((store.root / "records").glob("*.md"))


def test_refuses_a_bundle_with_a_record_dropped(tmp_path):
    store = project_store(tmp_path / "s")
    bundle = copy.deepcopy(fixture_bundle())
    del bundle["files"][PENDING]
    with pytest.raises(RestoreRefused, match="payload digest"):
        store.restore(bundle, confirm_as_person=True)
    bundle["payload_sha256"] = payload_digest(bundle)
    with pytest.raises(RestoreRefused, match="manifest lists"):
        store.restore(bundle, confirm_as_person=True)


@pytest.mark.parametrize("path", [
    "records/../config.md", "records/../../outside.md", "../records/x-y-z.md", "records/a/b.md",
    "records\\..\\escape.md", "records/con.md", "records/UPPER.md", "receipts/x-y-z.md",
    "/records/x-y-z.md", "records/x-y-z.md.md",
])
def test_refuses_path_traversal_and_unusable_ids(tmp_path, path):
    store = project_store(tmp_path / "s")
    bundle = fixture_bundle()
    files = dict(bundle["files"])
    files[path] = files.pop(PENDING)
    bad = with_files(bundle, files)
    snap = snapshot(store)
    with pytest.raises(RestoreRefused, match="not at records|not a usable record id"):
        store.restore(bad, confirm_as_person=True)
    assert snapshot(store) == snap
    assert not (tmp_path / "outside.md").exists() and not (tmp_path / "s" / "config.md").exists()


def test_refuses_an_id_that_differs_from_its_file_name(tmp_path):
    store = project_store(tmp_path / "s")
    bundle = fixture_bundle()
    files = dict(bundle["files"])
    files["records/some-other-id.md"] = files.pop(PENDING)
    with pytest.raises(RestoreRefused, match="does not equal"):
        store.restore(with_files(bundle, files), confirm_as_person=True)


def test_refuses_two_active_records_on_one_subject(tmp_path):
    store = project_store(tmp_path / "s")
    bundle = fixture_bundle()
    files = dict(bundle["files"])
    files["records/corvane-approval-copy.md"] = files[PENDING].replace(
        "id: corvane-approval-pending", "id: corvane-approval-copy")
    with pytest.raises(RestoreRefused, match="one subject"):
        store.restore(with_files(bundle, files), confirm_as_person=True)


def test_refuses_credential_shapes(tmp_path):
    store = project_store(tmp_path / "s")
    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
    bundle = fixture_bundle()
    bad = raw_bundle(bundle, dict(bundle["files"], **{PENDING: bundle["files"][PENDING].replace(
        "Eval fixture", "Eval fixture " + token, 1)}))
    with pytest.raises(RestoreRefused, match="credential") as exc:
        store.restore(bad, confirm_as_person=True)
    assert token not in str(exc.value)


def test_refuses_when_the_module_is_off(tmp_path):
    store, _ = Store.init(tmp_path / "s", profile="minimal", scope_level="project", scope_name="infra",
                          clock=fixture_clock, runtime="test-runtime")
    with pytest.raises(RestoreRefused, match="import-restore"):
        store.restore(fixture_bundle(), confirm_as_person=True)


# -------------------------------------------------------------- atomicity

def test_failure_at_commit_leaves_the_store_unchanged(tmp_path, monkeypatch):
    store = project_store(tmp_path / "s")
    snap = snapshot(store)

    def boom(paths, message, dates=None):
        # The files are in place and staged when the commit fails.
        assert list((store.root / "records").glob("*.md"))
        raise StoreError("simulated commit failure")

    # A nested context, so undoing it keeps the autouse git identity.
    with monkeypatch.context() as mp:
        mp.setattr(store, "_commit", boom)
        with pytest.raises(StoreError, match="simulated"):
            store.restore(fixture_bundle(), confirm_as_person=True)
    assert snapshot(store) == snap
    assert not [p for p in (store.root / ".git").iterdir() if p.name.startswith("tendmem-restore-")]
    store.restore(fixture_bundle(), confirm_as_person=True)  # still an empty store


def test_failure_after_the_commit_rolls_it_back(tmp_path, monkeypatch):
    store = project_store(tmp_path / "s")
    snap = snapshot(store)
    real_commit = store._commit

    def commit_then_fail(paths, message, dates=None):
        real_commit(paths, message, dates=dates)
        raise KeyboardInterrupt

    monkeypatch.setattr(store, "_commit", commit_then_fail)
    with pytest.raises(KeyboardInterrupt):
        store.restore(fixture_bundle(), confirm_as_person=True)
    assert snapshot(store) == snap


def test_a_bad_record_late_in_the_bundle_writes_nothing(tmp_path):
    store = project_store(tmp_path / "s")
    bad = _edit(fixture_bundle(), "records/quoddy-approval-declined.md", "stance: asserted", "stance: maybe")
    snap = snapshot(store)
    with pytest.raises(RestoreRefused):
        store.restore(bad, confirm_as_person=True)
    assert snapshot(store) == snap


def test_read_bundle_accepts_path_bytes_and_dict(tmp_path):
    bundle = fixture_bundle()
    out = tmp_path / "b.json"
    out.write_bytes(serialize(bundle))
    assert read_bundle(out) == read_bundle(serialize(bundle)) == read_bundle(bundle)
