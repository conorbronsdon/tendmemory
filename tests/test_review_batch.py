"""One confirmation covers several proposals, and only the ones it showed
(DESIGN decision 55)."""
from __future__ import annotations

import pytest

from tendmemory import curate as cur
from tendmemory import person, proposals, review, review_batch, review_queue
from tendmemory.cli import EXIT_PARTIAL, EXIT_PERSON, EXIT_REFUSED, main
from tendmemory.store import StoreError

from conftest import basic_input, git

WHY = "I moved off that project."


def retraction(store, n, **over):
    rid = store.capture(basic_input(claim="Fact %d." % n, subject="test/fact-%d" % n, **over)).id
    return rid, cur.retract(store, rid, "withdrawn", reason="Old fact %d." % n).run


@pytest.fixture
def terminal(monkeypatch):
    """Answer prompts in order. An answer may be a function run at the prompt."""

    class Terminal:
        answers, prompts, shown = [], [], []

        @property
        def text(self):
            return "\n".join(self.shown)

    t = Terminal()
    t.answers, t.prompts, t.shown = [], [], []

    def ask(prompt):
        t.prompts.append(prompt)
        answer = t.answers.pop(0)
        return answer() if callable(answer) else answer

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", ask)
    monkeypatch.setattr(person, "show", t.shown.append)
    return t


def head(store):
    return git(store.root, "rev-parse", "HEAD").strip()


def active(store, rid):
    return store._record_path(rid)[0] == "records"


def batch(store):
    return main(["--store", str(store.root), "review", "--batch"])


def test_one_confirmation_accepts_seven_and_rejects_one(standard, terminal):
    made = [retraction(standard, n) for n in range(8)]
    order = [row.run for row in review_batch.waiting(standard).rows]
    keep = order.index(made[3][1]) + 1
    others = " ".join(str(n) for n in range(1, 9) if n != keep)
    terminal.answers = [others, str(keep), WHY, "accept 7 reject 1"]
    assert batch(standard) == 0
    assert len(terminal.prompts) == 4
    assert [active(standard, rid) for rid, _ in made] == [n == 3 for n in range(8)]
    for n in range(8):
        assert "Memory: Fact %d." % n in terminal.text and "Reason given: Old fact %d." % n in terminal.text
    assert "Applied 7 accepted changes." in terminal.text and "Rejected 1 change." in terminal.text
    for n, (_, run) in enumerate(made):
        [(_, _, decision)] = proposals.load_run(standard, run)["decisions"]
        if n == 3:
            assert decision["accepted"] == [] and len(decision["rejected"]) == 1
        else:
            [entry] = decision["accepted"]
            assert decision["statements"][entry["id"]]["text"] == WHY
            assert entry["item"]["review_source"]["quote"] == WHY
    assert git(standard.root, "log", "--format=%B").count("via: batch") == 8
    assert not git(standard.root, "status", "--porcelain").strip()
    queue = review_queue.overview(standard)
    assert queue["runs"] == [] and not queue["partial"]
    assert not standard.lint().errors


def test_items_nobody_names_stay_waiting(standard, terminal):
    made = [retraction(standard, n) for n in range(3)]
    first = review_batch.waiting(standard).rows[0]
    terminal.answers = ["1", "", WHY, "accept 1"]
    assert batch(standard) == 0
    assert "Leave for later: 2, 3" in terminal.text
    assert not active(standard, first.item["target"])
    assert sum(active(standard, rid) for rid, _ in made) == 2
    assert len(review_batch.waiting(standard).rows) == 2


def test_the_phrase_must_match_and_nothing_is_recorded_when_it_does_not(standard, terminal):
    [(rid, _), _] = [retraction(standard, n) for n in range(2)]
    before = head(standard)
    for wrong in ("accept 1", "yes", "", "accept 2 reject 0"):
        terminal.answers = ["1-2", "", WHY, wrong]
        assert batch(standard) == EXIT_PERSON
        assert head(standard) == before and active(standard, rid)


def test_a_proposal_that_changed_during_the_prompt_stops_the_whole_batch(standard, terminal):
    made = [retraction(standard, n) for n in range(3)]
    rows = review_batch.waiting(standard).rows
    state = {}

    def decided_elsewhere():
        review.decide(standard, rows[2].run, reject=[rows[2].id], person=lambda *a: None)
        state["head"] = head(standard)
        return "accept 3"

    terminal.answers = ["1-3", "", WHY, decided_elsewhere]
    assert batch(standard) == EXIT_REFUSED
    assert head(standard) == state["head"]
    assert all(active(standard, rid) for rid, _ in made)


def test_a_proposal_whose_text_is_not_the_one_shown_is_refused(standard, terminal):
    rid, _ = retraction(standard, 1)
    [row] = review_batch.waiting(standard).rows
    row.digest = "0" * 64
    before = head(standard)
    with pytest.raises(StoreError, match="changed or was decided after it was shown"):
        review_batch.record(standard, [row], [], WHY)
    assert head(standard) == before and active(standard, rid)


def test_a_failure_partway_is_reported_and_a_second_run_finishes(standard, terminal, monkeypatch):
    made = [retraction(standard, n) for n in range(3)]
    order = [row.run for row in review_batch.waiting(standard).rows]
    real = review.apply

    def broken(store, run, sha):
        if run == order[1]:
            raise StoreError("the disk is full")
        if run == order[2]:
            raise OSError("the disk is gone")
        return real(store, run, sha)

    monkeypatch.setattr(review, "apply", broken)
    terminal.answers = ["1-3", "", WHY, "accept 3"]
    assert batch(standard) == EXIT_PARTIAL
    text = terminal.text
    assert "Applied 1 accepted change." in text
    for run, why in ((order[1], "the disk is full"), (order[2], "the disk is gone")):
        assert "Accepted, not applied yet: retract-001 in %s. %s" % (run, why) in text
    assert "Not reached" not in text
    assert sum(active(standard, rid) for rid, _ in made) == 2

    monkeypatch.setattr(review, "apply", real)
    terminal.prompts.clear()
    terminal.answers = []
    assert batch(standard) == 0
    assert terminal.prompts == []  # what was accepted is not asked again
    assert not any(active(standard, rid) for rid, _ in made)
    commits = head(standard)
    assert batch(standard) == 0 and head(standard) == commits


def test_an_error_nobody_expected_stops_the_batch_and_says_where(standard, terminal, monkeypatch):
    made = [retraction(standard, n) for n in range(3)]
    order = [row.run for row in review_batch.waiting(standard).rows]

    def broken(*args):
        raise RuntimeError("a bug")

    monkeypatch.setattr(review, "apply", broken)
    terminal.answers = ["1-3", "", WHY, "accept 3"]
    with pytest.raises(RuntimeError):
        batch(standard)
    assert "Accepted, not applied yet: retract-001 in %s. a bug" % order[0] in terminal.text
    assert [("Not reached: retract-001 in %s." % run) in terminal.text for run in order] == [False, True, True]
    assert all(active(standard, rid) for rid, _ in made)


def test_a_file_error_while_recording_is_reported_as_not_known(standard, terminal, monkeypatch):
    [retraction(standard, n) for n in range(2)]
    order = [row.run for row in review_batch.waiting(standard).rows]
    real = review.decide

    def broken(store, run, **kw):
        if run == order[0]:
            raise OSError("the disk is gone")
        return real(store, run, **kw)

    monkeypatch.setattr(review, "decide", broken)
    terminal.answers = ["1-2", "", WHY, "accept 2"]
    assert batch(standard) == EXIT_PARTIAL
    assert "May or may not be recorded: retract-001 in %s. the disk is gone" % order[0] in terminal.text
    assert "Applied 1 accepted change." in terminal.text


def test_a_decision_that_already_failed_is_not_applied_again(standard, terminal):
    """A stale retraction is decided again: only the new decision is left."""
    rid, run = retraction(standard, 1)
    [row] = review_batch.waiting(standard).rows
    _, path = standard._record_path(rid)
    before = path.read_text(encoding="utf-8")
    decide = dict(accept=[row.id], statements={row.id: WHY}, person=lambda *a: None)
    first = review.decide(standard, run, **decide)

    def text_is(text):
        path.write_text(text, encoding="utf-8", newline="\n")
        git(standard.root, "commit", "-q", "-am", "test: edit")

    text_is(before + "\nAn edit.\n")
    assert not review.apply(standard, run, first["review_sha256"]).applied
    text_is(before)
    second = review.decide(standard, run, **decide)
    assert review_batch.waiting(standard).accepted == [(run, second["review_sha256"], [row.id])]
    assert batch(standard) == 0
    assert terminal.prompts == [] and not active(standard, rid)


def test_a_run_that_cannot_be_checked_is_not_a_clean_exit(standard, terminal, monkeypatch):
    retraction(standard, 1)
    monkeypatch.setattr(review_queue, "verified", lambda *a: None)
    assert batch(standard) == EXIT_PARTIAL
    assert "could not be checked" in terminal.text and terminal.prompts == []


def test_a_changed_record_comes_back_stale_and_the_rest_goes_ahead(standard, terminal):
    made = [retraction(standard, n) for n in range(2)]
    rows = review_batch.waiting(standard).rows
    target = rows[0].item["target"]
    _, path = standard._record_path(target)

    def edit():
        path.write_text(path.read_text(encoding="utf-8") + "\nAn edit.\n", encoding="utf-8", newline="\n")
        git(standard.root, "commit", "-q", "-am", "test: edit")
        return "accept 2"

    terminal.answers = ["1-2", "", WHY, edit]
    assert batch(standard) == EXIT_PARTIAL
    assert active(standard, target)
    assert sum(active(standard, rid) for rid, _ in made) == 1
    assert "Applied 1 accepted change." in terminal.text and "Not done: " in terminal.text


def test_only_a_retraction_can_be_accepted_and_anything_can_be_rejected(standard, terminal):
    rid, _ = retraction(standard, 1)
    [row] = review_batch.waiting(standard).rows
    row.item = dict(row.item, action="supersede", successor={"claim": "New words."})
    assert row.why_not == "only a retraction can be accepted here"
    assert "not accept it" in "\n".join(review_batch.describe(row))
    row.item["review_tier"], row.item["action"] = 3, "retract"
    assert row.why_not == "it is marked for a review of its own"
    found = review_batch.Waiting(rows=[row])
    terminal.answers = ["1", "reject 1"]
    accept, reject, statement = review_batch.ask(found)
    assert (accept, reject, statement) == ([], [row], None)
    assert not any("Accept which" in p for p in terminal.prompts)


def test_a_change_shows_every_field_it_would_set(standard):
    """The same lines as a single review, so nothing is rejected unseen."""
    rid = standard.capture(basic_input(claim="Old words.", subject="test/words")).id
    base = {"id": "a-001", "target": rid, "base_sha256": "0" * 64, "review_tier": 1, "evidence": [
        {"ref": "session:x", "authority": "agent", "observed_at": "2026-12-01", "quote": "Seen here."}],
        "reasoning": "It moved."}
    for item, texts in (
            (dict(base, action="supersede", successor={"claim": "New words."}), ["successor claim: New words."]),
            (dict(base, action="amend", depends_on=[{"id": "other-record", "sha256": "1" * 64}]),
             ["Replace dependencies from", "other-record"]),
            (dict(base, action="add", record={"claim": "Added.", "subject": "test/new"}),
             ["proposed claim: Added.", "subject test/new"])):
        shown = "\n".join(review_batch._details(standard, item, "RUN", set()))
        for text in texts + ["It moved.", "Seen here."]:
            assert text in shown, (item["action"], text)


def test_a_record_that_cannot_be_shown_cannot_be_accepted(standard, terminal):
    rid, _ = retraction(standard, 1)
    _, path = standard._record_path(rid)
    path.write_text(path.read_text(encoding="utf-8") + "\nAn edit.\n", encoding="utf-8", newline="\n")
    git(standard.root, "commit", "-q", "-am", "test: edit")
    [row] = review_batch.waiting(standard).rows
    assert row.record is None and row.why_not == "its record cannot be shown here"
    assert "Fact 1." not in "\n".join(review_batch.describe(row))


def test_bad_answers_are_asked_again(standard, terminal):
    [retraction(standard, n) for n in range(2)]
    terminal.answers = ["9", "x", "1 1", "2-1", "1", "1", "2", "", "a" * 501,
                        "The key is AKIA" + "ABCDEFGHIJKLMNOP", WHY, "accept 1 reject 1"]
    assert batch(standard) == 0
    assert terminal.answers == [] and terminal.text.count("Try again.") == 5
    assert "AKIA" not in git(standard.root, "log", "-p")


def test_no_more_than_the_limit_at_once(standard, terminal, monkeypatch):
    monkeypatch.setattr(review_batch, "LIMIT", 2)
    [retraction(standard, n) for n in range(3)]
    found = review_batch.waiting(standard)
    assert len(found.rows) == 2 and found.more == 1
    terminal.answers = ["1-3", "1-2", "", WHY, "accept 2"]
    assert batch(standard) == 0
    assert "1 more after these" in terminal.text
    assert len(review_batch.waiting(standard).rows) == 1


def test_choosing_none_moves_on_to_the_next_ones(standard, terminal, monkeypatch):
    monkeypatch.setattr(review_batch, "LIMIT", 2)
    [retraction(standard, n) for n in range(5)]
    order = [row.run for row in review_batch.waiting(standard).rows]
    terminal.answers = ["", "", "", "", "1", "", WHY, "accept 1"]
    assert batch(standard) == 0
    assert terminal.answers == [] and "Applied 1 accepted change." in terminal.text
    left = review_batch.waiting(standard)
    assert [row.run for row in left.rows] == order and left.more == 2


def test_a_retraction_accepted_elsewhere_while_paging_is_left_for_next_time(standard, terminal, monkeypatch):
    monkeypatch.setattr(review_batch, "LIMIT", 2)
    [retraction(standard, n) for n in range(3)]
    last = [row for row in review_batch.waiting(standard, {
        (row.run, row.id) for row in review_batch.waiting(standard).rows}).rows]
    [other] = last

    def accepted_elsewhere():
        review.decide(standard, other.run, accept=[other.id], statements={other.id: WHY}, person=lambda *a: None)
        return ""

    terminal.answers = ["", accepted_elsewhere]
    assert batch(standard) == 0
    assert terminal.answers == [] and "Applied" not in terminal.text
    assert active(standard, other.item["target"])
    terminal.answers = ["", ""]
    assert batch(standard) == 0
    assert "1 change you already accepted will be applied." in terminal.text
    assert not active(standard, other.item["target"])


def test_a_run_that_cannot_be_checked_while_paging_is_said_once(standard, terminal, monkeypatch):
    monkeypatch.setattr(review_batch, "LIMIT", 1)
    [retraction(standard, n) for n in range(3)]
    real = review_batch.waiting

    def later_partial(store, passed=()):
        found = real(store, passed)
        found.partial = bool(passed)
        return found

    monkeypatch.setattr(review_batch, "waiting", later_partial)
    terminal.answers = [""] * 6
    assert batch(standard) == EXIT_PARTIAL
    assert terminal.answers == [] and terminal.text.count(review_batch.PARTIAL) == 1


def test_a_run_changed_after_the_first_check_is_refused_alone(standard, terminal, monkeypatch):
    [retraction(standard, n) for n in range(2)]
    rows = review_batch.waiting(standard).rows
    real = review.apply

    def then_decided_elsewhere(store, run, sha):
        if run == rows[0].run:
            review.decide(store, rows[1].run, reject=[rows[1].id], person=lambda *a: None)
        return real(store, run, sha)

    monkeypatch.setattr(review, "apply", then_decided_elsewhere)
    out = review_batch.record(standard, rows, [], WHY)
    assert out.applied == [(rows[0].run, rows[0].id)]
    assert [(run, iid) for run, iid, _ in out.failed] == [(rows[1].run, rows[1].id)]


def test_a_batch_refused_before_any_write_says_nothing_was_recorded(standard, terminal, monkeypatch):
    [retraction(standard, n) for n in range(2)]

    def broken(*args):
        raise StoreError("the history cannot be read")

    monkeypatch.setattr(review_batch, "check", broken)
    terminal.answers = ["1-2", "", WHY, "accept 2"]
    before = head(standard)
    assert batch(standard) == EXIT_REFUSED
    assert "None of the decisions you just made was recorded." in terminal.text
    assert "Not reached" not in terminal.text and "to finish" not in terminal.text
    assert head(standard) == before


@pytest.mark.parametrize("change", ["applied", "stale"])
def test_a_retraction_applied_elsewhere_is_reported_as_it_ended(standard, terminal, monkeypatch, change):
    """Another process applies the accepted retraction before this one does."""
    rid, _ = retraction(standard, 1)
    [row] = review_batch.waiting(standard).rows
    real = review.apply

    def elsewhere_first(store, run, sha):
        if change == "stale":
            _, path = store._record_path(rid)
            path.write_text(path.read_text(encoding="utf-8") + "\nAn edit.\n", encoding="utf-8", newline="\n")
            git(store.root, "commit", "-q", "-am", "test: edit")
        real(store, run, sha)
        return real(store, run, sha)

    monkeypatch.setattr(review, "apply", elsewhere_first)
    out = review_batch.record(standard, [row], [], WHY)
    assert not out.unapplied and active(standard, rid) == (change == "stale")
    if change == "applied":
        assert out.applied == [(row.run, row.id)] and not out.problems
    else:
        assert not out.applied and [entry[:2] for entry in out.failed] == [(row.run, row.id)]


def test_a_hidden_memory_that_changes_again_is_not_rejected(standard, terminal):
    rid, _ = retraction(standard, 1)
    _, path = standard._record_path(rid)

    def edit():
        path.write_text(path.read_text(encoding="utf-8") + "\nAn edit.\n", encoding="utf-8", newline="\n")
        git(standard.root, "commit", "-q", "-am", "test: edit")

    edit()
    [row] = review_batch.waiting(standard).rows
    assert row.record is None
    edit()
    out = review_batch.record(standard, [], [row], None)
    assert not out.rejected and "changed after it was shown" in out.failed[0][2]
    [row] = review_batch.waiting(standard).rows
    assert review_batch.record(standard, [], [row], None).rejected == [(row.run, row.id)]


def test_it_needs_a_person_at_a_terminal(standard, capsys, monkeypatch):
    rid, _ = retraction(standard, 1)
    monkeypatch.setattr(person, "ask", lambda prompt: pytest.fail("asked without a terminal"))
    before = head(standard)
    assert batch(standard) != 0
    assert "needs a person at an interactive terminal" in capsys.readouterr().err
    assert head(standard) == before


@pytest.mark.parametrize("extra", [["RUN"], ["--accept", "a"], ["--queue"], ["--format", "json"],
                                   ["--statement", "a=b"], ["--outcomes"], ["--confirm-as-person"]], ids=lambda e: e[0])
def test_it_takes_no_other_decision_options(standard, terminal, capsys, extra):
    assert main(["--store", str(standard.root), "review", "--batch", *extra]) == EXIT_REFUSED
    assert "refused" in capsys.readouterr().err and terminal.prompts == []


def test_stopping_at_a_prompt_records_nothing(standard, terminal, capsys):
    rid, _ = retraction(standard, 1)
    before = head(standard)

    def stop():
        raise KeyboardInterrupt

    terminal.answers = ["1", "", stop]
    assert batch(standard) != 0
    assert "nothing was recorded" in capsys.readouterr().err
    assert head(standard) == before and active(standard, rid)


def test_a_warning_the_person_did_not_see_stops_that_run(standard, terminal, monkeypatch):
    rid, _ = retraction(standard, 1)
    [row] = review_batch.waiting(standard).rows
    monkeypatch.setattr(review, "delivery_warning", lambda *a, **kw: "Startup impact: something new.")
    before = head(standard)
    out = review_batch.record(standard, [row], [], WHY)
    assert "a warning you were not shown" in out.failed[0][2]
    assert head(standard) == before and active(standard, rid)


def test_a_warning_shown_for_another_item_does_not_count(standard, terminal, monkeypatch):
    [retraction(standard, n) for n in range(2)]
    rows = review_batch.waiting(standard).rows
    rows[0].warning = "Startup impact: the same words."
    monkeypatch.setattr(review, "delivery_warning", lambda *a, **kw: "Startup impact: the same words.")
    out = review_batch.record(standard, rows, [], WHY)
    assert [run for run, _ in out.applied] == [rows[0].run]
    assert [run for run, *_ in out.failed] == [rows[1].run]


@pytest.mark.parametrize("text,numbers", [("", []), ("1 3-5, 7", [1, 3, 4, 5, 7]), (" 2,1 ", [1, 2])])
def test_numbers(text, numbers):
    assert review_batch.parse_numbers(text, 8) == numbers


def test_a_hidden_memory_that_cannot_be_read_is_not_decided(standard, terminal, monkeypatch):
    """It could change and look the same both times."""
    rid, _ = retraction(standard, 1)
    _, path = standard._record_path(rid)
    with monkeypatch.context() as patch:
        patch.setattr(review, "preview_record", lambda *a, **k: None)
        real = type(path).read_bytes

        def denied(self):
            if self.name == path.name:
                raise PermissionError("denied")
            return real(self)

        patch.setattr(type(path), "read_bytes", denied)
        [row] = review_batch.waiting(standard).rows
        assert row.record is None and row.state == review_batch.UNREADABLE
        assert review_batch._changed(standard, row)


@pytest.mark.parametrize("error", [OSError("the disk went away"), RuntimeError("a bug")])
def test_an_apply_whose_outcome_cannot_be_read_is_not_called_unapplied(standard, terminal, monkeypatch, error):
    rid, _ = retraction(standard, 1)
    [row] = review_batch.waiting(standard).rows
    real, out = review.apply, review_batch.Outcome()

    def committed_then_failed(store, run, sha):
        real(store, run, sha)
        monkeypatch.setattr(review_batch, "_applied_already", unreadable)
        raise error

    def unreadable(*args):
        raise OSError("the disk went away")

    monkeypatch.setattr(review, "apply", committed_then_failed)
    if isinstance(error, OSError):
        review_batch.record(standard, [row], [], WHY, out=out)
    else:
        with pytest.raises(RuntimeError):
            review_batch.record(standard, [row], [], WHY, out=out)
    assert not active(standard, rid) and not out.unapplied and out.problems == 1
    said = " ".join(review_batch.report(out))
    assert "may or may not be applied: %s in %s" % (row.id, row.run) in said and "not applied yet" not in said


def test_an_apply_whose_receipt_does_not_count_is_not_called_unapplied(standard, terminal, monkeypatch):
    rid, _ = retraction(standard, 1)
    [row] = review_batch.waiting(standard).rows
    real, out, before = review.apply, review_batch.Outcome(), set(standard._receipt_paths())

    def committed_then_damaged(store, run, sha):
        before.update(store._receipt_paths())
        real(store, run, sha)
        [made] = set(store._receipt_paths()) - before
        made.write_bytes(made.read_bytes() + b" ")
        raise OSError("the disk went away")

    monkeypatch.setattr(review, "apply", committed_then_damaged)
    review_batch.record(standard, [row], [], WHY, out=out)
    assert not active(standard, rid) and not out.unapplied and [e[1] for e in out.unclear] == [row.id]
