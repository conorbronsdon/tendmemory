"""The standalone viewer has no decisions, active content, or unbounded source reads."""
import json

import pytest

from conftest import ACME_ROW, REGISTER, basic_input, selected_input, store_on, write_files
from tendmemory import cli, curate, person, proposals, review, review_html
from tendmemory.store import StoreError


@pytest.fixture
def changed(sstore, src):
    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    result = curate.curate(sstore, "rot")
    assert len(result.items) == 1
    return result.run, rid


def test_document_is_read_only_and_shows_only_selected_evidence(sstore, changed, capsys):
    run, _ = changed
    args = ["--store", str(sstore.root), "review", run, "--format", "html"]
    assert cli.main(args) == 0
    html = capsys.readouterr().out
    assert html.startswith("<!doctype html>") and html.endswith("</html>\n")
    assert "default-src 'none'" in html and "<script" not in html and "<form" not in html
    assert "Acme Hosting migration is pending" in html and "Approved" in html
    assert "selected span matches" in html and "A flag leaves memory unchanged" in html
    assert str(sstore.root) not in html and "1 open" in html
    assert cli.main([*args, "--accept", "rot-001", "--confirm-as-person"]) == 1
    assert "read-only" in capsys.readouterr().err
    assert not proposals.decision_files(sstore, run)


def test_changes_after_run_are_not_exported(changed, sstore, src):
    run, rid = changed
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Private revision")})
    html = review_html.render(sstore, run)
    assert "Source changed" in html and "Private revision" not in html
    path = proposals.record_file(sstore, rid)[1]
    path.write_text("changed target", encoding="utf-8")
    html = review_html.render(sstore, run)
    assert "Preview withheld" in html and "changed target" not in html and "Approved" not in html


def test_legacy_digest_cannot_establish_a_type_change(sstore, src):
    from tendmemory.spans import span_digest

    write_files(src, {"feature.json": '{"enabled":true}'})
    evidence = {"ref": "feature.json", "select": {"kind": "json_path", "path": "$.enabled"},
                "sha256": span_digest("true")}
    html = review_html._span(sstore, evidence)
    assert "Unverifiable" in html and "legacy digest has no value type" in html
    assert "Source changed" not in html and "<blockquote>" not in html
    evidence["sha256"] = span_digest("true", json_string=True)
    assert "Source changed" in review_html._span(sstore, evidence)


def test_successor_and_selected_span(tmp_path, clock, src):
    sstore = store_on(tmp_path, clock, src, "minimal")
    sstore.config_change("modules.ui", True)
    rid = sstore.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    result = curate.curate(sstore, "rot", proposals=[{
        "action": "supersede", "target": rid, "base_sha256": proposals.record_digest(sstore, rid),
        "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW)}], "valid_to": "2026-12-07",
        "successor": {"claim": "Our migration was approved."}}], model="example")
    html = review_html.render(sstore, result.run)
    assert "Our migration was approved." in html and "Selected span matches" in html
    assert "Previous claim ends" in html


def test_escape_every_field_and_hide_person_statement(standard, monkeypatch):
    rid = standard.capture(basic_input(claim="Fix <b>markup</b> & quotes.")).id
    result = curate.retract(standard, rid, "withdrawn", reason="</style><script>run()</script>\u202e")
    iid = result.items[0]["id"]
    monkeypatch.setattr(person, "require_person", lambda *args: None)
    review.decide(standard, result.run, accept=[iid], statements={iid: "My private statement."})
    html = review_html.render(standard, result.run)
    assert "&lt;b&gt;markup&lt;/b&gt; &amp; quotes" in html
    assert "<script" not in html and "&lt;script&gt;" in html and "\\u202e" in html
    assert "My private statement" not in html and "1 decided" in html


@pytest.mark.parametrize("case", ["sensitive", "credential", "malformed"])
def test_untrusted_stored_items(sstore, changed, case):
    run, _ = changed
    path = proposals.run_dir(sstore, run) / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    item = data["items"][0]
    if case == "sensitive":
        rid = sstore.capture(basic_input(sensitive=True, claim="Private note.")).id
        item.update(target=rid, base_sha256=proposals.record_digest(sstore, rid))
        item.pop("bound", None)
    elif case == "credential":
        item["reasoning"] = "password=abcdefghijk"
    else:
        item["action"] = "not-valid"
    proposals.write_json(path, data)
    if case == "malformed":
        with pytest.raises(proposals.RunRefused):
            review_html.render(sstore, run)
    else:
        html = review_html.render(sstore, run)
        assert "Preview withheld" in html and "Approved" not in html
        assert "Private note" not in html and "abcdefghijk" not in html


def test_ui_off_disables_html_only(standard):
    run = curate.curate(standard, "rot").run
    assert "No proposals to review" in review_html.render(standard, run)
    standard.config_change("modules.ui", False)
    with pytest.raises(StoreError, match="modules.ui"):
        review_html.render(standard, run)
    assert "0 items" in review.show(standard, run)


def test_invalid_selector_and_remote_do_not_trigger_a_source_read(sstore, changed, monkeypatch):
    run, _ = changed
    path = proposals.run_dir(sstore, run) / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    evidence = data["items"][0]["evidence"]
    evidence.append(dict(evidence[0], ref="github:org/project/issues/13"))
    evidence[0]["select"] = {"kind": ["lines"]}
    proposals.write_json(path, data)
    monkeypatch.setattr(type(sstore.source_root()), "read", lambda *args: pytest.fail("unexpected source read"))
    assert review_html.render(sstore, run).count("Selected span unavailable") == 2


def test_linked_run_is_refused(sstore, changed, tmp_path):
    run, _ = changed
    path = proposals.run_dir(sstore, run) / "proposals.json"
    external = tmp_path / "external.json"
    path.rename(external)
    try:
        path.symlink_to(external)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(StoreError, match="ordinary proposal"):
        review_html.render(sstore, run)
