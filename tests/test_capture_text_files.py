"""capture reads --body and --quote text from a file or stdin (issue 15).

Text read this way is the same input as the inline flags: the same record
bytes, the same warnings and the same refusals."""
import io
import re
import sys

import pytest

from tendmemory.cli import main

from conftest import git

CLAIM = "Run make test-fast for quick tests."
SUBJECT = "project/tests/fast"
RID = "project-tests-fast"


def _init(tmp_path, name):
    store = str(tmp_path / name)
    assert main(["init", store, "--profile", "minimal"]) == 0
    return store


def _capture(store, *extra):
    return main(["--store", store, "capture", "--claim", CLAIM, "--subject", SUBJECT,
                 "--source", "session:a/turn-1"] + list(extra))


def _record_bytes(store):
    """The record file, with the capture time (a real clock here) masked."""
    data = (tmp_root(store) / "records" / (RID + ".md")).read_bytes()
    return re.sub(rb"'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ'", b"'<time>'", data)


def tmp_root(store):
    from pathlib import Path
    return Path(store)


def _stdin(monkeypatch, data: bytes):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data), encoding="utf-8"))


def _same_as_inline(tmp_path, capsys, monkeypatch, quote, body, via_stdin=None):
    """Capture once inline and once from files; return both (bytes, stderr)."""
    inline = _init(tmp_path, "inline")
    capsys.readouterr()
    assert _capture(inline, "--quote", quote, "--body", body) == 0
    inline_err = capsys.readouterr().err
    qf, bf = tmp_path / "quote.txt", tmp_path / "body.md"
    qf.write_bytes(quote.encode("utf-8"))
    bf.write_bytes(body.encode("utf-8"))
    files = _init(tmp_path, "files")
    capsys.readouterr()
    args = ["--quote-file", str(qf), "--body-file", str(bf)]
    if via_stdin == "quote":
        _stdin(monkeypatch, quote.encode("utf-8"))
        args[1] = "-"
    elif via_stdin == "body":
        _stdin(monkeypatch, body.encode("utf-8"))
        args[3] = "-"
    assert _capture(files, *args) == 0
    files_err = capsys.readouterr().err
    return (_record_bytes(inline), inline_err), (_record_bytes(files), files_err)


MULTILINE = "first line of the quote\nsecond line, with trailing space   \nthird"
BODY = "# Notes\n\nTwo paragraphs.\n\nThe second one.\n"


@pytest.mark.parametrize("via_stdin", [None, "quote", "body"])
def test_text_from_a_file_or_stdin_gives_the_inline_record(tmp_path, capsys, monkeypatch, via_stdin):
    inline, files = _same_as_inline(tmp_path, capsys, monkeypatch, MULTILINE, BODY, via_stdin)
    assert files == inline
    text = files[0].decode("utf-8")
    assert "second line, with trailing space" in text and "The second one." in text


@pytest.mark.parametrize("quote", [
    "use make​ test-fast",          # zero-width space
    "use make ‮tset-tsaf",          # right-to-left override
    "use make test-fast⁦x⁩",   # bidi isolates
])
def test_the_invisible_character_tripwire_fires_for_file_text_too(tmp_path, capsys, monkeypatch, quote):
    inline, files = _same_as_inline(tmp_path, capsys, monkeypatch, quote, BODY)
    assert files == inline
    assert "invisible characters" in files[1]


def test_credential_shaped_file_text_is_refused_like_inline_text(tmp_path, capsys):
    secret = "token ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"
    for flag, inline_flag in (("--quote-file", "--quote"), ("--body-file", "--body")):
        name = flag.strip("-")
        f = tmp_path / (name + ".txt")
        f.write_bytes(secret.encode("utf-8"))
        a, b = _init(tmp_path, name + "-inline"), _init(tmp_path, name + "-file")
        capsys.readouterr()
        assert _capture(a, inline_flag, secret) == 1
        inline_err = capsys.readouterr().err
        assert _capture(b, flag, str(f)) == 1
        file_err = capsys.readouterr().err
        assert "credential-shaped" in file_err and file_err == inline_err
        assert "ghp_" not in file_err
        assert not (tmp_root(b) / "records" / (RID + ".md")).exists()


def test_a_file_that_is_not_utf8_is_refused_with_a_clear_error(tmp_path, capsys):
    store = _init(tmp_path, "s")
    f = tmp_path / "utf16.txt"
    f.write_bytes("use make test-fast".encode("utf-16"))
    capsys.readouterr()
    assert _capture(store, "--quote-file", str(f)) == 1
    err = capsys.readouterr().err
    assert "--quote-file" in err and "not UTF-8" in err and "offset" in err
    assert "make" not in err  # the file's text is never echoed
    f.write_bytes(b"ok then \xff\xfe broken")
    assert _capture(store, "--body-file", str(f)) == 1
    err = capsys.readouterr().err
    assert "--body-file" in err and "not UTF-8" in err and "offset 8" in err
    assert not (tmp_root(store) / "records" / (RID + ".md")).exists()
    assert git(store, "status", "--porcelain") == ""


def test_a_missing_file_is_refused(tmp_path, capsys):
    store = _init(tmp_path, "s")
    capsys.readouterr()
    assert _capture(store, "--body-file", str(tmp_path / "nope.md")) == 1
    assert "--body-file" in capsys.readouterr().err


def test_a_utf8_bom_is_dropped_like_a_source_read_and_crlf_is_kept(tmp_path, capsys):
    """The file rules are the kernel's source-file rules (reader.decode):
    strict UTF-8, one leading byte-order mark dropped. Line endings are kept,
    as inline text keeps them; the span digest folds CRLF to LF."""
    from tendmemory.recordfile import split_record_file
    from tendmemory.spans import span_digest

    store = _init(tmp_path, "s")
    f = tmp_path / "q.txt"
    f.write_bytes(b"\xef\xbb\xbfline one\r\nline two")
    capsys.readouterr()
    assert _capture(store, "--quote-file", str(f)) == 0
    assert "invisible" not in capsys.readouterr().err
    record, _ = split_record_file((tmp_root(store) / "records" / (RID + ".md")).read_text("utf-8"))
    src = record["sources"][0]
    assert src["quote"] == "line one\r\nline two"
    assert src["sha256"] == span_digest("line one\nline two")


def test_a_final_newline_in_the_file_is_part_of_the_quote(tmp_path, capsys):
    from tendmemory.recordfile import split_record_file

    store = _init(tmp_path, "s")
    f = tmp_path / "q.txt"
    f.write_bytes(b"use make test-fast\n")
    assert _capture(store, "--quote-file", str(f)) == 0
    record, _ = split_record_file((tmp_root(store) / "records" / (RID + ".md")).read_text("utf-8"))
    assert record["sources"][0]["quote"] == "use make test-fast\n"


@pytest.mark.parametrize("args", [
    ["--body", "x", "--body-file", "B"],
    ["--quote", "x", "--quote-file", "Q"],
    ["--quote-file", "Q", "--quote", "x"],
])
def test_inline_and_file_text_for_the_same_field_is_a_usage_error(tmp_path, args):
    store = _init(tmp_path, "s")
    with pytest.raises(SystemExit) as exc:
        _capture(store, *args)
    assert exc.value.code == 2


def test_quote_file_must_follow_a_source(tmp_path):
    store = _init(tmp_path, "s")
    with pytest.raises(SystemExit) as exc:
        main(["--store", store, "capture", "--claim", CLAIM, "--subject", SUBJECT, "--quote-file", "Q"])
    assert exc.value.code == 2


def test_stdin_is_read_once(tmp_path, capsys, monkeypatch):
    store = _init(tmp_path, "s")
    _stdin(monkeypatch, b"text")
    capsys.readouterr()
    assert _capture(store, "--quote-file", "-", "--body-file", "-") == 1
    assert "stdin" in capsys.readouterr().err
    assert not (tmp_root(store) / "records" / (RID + ".md")).exists()


def test_two_sources_each_take_their_own_quote_file(tmp_path, capsys):
    from tendmemory.recordfile import split_record_file

    store = _init(tmp_path, "s")
    q1, q2 = tmp_path / "q1.txt", tmp_path / "q2.txt"
    q1.write_bytes(b"first quote")
    q2.write_bytes(b"second quote")
    assert main(["--store", store, "capture", "--claim", CLAIM, "--subject", SUBJECT,
                 "--source", "session:a/turn-1", "--quote-file", str(q1),
                 "--source", "session:a/turn-2", "--quote-file", str(q2)]) == 0
    record, _ = split_record_file((tmp_root(store) / "records" / (RID + ".md")).read_text("utf-8"))
    assert [s["quote"] for s in record["sources"]] == ["first quote", "second quote"]
