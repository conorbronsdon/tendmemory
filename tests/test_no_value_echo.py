"""A schema or validation error never echoes the value it rejects.

Text that fails a limit (a quote over 500 characters, say) is often private:
a note piped in through `--quote-file -`. The error names the field, the
rule and its limit, and for text the actual length, never the text itself,
whichever way the text came in."""
import io
import sys

import pytest

from tendmemory.cli import main
from tendmemory.schema import record_errors, sidecar_errors

SECRET = "PRIVATENOTE"
NOTE = (SECRET + " ") * 43 + SECRET[:4]
assert len(NOTE) == 520

BASE = {
    "id": "fast-test-command",
    "subject": "project/tests/fast",
    "claim": "Run make test-fast for quick tests.",
    "mode": "value",
    "sources": [{"ref": "session:a/turn-1"}],
    "status": "active",
}


def _init(tmp_path):
    store = str(tmp_path / "store")
    assert main(["init", store, "--profile", "minimal"]) == 0
    return store


def _run(store, capsys, monkeypatch, *extra, stdin=None):
    if stdin is not None:
        monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(stdin.encode("utf-8")),
                                                           encoding="utf-8"))
    capsys.readouterr()
    rc = main(["--store", store, "capture", "--claim", "Run make test-fast for quick tests.",
               "--subject", "project/tests/fast", "--source", "session:a/turn-1"] + list(extra))
    out = capsys.readouterr()
    return rc, out.out, out.err


@pytest.mark.parametrize("how", ["stdin", "file", "inline"])
def test_an_over_long_quote_is_refused_without_its_text(tmp_path, capsys, monkeypatch, how):
    store = _init(tmp_path)
    if how == "stdin":
        rc, out, err = _run(store, capsys, monkeypatch, "--quote-file", "-", stdin=NOTE)
    elif how == "file":
        qf = tmp_path / "note.txt"
        qf.write_bytes(NOTE.encode("utf-8"))
        rc, out, err = _run(store, capsys, monkeypatch, "--quote-file", str(qf))
    else:
        rc, out, err = _run(store, capsys, monkeypatch, "--quote", NOTE)
    assert rc != 0
    assert SECRET not in out and SECRET not in err
    # The field, the limit and the actual length, and nothing of the text.
    assert "sources/0/quote" in err and "500" in err and "520" in err


def test_a_note_through_body_file_never_reaches_the_output(tmp_path, capsys, monkeypatch):
    store = _init(tmp_path)
    rc, out, err = _run(store, capsys, monkeypatch, "--quote", "make test-fast",
                        "--body-file", "-", stdin=NOTE)
    assert rc == 0
    assert SECRET not in out and SECRET not in err


def test_a_body_file_capture_refused_on_another_field_shows_no_body(tmp_path, capsys, monkeypatch):
    store = _init(tmp_path)
    rc, out, err = _run(store, capsys, monkeypatch, "--quote", NOTE.replace(SECRET, "OTHERNOTEXX"),
                        "--body-file", "-", stdin=NOTE)
    assert rc != 0
    assert SECRET not in out and SECRET not in err and "OTHERNOTEXX" not in err


def test_an_over_long_claim_is_refused_without_its_text(tmp_path, capsys):
    store = _init(tmp_path)
    capsys.readouterr()
    rc = main(["--store", store, "capture", "--claim", NOTE, "--subject", "project/tests/fast",
               "--source", "session:a/turn-1"])
    out = capsys.readouterr()
    assert rc != 0
    assert SECRET not in out.out and SECRET not in out.err
    assert "claim" in out.err and "500" in out.err and "520" in out.err


# Every kind of schema failure, each carrying the secret in the rejected value
# or in a key the record should not have.
BAD = [
    ("maxLength", {"claim": NOTE}),
    ("minLength", {"claim": ""}),
    ("pattern", {"subject": SECRET + " with spaces"}),
    ("type", {"claim": [SECRET]}),
    ("type of a mapping", {"sources": {"ref": SECRET}}),
    ("enum", {"status": SECRET}),
    ("enum of a mode", {"mode": SECRET}),
    ("additional property", {SECRET: "x"}),
    ("additional property value", {"x_" + "y": SECRET}),
    ("nested", {"sources": [{"ref": "session:a/turn-1", "quote": NOTE}]}),
    ("nested extra key", {"sources": [{"ref": "session:a/turn-1", SECRET: 1}]}),
    ("number", {"retrieval": {"importance": SECRET}}),
    ("array items", {"entities": [SECRET * 10]}),
    ("required", {"id": None}),
]


@pytest.mark.parametrize("name,change", BAD, ids=[b[0] for b in BAD])
@pytest.mark.parametrize("profile", ["minimal", "standard", "strict"])
def test_no_schema_message_carries_the_rejected_value(name, change, profile):
    record = dict(BASE)
    for k, v in change.items():
        if v is None:
            record.pop(k, None)
        else:
            record[k] = v
    errors = record_errors(record, profile)
    assert errors, name
    for e in errors:
        assert SECRET not in e, e


def test_no_sidecar_message_carries_the_rejected_value():
    errors = sidecar_errors({"claim": NOTE, SECRET: [SECRET]})
    assert errors
    assert not any(SECRET in e for e in errors), errors


# A record file whose frontmatter is not valid YAML: the parser's message
# quotes the source line, and that line can hold a private claim.
BROKEN_YAML = [
    "claim: " + SECRET + " one: two: three\n",            # mapping values not allowed
    "claim: '" + SECRET + " never closed\n",              # scanner error
    "claim: [" + SECRET + "\nsubject: x\n",               # parser error
    "claim: *" + SECRET + "\n",                           # undefined alias
    "claim: !!python/name:" + SECRET + " x\n",            # constructor error
    "claim:\n\t- " + SECRET + "\n",                       # tab
]


@pytest.mark.parametrize("frontmatter", BROKEN_YAML, ids=range(len(BROKEN_YAML)))
def test_a_frontmatter_yaml_error_never_quotes_the_source(frontmatter):
    from tendmemory.recordfile import RecordFileError, file_errors, split_record_file

    text = "---\nid: fast-test-command\n" + frontmatter + "---\nbody\n"
    with pytest.raises(RecordFileError) as exc:
        split_record_file(text)
    msg = str(exc.value)
    assert SECRET not in msg, msg
    assert "line" in msg and "column" in msg, msg
    assert not any(SECRET in e for e in file_errors(text))


def test_an_impossible_date_names_the_field_not_the_value():
    from tendmemory.schema import fingerprint
    from tendmemory.store import impossible_dates

    found = impossible_dates({"valid_from": "2026-02-31", SECRET: {"at": "2026-04-31"}})
    assert found and not any("2026-02-31" in e or "2026-04-31" in e or SECRET in e for e in found), found
    assert any(e.startswith("valid_from:") for e in found)
    assert any(e.startswith(fingerprint(SECRET) + "/at:") for e in found), found


def test_a_non_string_source_key_is_fingerprinted():
    from tendmemory import selectors as sel_mod
    from tendmemory.schema import fingerprint

    doc = "state: {? [%s, b] : x}\n" % SECRET
    found = sel_mod.select(doc, {"kind": "json_path", "path": "$.state"}, "cfg/release.yaml")
    assert not found.ok and SECRET not in found.reason
    assert fingerprint("[%s, b]" % SECRET) in found.reason


def test_get_names_an_impossible_date_by_field_only(tmp_path, capsys):
    from pathlib import Path

    from conftest import git

    store = _init(tmp_path)
    capsys.readouterr()
    assert main(["--store", store, "capture", "--claim", "Run make test-fast for quick tests.",
                 "--subject", "project/tests/fast", "--source", "session:a/turn-1",
                 "--quote", "make test-fast"]) == 0
    path = next((Path(store) / "records").glob("*.md"))
    text = path.read_text(encoding="utf-8")
    start = text.index("valid_from: '") + len("valid_from: '")
    path.write_text(text[:start] + "2026-02-30" + text[start + 10:], encoding="utf-8", newline="\n")
    git(store, "commit", "-q", "-am", "an impossible valid_from")
    capsys.readouterr()
    main(["--store", store, "get", path.stem])
    out = capsys.readouterr()
    both = out.out + out.err
    assert "2026-02-30" not in both, both
    assert "valid_from" in both, both
