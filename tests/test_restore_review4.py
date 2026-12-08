"""Fourth review round on restore: the epoch and the marker are ordered so a
read always sees one of them, a failed final epoch write rolls the restore
back, every confirmation restore accepts can be confirmed, and no public read
takes a memo that skips the marker."""
import errno
import inspect
import subprocess
import threading

import pytest

from test_export_restore import SCOPE, fixture_tool, raw_bundle
from test_export_restore import project_store as infra_store
from test_restore_review import approve, bundle_of, confirm_held, fixture_files, project_store  # noqa: F401
from test_restore_slice_b import RID, store  # noqa: F401
from tendmemory import restore as restore_mod
from tendmemory.restore import RestoreRefused, read_bundle
from tendmemory.store import Store, StoreError, held_confirmation_problems
from conftest import REPO


def head(root):
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True,
                          check=True, stdin=subprocess.DEVNULL).stdout.strip()


# ------------------------------------------- 1. epoch and marker ordering

def test_a_read_that_ends_just_before_the_final_bump_is_refused(tmp_path, approve, monkeypatch):
    """Codex's interleaving: a get starts after the first epoch bump and
    before the marker, reads the published record, and finishes after the
    rollback has run but just before the final epoch bump. It must see the
    marker or a moved epoch, so it never returns the rolled-back record."""
    bundle = bundle_of(fixture_files("no-source/default"))
    rid = "staging-db-flaky-mondays"
    store = project_store(tmp_path / "s")
    reader = Store(store.root, clock=store.clock)
    began, published, read_done, release = (threading.Event() for _ in range(4))
    real_get, real_bump = reader._get, restore_mod.bump_epoch
    result, bumps = {}, []

    def paused_get(*a, **k):
        began.set()
        assert published.wait(30)
        try:
            return real_get(*a, **k)
        finally:
            read_done.set()
            assert release.wait(30)

    monkeypatch.setattr(reader, "_get", paused_get)
    t = threading.Thread(target=lambda: result.setdefault("got", reader.get(rid)))

    def bump(root):
        bumps.append(1)
        if len(bumps) == 1:
            real_bump(root)
            t.start()  # the read begins after the first bump
            assert began.wait(30)
            return
        # The final bump: the read ends just before it.
        release.set()
        t.join(30)
        real_bump(root)

    def checkpoint(name):
        if name == "commit":
            published.set()
            assert read_done.wait(30)
            raise OSError(errno.EIO, "fault after publish")

    monkeypatch.setattr(restore_mod, "bump_epoch", bump)
    monkeypatch.setattr(restore_mod, "_checkpoint", checkpoint)
    try:
        with pytest.raises(StoreError):
            store.restore(bundle, confirm_as_person=True)
    finally:
        release.set()
        published.set()
        if t.is_alive():
            t.join(30)
    assert len(bumps) == 2
    assert not (store.root / "records" / (rid + ".md")).exists()
    got = result["got"]
    assert got.record is None and any("restore" in r for r in got.reasons)


def test_the_marker_is_removed_after_the_final_bump(tmp_path, approve, monkeypatch):
    """At the finish and at rollback, the epoch moves while the marker is
    still there; at the start it moves before the marker appears."""
    seen = []
    real_bump = restore_mod.bump_epoch

    def bump(root):
        seen.append(restore_mod.marker_path(root).exists())
        real_bump(root)

    monkeypatch.setattr(restore_mod, "bump_epoch", bump)
    store = project_store(tmp_path / "ok")
    store.restore(bundle_of(fixture_files()), confirm_as_person=True)
    assert seen == [False, True]

    seen.clear()

    def checkpoint(name):
        if name == "committed":
            raise OSError(errno.EIO, "fault after commit")

    monkeypatch.setattr(restore_mod, "_checkpoint", checkpoint)
    store = project_store(tmp_path / "rb")
    with pytest.raises(StoreError):
        store.restore(bundle_of(fixture_files()), confirm_as_person=True)
    assert seen == [False, True]
    assert not restore_mod.marker_path(store.root).exists()


# --------------------------------------- 2. a failed final epoch write

def test_a_failed_final_epoch_write_rolls_back_and_a_retry_works(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    before = head(store.root)
    real_bump, calls = restore_mod.bump_epoch, []

    def bump(root):
        calls.append(1)
        if len(calls) == 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        real_bump(root)

    monkeypatch.setattr(restore_mod, "bump_epoch", bump)
    with pytest.raises(StoreError, match="nothing was kept"):
        store.restore(bundle_of(fixture_files()), confirm_as_person=True)
    assert head(store.root) == before
    assert not restore_mod.marker_path(store.root).exists()
    for d in ("records", "review", "history"):
        assert list((store.root / d).glob("*.md")) == []
    assert not any(p.name.endswith("-restore.json") for p in (store.root / "receipts").iterdir())
    # The destination is empty again, so a retry works.
    result = store.restore(bundle_of(fixture_files()), confirm_as_person=True)
    assert result.restored


def test_when_rollback_cannot_move_the_epoch_the_marker_stays(tmp_path, approve, monkeypatch):
    store = project_store(tmp_path / "s")
    real_bump, calls = restore_mod.bump_epoch, []

    def bump(root):
        calls.append(1)
        if len(calls) >= 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        real_bump(root)

    monkeypatch.setattr(restore_mod, "bump_epoch", bump)
    with pytest.raises(StoreError, match="could not"):
        store.restore(bundle_of(fixture_files()), confirm_as_person=True)
    # Fail closed: a read that overlapped cannot be told apart, so the store
    # stays refused until a person clears it.
    assert restore_mod.marker_path(store.root).exists()


# --------------------------- 3. what restore accepts, restore-confirm accepts

BILLING = "records/billing-event-sourcing-declined.md"


def examples_bundle():
    return fixture_tool.fixture_bundle(REPO / "examples", scope=SCOPE)


def with_confirmation_by(bundle, by=None, at=None):
    files = dict(bundle["files"])
    text = files[BILLING]
    if by is not None:
        text = text.replace("  by: platform-team-approver\n", "  by: %s\n" % by)
    if at is not None:
        text = text.replace('  at: "2026-07-23T09:15:00Z"\n', "  at: %s\n" % at)
    files[BILLING] = text
    return raw_bundle(bundle, files)


def test_restore_refuses_a_confirmation_restore_confirm_would_refuse(tmp_path, approve):
    # Round 5: `Alice` is schema-valid and accepted (test_restore_review5);
    # a confirming principal with a control character is not.
    bundle = with_confirmation_by(examples_bundle(), by='"a\\x1b[2Jb"')
    with pytest.raises(RestoreRefused, match="billing-event-sourcing-declined.*could never be confirmed"):
        infra_store(tmp_path / "s").restore(bundle, confirm_as_person=True)


BYS = ["platform-team-approver", "Alice", "owner", "a.b_c-d", "-x", "x" * 64, "x" * 65,
       "AKIAIOSFODNN7EXAMPLE", "'a b'", "'/home/a'"]
ATS = ['"2026-07-23T09:15:00Z"', '"2026-07-23T09:15:00+00:00"', '"2026-07-23"']


@pytest.mark.parametrize("by", BYS)
@pytest.mark.parametrize("at", ATS)
def test_every_confirmation_restore_plans_passes_restore_confirm(tmp_path, by, at):
    """Planning accepts a confirmation exactly when restore-confirm's own
    projection and validators accept it."""
    config = infra_store(tmp_path / "s").config
    try:
        bundle = read_bundle(with_confirmation_by(examples_bundle(), by=by, at=at))
        planned = restore_mod.plan(bundle, config, "2026-11-19T10:00:00Z")
    except RestoreRefused:
        planned = None
    from tendmemory.export import claim_digest

    if planned is None:
        return  # refused: nothing to confirm later
    for p in planned:
        if "confirmation" in p.record:
            entry = {"confirmation": p.record["confirmation"], "claim_sha256": claim_digest(p.record.get("claim"))}
            assert held_confirmation_problems(entry) == [], (p.id, by, at)


def test_everything_restore_holds_from_the_examples_can_be_confirmed(tmp_path, approve):
    store = infra_store(tmp_path / "s")
    result = store.restore(examples_bundle(), confirm_as_person=True)
    assert result.inert_confirmations
    confirm_held(store, result)
    assert store.pending_restore_confirmations() == {}


# ---------------------------------------- 4. no memo on a public read

def _public_reads(store, path):
    from tendmemory import checking, history, recall

    repo = store.source_repo
    return {
        "get": lambda: store.get(RID),
        "load": lambda: store.load(RID),
        "eligible": lambda: store.eligible(RID, path),
        "iter_eligible": lambda: list(store.iter_eligible()),
        "lint": lambda: store.lint(),
        "export": lambda: store.export(),
        "why": lambda: history.why(store, RID, read_budget=5),
        "history id": lambda: history.history(store, RID),
        "history valid_at": lambda: history.history(store, valid_at_date="2026-11-01"),
        "history believed_at": lambda: history.history(store, believed_at_date="2026-11-01"),
        "recall": lambda: recall.recall(store, "staging database mondays", resolve_pointers=True,
                                        token_budget=400, read_budget=5),
        "check": lambda: checking.check_all(store, repo=repo),
        "check --since": lambda: checking.check_since(store, "HEAD", repo=repo),
        "impact": lambda: checking.diff_spans(store, "HEAD", head="HEAD", repo=repo),
    }


READS = ["get", "load", "eligible", "iter_eligible", "lint", "export", "why", "history id",
         "history valid_at", "history believed_at", "recall", "check", "check --since", "impact"]


@pytest.mark.parametrize("name", READS)
def test_every_public_read_refuses_under_the_marker(store, name):
    path = store.root / "records" / (RID + ".md")
    restore_mod.marker_path(store.root).write_text("{}", encoding="utf-8")
    try:
        got = _public_reads(store, path)[name]()
    except StoreError as exc:
        assert "restore did not finish" in str(exc)
        return
    if name == "get":
        assert got.record is None and any("restore did not finish" in r for r in got.reasons)
        return
    if name == "lint":  # lint reports instead of raising
        assert any("restore did not finish" in e for e in got.errors)
        return
    raise AssertionError("%s served under the marker: %r" % (name, got))


def test_no_public_read_takes_a_memo(store):
    from tendmemory import checking, history, recall

    assert not hasattr(Store, "new_read_memo")
    fns = [getattr(Store, n) for n in dir(Store) if not n.startswith("_") and callable(getattr(Store, n))]
    fns += [history.why, history.history, recall.recall, checking.check_all, checking.check_since,
            checking.diff_spans]
    for fn in fns:
        params = inspect.signature(inspect.unwrap(fn)).parameters
        assert not any("memo" in p or p == "_seen" for p in params), fn.__name__


def test_eligible_with_a_memo_cannot_skip_the_marker(store):
    path = store.root / "records" / (RID + ".md")
    restore_mod.marker_path(store.root).write_text("{}", encoding="utf-8")
    memo = {"text": {}, "parent": {}, "eligible": {}, "reasons": {}, "authority": {}}
    with pytest.raises((StoreError, TypeError)):
        store.eligible(RID, path, memo=memo)
