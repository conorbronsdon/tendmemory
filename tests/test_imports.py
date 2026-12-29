"""Preview first. Imported values enter through the normal inbox gates."""
import json
import os
import random
import subprocess
import sys
from pathlib import Path
import pytest

from conftest import git
from tendmemory import cli, history, imports, inbox, person
from tendmemory.credentials import find_credentials
from tendmemory.reader import SourceRoot
from tendmemory.sdk import Memory
from tendmemory.spans import span_digest
from tendmemory.store import Store, StoreError


def run(store, monkeypatch, capsys, path, *options, code=0):
    monkeypatch.setattr(cli, "_store", lambda args: store)
    assert cli.main(["import", path, "--json", *options]) == code
    out, err = capsys.readouterr()
    return json.loads(out) if out else err


def test_preview_stage_apply_and_repeat(sstore, src, monkeypatch, capsys):
    path = src / "notes.md"
    path.write_bytes(b"# Team\r\n- Builds use make.\r\n- Deploys need approval.\r\n")
    head = git(sstore.root, "rev-parse", "HEAD")
    preview = run(sstore, monkeypatch, capsys, path.name)
    assert [i["claim"] for i in preview["items"]] == ["Builds use make.", "Deploys need approval."]
    assert preview["ready"] == 2 and preview["held"] == 0
    assert not inbox.pending(sstore) and git(sstore.root, "rev-parse", "HEAD") == head
    staged = run(sstore, monkeypatch, capsys, path.name, "--stage", preview["sha256"], "--item", "2")
    [name] = inbox.pending(sstore)
    assert staged["staged"] == [{"item": 2, "draft": name}] and staged["contradiction_checks"] == "off"
    assert not list(sstore.iter_eligible())
    plan = inbox.show(sstore, name)
    record = plan["record"]
    assert record["authority"] == record["sources"][0]["authority"] == "untrusted"
    assert record["stance"] == "reported" and "confirmation" not in record
    assert plan["selected_spans"] == ["- Deploys need approval."]
    monkeypatch.setattr(person, "show", lambda _: None)
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.rsplit("Type ", 1)[1].split(" to confirm")[0])
    inbox.apply(sstore, name, plan["review_sha256"], True)
    assert sstore.get(record["id"]).record["authority"] == "untrusted"
    again = run(sstore, monkeypatch, capsys, path.name)
    assert again["ready"] == 1 and again["items"][1]["state"] == "duplicate"
    assert not sstore.lint().errors


def test_changed_source_and_stale_preview(sstore, src, monkeypatch, capsys):
    path = src / "notes.md"
    path.write_text("First value.", encoding="utf-8")
    preview = run(sstore, monkeypatch, capsys, path.name)
    path.write_text("Next value.", encoding="utf-8")
    assert "changed" in run(sstore, monkeypatch, capsys, path.name, "--stage", preview["sha256"], code=1)
    assert not inbox.pending(sstore)
    preview = run(sstore, monkeypatch, capsys, path.name)
    run(sstore, monkeypatch, capsys, path.name, "--stage", preview["sha256"])
    path.write_text("Last value.", encoding="utf-8")
    with pytest.raises(StoreError):
        inbox.show(sstore, inbox.pending(sstore)[0])


def test_mixed_directory(sstore, src, monkeypatch, capsys):
    folder = src / "notes"
    folder.mkdir()
    (folder / "AGENTS.md").write_text("Always run the tests.", encoding="utf-8")
    (folder / "CLAUDE.md").write_text("# Rules\nDo not drop data.", encoding="utf-8")
    (folder / "memo.md").write_text("---\nname: Build\n---\n# Notes\nBuilds use make.\n\n"
                                   "Builds use make.\n\n```\nrm example\n```\n", encoding="utf-8")
    (folder / "other.txt").write_text("Not selected", encoding="utf-8")
    plan = run(sstore, monkeypatch, capsys, "notes")
    assert [i["state"] for i in plan["items"]] == ["rule", "rule", "ready", "duplicate"]
    assert plan["ready"] == 1
    assert "rm example" not in str(plan) and "Not selected" not in str(plan)
    assert "Always run" not in str(plan) and "drop data" not in str(plan)
    assert all(i["claim"] is None and "quote" not in i for i in plan["items"] if i["state"] != "ready")
    assert "ready" in run(sstore, monkeypatch, capsys, "notes", "--stage", plan["sha256"], "--item", "1", code=1)
    assert not inbox.pending(sstore)


def test_foreign_json_drops_provenance(sstore, src, monkeypatch, capsys):
    data = {"memories": ["The project uses a blue theme.", {"memory": "Meeting day is Thursday.",
             "authority": "principal_statement", "confirmation": {"by": "ignored"}, "hot": True}]}
    (src / "saved.json").write_text(json.dumps(data), encoding="utf-8")
    plan = run(sstore, monkeypatch, capsys, "saved.json")
    assert plan["ready"] == 2 and "ignored" not in str(plan)
    run(sstore, monkeypatch, capsys, "saved.json", "--stage", plan["sha256"])
    drafts = [inbox.show(sstore, name)["record"] for name in inbox.pending(sstore)]
    assert len(drafts) == 2
    for record in drafts:
        assert record["authority"] == "untrusted" and "confirmation" not in record and not record.get("retrieval")


def test_mcp_observations_and_relations(sstore, src, monkeypatch, capsys):
    lines = [{"type": "entity", "name": "Build", "entityType": "Task", "observations": ["Uses make", "Runs nightly"]},
             {"type": "relation", "from": "Build", "to": "Package", "relationType": "requires"}]
    (src / "graph.jsonl").write_text("\n".join(map(json.dumps, lines)), encoding="utf-8")
    plan = run(sstore, monkeypatch, capsys, "graph.jsonl")
    assert plan["ready"] == 3
    run(sstore, monkeypatch, capsys, "graph.jsonl", "--stage", plan["sha256"])
    rows = [inbox.show(sstore, name) for name in inbox.pending(sstore)]
    assert len(rows) == 3 and all(r["record"]["authority"] == "untrusted" for r in rows)
    assert any("requires" in r["record"]["claim"] for r in rows)


@pytest.mark.parametrize("name", ["../other.md", "missing.md", ".git/config", "/tmp/local.md", "https://example.com"])
def test_only_local(sstore, name, monkeypatch, capsys):
    run(sstore, monkeypatch, capsys, name, code=1)
    assert not inbox.pending(sstore)


@pytest.mark.parametrize("text", ["email: joe@example.org", "password=longlongvalue", "Bad\\u0040example.org"])
def test_no_private_values_in_preview_or_git(sstore, src, monkeypatch, capsys, text):
    path = src / "notes.json"
    path.write_text('["' + text + '"]', encoding="utf-8")
    output = run(sstore, monkeypatch, capsys, path.name, code=1)
    assert text not in output and "example.org" not in output
    assert not inbox.pending(sstore)


def test_partial_batch_and_retry(sstore, src, monkeypatch, capsys):
    path = src / "notes.md"
    path.write_text("- Already staged.\n- Retry me.\n- Last entry.", encoding="utf-8")
    plan = run(sstore, monkeypatch, capsys, path.name)
    capture = sstore.capture

    def interrupt(request, **kwargs):
        if request.claim == "Retry me.":
            raise StoreError("private details")
        return capture(request, **kwargs)

    monkeypatch.setattr(sstore, "capture", interrupt)
    result = run(sstore, monkeypatch, capsys, path.name, "--stage", plan["sha256"], code=cli.EXIT_PARTIAL)
    [draft] = inbox.pending(sstore)
    assert result["staged"] == [{"item": 1, "draft": draft}] and result["stopped_at"] == 2
    for private in ("private details", "Already staged", "Retry me", path.name):
        assert private not in str(result)

    monkeypatch.setattr(sstore, "capture", capture)
    assert "changed" in run(sstore, monkeypatch, capsys, path.name, "--stage", plan["sha256"], code=1)
    retry = run(sstore, monkeypatch, capsys, path.name)
    assert "Already staged" not in str(retry)
    assert retry["items"][0]["state"] == "duplicate"
    result = run(sstore, monkeypatch, capsys, path.name, "--stage", retry["sha256"])
    assert [r["item"] for r in result["staged"]] == [2, 3]
    assert len(inbox.pending(sstore)) == 3 and not list(sstore.iter_eligible())
    assert not sstore.lint().errors


def test_sdk_typed_selection_and_capture_off(sstore, src):
    memory = Memory(sstore.root, clock=sstore.clock)
    (src / "notes.json").write_text('["true", "Another."]', encoding="utf-8")
    plan = memory.preview_import(Path("notes.json"))
    for bad in ([1, 1], [1, 3], [True], [1.0], [[]], []):
        with pytest.raises(StoreError, match="distinct ready"):
            memory.stage_import("notes.json", confirm=plan["sha256"], items=bad)
    assert not memory.pending_drafts()
    result = memory.stage_import(Path("notes.json"), confirm=plan["sha256"], items=[1])
    [draft] = memory.pending_drafts()
    assert result == {"staged": [{"item": 1, "draft": draft}], "stopped_at": None}
    [source] = memory.review_draft(draft)["record"]["sources"]
    assert source["sha256"] == span_digest("true", json_string=True)
    assert "expected_sha256" not in source
    memory.capture_off()
    retry = memory.preview_import("notes.json")
    result = memory.stage_import("notes.json", confirm=retry["sha256"])
    assert result["stopped_at"] == 2 and not result["staged"]
    assert "capture is off" in result["reason"]
    assert memory.pending_drafts() == [draft]


def test_typed_value_changed_between_stage_preview_and_capture(sstore, src, monkeypatch):
    path = src / "notes.json"
    path.write_text('["true"]', encoding="utf-8")
    plan = imports.preview(sstore, path.name)
    capture = sstore.capture

    def swap(request, **kwargs):
        path.write_text('[true]', encoding="utf-8")
        return capture(request, **kwargs)

    monkeypatch.setattr(sstore, "capture", swap)
    result = imports.stage(sstore, path.name, plan["sha256"])
    assert result["stopped_at"] == 1 and not inbox.pending(sstore)


def test_import_obeys_new_config_on_existing_client(sstore, src):
    path = src / "notes.md"
    path.write_text("Build with make.", encoding="utf-8")
    plan = imports.preview(sstore, path.name)
    other = Store(sstore.root, clock=sstore.clock)
    other.config_change("modules.ui", False)
    with pytest.raises(StoreError, match="changed"):
        imports.stage(sstore, path.name, plan["sha256"])
    other.config_change("modules.import-restore", False)
    with pytest.raises(StoreError, match="import-restore module"):
        imports.preview(sstore, path.name)
    assert not inbox.pending(sstore)


def test_import_checks_configuration_at_capture(sstore, src, monkeypatch):
    path = src / "notes.md"
    path.write_text("Build with make.", encoding="utf-8")
    plan = imports.preview(sstore, path.name)
    capture = sstore.capture

    def disable(request, **kwargs):
        Store(sstore.root, clock=sstore.clock).config_change("modules.import-restore", False)
        return capture(request, **kwargs)

    monkeypatch.setattr(sstore, "capture", disable)
    result = imports.stage(sstore, path.name, plan["sha256"])
    assert result["stopped_at"] == 1 and not inbox.pending(sstore)


def test_limits_checked_before_writes(sstore, src, monkeypatch):
    folder = src / "notes"
    folder.mkdir()
    (folder / "a.md").write_text("- A\n- B\n", encoding="utf-8-sig")
    (folder / "b.md").write_text("- C\n", encoding="utf-8")
    with monkeypatch.context() as patch:
        patch.setattr(imports, "MAX_BYTES", 13)
        with pytest.raises(StoreError, match="2 MiB"):
            imports.preview(sstore, "notes")
    for name, reason in (("_MAX_FILES", "Markdown files"), ("_MAX_ITEMS", "entries")):
        with monkeypatch.context() as patch:
            patch.setattr(imports, name, 1)
            with pytest.raises(StoreError, match=reason):
                imports.preview(sstore, "notes")
    path = src / "many.json"
    path.write_text(json.dumps([f"Note {i}" for i in range(21)]), encoding="utf-8")
    plan = imports.preview(sstore, path.name)
    with pytest.raises(StoreError, match="at most 20"):
        imports.stage(sstore, path.name, plan["sha256"])
    assert not inbox.pending(sstore)


def test_markdown_fences_and_spans(sstore, src):
    path = src / "notes.md"
    path.write_text(
        "---\nlabel: hidden\n---  \n# Title\n- First note\n  continued.\n"
        "- ````python\nhidden\n```\nhidden\n`````\n"
        "> ~~~sh\n> hidden\n> ~~~~\n"
        "1. ```\nhidden\n- ```\nhidden\n```\n"
        "Last note.\n", encoding="utf-8")
    plan = imports.preview(sstore, path.name)
    assert "hidden" not in str(plan)
    assert [i["claim"] for i in plan["items"]] == ["First note continued.", "Last note."]
    assert plan["items"][0]["select"] == {"kind": "lines", "from": 5, "to": 6}
    assert plan["items"][0]["quote"] == "- First note\n  continued."
    path.write_text("Note.\n~~~\nhidden\n```", encoding="utf-8")
    with pytest.raises(StoreError, match="unterminated Markdown code fence"):
        imports.preview(sstore, path.name)


def test_preview_shows_complete_jsonl_evidence_on_a_single_safe_line(sstore, src, monkeypatch, capsys):
    path = src / "graph.jsonl"
    row = {"type": "entity", "name": "Task", "observations": ["Line\nNext\u202e"], "extra": "Also staged"}
    path.write_text(json.dumps(row, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(cli, "_store", lambda args: sstore)
    assert cli.main(["import", path.name]) == 0
    out, _ = capsys.readouterr()
    assert "Also staged" in out and "Evidence entering Git" in out
    assert "Line\\u000aNext\\u202e" in out and "\u202e" not in out
    assert not inbox.pending(sstore)


def test_private_or_history_metadata_withheld(sstore, src):
    path = src / "saved.json"
    for metadata in (r'"pass\u0077ord":"longpassword"', '"access_key":"longpassword"',
                     '"notice":' + json.dumps(history.NOT_EVIDENCE).replace("history", r"hist\u006fry")):
        path.write_text('{"memories":["Plain note"],' + metadata + '}', encoding="utf-8")
        with pytest.raises(StoreError) as refusal:
            imports.preview(sstore, path.name)
        assert "longpassword" not in str(refusal.value) and "Plain note" not in str(refusal.value)
    assert not inbox.pending(sstore)


def test_oversized_quotes_are_held_without_content(sstore, src):
    path = src / "graph.jsonl"
    data = {"type": "entity", "name": "Build", "observations": ["Short", "Small"], "metadata": "z" * 501}
    path.write_text(json.dumps(data), encoding="utf-8")
    plan = imports.preview(sstore, path.name)
    assert [i["state"] for i in plan["items"]] == ["split", "split"]
    assert "Build" not in str(plan) and "Short" not in str(plan) and "zz" not in str(plan)
    with pytest.raises(StoreError, match="distinct ready"):
        imports.stage(sstore, path.name, plan["sha256"])


@pytest.mark.parametrize("bad", ['[{"text": "Hidden", "text": "Other"}]', '[{"text":"Hidden","memory":"Other"}]',
                                 '["Hidden", NaN]', '[' * 3000, '["Hidden", "\\ud800"]'])
def test_invalid_document_is_rejected_as_a_whole(sstore, src, bad):
    path = src / "notes.json"
    path.write_text(bad, encoding="utf-8")
    with pytest.raises(StoreError) as refusal:
        imports.preview(sstore, path.name)
    assert "Hidden" not in str(refusal.value) and "Other" not in str(refusal.value)
    assert not inbox.pending(sstore)


def test_rejects_linked_source_files(sstore, src):
    path = src / "notes.md"
    path.write_text("Link target.", encoding="utf-8")
    try:
        (src / "linked.md").hardlink_to(path)
    except (NotImplementedError, OSError):
        pytest.skip("no hard links on this filesystem")
    with pytest.raises(StoreError, match="without links"):
        imports.preview(sstore, path.name)
    assert not inbox.pending(sstore)


def test_import_guide_in_a_new_store(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    project = tmp_path / "project"
    project.mkdir()
    (project / "notes.md").write_text("# Build\n- Build with make.\n- Release builds run on Friday.\n",
                                      encoding="utf-8")
    assert cli.main(["init", "memory", "--source-root", "../project"]) == 0
    capsys.readouterr()
    command = ["--store", "memory", "import", "notes.md"]
    assert cli.main(command) == 0
    out, _ = capsys.readouterr()
    assert "2 ready" in out and "Build with make." in out
    sha = out.split("--stage ")[1].split()[0]
    assert cli.main([*command, "--stage", sha, "--item", "1"]) == 0
    out, err = capsys.readouterr()
    on, plan = err.split("on with tendmem ")[1].strip().split(", then give your agent the plan from tendmem ")
    assert "from the store directory" in err
    with monkeypatch.context() as there:       # as printed, from the directory it names
        there.setenv("TENDMEM_STORE", str(tmp_path / "elsewhere"))
        there.chdir("memory")
        assert cli.main(on.split()) == 0 and cli.main(plan.split()) == 0
    capsys.readouterr()
    assert "From the store directory" in out and "inbox show" in out and "Build with make." not in out
    assert cli.main(["--store", "memory", "inbox", "list"]) == 0
    out, _ = capsys.readouterr()
    memory = Memory("memory")
    [draft] = memory.pending_drafts()
    assert draft in out
    assert memory.review_draft(draft)["selected_spans"] == ["- Build with make."]
    assert not memory.recall("Build").entries


def link(new, target):
    try:
        new.hardlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("no hard links here")


def note(kind=None, nested=False, body="Text.", name="a-note", description="What it says."):
    front = "name: %s\ndescription: %s\n" % (name, description)
    if kind:
        front += ("metadata:\n  type: %s\n" if nested else "type: %s\n") % kind
    return "---\n%s---\n%s\n" % (front, body)


def test_by_note_counts_rules_and_facts_past_the_import_limit(sstore, src, monkeypatch, capsys):
    folder = src / "memory"
    folder.mkdir()
    for n in range(40):
        (folder / ("rule-%02d.md" % n)).write_text(note("feedback", nested=n % 2), encoding="utf-8")
    for n, kind in enumerate(["project", "reference", "user"] * 5):
        (folder / ("fact-%02d.md" % n)).write_text(note(kind, body="One.\n\nTwo.\n\n- Three."), encoding="utf-8")
    (folder / "MEMORY.md").write_text("- [A](rule-00.md)\n- [B](fact-00.md)\n", encoding="utf-8")
    (folder / "CLAUDE.md").write_text("Always run tests.\n", encoding="utf-8")
    (folder / "plain.md").write_text("No frontmatter.\n", encoding="utf-8")
    (folder / "odd.md").write_text(note("[feedback]"), encoding="utf-8")
    (folder / "skip.txt").write_text("x", encoding="utf-8")
    (folder / ".hidden.md").write_text(note("user"), encoding="utf-8")
    head = git(sstore.root, "rev-parse", "HEAD")
    with pytest.raises(StoreError, match="at most 50"):
        imports.preview(sstore, "memory")
    report = run(sstore, monkeypatch, capsys, "memory", "--by-note")
    assert report["counts"] == {"rule": 41, "fact": 15, "untyped": 2, "index": 1, "withheld": 0}
    row, = [n for n in report["notes"] if n["source"] == "memory/rule-01.md"]
    kinds = [n["kind"] for n in report["notes"]]
    assert kinds == sorted(kinds, key=["rule", "fact", "untyped", "index"].index)
    assert row == {"source": "memory/rule-01.md", "kind": "rule", "type": "feedback", "name": "a-note",
                   "description": "What it says."}
    assert git(sstore.root, "rev-parse", "HEAD") == head and not inbox.pending(sstore)
    assert git(sstore.root, "status", "--porcelain") == ""
    assert cli.main(["import", "memory", "--by-note"]) == 0
    out = capsys.readouterr().out
    assert "41 rules, 15 facts, 2 with no known type. 1 index files skipped" in out
    assert "rule     feedback   memory/rule-01.md  a-note: What it says." in out
    assert "only lists notes" in run(sstore, monkeypatch, capsys, "memory", "--by-note", "--stage", "0" * 64, code=1)


@pytest.mark.parametrize("name, content", [
    ("mail.md", note("user", body="Write to dana@example.com.")),
    ("escaped.md", note("user", description='"dana\\u0040example.com"')),
    ("elsewhere.md", '---\nname: a\nowner:\n  - "dana\\u0040example.com"\n---\nText.\n'),
    ("repeated.md", '---\nname: "dana\\u0040example.com"\nname: Safe\n---\nText.\n'),
    ("equal.md", '---\ntrue: "dana\\u0040example.com"\nyes: safe\n---\nText.\n'),
    ("nested.md", '---\nname: a\nx:\n  "pass\\u0077ord": longpassword\n  password: {}\n---\nText.\n'),
    ("list.md", "---\nname: a\npassword:\n  - longpassword123\n---\nText.\n"),
    ("flow.md", "---\nname: a\napi_key: [first, longpassword123]\n---\nText.\n"),
    ("flow-back.md", "---\nname: a\napi_key: [longpassword123, last]\n---\nText.\n"),
    ("map.md", "---\nname: a\npassword:\n  old:\n    value: longpassword123\n---\nText.\n"),
    ("inner.md", "---\nname: a\nold:\n  - x: {password: [longpassword123]}\n---\nText.\n"),
    ("as-key.md", "---\nname: a\npassword:\n  longpassword123: old\n---\nText.\n"),
    ("listed-key.md", "---\nname: a\n? [old, password]\n: longpassword123\n---\nText.\n"),
    ("mixed.md", "---\nname: a\nk: &k [{note: x}, {deep: [longpassword123]}]\npassword: *k\n---\nText.\n"),
    ("binary.md", "---\nname: a\nowner: !!binary ZGFuYUBleGFtcGxlLmNvbQ==\n---\nText.\n"),
    ("dana@example.com.md", note("user")),
    ("key.md", note("project", body="AKIA" + "ABCDEFGHIJKLMNOP")),
    ("bytes.md", b"\xff\xfe"),
    ("broken.md", '---\nname: "dana\\u0040example.com"\ntype: feedback\nx: [\n---\nText.\n'),
    ("open.md", "---\nname: a\ntype: feedback\nText.\n"),
    ("fence.md", note("feedback", body="```sh\nmake\n")),
])
def test_by_note_counts_a_withheld_note_without_naming_it(sstore, src, monkeypatch, capsys, name, content):
    folder = src / "memory"
    folder.mkdir()
    (folder / "good.md").write_text(note("project"), encoding="utf-8")
    (folder / name).write_bytes(content if isinstance(content, bytes) else content.encode("utf-8"))
    report = run(sstore, monkeypatch, capsys, "memory", "--by-note")
    assert report["counts"]["withheld"] == 1 and report["counts"]["fact"] == 1
    text = json.dumps(report)
    assert name not in text and not [s for s in ("dana", "AKIA", "longpassword") if s in text]
    assert cli.main(["import", "memory", "--by-note"]) == 0
    shown = capsys.readouterr()
    assert "1 withheld." in shown.out and "Their names are not shown." in shown.out
    assert not [private for private in (name, "dana", "AKIA") if private in shown.out + shown.err]


def test_by_note_refuses_a_private_folder_name_without_repeating_it(sstore, src, monkeypatch, capsys):
    (src / "dana@example.com").mkdir()
    (src / "dana@example.com" / "one.md").write_text(note("project"), encoding="utf-8")
    monkeypatch.chdir(sstore.root)
    assert cli.main(["import", "dana@example.com", "--by-note"]) != 0
    shown = capsys.readouterr()
    assert "import withheld" in shown.err and "dana" not in shown.out + shown.err


def test_by_note_counts_the_bytes_it_reads(sstore, src, monkeypatch):
    folder = src / "memory"
    folder.mkdir()
    for name in ("one.md", "two.md"):
        (folder / name).write_text(note("project"), encoding="utf-8")
    monkeypatch.setattr(imports, "_MAX_NOTES_BYTES", 400)
    assert len(imports.survey(sstore, "memory")["notes"]) == 2  # the listed sizes fit
    real = SourceRoot.read

    def grown(root, name, *args):  # after every size was taken, so only the bytes read can tell
        (src / name).write_text(note("project", body="x" * 300), encoding="utf-8")
        return real(root, name, *args)

    monkeypatch.setattr(SourceRoot, "read", grown)
    with pytest.raises(StoreError, match="MiB in total"):
        imports.survey(sstore, "memory")


@pytest.mark.parametrize("opening, closing", [("---", "---  "), ("--- ", "...")])
def test_by_note_reads_every_delimiter_plain_import_does(sstore, src, opening, closing):
    folder = src / "memory"
    folder.mkdir()
    (folder / "one.md").write_text("%s\nname: a\ntype: feedback\n%s\nText.\n" % (opening, closing), encoding="utf-8")
    (one,) = imports.survey(sstore, "memory")["notes"]
    assert (one["kind"], one["name"]) == ("rule", "a")


def test_by_note_keeps_an_unknown_type_and_bounds_aliases(sstore, src):
    folder = src / "memory"
    folder.mkdir()
    (folder / "odd.md").write_text(note("preference"), encoding="utf-8")
    merges = ["m0: &m0 {k: v}"] + ["m%d: &m%d {<<: [*m%d, *m%d]}" % (n, n, n - 1, n - 1) for n in range(1, 60)]
    (folder / "merge.md").write_text("---\n%s\ntype: user\n---\nText.\n" % "\n".join(merges), encoding="utf-8")
    (folder / "quoted.md").write_text(note('" feedback "'), encoding="utf-8")
    layers = ["a0: &a0 [x, x]"] + ["a%d: &a%d [*a%d, *a%d]" % (n, n, n - 1, n - 1) for n in range(1, 60)]
    (folder / "deep.md").write_text("---\n%s\ntype: user\n---\nText.\n" % "\n".join(layers), encoding="utf-8")
    rule, fact, merged, odd = imports.survey(sstore, "memory")["notes"]
    assert (merged["source"], merged["kind"]) == ("memory/merge.md", "fact")
    assert (rule["kind"], rule["type"]) == ("rule", "feedback")
    assert (fact["source"], fact["kind"]) == ("memory/deep.md", "fact")
    assert (odd["kind"], odd["type"], odd["name"]) == ("untyped", "preference", "a-note")


def test_by_note_bounds_the_pairs_it_checks(sstore, src, monkeypatch):
    folder = src / "memory"
    folder.mkdir()
    # 150 keys, each over every key and value below it.
    deep = "".join("%sk%d:\n" % (" " * n, n) for n in range(150)) + " " * 150 + "end: x\n"
    (folder / "deep.md").write_text("---\n%s---\nText.\n" % deep, encoding="utf-8")
    assert imports.survey(sstore, "memory")["counts"]["untyped"] == 1
    checked, real = [], imports._check_text
    monkeypatch.setattr(imports, "_check_text", lambda text: (checked.append(text), real(text)))
    monkeypatch.setattr(imports, "_MAX_WORK", 20000)  # more than its length, less than its 11,325 pairs need
    assert len(deep) < 20000 and imports.survey(sstore, "memory")["counts"]["withheld"] == 1
    assert 150 < len(checked) < 5000


def test_by_note_never_parses_frontmatter_over_its_limit(sstore, src, monkeypatch):
    (src / "memory").mkdir()
    note = src / "memory" / "one.md"
    parsed, real = [], imports.yaml.compose
    monkeypatch.setattr(imports.yaml, "compose", lambda *a, **kw: (parsed.append(1), real(*a, **kw))[1])
    monkeypatch.setattr(imports, "_MAX_WORK", 1000)
    note.write_text("---\nname: a\n%s\n---\nText.\n" % ("#" * 1000), encoding="utf-8")
    assert imports.survey(sstore, "memory")["counts"]["withheld"] == 1 and not parsed
    # At the limit it is parsed, and a long note under short frontmatter is not refused.
    note.write_text("---\nname: a\n%s\n---\n%s\n" % ("#" * 992, "Text. " * 500), encoding="utf-8")
    assert imports.survey(sstore, "memory")["counts"]["untyped"] == 1 and parsed


# Each makes "password" or "api key" a mapping key: plain, escaped, tagged, an
# alias, or a list or mapping that YAML also allows as a key.
_KEYS = ("password", '"pass\\u0077ord"', "!x password", "*word", "[old, password]", "{old: password}",
         "{password: old}", "[[old], {a: [password]}]", "[api, key]", "{api: key}", "[[api], [key]]",
         "[*api, *key]", "&k%d [1, password]", "[null, password]")
_VALUES = ("longpassword123", '"long\\u0070assword123"', "!x longpassword123", "'longpassword123'", "123456789012",
           "*long", "&v%d longpassword123")
_ANCHORS = "anchors: [&word password, &api api, &key key, &long longpassword123]\n"


def _buried(rng, n):
    """One frontmatter with a secret-shaped key over a value: the key at a
    random depth, the value at a random depth below it."""
    def wrap(text):
        for _ in range(rng.randrange(5)):
            text = rng.choice(("[%s]", "[a, %s, b]", "{c: %s}", "{? [d, e] : %s}", "{? {f: g} : [%s]}",
                               "{? %s : h}", "[{i: j}, %s]")) % text
        return text

    def fill(text):
        return text % n if "%d" in text else text

    key, value = fill(rng.choice(_KEYS)), fill(rng.choice(_VALUES))
    return _ANCHORS + "deep: " + wrap("{? %s : %s}" % (key, wrap(value))) + "\n"


def test_by_note_pairs_every_kind_of_key_with_every_value_beneath_it():
    rng = random.Random(99)
    for n in range(1500):
        front = _buried(rng, n)
        with pytest.raises(StoreError, match="credential"):
            imports._front("---\n%s---\n" % front, imports._Work())
            pytest.fail("not withheld:\n" + front)
        # The same shape with an ordinary key is read, so it is the pair that is refused.
        plain = front.replace("pass\\u0077ord", "colour").replace("password}", "colour}")
        for word, other in ((" password", " colour"), ("[password", "[colour"), ("{password", "{colour"),
                            ("api", "red"), ("key", "blue")):
            plain = plain.replace(word, other)
        assert "deep" in imports._front("---\n%s---\n" % plain, imports._Work()), plain


_EMPTY = ",".join(["[]"] * 500)


@pytest.mark.parametrize("front", [
    "? &k [%s]\n: 1\n" % _EMPTY + "? *k\n: 1\n" * 300,  # a key with no text, repeated
    "e: &e []\n? &k [%s]\n: 1\n" % ",".join(["*e"] * 500) + "? *k\n: 1\n" * 300,  # and one that repeats one alias
    "v: &v [%s]\n" % _EMPTY + "? []\n: *v\n" * 300,  # a value with no text, under keys with none
    "v: &v [%s]\n" % _EMPTY + "a: *v\n" * 300,
    "? &k [%s]\n: 1\n" % ",".join(["ab"] * 500) + "? *k\n: 1\n" * 300,  # text on both sides
])
def test_by_note_spends_every_step_from_its_limit(sstore, src, monkeypatch, front):
    (src / "memory").mkdir()
    (src / "memory" / "one.md").write_text("---\n%s---\nText.\n" % front, encoding="utf-8")
    limit, steps = 5000, 0
    assert len(front) < limit  # so it is parsed, and the check itself has to stop
    monkeypatch.setattr(imports, "_MAX_WORK", limit)

    def count(frame, event, arg):  # lines the check really runs, whatever it says it spent
        nonlocal steps
        if frame.f_code.co_name not in ("_front", "_nodes", "spend"):
            return None
        steps += event == "line"
        return count

    before = sys.gettrace()
    sys.settrace(count)
    try:
        report = imports.survey(sstore, "memory")
    finally:
        sys.settrace(before)
    assert report["counts"]["withheld"] == 1
    # The fixed part reads the front matter's lines once. The rest is a few lines a step.
    assert steps < 15 * limit + 5 * front.count("\n")


def test_by_note_checks_each_line_as_it_is_printed(sstore, src, monkeypatch, capsys):
    rng = random.Random(7)
    folder = src / "memory"
    folder.mkdir()
    ordinary = ["colour", "build", "make it blue"]
    parts = ordinary + ["password", "old password", "api_key", "password:", "longpassword123", "longpassword123 x"]
    secret = 0
    for n in range(400):
        # Quoted, so only the printed line can join one field to the next.
        fields = {key: rng.choice(parts) for key in ("type", "name", "description") if rng.random() < 0.9}
        front = "".join('%s: "%s"\n' % item for item in rng.sample(sorted(fields.items()), len(fields)))
        (folder / ("n%03d.md" % n)).write_text("---\n%s---\nText.\n" % front, encoding="utf-8")
        label = ": ".join(fields[key] for key in ("name", "description") if key in fields)
        secret += bool(find_credentials(label))
    assert secret > 20
    report = run(sstore, monkeypatch, capsys, "memory", "--by-note")
    assert cli.main(["import", "memory", "--by-note"]) == 0
    printed = [text for text in capsys.readouterr().out.splitlines() if "memory/n" in text]
    assert not [text for text in printed if find_credentials(text)]
    listed = [n for n in report["notes"] if n["kind"] != "withheld"]
    assert len(listed) == len(printed) and secret <= report["counts"]["withheld"] < 200
    for n in listed:  # and --json holds no pair that a reader would join the same way
        assert not find_credentials("%s: %s" % (n["name"], n["description"]))


def test_by_note_leaves_out_a_folder_named_like_a_note(sstore, src):
    (src / "memory" / "archive.md").mkdir(parents=True)
    with pytest.raises(StoreError, match="no Markdown files"):
        imports.survey(sstore, "memory")
    (src / "memory" / "one.md").write_text(note("project"), encoding="utf-8")
    assert imports.survey(sstore, "memory")["counts"] == {
        "rule": 0, "fact": 1, "untyped": 0, "index": 0, "withheld": 0}


def test_by_note_follows_no_link_and_bounds_the_folder(sstore, src, tmp_path, monkeypatch):
    folder = src / "memory"
    folder.mkdir()
    (folder / "one.md").write_text(note("project"), encoding="utf-8")
    link(folder / "two.md", folder / "one.md")
    report = imports.survey(sstore, "memory")  # the first name is withheld too, not only the added one
    assert report["counts"]["withheld"] == 2 and {n["source"] for n in report["notes"]} == {None}
    for ref in ("../memory", "memory/one.md", str(folder)):
        with pytest.raises(StoreError):
            imports.survey(sstore, ref)
    monkeypatch.setattr(imports, "_MAX_NOTES", 1)
    with pytest.raises(StoreError, match="at most 1 Markdown files"):
        imports.survey(sstore, "memory")


def test_no_contradiction_notice_when_the_curator_is_on_or_nothing_is_staged(sstore, src, monkeypatch, capsys):
    (src / "notes.md").write_text("- Builds use make.\n", encoding="utf-8")
    args = ["--store", str(sstore.root), "import", "notes.md"]
    # Off, with nothing staged.
    assert cli.main([*args, "--stage", "0" * 64, "--json"]) == 1
    out, err = capsys.readouterr()
    assert "ontradiction" not in out + err
    assert cli.main(["--store", str(sstore.root), "config", "set", "curators.contradiction", "on"]) == 0
    capsys.readouterr()
    assert cli.main([*args, "--json"]) == 0
    sha = json.loads(capsys.readouterr().out)["sha256"]
    assert cli.main([*args, "--stage", "0" * 64]) == 1
    assert "Contradiction" not in capsys.readouterr().err
    assert cli.main([*args, "--stage", sha, "--json"]) == 0
    out, err = capsys.readouterr()
    assert "contradiction_checks" not in json.loads(out) and "Contradiction" not in err


@pytest.mark.parametrize("text", [
    "- [Dana](dana@example.com.md)\n",
    note(description='"dana\\u0040example.com"'),
    "---\nname: a\n",
    "```\nopen\n",
    "- one\n" * (imports.MAX_BYTES // 6 + 1),  # too large for a note
    "\udcff",  # not UTF-8
], ids=["address", "escaped-address", "open-frontmatter", "open-fence", "large", "not-utf-8"])
def test_by_note_counts_the_index_whatever_it_holds(sstore, src, monkeypatch, capsys, text):
    (src / "memory").mkdir()
    (src / "memory" / "MEMORY.md").write_text(text, encoding="utf-8", errors="surrogateescape")
    report = run(sstore, monkeypatch, capsys, "memory", "--by-note")
    assert report["counts"]["index"] == 1 and report["counts"]["withheld"] == 0
    assert report["notes"] == [{"source": "memory/MEMORY.md", "kind": "index", "type": None, "name": None,
                                "description": None}]


@pytest.mark.parametrize("nested", [False, True])
def test_by_note_shows_a_type_given_as_a_list(sstore, src, monkeypatch, capsys, nested):
    (src / "memory").mkdir()
    (src / "memory" / "one.md").write_text(note("[feedback, user, {a: b}]", nested=nested), encoding="utf-8")
    (row,) = run(sstore, monkeypatch, capsys, "memory", "--by-note")["notes"]
    assert (row["kind"], row["type"]) == ("untyped", "[feedback, user, ?]")
    assert cli.main(["import", "memory", "--by-note"]) == 0
    assert "untyped  [feedback, user, ?] memory/one.md" in capsys.readouterr().out


@pytest.mark.parametrize("given, shown", [
    ("[]", "[]"),
    ("[project, project, project, project, project, feedback]", "[project, project, project, project, project, ...]"),
    ("[%s, user]" % ("a" * 501), "[%s..., user]" % ("a" * 497)),
    ("[%s, user]" % ("a" * 500), "[%s, user]" % ("a" * 500)),
])
def test_by_note_never_sorts_by_part_of_a_list(sstore, src, given, shown):
    (src / "memory").mkdir()
    (src / "memory" / "one.md").write_text(
        "---\ntype: %s\nmetadata:\n  type: feedback\n---\nText.\n" % given, encoding="utf-8")
    (row,) = imports.survey(sstore, "memory")["notes"]
    assert (row["kind"], row["type"]) == ("untyped", shown)


def test_by_note_counts_a_junction_named_like_a_note_as_withheld(sstore, src, tmp_path):
    folder, outside = src / "memory", tmp_path / "outside"
    folder.mkdir()
    outside.mkdir()
    if os.name != "nt":
        pytest.skip("directory junctions are Windows-only")
    made = subprocess.run(["cmd", "/c", "mklink", "/J", str(folder / "archive.md"), str(outside)], capture_output=True)
    if made.returncode:
        pytest.skip("mklink /J failed here")
    assert imports.survey(sstore, "memory")["counts"]["withheld"] == 1


def test_by_note_counts_only_the_bytes_it_reads_toward_its_limit(sstore, src, monkeypatch):
    folder = src / "memory"
    folder.mkdir()
    (folder / "one.md").write_text(note("project"), encoding="utf-8")
    (folder / "large.md").write_text("x" * 3000, encoding="utf-8")
    (folder / "dana@example.com.md").write_text("z" * 900, encoding="utf-8")
    (folder / "linked.md").write_text("y" * 900, encoding="utf-8")
    link(folder / "again.md", folder / "linked.md")
    monkeypatch.setattr(imports, "MAX_BYTES", 1000)
    monkeypatch.setattr(imports, "_MAX_NOTES_BYTES", 200)
    counts = imports.survey(sstore, "memory")["counts"]
    assert (counts["fact"], counts["withheld"]) == (1, 4)
    (folder / "two.md").write_text(note("project", body="x" * 200), encoding="utf-8")
    with pytest.raises(StoreError, match="MiB in total"):
        imports.survey(sstore, "memory")


def test_by_note_bounds_the_work_of_a_whole_folder(sstore, src, monkeypatch):
    folder = src / "memory"
    folder.mkdir()
    front = "v: &v [%s]\n" % ",".join(["ab"] * 40) + "".join("a%d: *v\n" % n for n in range(10))
    for n in range(5):
        (folder / ("n%d.md" % n)).write_text("---\n%s---\nText.\n" % front, encoding="utf-8")
    assert imports.survey(sstore, "memory")["counts"]["untyped"] == 5
    monkeypatch.setattr(imports, "_MAX_SURVEY_WORK", 10000)  # each note passes alone, all five do not
    with pytest.raises(StoreError, match="too large to check together"):
        imports.survey(sstore, "memory")
    for n in range(1, 5):
        (folder / ("n%d.md" % n)).unlink()
    assert imports.survey(sstore, "memory")["counts"]["untyped"] == 1
