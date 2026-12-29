"""What a curator is told must be what the gate accepts."""
import json
import re
from importlib import resources

import pytest

from conftest import selected_input, write_files
from test_apply import APPROVED
from tendmemory import curate
from tendmemory.proposals import load_run, record_digest


def rot():
    return resources.files("tendmemory").joinpath("curators/rot.md").read_text(encoding="utf-8")


def example(store, rid):
    [block] = re.findall(r"```json\n(.*?)```", rot(), re.S)
    [proposal] = json.loads(block)
    assert (proposal["target"], proposal["base_sha256"]) == ("RECORD-ID", "BASE-SHA256-FROM-THE-PLAN")
    return dict(proposal, target=rid, base_sha256=record_digest(store, rid))


def run(store, src, change):
    rid = store.capture(selected_input(valid_from="2026-10-05")).id
    write_files(src, {"ops/approvals.md": APPROVED})
    proposal = change(example(store, rid))
    return load_run(store, curate.curate(store, "rot", proposals=[proposal]).run)


def test_the_rot_prompts_example_passes_the_gate_as_written(sstore, src):
    data = run(sstore, src, lambda p: p)
    assert data["rejected"] == []
    [item] = [i for i in data["items"] if i.get("origin") == "runtime"]
    assert item.get("downgraded_from", item["action"]) == "supersede"
    change = item.get("original", item)
    assert change["valid_to"] == "2026-11-30"
    assert change["successor"]["claim"] == (
        "The register lists Acme Hosting as Approved, dated 2026-11-30.")


@pytest.mark.parametrize("change", [
    lambda p: {("op" if k == "action" else k): v for k, v in p.items()},
    lambda p: dict(p, valid_to="2026-11-30T16:42:00Z"),
])
def test_the_two_mistakes_the_prompt_now_prevents_are_still_rejected(sstore, src, change):
    data = run(sstore, src, change)
    assert len(data["rejected"]) == 1
    assert not [i for i in data["items"] if i.get("origin") == "runtime"]


def test_the_rot_prompt_names_the_action_field_and_the_date_format():
    text = " ".join(rot().split())
    assert "`action` set to one of" in text and "`valid_to` is a date, `YYYY-MM-DD`, with no time" in text
