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
    with pytest.raises(OSError):
        batch(standard)
    text = terminal.text
    assert "Applied 1 accepted change." in text
    assert "Accepted, not applied yet: %s in %s. the disk is full" % (
        proposals.load_run(standard, order[1])["items"][0]["id"], order[1]) in text
    assert "Not reached: " in text and order[2] in text.split("Not reached: ")[1]
    assert sum(active(standard, rid) for rid, _ in made) == 2

    monkeypatch.setattr(review, "apply", real)
    terminal.prompts.clear()
    terminal.answers = []
    assert batch(standard) == 0
    assert terminal.prompts == []  # what was accepted is not asked again
    assert not any(active(standard, rid) for rid, _ in made)
    commits = head(standard)
    assert batch(standard) == 0 and head(standard) == commits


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
    text = "\n".join(review_batch.describe(row))
    assert "New wording: New words." in text and "not accept it" in text
    found = review_batch.Waiting(rows=[row])
    terminal.answers = ["1", "reject 1"]
    accept, reject, statement = review_batch.ask(found)
    assert (accept, reject, statement) == ([], [row], None)
    assert not any("Accept which" in p for p in terminal.prompts)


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


def test_it_needs_a_person_at_a_terminal(standard, capsys, monkeypatch):
    rid, _ = retraction(standard, 1)
    monkeypatch.setattr(person, "ask", lambda prompt: pytest.fail("asked without a terminal"))
    before = head(standard)
    assert batch(standard) != 0
    assert "needs a person at an interactive terminal" in capsys.readouterr().err
    assert head(standard) == before


@pytest.mark.parametrize("extra", [["RUN"], ["--accept", "a"], ["--queue"], ["--format", "json"],
                                   ["--statement", "a=b"], ["--outcomes"]], ids=lambda e: e[0])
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


@pytest.mark.parametrize("text,numbers", [("", []), ("1 3-5, 7", [1, 3, 4, 5, 7]), (" 2,1 ", [1, 2])])
def test_numbers(text, numbers):
    assert review_batch.parse_numbers(text, 8) == numbers
