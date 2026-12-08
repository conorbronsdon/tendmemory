"""Authority stamping: per-source classes and the record's weakest-source authority."""
import pytest

from tendmemory import authority as auth
from tendmemory.store import CaptureRejected, SourceInput

from conftest import basic_input


def test_weakest_wins():
    assert auth.record_authority(["system_of_record", "agent_report"]) == "agent_report"
    assert auth.record_authority(["principal_statement"], ["untrusted"]) == "untrusted"
    assert auth.record_authority(["system_of_record"]) == "system_of_record"


def test_external_channel_and_urls_are_untrusted():
    assert auth.stamp_source("session:1", "external", None, "c") == "untrusted"
    assert auth.stamp_source("https://example.com/x", "agent", None, "c") == "untrusted"
    assert auth.stamp_source("Makefile", "agent", None, "c") == "agent_report"


def test_caller_cannot_raise_a_class():
    # Without the authority module only two classes exist.
    v = auth.Verification(registry_match=True)
    assert auth.stamp_source("x", "agent", "the claim", "the claim", v, authority_module=False) == "agent_report"
    # With it, a top class needs the kernel's own verification...
    assert auth.stamp_source("x", "agent", "the claim", "the claim", auth.NOTHING_VERIFIED, True) == "agent_report"
    assert auth.stamp_source("x", "agent", "the claim", "the claim", v, True) == "system_of_record"
    # ...its quote...
    assert auth.stamp_source("x", "agent", None, "the claim", v, True) == "agent_report"
    # ...and a claim verbatim in the quote, or a confirmation.
    assert auth.stamp_source("x", "agent", "other words", "the claim", v, True) == "agent_report"
    assert auth.stamp_source("x", "agent", "other words", "the claim", v, True, confirmed=True) == "system_of_record"


def test_stored_higher_is_rejected():
    with pytest.raises(auth.AuthorityError):
        auth.check_stored("principal_statement", "agent_report")
    auth.check_stored("agent_report", "agent_report")
    auth.check_stored(None, "untrusted")


def test_capture_stamps_untrusted_in_minimal(minimal):
    result = minimal.capture(basic_input(
        sources=[SourceInput(ref="https://forum.example.com/t/1", quote="Limit is 60/min.")],
        invalidated_if=[],
    ))
    _, record, _ = minimal.load(result.id)
    assert record["authority"] == "untrusted"
    assert record["sources"][0]["authority"] == "untrusted"
    assert record["stance"] == "reported"


def test_capture_refuses_asserted_untrusted(minimal):
    with pytest.raises(CaptureRejected):
        minimal.capture(basic_input(
            sources=[SourceInput(ref="notes", channel="external")], stance="asserted", invalidated_if=[]))


def test_capture_cannot_make_a_rule_without_a_person(standard):
    with pytest.raises(CaptureRejected):
        standard.capture(basic_input(type="procedural"))


def test_stamp_ignores_caller_source_class(standard):
    record = {
        "id": "x-y", "claim": "c", "sources": [{"ref": "a", "authority": "system_of_record", "quote": "c"}],
    }
    stamped = standard.stamp_authority(record)
    assert stamped["sources"][0]["authority"] == "agent_report"
    assert stamped["authority"] == "agent_report"


def test_write_rejects_record_authority_above_recomputed_in_minimal(minimal):
    # The minimal schema has no upper-bound block, so only the kernel catches this.
    record = {"id": "x-y", "claim": "c", "sources": [{"ref": "a"}], "authority": "principal_statement"}
    with pytest.raises(CaptureRejected, match="higher than the recomputed"):
        minimal.stamp_authority(record)


def test_parent_lowers_authority(minimal):
    parent = minimal.capture(basic_input(
        subject="vendor/x/limit", sources=[SourceInput(ref="notes", channel="external")], invalidated_if=[]))
    child = {"id": "child-rec", "claim": "c", "sources": [{"ref": "own-work"}], "derived_from": [parent.id]}
    assert minimal.stamp_authority(child)["authority"] == "untrusted"
    with pytest.raises(CaptureRejected):
        minimal.stamp_authority(dict(child, authority="agent_report"))
    with pytest.raises(CaptureRejected, match="not in this store"):
        minimal.stamp_authority(dict(child, derived_from=["missing-parent"]))


def test_lint_finds_hand_raised_authority(minimal):
    result = minimal.capture(basic_input(invalidated_if=[]))
    text = result.path.read_text(encoding="utf-8")
    assert "\nauthority: agent_report\n" in text
    text = text.replace("\nauthority: agent_report\n", "\nauthority: principal_statement\n")
    result.path.write_text(text, encoding="utf-8", newline="\n")
    errors = minimal.lint().errors
    assert any("higher than the recomputed" in e for e in errors)
    assert minimal.get(result.id).record is None


def test_lint_warns_on_top_class_sources_it_cannot_verify(minimal):
    result = minimal.capture(basic_input(
        invalidated_if=[], sources=[SourceInput(ref="session:a/turn-1", quote="Use make test-fast.")]))
    text = result.path.read_text(encoding="utf-8").replace(
        "    authority: agent_report\n", "    authority: principal_statement\n")
    result.path.write_text(text, encoding="utf-8", newline="\n")
    assert any("cannot verify" in w for w in minimal.lint().warnings)


def _hand_write(store, rid, record):
    from tendmemory.recordfile import render_record_file

    path = store.root / "records" / (rid + ".md")
    path.write_text(render_record_file(record), encoding="utf-8", newline="\n")
    return path


def test_parent_class_is_recomputed_not_read(minimal):
    # A hand-written minimal parent with an untrusted source and no authority
    # field. Its stored field says nothing, so a child must not read
    # "agent_report" from the absence.
    parent = {
        "id": "planted-parent", "subject": "vendor/x/a", "claim": "A page said so.", "mode": "value",
        "status": "active", "stance": "reported",
        "sources": [{"ref": "https://example.com/p", "authority": "untrusted"}],
        "review": {"next_review": "2027-01-31"},
    }
    _hand_write(minimal, "planted-parent", parent)
    child = {"id": "child-rec", "claim": "c", "sources": [{"ref": "own-work"}], "derived_from": ["planted-parent"]}
    assert minimal.stamp_authority(child)["authority"] == "untrusted"
    laundered = dict(child, subject="vendor/x/b", mode="value", status="active", authority="agent_report",
                     review={"next_review": "2027-01-31"})
    _hand_write(minimal, "child-rec", laundered)
    assert any("child-rec" in e and "higher than the recomputed" in e for e in minimal.lint().errors)
    assert minimal.get("child-rec").record is None
