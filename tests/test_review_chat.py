"""A click on a question Tend wrote records decisions, and nothing else in
the chat does (DESIGN decision 56)."""
from __future__ import annotations

import copy
import io
import json
from datetime import timedelta

import pytest

from tendmemory import config as cfg
from tendmemory import curate as cur
from tendmemory import person, proposals, review, review_batch, review_chat
from tendmemory.cli import EXIT_PERSON, EXIT_REFUSED, main
from tendmemory.store import Store, StoreError

from conftest import basic_input, git
from test_review_batch import active, head, retraction

SID = "session-one"


@pytest.fixture(autouse=True)
def in_session(monkeypatch):
    monkeypatch.setenv("TENDMEM_SESSION", SID)
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    monkeypatch.setattr(person, "ask", lambda prompt: pytest.fail("asked at a terminal"))


class Chat:
    """The parts of a Claude Code session: an agent's commands and questions,
    and the client that shows a question and fills in what the person clicked."""

    def __init__(self, store, monkeypatch, capsys):
        self.store, self.monkeypatch, self.capsys, self.calls = store, monkeypatch, capsys, 0

    def run(self, *args):
        self.capsys.readouterr()
        code = main(["--store", str(self.store.root)] + list(args))
        out = self.capsys.readouterr()
        return code, out.out + out.err

    def hook(self, event, **data):
        data = dict({"session_id": SID, "hook_event_name": event, "tool_name": "AskUserQuestion"}, **data)
        raw = io.BytesIO(json.dumps(data, ensure_ascii=False).encode("utf-8"))
        self.monkeypatch.setattr("sys.stdin", io.TextIOWrapper(raw, encoding="cp1252"))
        code, out = self.run("adapter", "claude-code-question")
        assert code == 0
        return json.loads(out) if out else None

    def ask(self, text=review_chat.REVIEW, header="Tend", **extra):
        """The question the person would see, or the reason it is not shown."""
        self.calls += 1
        given = {"questions": [{"question": text, "header": header, "multiSelect": False,
                                "options": [{"label": "A", "description": "a"}, {"label": "B", "description": "b"}]}]}
        out = self.hook("PreToolUse", tool_use_id="call-%d" % self.calls, tool_input=given, **extra)
        if out is None:
            return None
        out = out["hookSpecificOutput"]
        if out["permissionDecision"] == "deny":
            return out["permissionDecisionReason"]
        assert out["permissionDecision"] == "ask"
        questions = out["updatedInput"]["questions"]
        return questions if len(questions) > 1 else questions[0]

    def click(self, questions, *labels, call=None, more=None, **extra):
        """Click the first button of every question, or the labels given."""
        questions = questions if isinstance(questions, list) else [questions]
        labels = labels or [q["options"][0]["label"] for q in questions]
        answers = {q["question"]: label for q, label in zip(questions, labels) if label}
        data = {"tool_use_id": call or "call-%d" % self.calls,
                "tool_input": {"questions": questions, "answers": answers},
                "tool_response": dict({"questions": questions, "answers": answers}, **more or {})}
        out = self.hook("PostToolUse", **{**data, **extra})
        assert out["systemMessage"] in out["hookSpecificOutput"]["additionalContext"]
        return out["systemMessage"]

    def turn_on(self):
        assert self.run("config", "set", "chat_approval", "on")[0] == 0
        said = self.click(self.ask(review_chat.TURN_ON))
        self.store.config, self.store.config_warning = self.store._load_config()
        return said

    def choose(self, *args):
        assert self.run("review", "--chat")[0] == 0
        code, out = self.run("review", "--chat", *args)
        assert code == 0, out
        return self.ask()


@pytest.fixture
def off(standard, monkeypatch, capsys):
    return Chat(standard, monkeypatch, capsys)


@pytest.fixture
def chat(off):
    assert "is on for this memory store" in off.turn_on()
    return off


def test_one_click_withdraws_seven_and_rejects_one(chat):
    store = chat.store
    for n in range(8):
        retraction(store, n)
    _, listed = chat.run("review", "--chat")
    order = [row.item["target"] for row in review_batch.waiting(store).rows]
    question = chat.choose("--accept", "1-3", "--accept", "5-8", "--reject", "4")
    assert question["options"][0]["label"] == "Withdraw 7 memories and reject 1 proposed change"
    assert question["options"][1]["label"] == "Not now" and question["header"] == "Tend"
    assert len(question["question"]) <= review_chat.MAX_TEXT
    for n in range(8):
        for text in (listed, question["question"]):
            assert "Memory: Fact %d." % n in text and "Reason given: Old fact %d." % n in text
    said = chat.click(question)
    assert "Applied 7 accepted changes." in said and "Rejected 1 change." in said
    assert said.count("Withdrawn: Fact") == 7 and said.count("Rejected: Fact") == 1
    assert [active(store, rid) for rid in order] == [n == 3 for n in range(8)]
    assert git(store.root, "log", "--format=%B").count("via: chat") == 9  # turning it on, and eight runs
    assert not git(store.root, "status", "--porcelain").strip() and not store.lint().errors


def test_what_the_person_clicked_is_kept_as_their_statement(chat):
    run = retraction(chat.store, 1)[1]
    question = chat.choose("--accept", "1")
    chat.click(question)
    [(_, _, decision)] = proposals.load_run(chat.store, run)["decisions"]
    assert [s["text"] for s in decision["statements"].values()] == ["Withdraw 1 memory"]
    assert "[decision 1 | confirmed by a click in the chat]" in review.show(chat.store, run)


def test_a_review_shows_a_terminal_decision_as_one(standard):
    run = retraction(standard, 1)[1]
    assert "[decision" not in review.show(standard, run)
    review.decide(standard, run, reject=["retract-001"], person=lambda *a: None)
    assert "[decision 1 | confirmed at a terminal]" in review.show(standard, run)


# ------------------------------------------------------------ turning it on


def test_off_until_the_person_clicks(off):
    rid, _ = retraction(off.store, 1)
    before = head(off.store)
    assert "chat_approval" not in cfg.risks_on(off.store.config)
    code, out = off.run("review", "--chat")
    assert code == EXIT_REFUSED and "is off" in out
    assert "is off" in off.ask() and "nobody asked to turn it on" in off.ask(review_chat.TURN_ON)
    assert head(off.store) == before and active(off.store, rid)


def test_an_agent_can_ask_for_it_but_its_commands_do_not_turn_it_on(off):
    code, out = off.run("config", "set", "chat_approval", "on")
    assert code == 0 and review_chat.TURN_ON in out and "pending" in out
    request = Store(off.store.root).config["pending"][0]["id"]
    assert off.run("config", "confirm", request, "--confirm-as-person")[0] == EXIT_PERSON
    path = off.store.root / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8") + "chat_approval: true\n", encoding="utf-8")
    assert not cfg.chat_approval(Store(off.store.root).config)


@pytest.mark.parametrize("label", ["Not now", "", "yes", "turn it on"])
def test_any_other_answer_leaves_it_off(off, label):
    off.run("config", "set", "chat_approval", "on")
    question = off.ask(review_chat.TURN_ON)
    assert "weaker check than the terminal" in question["question"]
    assert "Nothing was recorded" in off.click(question, label)
    assert "not a question Tend asked" in off.click(question)
    assert not cfg.chat_approval(Store(off.store.root).config)


def test_a_click_confirms_no_other_setting(off):
    store = off.store
    other = store.config_change("curation.proposals", "50")
    assert other["status"] == "pending"
    assert "nobody asked" in off.ask(review_chat.TURN_ON)
    with pytest.raises(StoreError, match="confirmed at a terminal"):
        store.confirm_chat_approval(other["request_id"], store._config_digest())


def test_settings_that_changed_since_the_question_are_refused(off):
    off.run("config", "set", "chat_approval", "on")
    question = off.ask(review_chat.TURN_ON)
    off.run("config", "set", "curation.proposals", "3")
    assert "settings changed" in off.click(question)
    assert not cfg.chat_approval(Store(off.store.root).config)


def test_turning_it_off_needs_nobody_and_stops_an_open_question(chat):
    rid, _ = retraction(chat.store, 1)
    question = chat.choose("--accept", "1")
    assert "chat_approval" in cfg.risks_on(chat.store.config)
    assert chat.store.config_change("chat_approval", "off")["status"] == "applied"
    assert "is off" in chat.click(question) and active(chat.store, rid)


def test_only_a_true_value_turns_it_on():
    base = cfg.default_config()
    for value in ("true", 1, None, "on"):
        assert not cfg.chat_approval(dict(base, chat_approval=value))
    assert cfg.shape_problems(dict(base, chat_approval="on"))
    assert cfg.loosening_reasons(base, dict(base, chat_approval=True))
    assert not cfg.loosening_reasons(dict(base, chat_approval=True), base)


# ------------------------------------------------------------ the question


def test_other_questions_and_tools_are_left_alone_without_opening_the_store():
    def closed():
        pytest.fail("opened the store")

    question = {"question": review_chat.REVIEW, "header": "Color", "options": []}
    for event in ("PreToolUse", "PostToolUse"):
        for data in ({"tool_name": "AskUserQuestion", "tool_input": {"questions": [question]}},
                     {"tool_name": "Bash", "tool_input": {"questions": [dict(question, header="Tend")]}},
                     {"tool_name": "AskUserQuestion", "tool_input": "Tend"}, {}):
            assert review_chat.hook(closed, dict(data, hook_event_name=event)) is None
    assert review_chat.hook(closed, {"hook_event_name": "Stop"}) is None


def test_an_agent_cannot_word_or_answer_a_question_headed_tend(chat):
    retraction(chat.store, 1)
    chat.choose("--accept", "1")
    for header in ("Tend", " tend "):
        assert "is Tend's" in chat.ask("Is this fine?", header=header)
    own = {"question": review_chat.REVIEW, "header": "Tend", "options": []}
    for given in ({"questions": [own], "answers": {review_chat.REVIEW: "yes"}},
                  {"questions": [own, dict(own, header="Other")]}):
        out = chat.hook("PreToolUse", tool_use_id="x", tool_input=given)["hookSpecificOutput"]
        assert out["permissionDecision"] == "deny" and "on its own" in out["permissionDecisionReason"]
    assert "subagent" in chat.ask(agent_id="a1")


def test_nothing_is_asked_before_the_agent_passes_on_a_choice(chat):
    retraction(chat.store, 1)
    assert "nothing is chosen" in chat.ask()
    chat.run("review", "--chat")
    assert "nothing is chosen" in chat.ask()


@pytest.mark.parametrize("args, why", [
    (["--accept", "3"], "not a number from the list"), (["--accept", "x"], "not a number"),
    (["--accept", ""], "name the numbers"), (["--accept", "1", "--reject", "1"], "in both"), (["--accept", "1", "--accept", "1"], "there twice")])
def test_a_choice_that_is_not_on_the_list_is_refused(chat, args, why):
    for n in range(2):
        retraction(chat.store, n)
    chat.run("review", "--chat")
    code, out = chat.run("review", "--chat", *args)
    assert code == EXIT_REFUSED and why in out and "nothing is chosen" in chat.ask()


def test_a_long_list_is_split_and_each_button_covers_its_own_part(chat, monkeypatch):
    for n in range(6):
        retraction(chat.store, n)
    rows = review_batch.waiting(chat.store).rows
    whole = chat.choose("--accept", "1-5", "--reject", "6")
    monkeypatch.setattr(review_chat, "MAX_TEXT", len(whole["question"]) // 2)
    questions = chat.ask()  # a card that was closed can be asked again
    assert 2 <= len(questions) <= 4 and len({q["question"] for q in questions}) == len(questions)
    assert all(len(q["question"]) <= review_chat.MAX_TEXT for q in questions)
    for n in range(6):
        assert sum("Memory: Fact %d." % n in q["question"] for q in questions) == 1
    said = chat.click(questions, questions[0]["options"][0]["label"], *["Not now"] * (len(questions) - 1))
    assert "The rest is still waiting." in said
    first = [row for row in rows if "Memory: %s" % row.record["claim"] in questions[0]["question"]]
    assert 0 < len(first) < 5 and "Applied %d" % len(first) in said
    for row in rows:
        assert active(chat.store, row.item["target"]) == (row not in first)
    assert len(review_batch.waiting(chat.store).rows) == 6 - len(first)


def test_proposals_that_read_the_same_take_a_click_each(chat, monkeypatch):
    made = [chat.store.capture(basic_input(claim="Same.", subject="test/same-%d" % n)).id for n in range(2)]
    for rid in made:
        cur.retract(chat.store, rid, "withdrawn", reason="Old.")
    one = review_chat.describe
    monkeypatch.setattr(review_chat, "describe", lambda row: [t for t in one(row) if not t.startswith("About: ")])
    chat.choose("--accept", "1-2")
    longest = len(chat.ask()["question"])
    monkeypatch.setattr(review_chat, "MAX_TEXT", longest - 5)
    questions = chat.ask()
    assert len(questions) == 2 and questions[0]["question"] != questions[1]["question"]
    assert "Applied 1 accepted change." in chat.click(questions, questions[0]["options"][0]["label"], "Not now")
    assert sorted(active(chat.store, rid) for rid in made) == [False, True]


def test_questions_that_read_the_same_are_not_shown(chat, monkeypatch):
    for n in range(2):
        retraction(chat.store, n)
    chat.choose("--accept", "1-2")
    monkeypatch.setattr(review_chat, "MAX_TEXT", 150)
    monkeypatch.setattr(review_chat, "_text", lambda group, blocks: "Same?" + " " * (0 if len(blocks) < 2 else 150))
    assert "would read the same" in chat.ask()


def test_rejecting_an_addition_says_it_is_not_added(monkeypatch):
    item = {"id": "a", "action": "add", "target": "new", "record": {"claim": "Added.", "subject": "test/new"}}
    row = review_batch.Row("run", item, "d", None, None, ["claim: Added."])
    monkeypatch.setattr(review_chat, "_rows", lambda store, draft: ([], [row]))
    [question], _ = review_chat._review_questions(None, {})
    assert "1. Reject this, so it is not added: Add a memory\n   claim: Added." in question["question"]


@pytest.mark.parametrize("side", ["--accept", "--reject"])
def test_a_memory_that_changes_right_before_the_write_stops_it(chat, monkeypatch, side):
    rid, _ = retraction(chat.store, 1)
    question, real, before = chat.choose(side, "1"), review_batch.check, head(chat.store)

    def check(store, rows):
        real(store, rows)
        monkeypatch.setattr(review, "preview_record", lambda *a: {"claim": "Another."})

    monkeypatch.setattr(review_batch, "check", check)
    assert "changed after it was shown" in chat.click(question)
    assert head(chat.store) == before and active(chat.store, rid)


@pytest.mark.parametrize("side", ["--accept", "--reject"])
def test_a_warning_that_appears_right_before_the_write_stops_it(chat, monkeypatch, side):
    rid, _ = retraction(chat.store, 1)
    question, real, before = chat.choose(side, "1"), review_batch.check, head(chat.store)

    def check(store, rows):
        real(store, rows)
        monkeypatch.setattr(review, "delivery_warning", lambda *a, **k: "Startup impact: new")

    monkeypatch.setattr(review_batch, "check", check)
    assert "a warning you were not shown: Startup impact: new" in chat.click(question)
    assert head(chat.store) == before and active(chat.store, rid)


def test_turning_it_off_right_before_the_write_stops_it(chat, monkeypatch):
    rid, _ = retraction(chat.store, 1)
    question, real = chat.choose("--accept", "1"), review_batch.check
    monkeypatch.setattr(review_batch, "check",
                        lambda store, rows: (real(store, rows), store.config_change("chat_approval", "off")))
    assert "was turned off" in chat.click(question) and active(chat.store, rid)


def test_two_changes_to_one_memory_can_be_split_between_questions(chat, monkeypatch):
    rid, _ = retraction(chat.store, 1)
    cur.retract(chat.store, rid, "never_true", reason="Again.")
    whole = chat.choose("--accept", "1", "--reject", "2")
    monkeypatch.setattr(review_chat, "MAX_TEXT", len(whole["question"]) - 5)
    questions = chat.ask()
    said = chat.click(questions)
    assert len(questions) == 2 and "Applied 1 accepted change." in said and "Rejected 1 change." in said
    assert not active(chat.store, rid)


def test_two_changes_to_one_memory_can_be_decided_together(chat):
    rid, _ = retraction(chat.store, 1)
    cur.retract(chat.store, rid, "never_true", reason="Again.")
    question = chat.choose("--accept", "1", "--reject", "2")
    assert "2. Reject this change, so it is not made: Withdraw this memory" in question["question"]
    said = chat.click(question)
    assert "Applied 1 accepted change." in said and "Rejected 1 change." in said and not active(chat.store, rid)


def test_too_much_for_one_card_is_refused(chat, monkeypatch):
    for n in range(5):
        retraction(chat.store, n)
    chat.run("review", "--chat")
    longest = len(chat.choose("--accept", "1")["question"])
    chat.run("review", "--chat")
    monkeypatch.setattr(review_chat, "MAX_TEXT", longest + 5)
    code, out = chat.run("review", "--chat", "--accept", "1-5")
    assert code == EXIT_REFUSED and "too much to read" in out
    monkeypatch.setattr(review_chat, "MAX_TEXT", longest - 5)
    assert "too much to read" in chat.run("review", "--chat", "--accept", "1")[1]


@pytest.mark.parametrize("item, text", [
    ({"action": "merge", "survivor": "keep-me-1"}, "Keep this memory instead: keep-me-1"),
    ({"action": "down_weight", "factor": 0.25}, "New rank factor (1 is unchanged): 0.25")])
def test_the_list_says_what_a_change_it_can_only_reject_would_do(monkeypatch, item, text):
    monkeypatch.setattr(review, "delivery_warning", lambda *a, **k: None)
    assert review_batch._details(None, item, "run", None) == [text]
    assert "  " + text in review._render_item(None, item, None, False, "run", None)  # and in tendmem review RUN


def test_what_a_batch_cannot_accept_the_chat_cannot_either(chat, monkeypatch):
    rid, _ = retraction(chat.store, 1)
    monkeypatch.setattr(review_batch.Row, "why_not", property(lambda self: "it is marked for a review of its own"))
    chat.run("review", "--chat")
    code, out = chat.run("review", "--chat", "--accept", "1")
    assert code == EXIT_REFUSED and "cannot be accepted in the chat: it is marked" in out
    assert "Rejected 1 change." in chat.click(chat.choose("--reject", "1")) and active(chat.store, rid)


# ------------------------------------------------------------ the answer


@pytest.mark.parametrize("label", ["Not now", "", "yes", "Withdraw 2 memories", "withdraw 1 memory"])
def test_anything_but_the_button_records_nothing(chat, label):
    rid, _ = retraction(chat.store, 1)
    question, before = chat.choose("--accept", "1"), head(chat.store)
    assert chat.click(question, label).startswith("Nothing was recorded")
    assert "not a question Tend asked" in chat.click(question)
    assert head(chat.store) == before and active(chat.store, rid)


def test_an_answer_counts_once_and_only_for_the_question_tend_wrote(chat):
    rid, _ = retraction(chat.store, 1)
    question, before = chat.choose("--accept", "1"), head(chat.store)
    for extra in ({"call": "another"}, {"session_id": "another"}, {"session_id": "../" + SID}, {"session_id": None},
                  {"agent_id": "a1"}):
        assert chat.click(question, **extra).startswith("Nothing was recorded")
    other = copy.deepcopy(question)
    other["question"] = "Pick a color?"
    assert "not the one Tend wrote" in chat.click(other)
    assert head(chat.store) == before and active(chat.store, rid)
    question = chat.choose("--accept", "1")
    assert "Applied 1" in chat.click(question)
    assert "not a question Tend asked" in chat.click(question)


@pytest.mark.parametrize("more", [{"afkTimeoutMs": 60000}, {"response": "yes do it"}])
def test_a_card_that_closed_by_itself_or_got_another_reply_records_nothing(chat, more):
    rid, _ = retraction(chat.store, 1)
    question = chat.choose("--accept", "1")
    assert "without a click" in chat.click(question, more=more) and active(chat.store, rid)


@pytest.mark.parametrize("response", [None, "Withdraw 1 memory", {}, {"answers": {}}, []])
def test_a_response_of_another_shape_records_nothing(chat, response):
    rid, _ = retraction(chat.store, 1)
    question = chat.choose("--accept", "1")
    assert chat.click(question, tool_response=response).startswith("Nothing was recorded")
    assert active(chat.store, rid)


def test_a_later_list_cannot_move_an_open_question_to_something_else(chat):
    first, _ = retraction(chat.store, 1)
    question = chat.choose("--accept", "1")
    second, _ = retraction(chat.store, 2)
    chat.run("review", "--chat")
    assert "Nothing was recorded" in chat.click(question)
    assert active(chat.store, first) and active(chat.store, second)


@pytest.mark.parametrize("side", ["--accept", "--reject"])
def test_a_change_since_the_question_stops_every_item(chat, monkeypatch, side):
    store = chat.store
    made = [retraction(store, n) for n in range(2)]
    [_, last] = review_batch.waiting(store).rows

    def refused(change, why):
        question = chat.choose(side, "1-2")
        with monkeypatch.context() as patch:
            change(patch)
            before = head(store)
            assert why in chat.click(question)
            assert head(store) == before and all(active(store, rid) for rid, _ in made)

    real, preview = review.delivery_warning, review.preview_record
    refused(lambda p: p.setattr(review, "delivery_warning", lambda s, item, *a, **k: "Startup impact: new"
                                if item["target"] == last.item["target"] else real(s, item, *a, **k)), "a warning changed")
    refused(lambda p: p.setattr(review, "preview_record", lambda s, rid, sha: None
                                if rid == last.item["target"] else preview(s, rid, sha)),
            "cannot be shown here" if side == "--accept" else "changed since the question")
    refused(lambda p: review.decide(store, last.run, reject=[last.id], person=lambda *a: None),
            "changed or was decided")


def test_an_old_question_is_refused(chat):
    rid, _ = retraction(chat.store, 1)
    question = chat.choose("--accept", "1")
    state = review_chat._load(chat.store, SID)
    state["asked"]["at"] = (review_chat._now(chat.store) - timedelta(hours=25)).isoformat()
    review_chat._save(chat.store, SID, state)
    assert "more than a day old" in chat.click(question) and active(chat.store, rid)


def test_a_failure_partway_says_so_and_names_the_command_that_finishes(chat, monkeypatch):
    made = [retraction(chat.store, n) for n in range(2)]
    broken = review_batch.waiting(chat.store).rows[1].run
    question, real = chat.choose("--accept", "1-2"), review.apply

    def apply(store, run, sha):
        if run == broken:
            raise StoreError("the disk is full")
        return real(store, run, sha)

    with monkeypatch.context() as patch:
        patch.setattr(review, "apply", apply)
        said = chat.click(question)
    assert "Applied 1 accepted change." in said and "Accepted, not applied yet" in said
    assert said.count("Withdrawn: ") == 1
    _, listed = chat.run("review", "--chat")
    [command] = [text.split() for text in listed.splitlines() if text.strip().startswith("tendmem apply " + broken)]
    assert chat.run(*command[1:])[0] == 0
    assert not any(active(chat.store, rid) for rid, _ in made)


def test_chat_goes_only_with_its_own_options_and_needs_a_session(chat, monkeypatch):
    for extra in (["--batch"], ["some-run"], ["--confirm-as-person"], ["--queue"], ["--acknowledge", "1"],
                  ["--statement", "a=b"]):
        assert chat.run("review", "--chat", *extra)[0] == EXIT_REFUSED
    assert chat.run("review", "--batch", "--accept", "1")[0] == EXIT_REFUSED
    monkeypatch.delenv("TENDMEM_SESSION")
    for args in ([], ["--accept", "1"]):
        code, out = chat.run("review", "--chat", *args)
        assert code == EXIT_REFUSED and "works in a Claude Code session" in out
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    assert chat.run("review", "--chat")[0] == 0


def test_a_hidden_memory_that_changes_before_the_click_is_not_rejected(chat):
    rid, _ = retraction(chat.store, 1)
    _, path = chat.store._record_path(rid)

    def edit():
        path.write_text(path.read_text(encoding="utf-8") + "\nAn edit.\n", encoding="utf-8", newline="\n")
        git(chat.store.root, "commit", "-q", "-am", "test: edit")

    edit()
    question = chat.choose("--reject", "1")
    assert "its text cannot be shown here" in question["question"]
    edit()
    before = head(chat.store)
    assert "changed since the question" in chat.click(question) and head(chat.store) == before
    assert "Rejected 1 change." in chat.click(chat.choose("--reject", "1"))


def test_an_error_between_questions_names_the_ones_left(chat, monkeypatch):
    [retraction(chat.store, n) for n in range(3)]
    monkeypatch.setattr(review_chat, "MAX_TEXT", len(chat.choose("--accept", "1")["question"]) + 45)
    questions = chat.choose("--accept", "1-3")
    rows = review_batch.waiting(chat.store).rows
    assert len(questions) == 3
    real, calls = review_chat.record, []

    def then_a_bug(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("a bug")
        return real(*args, **kwargs)

    monkeypatch.setattr(review_chat, "record", then_a_bug)
    said = chat.click(questions)
    assert "Applied 1 accepted change." in said and "a bug" in said
    assert [("Not reached: %s in %s." % (row.id, row.run)) in said for row in rows] == [False, True, True]


def test_an_error_in_the_first_question_names_every_one_clicked(chat, monkeypatch):
    [retraction(chat.store, n) for n in range(3)]
    monkeypatch.setattr(review_chat, "MAX_TEXT", len(chat.choose("--accept", "1")["question"]) + 45)
    questions = chat.choose("--accept", "1-3")
    rows, before = review_batch.waiting(chat.store).rows, head(chat.store)

    def a_bug(*args, **kwargs):
        raise RuntimeError("a bug")

    monkeypatch.setattr(review_chat, "record", a_bug)
    said = chat.click(questions)
    assert "a bug" in said and head(chat.store) == before
    assert all(("Not reached: %s in %s." % (row.id, row.run)) in said for row in rows)
