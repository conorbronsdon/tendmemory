"""Record file parse, write and digests."""
import pytest

from tendmemory.recordfile import (
    RecordFileError, file_errors, render_record_file, split_record_file,
)
from tendmemory.spans import normalize_span, span_digest

RECORD = {
    "schema_version": 1,
    "id": "round-trip",
    "mode": "value",
    "subject": "project/x/y",
    "claim": "Colons: here, unicode éß, and a line\n---\nthat is only dashes.",
    "status": "active",
    "valid_from": "2026-12-07",
    "recorded_at": "2026-12-07T12:00:00Z",
    "sources": [{"ref": "session:a/turn-1", "quote": "yes: 2026-01-01\n...", "sha256": span_digest("yes: 2026-01-01\n...")}],
    "review": {"next_review": "2027-03-07"},
}


def test_round_trip_keeps_strings_and_types():
    text = render_record_file(RECORD, "Body for people.")
    record, body = split_record_file(text)
    assert record == RECORD
    assert isinstance(record["valid_from"], str)
    assert isinstance(record["recorded_at"], str)
    assert body.strip() == "Body for people."
    assert file_errors(text) == []


def test_written_file_has_lf_and_quoted_dates():
    text = render_record_file(RECORD)
    assert "\r" not in text
    assert 'valid_from: "2026-12-07"' in text or "valid_from: '2026-12-07'" in text
    assert text.startswith("---\n")


def test_delimiter_must_be_a_whole_line():
    good = render_record_file(RECORD)
    assert file_errors("--- \n" + good[4:])
    assert file_errors("text\n" + good)
    assert file_errors("---\nid: a\n")  # never closed
    assert file_errors("---\nid: a\n ---\n")  # an indented delimiter does not close it


def test_crlf_file_is_read():
    text = render_record_file(RECORD).replace("\n", "\r\n")
    record, _ = split_record_file(text)
    assert record["id"] == "round-trip"


def test_unquoted_date_is_not_a_string():
    record, _ = split_record_file("---\nvalid_from: 2026-12-07\n---\n")
    assert not isinstance(record["valid_from"], str)


def test_sensitive_stub_body_must_be_empty():
    stub = {"id": "s-abcdefghij", "sensitive": True}
    assert file_errors("---\nid: s-abcdefghij\nsensitive: true\n---\n") == []
    assert file_errors("---\nid: s-abcdefghij\nsensitive: true\n---\nsecret text\n")
    with pytest.raises(RecordFileError):
        render_record_file(stub, "text")


def test_span_digest_normalization():
    assert normalize_span("a  \r\nb\t\rc") == "a\nb\nc"
    assert span_digest("a  \r\nb") == span_digest("a\nb")
    assert span_digest("a") != span_digest("a\n")
    # Known value, independent of the implementation.
    assert span_digest("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_wrong_quote_digest_is_a_file_error():
    bad = dict(RECORD, sources=[{"ref": "x", "quote": "q", "sha256": "0" * 64}])
    text = render_record_file(bad)
    assert "span digest does not match its quote" in file_errors(text)
