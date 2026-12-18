"""A person can bind one ambiguous legacy source, never silently or in bulk."""
import copy
import json
from datetime import timedelta

import pytest

from conftest import git, hand_write, selected_input, write_files
from tendmemory import bind_json, checks, cli, gate, person, review, review_html, selectors, sidecar
from tendmemory.proposals import decision_files, iter_runs
from tendmemory.spans import span_digest
from tendmemory.store import SourceInput, StoreError

SELECT = {"kind": "json_path", "path": "$.state"}


def legacy(store, src, value=True, *, quote=True, **over):
    """Backdate the digest only, as a pre-upgrade fixture would have it."""
    text = json.dumps({"state": value})
    write_files(src, {"state.json": text})
    picked = selectors.select(text, SELECT)
    request = selected_input(
        subject="policy/feature", claim="The feature flag controls deployment.",
        sources=[SourceInput(ref="state.json", select=SELECT, quote=picked.span if quote else None)], **over)
    saved = store.capture(request)
    d, record, body = store.load(saved.id)
    record["sources"][0]["sha256"] = span_digest(picked.span)
    hand_write(store, d, record, body, commit=True)
    return saved


def stage(store, rid):
    [row] = bind_json.preview(store, rid)["sources"]
    return bind_json.propose(store, rid, row["source"], row["type"], row["preview_sha256"])


def interactive(monkeypatch):
    prompts = []
    monkeypatch.setattr(person, "is_interactive", lambda: True)

    def type_phrase(prompt):
        phrase = prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]
        prompts.append(phrase)
        return phrase

    monkeypatch.setattr("builtins.input", type_phrase)
    return prompts


def test_cli_real_review_requires_the_type_then_only_digest_changes(sstore, src, monkeypatch, capsys):
    saved = legacy(sstore, src)
    before = sstore.load(saved.id)[1]
    head = git(sstore.root, "rev-parse", "HEAD")
    monkeypatch.setattr(cli, "_store", lambda args: sstore)
    cmd = ["bind-json", saved.id]
    assert cli.main(cmd + ["--json"]) == 0
    [row] = json.loads(capsys.readouterr().out)["sources"]
    assert row["type"] == "boolean" and row["source"] == 0
    assert "quote" not in row and "value" not in row
    assert cli.main(cmd) == 0
    text = capsys.readouterr().out
    assert "original type is unknown" in text and row["preview_sha256"] in text
    assert git(sstore.root, "rev-parse", "HEAD") == head
    assert sstore.renew([saved.id])["renewed"] == []
    options = ["--source", "0", "--type", "boolean", "--preview", row["preview_sha256"]]
    assert cli.main(cmd + ["--propose", *options, "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    run, iid = result["run"], result["item"]
    for shown in [review.show(sstore, run), review_html.render(sstore, run)]:
        assert f"Bind {saved.id} source 0 as boolean" in shown
    assert sstore.load(saved.id)[1] == before
    with pytest.raises(person.PersonRequired):
        review.decide(sstore, run, accept=[iid])
    prompts = interactive(monkeypatch)
    with monkeypatch.context() as bad:
        bad.setattr("builtins.input", lambda prompt: run)
        with pytest.raises(person.PersonRequired, match="did not match"):
            review.decide(sstore, run, accept=[iid], confirm_as_person=True)
    assert not decision_files(sstore, run)
    decision = review.decide(sstore, run, accept=[iid], confirm_as_person=True)
    assert prompts == [run, f"{saved.id} source 0 boolean"]
    assert sstore.load(saved.id)[1] == before
    applied = review.apply(sstore, run, decision["review_sha256"])
    assert applied.applied == [iid], applied.refused
    expected = copy.deepcopy(before)
    expected["sources"][0]["sha256"] = span_digest("true", json_string=False)
    assert sstore.load(saved.id)[1] == expected
    assert not bind_json.preview(sstore, saved.id)["sources"]
    assert checks.compare(expected["sources"][0], sstore.source_root().read("state.json")).outcome == checks.VERIFIED
    write_files(src, {"state.json": '{"state":"true"}'})
    assert checks.compare(expected["sources"][0], sstore.source_root().read("state.json")).outcome == checks.CHANGED


@pytest.mark.parametrize("value,kind", [("true", "string"), (10, "number"), (False, "boolean"),
                                         (None, "null"), ([1], "array"), ({"key": 1}, "object")])
def test_an_ambiguous_display_never_supplies_the_old_type(sstore, src, value, kind):
    saved = legacy(sstore, src, value, quote=False)
    [row] = bind_json.preview(sstore, saved.id)["sources"]
    assert row["type"] == kind
    with pytest.raises(StoreError):
        bind_json.propose(sstore, saved.id, 0, "string" if kind != "string" else "number", row["preview_sha256"])
    assert not list(iter_runs(sstore))


def test_record_index_type_and_preview_are_all_required(sstore, src, monkeypatch):
    saved = legacy(sstore, src)
    [row] = bind_json.preview(sstore, saved.id)["sources"]
    monkeypatch.setattr(cli, "_store", lambda args: sstore)
    cmd = ["bind-json", saved.id]
    options = ["--source", "0", "--type", "boolean", "--preview", row["preview_sha256"]]
    for args in (options, ["--propose"], ["--propose", *options[:-2]], ["--propose", *options[2:]],
                 ["--propose", "--source", "1", *options[2:]], ["--propose", *options[:-1], "0" * 64]):
        assert cli.main(cmd + args) == cli.EXIT_REFUSED
    d, record, body = sstore.load(saved.id)
    hand_write(sstore, d, dict(record, claim="Changed since preview."), body)
    assert cli.main(cmd + ["--propose", *options]) == cli.EXIT_REFUSED
    assert not list(iter_runs(sstore))


def test_no_automatic_rebind_by_an_ordinary_amend(sstore, src, monkeypatch):
    saved = legacy(sstore, src)
    before = saved.path.read_bytes()
    interactive(monkeypatch)
    from tendmemory import sdk
    client = sdk.Memory(sstore.root, clock=sstore.clock)
    batch = client.propose({"action": "amend", "target": saved.id, "base_sha256": client.get(saved.id).sha256,
                            "evidence": [{"ref": "state.json", "select": SELECT}]})
    [item] = batch.items
    decision = client.decide(batch.run, accept=[item["id"]], confirm_as_person=True)
    client.apply(batch.run, confirm=decision["review_sha256"])
    assert saved.path.read_bytes() == before


def test_gate_rechecks_the_binding_even_for_a_direct_request(sstore, src):
    saved = legacy(sstore, src)
    record, base = bind_json._ordinary(sstore, saved.id)
    valid = bind_json._candidate(sstore, record, base, 0)
    binding = valid["bind_json"]
    evidence, = valid["evidence"]
    ctx = gate.GateContext.for_curate(sstore, "propose")
    assert gate.check(sstore, valid, ctx).outcome == gate.PASS
    for override in [dict(action="confirm"), dict(depends_on=[]), dict(evidence=[]),
                     dict(evidence=[evidence, evidence]), dict(evidence=[dict(evidence, ref="elsewhere.json")]),
                     dict(evidence=[dict(evidence, quote="true")]), dict(evidence=[dict(evidence, select={})]),
                     dict(evidence=[dict(evidence, sha256="a" * 64)]), dict(bind_json=dict(binding, source=False)),
                     dict(bind_json=dict(binding, type="string")), dict(bind_json=dict(binding, extra=True))]:
        assert gate.check(sstore, dict(valid, **override), ctx).outcome == gate.REJECT
    assert gate.check(sstore, valid, gate.GateContext.for_curate(sstore, "rot")).outcome == gate.REJECT


def test_live_change_blocks_every_stage_even_with_identical_display(sstore, src, monkeypatch):
    saved = legacy(sstore, src)
    before = saved.path.read_bytes()
    [row] = bind_json.preview(sstore, saved.id)["sources"]
    write_files(src, {"state.json": '{"state":"true"}'})
    with pytest.raises(StoreError, match="preview"):
        bind_json.propose(sstore, saved.id, 0, row["type"], row["preview_sha256"])
    assert not list(iter_runs(sstore))
    batch = stage(sstore, saved.id)
    [item] = batch.items
    write_files(src, {"state.json": '{"state":true}'})
    interactive(monkeypatch)
    with pytest.raises(StoreError, match="preview"):
        review.decide(sstore, batch.run, accept=[item["id"]], confirm_as_person=True)
    assert not decision_files(sstore, batch.run)
    write_files(src, {"state.json": '{"state":"true"}'})
    decision = review.decide(sstore, batch.run, accept=[item["id"]], confirm_as_person=True)
    write_files(src, {"state.json": '{"state":true}'})
    result = review.apply(sstore, batch.run, decision["review_sha256"])
    assert not result.applied and result.stale
    assert saved.path.read_bytes() == before


def test_no_preview_for_typed_ordinary_changed_or_mismatching_sources(sstore, src):
    saved = legacy(sstore, src)
    for text in ('{"state":false}', '{"state":"off"}', '{}', '{"state":true,"state":true}', '{'):
        write_files(src, {"state.json": text})
        assert not bind_json.preview(sstore, saved.id)["sources"]
    write_files(src, {"state.json": '{"state":true}'})
    d, record, body = sstore.load(saved.id)
    record["sources"][0]["quote"] = "mismatch"
    hand_write(sstore, d, record, body)
    assert not bind_json.preview(sstore, saved.id)["sources"]
    record["sources"][0]["quote"] = "true"
    for tag in (True, False):
        record["sources"][0]["sha256"] = span_digest("true", json_string=tag)
        hand_write(sstore, d, record, body)
        assert not bind_json.preview(sstore, saved.id)["sources"]
    record["sources"][0].update(quote="open", sha256=span_digest("open"))
    hand_write(sstore, d, record, body)
    write_files(src, {"state.json": '{"state":"open"}'})
    assert not bind_json.preview(sstore, saved.id)["sources"]


def test_preserves_unrelated_sources_and_disambiguates_one_index(sstore, src, monkeypatch):
    write_files(src, {"state.yml": "state: yes\nother: 17\n"})
    other = {"kind": "json_path", "path": "$.other"}
    saved = sstore.capture(selected_input(sources=[
        SourceInput("state.yml", select=SELECT), SourceInput("state.yml", select=other)]))
    d, record, body = sstore.load(saved.id)
    for source, display in zip(record["sources"], ("true", "17")):
        source["sha256"] = span_digest(display)
    hand_write(sstore, d, record, body, commit=True)
    first, second = bind_json.preview(sstore, saved.id)["sources"]
    assert first["source"] == 0 and first["type"] == "boolean"
    assert second["source"] == 1 and second["type"] == "number"
    with pytest.raises(StoreError):
        bind_json.propose(sstore, saved.id, 1, "number", first["preview_sha256"])
    batch = bind_json.propose(sstore, saved.id, 1, "number", second["preview_sha256"])
    [item] = batch.items
    interactive(monkeypatch)
    decision = review.decide(sstore, batch.run, accept=[item["id"]], confirm_as_person=True)
    assert review.apply(sstore, batch.run, decision["review_sha256"]).applied == [item["id"]]
    expected = copy.deepcopy(record)
    expected["sources"][1]["sha256"] = span_digest("17", json_string=False)
    assert sstore.load(saved.id)[1] == expected
    [remaining] = bind_json.preview(sstore, saved.id)["sources"]
    assert remaining["source"] == 0 and remaining["preview_sha256"] != first["preview_sha256"]


def test_never_opens_sensitive_or_noncurrent_records(sstore, src, monkeypatch, clock, capsys):
    saved = legacy(sstore, src)
    secret = sstore.capture(selected_input(sensitive=True, claim="Secret information."))
    monkeypatch.setattr(sidecar, "open_entry", lambda *a: pytest.fail("opened a sidecar"))
    monkeypatch.setattr(cli, "_store", lambda args: sstore)
    assert cli.main(["bind-json", secret.id, "--json"]) == cli.EXIT_REFUSED
    output = capsys.readouterr()
    assert not output.out and "Secret information" not in output.err
    clock.state["now"] += timedelta(days=500)
    with pytest.raises(StoreError):
        bind_json.preview(sstore, saved.id)
    assert not list(iter_runs(sstore))


def test_no_class_changes_at_apply(sstore, src, monkeypatch):
    saved = legacy(sstore, src)
    before = saved.path.read_bytes()
    batch = stage(sstore, saved.id)
    [item] = batch.items
    interactive(monkeypatch)
    decision = review.decide(sstore, batch.run, accept=[item["id"]], confirm_as_person=True)
    monkeypatch.setattr(sstore, "stamp_authority", lambda record: dict(record, authority="system_of_record"))
    result = review.apply(sstore, batch.run, decision["review_sha256"])
    assert not result.applied and result.stale
    assert saved.path.read_bytes() == before


def test_cannot_retarget_the_source_behind_a_preview(sstore, src, tmp_path):
    saved = legacy(sstore, src)
    [row] = bind_json.preview(sstore, saved.id)["sources"]
    path = src / "state.json"
    same = src / "same.json"
    path.rename(same)
    path.symlink_to(same)
    assert not bind_json.preview(sstore, saved.id)["sources"]
    replacement = tmp_path / "another-source"
    replacement.mkdir()
    (replacement / "state.json").write_bytes(same.read_bytes())
    sstore.config["source_root"] = str(replacement)
    [new_row] = bind_json.preview(sstore, saved.id)["sources"]
    assert row["preview_sha256"] != new_row["preview_sha256"]
    with pytest.raises(StoreError, match="preview"):
        bind_json.propose(sstore, saved.id, 0, "boolean", row["preview_sha256"])
    assert not list(iter_runs(sstore))
