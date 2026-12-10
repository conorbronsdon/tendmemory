"""Round 20: a second scope cut. No flag-only mode and no curator report
that settles a flag: review state changes only when a person acts.
`retracted_claim` checks each history file itself, and apply counts only
apply receipts the kernel audit counts."""

import json

import pytest

from test_slice_c_fixes import three_rejected_passes
from test_slice_c_fixes3 import at_terminal, change_validity, contradiction, down, labelled, mstore, two_rules  # noqa: F401
from test_slice_c_fixes7 import _rewrite_run
from test_slice_c_fixes9 import _retracted_file
from test_stage2_review import forge
from tendmemory import curate, review
from tendmemory import proposals as props
from tendmemory.cli import main
from tendmemory.config import ConfigError
from tendmemory.proposals import digest, file_digest, load_run
from tendmemory.recordfile import read_text
from tendmemory.store import CaptureRejected, StoreError

from conftest import basic_input, git


# ------------------------------------------------ cut 1: flag-only mode


def test_r20_rejected_passes_never_turn_changes_into_flags(mstore, at_terminal):
    rid = three_rejected_passes(mstore)
    result = curate.curate(mstore, "rot", proposals=[down(mstore, rid, 9)])
    assert [i["action"] for i in result.items] == ["down_weight"], result.items
    assert not any(r.get("kind", "").startswith("flag-only") for _, r in mstore.counted_receipts()[0])


def test_r20_no_flag_only_switch_in_the_config_or_the_cli(mstore, capsys):
    with pytest.raises((ConfigError, StoreError)):
        mstore.config_change("curation.accept_floor", "0.1")
    assert "accept_floor" not in mstore.config.get("curation", {})
    with pytest.raises(SystemExit):
        main(["--store", str(mstore.root), "budget", "--reset-flag-only", "--confirm-as-person"])


# ------------------------------------------------ cut 2: conflict_gone


def _gone_item(store, run, flag, a, b, iid):
    return {"id": iid, "action": "conflict_gone", "target": a, "recheck_of": "%s#%s" % (run, flag["id"]),
            "records": [a, b], "origin": "runtime", "held_for_person": True,
            "bound": [{"id": r, "material": props.material_digest(store, r)} for r in (a, b)],
            "review_tier": 2, "reasoning": "The curator reports that this conflict no longer holds."}


def _planted(store):
    """A stale flag, and a later run edited by hand to hold a gone report
    for it, with a hand-written decision record accepting it."""
    a, b = two_rules(store)
    run, flag = contradiction(store, a, b)
    change_validity(store, a)
    later = curate.curate(store, "contradiction", proposals=[], budget_tokens=1).run
    gid = "contradiction-001"
    item = _gone_item(store, run, flag, a, b, gid)

    def plant(data):
        data["items"].append(item)
        data["rechecks"] = [{"flag": item["recheck_of"], "outcome": "gone-for-review", "items": [gid]}]
    _rewrite_run(store, later, plant)
    said = "They no longer conflict."
    accepted = dict(item, review_source={"ref": "review:%s/1#%s" % (later, gid), "observed_at": "2026-12-07T12:00:00Z",
                                         "quote": said, "authority": "agent_report"})
    record = {"run": later, "seq": 1, "by": "owner", "at": "2026-12-07T12:00:00Z",
              "accepted": [{"id": gid, "digest": digest(accepted), "item": accepted}], "rejected": [],
              "acknowledged": [], "statements": {gid: {"by": "owner", "at": "2026-12-07T12:00:00Z", "text": said}}}
    path = store.root / "proposals" / later / "decisions" / "1.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "-m", "notes: by hand")
    return run, flag, later


def test_r20_a_planted_gone_report_drops_no_label(mstore):
    run, flag, later = _planted(mstore)
    assert labelled(mstore, flag["id"])
    assert props.flag_state(mstore, run, flag)[0] in ("needs_recheck", "recheck_escalated")
    with pytest.raises(props.RunRefused):
        load_run(mstore, later)


def test_r20_a_stored_gone_outcome_refuses_the_run(mstore):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    later = curate.curate(mstore, "contradiction", proposals=[], budget_tokens=1).run
    assert [r["outcome"] for r in load_run(mstore, later)["rechecks"]] == ["pending"]

    def plant(data):
        data["rechecks"][0]["outcome"] = "gone-for-review"
    _rewrite_run(mstore, later, plant)
    with pytest.raises(props.RunRefused):
        load_run(mstore, later)


def test_r20_a_stored_gone_item_refuses_the_run(mstore):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    later = curate.curate(mstore, "contradiction", proposals=[], budget_tokens=1).run
    item = _gone_item(mstore, run, flag, a, b, "contradiction-001")
    _rewrite_run(mstore, later, lambda data: data["items"].append(item))
    with pytest.raises(props.RunRefused):
        load_run(mstore, later)


def test_r20_no_gone_report_from_the_cli(mstore):
    with pytest.raises(SystemExit):
        main(["--store", str(mstore.root), "curate", "contradiction", "--conflict-gone", "x#contradiction-001"])


def test_r20_a_stale_flag_is_settled_by_a_person_acknowledging_it(mstore, at_terminal):
    a, b = two_rules(mstore)
    run, flag = contradiction(mstore, a, b)
    change_validity(mstore, a)
    assert labelled(mstore, flag["id"])
    review.decide(mstore, run, acknowledge=[flag["id"]], confirm_as_person=True)
    assert not labelled(mstore, flag["id"])


# ------------------------------------------------ fix 3: retraction shadowing


@pytest.mark.parametrize("folder", ["review", "records"])
def test_r20_a_same_named_file_elsewhere_does_not_hide_a_retraction(mstore, folder):
    rid = _retracted_file(mstore, mstore.root / "history")
    (mstore.root / folder).mkdir(exist_ok=True)
    (mstore.root / folder / (rid + ".md")).write_text("", encoding="utf-8")
    assert mstore.retracted_claim("Deploy only on Tuesdays.") == rid
    with pytest.raises(CaptureRejected, match="retracted"):
        mstore.capture(basic_input(id="again-one", subject="x/again", claim="Deploy only on Tuesdays."))


# ------------------------------------------------ fix 4: only audited apply receipts count


def _decided_run(store):
    a = store.capture(basic_input(id="ordinary-rule")).id
    run = curate.curate(store, "rot", proposals=[down(store, a)]).run
    [iid] = [i["id"] for i in load_run(store, run)["items"]]
    out = review.decide(store, run, accept=[iid], confirm_as_person=True)
    return a, run, iid, out


@pytest.mark.parametrize("sha", ["real", "0" * 64, 5], ids=["the review's digest", "another digest", "malformed"])
def test_r20_a_hand_committed_apply_receipt_neither_blocks_apply_nor_refuses_the_run(mstore, at_terminal, sha):
    a, run, iid, out = _decided_run(mstore)
    value = out["review_sha256"] if sha == "real" else sha
    forge(mstore, "apply", {"run": run, "review_seq": out["seq"], "review_sha256": value, "applied": [],
                            "stale": [], "refused": []}, commit_message="notes: by hand")
    load_run(mstore, run)
    assert review.apply(mstore, run, out["review_sha256"]).applied == [iid]


def test_r20_an_altered_apply_receipt_counts_for_nothing_and_a_second_apply_writes_nothing(mstore, at_terminal):
    a, run, iid, out = _decided_run(mstore)
    first = review.apply(mstore, run, out["review_sha256"])
    assert first.applied == [iid]
    receipt = first.receipt
    data = json.loads(read_text(receipt))
    receipt.write_text(json.dumps(dict(data, note="edited")), encoding="utf-8", newline="\n")
    git(mstore.root, "add", "-A")
    git(mstore.root, "commit", "-q", "-m", "notes: edit by hand")
    before = file_digest(mstore._record_path(a)[1])
    second = review.apply(mstore, run, out["review_sha256"])
    assert second.applied == [] and [e["id"] for e in second.refused + second.stale] == [iid]
    assert file_digest(mstore._record_path(a)[1]) == before


# ------------------------------------------------ round 21: a config saved before round 20


def test_r21_a_receipted_config_with_the_retired_floor_keeps_its_caps(mstore):
    import copy

    two_rules(mstore)
    old = copy.deepcopy(mstore.config)
    old["curation"] = dict(old["curation"], records=1, accept_floor=0.25)
    # As the kernel saved it before round 20: the file and its receipt, in one kernel commit.
    mstore._save_config(old, "set", mstore.runtime, change={"key": "curation.records", "value": "1"},
                        message="tendmem config: set curation.records\n")
    assert mstore.config_warning is None
    assert mstore.config["curation"]["records"] == 1
    assert len(curate.plan(mstore, "rot")["selection"]) == 1


def test_r21_each_valid_cap_is_kept_and_only_a_bad_one_defaults():
    from tendmemory import config as cfg

    c = cfg.curation({"curation": {"records": 1, "proposals": 0, "tokens": True, "unknown": 3}})
    assert c == dict(cfg.DEFAULT_CURATION, records=1)


def test_r21_a_retired_floor_holding_a_date_never_reaches_a_receipt(mstore, at_terminal):
    import datetime

    import yaml

    edited = dict(mstore.config, curation=dict(mstore.config["curation"], accept_floor=datetime.date(2026, 1, 1)))
    (mstore.root / "config.yaml").write_text(yaml.safe_dump(edited, sort_keys=False), encoding="utf-8")
    assert "accept_floor: 2026-01-01" in read_text(mstore.root / "config.yaml")
    assert main(["--store", str(mstore.root), "config", "confirm", "--accept-hand-edit", "--confirm-as-person"]) == 0
    [(_, receipt)] = [r for r in mstore.counted_receipts()[0] if r[1].get("action") == "accept_hand_edit"]
    assert "accept_floor" not in receipt["config"]["curation"]
    assert receipt["config"]["curation"] == mstore.config["curation"]
