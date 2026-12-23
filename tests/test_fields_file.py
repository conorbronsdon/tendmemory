"""capture --fields-file keeps private text out of the process arguments (issue 101)."""
import json
import os
import subprocess
import sys

import pytest

from conftest import commit_files, git
from tendmemory.cli import main
from tendmemory.store import Store

FIELDS = {"subject": "personal/pat/appointments", "claim": "Pat Example sees Dr. Sample on Fridays.",
          "sources": [{"external_source": "notes/clinic.md", "select": {"kind": "lines", "from": 3, "to": 3}}],
          "body": "Asked by Pat.", "entities": ["pat-example"],
          "invalidated_if": ["source_changed:The clinic note changes."]}
PRIVATE = ("personal/pat", "Pat Example", "Dr. Sample", "clinic", "Asked by Pat", "pat-example", '"lines"')


@pytest.fixture
def memory(tmp_path):
    src = tmp_path / "project"
    src.mkdir()
    git(src, "init", "-q")
    commit_files(src, {"notes/clinic.md": "# Clinic\n\nPat Example sees Dr. Sample on Fridays.\n"})
    return Store.init(tmp_path / "memory", source_root=str(src))[0]


# Records the arguments of the command and of every process it starts.
SPY = """
import json, subprocess, sys
seen, real = [list(sys.argv)], subprocess.Popen.__init__
def spy(self, args, *rest, **kw):
    seen.append(args if isinstance(args, str) else [str(a) for a in args])
    return real(self, args, *rest, **kw)
subprocess.Popen.__init__ = spy
from tendmemory.cli import main
code = main(sys.argv[2:])
open(sys.argv[1], "w", encoding="utf-8").write(json.dumps(seen))
sys.exit(code)
"""


@pytest.mark.parametrize("stdin", [False, True])
def test_no_private_text_is_in_any_process_argument(memory, tmp_path, stdin):
    fields = tmp_path / "fields.json"
    fields.write_text(json.dumps(FIELDS), encoding="utf-8")
    spy, seen = tmp_path / "spy.py", tmp_path / "seen.json"
    spy.write_text(SPY, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("TENDMEM_")}
    env["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)
    done = subprocess.run([sys.executable, str(spy), str(seen), "--store", str(memory.root), "capture", "--sensitive",
                           "--stance", "reported", "--fields-file", "-" if stdin else str(fields)],
                          input=json.dumps(FIELDS) if stdin else None, capture_output=True, text=True, env=env)
    assert done.returncode == 0, done.stderr
    calls = json.loads(seen.read_text(encoding="utf-8"))
    assert len(calls) > 2 and any("commit" in call for call in calls)
    assert not [text for text in PRIVATE if text in json.dumps(calls, ensure_ascii=False).replace("\\\"", '"')]
    assert not [text for text in PRIVATE if text in done.stdout + done.stderr + git(memory.root, "log", "-p", "--all")]


def test_the_file_gives_the_same_record_as_the_flags(memory, tmp_path):
    fields = tmp_path / "fields.json"
    fields.write_bytes(b"\xef\xbb\xbf" + json.dumps(FIELDS).encode())   # as Windows PowerShell saves it
    src = memory.root.parent / "project"
    other, _ = Store.init(tmp_path / "other", source_root=str(src))
    assert main(["--store", str(memory.root), "capture", "--stance", "reported", "--not-sensitive",
                 "--fields-file", str(fields)]) == 0
    assert main(["--store", str(other.root), "capture", "--stance", "reported", "--not-sensitive",
                 "--claim", FIELDS["claim"], "--subject", FIELDS["subject"], "--external-source", "notes/clinic.md",
                 "--select", json.dumps(FIELDS["sources"][0]["select"]), "--body", FIELDS["body"],
                 "--entity", "pat-example", "--invalidated-if", FIELDS["invalidated_if"][0]]) == 0
    (_, a, abody), (_, b, bbody) = (s.load("personal-pat-appointments") for s in (memory, other))

    def timeless(value):
        if isinstance(value, dict):
            return {k: timeless(v) for k, v in value.items()}
        if isinstance(value, list):
            return [timeless(v) for v in value]
        return "TIME" if isinstance(value, str) and value[:2] == "20" and value.endswith("Z") else value

    assert abody == bbody and timeless(a) == timeless(b) and a["authority"] == "untrusted"


@pytest.mark.parametrize("text", [
    "SECRET", '["SECRET"]', '{"claim": "SECRET", "claim": "SECRET"}', '{"SECRET": 1}', "[" * 100000,
    json.dumps(dict(FIELDS, claim=["SECRET"])), json.dumps(dict(FIELDS, subject=None)),
    json.dumps(dict(FIELDS, sources=[])), json.dumps(dict(FIELDS, sources=["SECRET"])),
    json.dumps(dict(FIELDS, sources=[{"quote": "SECRET"}])),
    json.dumps(dict(FIELDS, sources=[{"source": "SECRET", "external_source": "SECRET"}])),
    json.dumps(dict(FIELDS, sources=[{"source": "a", "SECRET": 1}])),
    json.dumps(dict(FIELDS, sources=[{"source": "a", "select": "SECRET"}])),
    json.dumps(dict(FIELDS, sources=[{"source": "a", "quote": 1}])),
    json.dumps(dict(FIELDS, body=1)), json.dumps(dict(FIELDS, entities="SECRET")),
    json.dumps(dict(FIELDS, invalidated_if=[1])), json.dumps(dict(FIELDS, claim="SECRET \ud800")),
])
def test_a_bad_file_is_refused_without_repeating_it(memory, tmp_path, capsys, text):
    fields = tmp_path / "fields.json"
    fields.write_text(text, encoding="utf-8")
    capsys.readouterr()
    assert main(["--store", str(memory.root), "capture", "--sensitive", "--fields-file", str(fields)]) == 1
    out = capsys.readouterr()
    assert "refused: --fields-file" in out.err and "SECRET" not in out.out + out.err
    assert not list(memory.iter_record_files())


@pytest.mark.parametrize("flags", [["--claim", "x"], ["--subject", "x"], ["--source", "x"], ["--body", "x"],
                                   ["--body-file", "x"], ["--entity", "x"], ["--invalidated-if", "event:x"],
                                   ["--pointer", "x"]])
def test_the_file_replaces_the_flags(memory, capsys, flags):
    with pytest.raises(SystemExit) as stop:
        main(["--store", str(memory.root), "capture", "--fields-file", "nope.json", *flags])
    assert stop.value.code == 2 and flags[0] in capsys.readouterr().err


def test_claim_and_subject_are_still_required_without_it(memory, capsys):
    with pytest.raises(SystemExit) as stop:
        main(["--store", str(memory.root), "capture", "--source", "session:a"])
    assert stop.value.code == 2 and "required: --claim, --subject" in capsys.readouterr().err
