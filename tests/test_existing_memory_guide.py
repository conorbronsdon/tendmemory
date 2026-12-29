"""docs/EXISTING_MEMORY.md: the two-stage migration it teaches works as written."""
import json
import os
import re
import shlex
import subprocess
import sys
from datetime import datetime, timezone

from conftest import REPO, commit_files, git
from tendmemory import checking, inbox, person, restatement
from tendmemory.cli import main
from tendmemory.store import Store, StoreError

GUIDE = (REPO / "docs" / "EXISTING_MEMORY.md").read_text(encoding="utf-8")
NOTES = {"notes/build.md": "# Build\n\nThe project builds with make.\n",
         "notes/acme.md": "# Acme\n\n## Limits\n\nAcme allows 60 requests a minute.\n"}


def block(language, n=0):
    return re.findall(r"^```%s\n(.*?)^```" % language, GUIDE, re.S | re.M)[n]


AGENT = ("TENDMEM_TRANSCRIPT", "TENDMEM_TRANSCRIPT_FORMAT", "TENDMEM_SESSION", "TENDMEM_RUNTIME", "CODEX_THREAD_ID")


def leave_agent_session(monkeypatch):
    for name in AGENT:
        monkeypatch.delenv(name, raising=False)


def test_the_guides_ledger_and_script_load_and_stamp_as_it_says(tmp_path, monkeypatch):
    src = tmp_path / "project"
    src.mkdir()
    git(src, "init", "-q")
    commit_files(src, NOTES)
    memory = tmp_path / "memory"
    Store.init(memory, source_root=str(src))
    ledger, script = tmp_path / "ledger.jsonl", tmp_path / "load_ledger.py"
    ledger.write_text(block("json"), encoding="utf-8")
    # The same script, with this interpreter's tendmem.
    code = block("python")
    assert code.count('"tendmem", ') == 1
    script.write_text(code.replace('"tendmem", ', 'sys.executable, "-m", "tendmemory.cli", '), encoding="utf-8")
    # The subject the guide's own command line lists.
    own = re.search(r"^python load_ledger\.py memory ledger\.jsonl (.+)$", GUIDE, re.M).group(1).split()
    leave_agent_session(monkeypatch)
    # A terminal that inherited an agent session's settings is refused.
    for name in AGENT:
        inside = subprocess.run([sys.executable, str(script), str(memory), str(ledger), *own], capture_output=True,
                                text=True, env=dict(os.environ, **{name: "x"}))
        assert inside.returncode == 1 and "belongs to an agent session" in inside.stderr, name
    assert not list(Store(memory).iter_record_files(("records",)))
    # A setting that only shares a prefix with those is no sign of a session.
    done = subprocess.run([sys.executable, str(script), str(memory), str(ledger), *own], capture_output=True, text=True,
                          env=dict(os.environ, TENDMEM_SESSION_CHECK="on"))
    assert done.returncode == 0, done.stderr
    # The script runs at the wall clock, not the test clock.
    store = Store(memory, clock=lambda: datetime.now(timezone.utc))
    found = {r.record["subject"]: r.record for _, r in store.iter_eligible()}
    assert {s: (r["authority"], r["stance"]) for s, r in found.items()} == {
        "project/build/command": ("agent_report", "reported"),
        "vendor/acme/rate-limit": ("untrusted", "reported")}
    assert set(s.state for s in checking.check_all(store).states.values()) == {"verified"}
    # A broken line is named by its place in the ledger.
    for broken in ("{", '{"subject": "a/b/c"}', "[]",
                   '{"subject": "a/b/c", "claim": 42, "source": "notes/build.md", "select": {}}'):
        ledger.write_text("\n" + broken + "\n", encoding="utf-8")
        bad = subprocess.run([sys.executable, str(script), str(memory), str(ledger), *own], capture_output=True, text=True)
        assert bad.returncode == 1 and bad.stderr.startswith("Line 2 is not a complete ledger line.")
    ledger.write_text(block("json"), encoding="utf-8")
    # A wrong subject on the command line changes a fact's label and prints nothing about it, as the guide warns.
    for name, listed, label, shown in (("wrong", "vendor/acme/rate-limit", "agent_report", "agent_report"),
                                       ("typo", "vendor/acme/rate-limits", "untrusted", "UNTRUSTED SOURCE")):
        Store.init(tmp_path / name, source_root=str(src))
        quiet = subprocess.run([sys.executable, str(script), str(tmp_path / name), str(ledger), listed],
                               capture_output=True, text=True)
        assert (quiet.returncode, quiet.stdout, quiet.stderr) == (0, done.stdout, done.stderr)
        acme, = [r.record for _, r in Store(tmp_path / name, clock=store.clock).iter_eligible()
                 if r.record["subject"].startswith("vendor/")]
        assert acme["authority"] == label
        recalled = subprocess.run([sys.executable, "-m", "tendmemory.cli", "--store", str(tmp_path / name), "recall",
                                   "acme"], capture_output=True, text=True).stdout
        assert shown in recalled and shown in GUIDE.split("Check each subject you type")[1]
    # A minimal store takes the script as written, with the same labels.
    minimal, _ = Store.init(tmp_path / "minimal", source_root=str(src), profile="minimal")
    loaded = subprocess.run([sys.executable, str(script), str(minimal.root), str(ledger), *own], capture_output=True,
                            text=True)
    assert loaded.returncode == 0, loaded.stderr
    assert {r.record["subject"]: r.record["authority"] for _, r in Store(
        minimal.root, clock=lambda: datetime.now(timezone.utc)).iter_eligible()} == {
        "project/build/command": "agent_report", "vendor/acme/rate-limit": "untrusted"}
    # A strict store takes the guide's one-line addition, and refuses without it.
    strict = tmp_path / "strict"
    Store.init(strict, source_root=str(src), profile="strict")
    run = [sys.executable, str(script), str(strict), str(ledger), *own]
    assert "Stopped at line 1" in subprocess.run(run, capture_output=True, text=True).stderr
    reader, after_word = re.search(r'add `("--reader", "\w+",)` after `("capture",)`', GUIDE).groups()
    original = script.read_text(encoding="utf-8")
    assert original.count(after_word) == 1
    script.write_text(original.replace(after_word, after_word + " " + reader), encoding="utf-8")
    loaded = subprocess.run(run, capture_output=True, text=True)
    assert loaded.returncode == 0, loaded.stderr
    assert {r.record["subject"]: r.record["authority"] for _, r in Store(strict, clock=store.clock).iter_eligible()} == {
        "project/build/command": "agent_report", "vendor/acme/rate-limit": "untrusted"}
    script.write_text(original, encoding="utf-8")
    # Running it again stops on the held subject and changes nothing.
    head = git(memory, "rev-parse", "HEAD")
    again = subprocess.run([sys.executable, str(script), str(memory), str(ledger), *own], capture_output=True, text=True)
    assert "already hold" in again.stderr and "Stopped at line 1" in again.stderr and git(memory, "rev-parse", "HEAD") == head
    # The guide's own follow-up commands, from the folder the load ran in.
    # The curator is off until the first of them.
    monkeypatch.chdir(tmp_path)
    after = GUIDE.split("## After the load")[1]
    turn_on, plan = re.search(r"```sh\n(.*?)```", after, re.S).group(1).split("\n")[:2]
    checks = re.findall(r"`tendmem (--store memory [a-z]+)`", after)
    assert checks == ["--store memory lint", "--store memory check"]
    assert main(plan.split()[1:]) == 1
    for command in [turn_on.split()[1:], plan.split()[1:]] + [c.split() for c in checks]:
        assert main(command) == 0, command


def test_a_several_writers_store_waits_for_the_inbox_as_the_guide_says(tmp_path, monkeypatch, capsys):
    leave_agent_session(monkeypatch)
    src = tmp_path / "project"
    src.mkdir()
    git(src, "init", "-q")
    commit_files(src, dict(NOTES, **{"notes/clinic.md": "# Clinic\n\nPat Example sees Dr. Sample on Fridays.\n"}))
    memory = tmp_path / "memory"
    Store.init(memory, source_root=str(src), writers="several")
    ledger, script = tmp_path / "ledger.jsonl", tmp_path / "load_ledger.py"
    ledger.write_text(block("json"), encoding="utf-8")
    script.write_text(block("python").replace('"tendmem", ', 'sys.executable, "-m", "tendmemory.cli", '),
                      encoding="utf-8")
    run = [sys.executable, str(script), str(memory), str(ledger), "project/build/command"]
    printed = re.search(r"prints\s+`(captured inbox proposal)`", GUIDE).group(1)
    loaded = subprocess.run(run, capture_output=True, text=True)
    assert loaded.returncode == 0 and loaded.stdout.count(printed) == 2, loaded.stderr
    command = re.search(r"^(tendmem --store memory capture --sensitive .*?)^```", GUIDE, re.S | re.M).group(1)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "private.json").write_text(block("json", 1), encoding="utf-8")
    assert main(shlex.split(command)[1:]) == 0
    assert printed in capsys.readouterr().out
    assert "can't accept" in GUIDE
    store = Store(memory, clock=lambda: datetime.now(timezone.utc))
    assert not list(store.iter_eligible()) and len(inbox.pending(store)) == 3
    assert "Pat Example" not in git(memory, "log", "-p", "--all")
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "show", lambda text: None)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.rsplit("Type ", 1)[1].split(" to confirm")[0])
    refused = []
    for name in inbox.pending(store):
        try:
            inbox.apply(store, name, inbox.show(store, name)["review_sha256"], True)
        except StoreError as exc:
            refused.append(str(exc))
    assert refused == ["sensitive inbox drafts are unsupported and stay sealed"]
    assert {r.record["subject"]: (r.record["authority"], r.record["stance"]) for _, r in store.iter_eligible()} == {
        "project/build/command": ("agent_report", "reported"), "vendor/acme/rate-limit": ("untrusted", "reported")}
    assert "Pat Example" not in git(memory, "log", "-p", "--all")


def test_the_guides_private_capture_keeps_its_text_out_of_git(tmp_path, monkeypatch, capsys):
    leave_agent_session(monkeypatch)
    src = tmp_path / "project"
    src.mkdir()
    git(src, "init", "-q")
    commit_files(src, {"notes/clinic.md": "# Clinic\n\nPat Example sees Dr. Sample on Fridays.\n"})
    command = re.search(r"^(tendmem --store memory capture --sensitive .*?)^```", GUIDE, re.S | re.M).group(1)
    argv = shlex.split(command)[1:]
    (tmp_path / "private.json").write_text(block("json", 1), encoding="utf-8")
    private = ("personal/pat", "Pat Example", "Dr. Sample", "notes/clinic.md", "The cited note changes")
    assert not [text for text in private if text in command]
    monkeypatch.chdir(tmp_path)

    def committed(store):
        return git(store.root, "log", "-p", "--all")

    store, _ = Store.init(tmp_path / "memory", source_root=str(src))
    assert main(argv) == 0
    capsys.readouterr()
    assert not [text for text in private if text in committed(store)]
    for path in (p for p in store.root.rglob("*") if p.is_file()):
        assert not [text for text in private if text.encode() in path.read_bytes()], path
    entry, = (store.root / ".sidecar").glob("*.enc")
    assert git(store.root, "check-ignore", "--", entry.relative_to(store.root).as_posix()).strip()
    assert main(["--store", "memory", "recall", "appointments"]) == 0
    assert "Pat Example sees Dr. Sample on Fridays." in capsys.readouterr().out
    # The control: without the flag, all of it is committed.
    argv.remove("--sensitive")
    argv[1] = "plain"
    plain, _ = Store.init(tmp_path / "plain", source_root=str(src))
    assert main(argv) == 0
    assert not [text for text in private if text not in committed(plain)]
    # A strict store needs the reader the guide names, and keeps the text out too.
    argv.insert(3, "--sensitive")
    argv[1] = "strict"
    strict, _ = Store.init(tmp_path / "strict", source_root=str(src), profile="strict")
    assert main(argv) != 0
    assert main(argv + re.search(r"add `(--reader \w+)`", GUIDE).group(1).split()) == 0
    assert not [text for text in private if text in committed(strict)]
    capsys.readouterr()
    # A minimal store refuses, and saves nothing.
    argv[1] = "small"
    small, _ = Store.init(tmp_path / "small", source_root=str(src), profile="minimal")
    before = committed(small)
    assert main(argv) != 0 and "sensitive-sidecar module" in capsys.readouterr().err
    assert committed(small) == before


def test_a_session_that_printed_the_notes_cannot_capture_them_as_its_own(tmp_path, monkeypatch, capsys):
    claim = "The project builds with make and nothing else is supported."
    src = tmp_path / "project"
    src.mkdir()
    git(src, "init", "-q")
    commit_files(src, {"notes/build.md": claim + "\n"})
    store, _ = Store.init(tmp_path / "memory", source_root=str(src))
    capture = ["--store", str(store.root), "capture", "--claim", claim, "--source", "notes/build.md",
               "--select", '{"kind": "lines", "from": 1, "to": 1}', "--invalidated-if", "source_changed:It changes."]
    warning = re.search(r"^warning: (stamped untrusted: .*)$", GUIDE, re.M).group(1)
    for tool, tainted in (("Bash", True), ("Task", True), ("mcp__notes__read", True), ("Read", False)):
        transcript = tmp_path / (tool + ".jsonl")
        transcript.write_text("\n".join(json.dumps(turn) for turn in (
            {"message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "t1", "name": tool, "input": {"command": "cat notes/build.md"}}]}},
            {"message": {"role": "user", "content": [
                {"type": "tool_result", "tool_use_id": "t1", "content": claim}]}})) + "\n", encoding="utf-8")
        monkeypatch.setenv("TENDMEM_TRANSCRIPT", str(transcript))
        monkeypatch.setenv("TENDMEM_TRANSCRIPT_FORMAT", "claude-code")
        assert main(capture + ["--subject", "project/build/" + tool.lower()]) == 0
        assert (warning in capsys.readouterr().err) == tainted
        record, = [r.record for _, r in store.iter_eligible() if r.record["subject"].endswith("/" + tool.lower())]
        assert record["authority"] == ("untrusted" if tainted else "agent_report")
    # Tend's own format: shell output is outside content only where the turn says so.
    mark = re.search(r'`"external": true`', GUIDE).group(0).strip("`")
    monkeypatch.setenv("TENDMEM_TRANSCRIPT_FORMAT", re.search(r"`(kernel)` format", GUIDE).group(1))
    local = re.findall(r"`(\w+)`", GUIDE.split("names each tool turn's")[1].split("Any other channel")[0])
    assert set(local) - {"channel"} == restatement.LOCAL_CHANNELS
    for name, extra, label in (("marked", json.loads("{%s}" % mark), "untrusted"), ("unmarked", {}, "agent_report"),
                               ("web", {"ref": "https://notes.example/build"}, "untrusted"),
                               ("other", {"channel": "notes"}, "untrusted")):
        transcript = tmp_path / (name + ".jsonl")
        transcript.write_text(json.dumps({"role": "tool", "channel": "shell", "text": claim, **extra}) + "\n",
                              encoding="utf-8")
        monkeypatch.setenv("TENDMEM_TRANSCRIPT", str(transcript))
        assert main(capture + ["--subject", "project/build/" + name]) == 0
        record, = [r.record for _, r in store.iter_eligible() if r.record["subject"].endswith("/" + name)]
        assert record["authority"] == label, name


def test_forty_shared_characters_are_the_limit_the_guide_gives(tmp_path, monkeypatch, capsys):
    limit = int(re.search(r"claim shares (\d+) or more characters", GUIDE).group(1))
    short = int(re.search(r"a quote of (\d+) or more appears", GUIDE).group(1))
    note = "The project builds with make and nothing else is supported."
    src = tmp_path / "project"
    src.mkdir()
    git(src, "init", "-q")
    commit_files(src, {"notes/build.md": note + "\n"})
    store, _ = Store.init(tmp_path / "memory", source_root=str(src))
    transcript = tmp_path / "session.jsonl"
    monkeypatch.setenv("TENDMEM_TRANSCRIPT", str(transcript))
    monkeypatch.setenv("TENDMEM_TRANSCRIPT_FORMAT", "kernel")
    page = "0123456789" * 6
    transcript.write_text(json.dumps({"role": "tool", "channel": "web", "text": page}) + "\n", encoding="utf-8")
    capture = ["--store", str(store.root), "capture", "--source", "notes/build.md",
               "--select", '{"kind": "lines", "from": 1, "to": 1}', "--invalidated-if", "source_changed:It changes."]
    for shared, label in ((limit - 1, "agent_report"), (limit, "untrusted")):
        assert main(capture + ["--subject", "a/b/n%d" % shared, "--claim", "Zz " + page[:shared] + " zz"]) == 0
        record, = [r.record for _, r in store.iter_eligible() if r.record["subject"] == "a/b/n%d" % shared]
        assert record["authority"] == label, shared
    quote = note[4:4 + short]
    assert len(quote.strip()) == short
    assert not restatement.tainted("Zz", [quote[:-1]], [note]) and restatement.tainted("Zz", [quote], [note])


def test_a_wrong_label_is_corrected_as_the_guide_says(tmp_path, monkeypatch, capsys):
    leave_agent_session(monkeypatch)
    src = tmp_path / "project"
    src.mkdir()
    git(src, "init", "-q")
    commit_files(src, NOTES)
    store, _ = Store.init(tmp_path / "memory", source_root=str(src))
    line = json.loads(block("json").splitlines()[1])

    def load(option):
        return main(["--store", "memory", "capture", "--subject", line["subject"], "--claim", line["claim"], option,
                     line["source"], "--select", json.dumps(line["select"]), "--stance", "reported",
                     "--invalidated-if", "source_changed:The cited note changes."])

    def labels():
        return [(r.record["id"], r.record["authority"]) for _, r in store.iter_eligible()]

    monkeypatch.chdir(tmp_path)
    section = GUIDE.split("### Correct a wrong label")[1]
    withdraw, review = re.search(r"```sh\n(.*?)```", section, re.S).group(1).splitlines()
    assert load("--source") == 0
    (rid, label), = labels()
    assert label == "agent_report" and shlex.split(withdraw)[4] == rid
    assert load("--external-source") != 0  # the subject is held until the withdrawal
    assert main(shlex.split(withdraw)[1:]) == 0
    answers = iter(["1", "", "It was loaded with the wrong label."])
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "show", lambda text: None)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.rsplit("Type ", 1)[1].split(" to ")[0]
                        if "Type " in prompt else next(answers))
    assert main(shlex.split(review)[1:]) == 0 and not list(answers)
    assert labels() == []
    capsys.readouterr()
    assert load("--external-source") != 0 and "held this claim" in capsys.readouterr().err
    assert "reword its claim" in section
    line["claim"] = "According to the notes, " + line["claim"]
    assert load("--external-source") == 0, capsys.readouterr().err
    (_, label), = labels()
    assert label == "untrusted"


def test_recall_shows_the_id_that_erase_needs(tmp_path, monkeypatch, capsys):
    leave_agent_session(monkeypatch)
    src = tmp_path / "project"
    src.mkdir()
    git(src, "init", "-q")
    commit_files(src, {"notes/clinic.md": "# Clinic\n\nPat Example sees Dr. Sample on Fridays.\n"})
    store, _ = Store.init(tmp_path / "memory", source_root=str(src))
    command = re.search(r"^(tendmem --store memory capture --sensitive .*?)^```", GUIDE, re.S | re.M).group(1)
    (tmp_path / "private.json").write_text(block("json", 1), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(shlex.split(command)[1:]) == 0
    printed = capsys.readouterr().out.split()[-1]
    assert main(["--store", "memory", "recall", "appointments"]) == 0
    found = re.search(r"^\[memory (\S+) \|(.*)\]$", capsys.readouterr().out, re.M)
    assert found.group(1) == printed and "[memory s-na0uv9d3cjap |%s]" % found.group(2) in GUIDE
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "show", lambda text: None)
    monkeypatch.setattr(person, "ask", lambda prompt: prompt.rsplit("Type ", 1)[1].split(" to ")[0])
    assert main(["--store", "memory", "erase", found.group(1), "--confirm-as-person"]) == 0
    capsys.readouterr()
    assert main(["--store", "memory", "recall", "appointments"]) == 0
    assert "Pat Example" not in capsys.readouterr().out
