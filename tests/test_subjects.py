"""Core near-duplicate warnings depend only on public, active subject keys."""
import pytest

from conftest import basic_input, git, hand_write, make_store
from tendmemory.store import Report
from tendmemory.subjects import warn_near_duplicates

SCOPE = ("private", "owner")


def warnings(active):
    report = Report()
    warn_near_duplicates(active, report)
    assert not report.errors and not report.info
    return report.warnings


def pair(a, b):
    return {(a, SCOPE): ["first-rec"], (b, SCOPE): ["second-rec"]}


@pytest.mark.parametrize("left,right,reason", [
    ("vendors/acme/approvals", "vendor/acme/approval", "plural"),
    ("project/security-policies", "projects/security-policy", "plural"),
    ("job/queue/status", "jobs/queues/statuses", "plural"),
    ("project/fast_test", "project/fast-test", "separator"),
    ("vendor/acme/approval", "vendors/acme-hosting/approval", "sibling"),
    ("project/infra/deploy", "project/infra/depoly", "transposed"),
    ("vendor/acme/approval", "vendor/acme/aproval", "extra"),
    ("workflow/review/priority", "workflow/reveiw/priority", "transposed"),
    ("support/archive", "support/archuve", "different"),
])
def test_recognized_variations(left, right, reason):
    active = pair(left, right)
    [message] = warnings(active)
    assert reason in message
    assert "tendmem why first-rec" in message and "tendmem why second-rec" in message
    assert left not in message and right not in message
    assert warnings(dict(reversed(list(active.items())))) == [message]


@pytest.mark.parametrize("left,right", [
    ("vendor/acme/approval-status", "vendor/corvane/approval-status"),
    ("vendor/east-coast/approval", "vendor/east-branch/approval"),
    ("project/infra/release-2-4/blocker-status", "project/infra/release-2-5/blocker-status"),
    ("project/build-a/command", "project/build-b/command"),
    ("team/foo/test", "team/food/test"),
    ("team/environment/role", "team/environment/rule"),
    ("owner/ops/default-region", "project/ops/default-region"),
])
def test_legitimate_siblings_and_distinct_numbers(left, right):
    assert warnings(pair(left, right)) == []


def test_scope_boundary_and_exact_duplicates():
    active = {("project/build", ("project", "one")): ["aaa", "bbb"],
              ("project/builds", ("project", "two")): ["ccc"],
              ("projects/build", ("private", "one")): ["ddd"]}
    assert not warnings(active)


@pytest.mark.parametrize("rid", ["con", "contains space", "trailing-newline\n", "123-4567", "sk-" + "x" * 23])
def test_unsafe_identifiers_stay_out_of_warnings(rid):
    active = {("team/project", SCOPE): [rid], ("teams/project", SCOPE): ["other-note"]}
    assert not warnings(active)


def test_dense_groups_have_a_deterministic_limit():
    index = {}
    for n in range(100):
        index[(f"service{n}/policy", SCOPE)] = [f"policy{n}"]
        index[(f"service{n}/policies", SCOPE)] = [f"policies{n}"]
    notes = warnings(index)
    assert len(notes) == 51 and "first 50" in notes[-1]
    assert notes == warnings(dict(reversed(list(index.items()))))


def test_large_store_with_one_repeated_leaf():
    index = {(f"release/service{i:05d}/schedule", SCOPE): [f"service{i:05d}"] for i in range(10_000)}
    assert not warnings(index)
    index[("release/service05000/scheduel", SCOPE)] = ["one-typo"]
    [message] = warnings(index)
    assert "one-typo" in message and "service05000" in message


@pytest.mark.parametrize("profile", ["minimal", "standard", "strict"])
def test_lint_advises_without_changing_store_or_eligibility(tmp_path, clock, profile):
    store = make_store(tmp_path, clock, profile)
    for rid, topic in (("policy-one", "company/policy"), ("policy-two", "companies/policies")):
        store.capture(basic_input(id=rid, subject=topic, readers=["owner"]))
    before = git(store.root, "rev-parse", "HEAD")
    report = store.lint()
    assert not report.errors
    [warning] = [item for item in report.warnings if "near-duplicate subjects" in item]
    assert "policy-one" in warning and "policy-two" in warning
    assert "company" not in warning and "quick test" not in warning
    assert store.get("policy-one").record and store.get("policy-two").record
    assert git(store.root, "rev-parse", "HEAD") == before and not git(store.root, "status", "--porcelain")


def test_history_inbox_and_sensitive_subjects_do_not_participate(standard):
    standard.capture(basic_input(id="current-key", subject="vendor/acme/approval"))
    standard.capture(basic_input(id="draft-key", subject="vendors/acme/approval"), proposal_only=True)
    sensitive = standard.capture(basic_input(subject="vendor/acme/approvals", sensitive=True))
    _, current, _ = standard.load("current-key")
    retired = dict(current, id="retired-key", subject="vendors/acme/approvals", status="superseded",
                   superseded_by="current-key", valid_to=standard.today().isoformat())
    hand_write(standard, "history", retired)
    report = standard.lint()
    assert not report.errors
    assert not any("near-duplicate" in msg or sensitive.id in msg for msg in report.warnings)


def test_cli_reports_actionable_pairs_without_failing(standard, capsys):
    from tendmemory.cli import main

    standard.capture(basic_input(id="vendor-review", subject="vendor/acme/approval"))
    standard.capture(basic_input(id="approval-note", subject="vendors/acme/approvals"))
    assert main(["--store", str(standard.root), "lint"]) == 0
    text = capsys.readouterr().out
    assert "near-duplicate subjects" in text
    for rid in ("approval-note", "vendor-review"):
        assert "tendmem why %s --json" % rid in text
        assert main(["--store", str(standard.root), "why", rid, "--json"]) == 0
        assert '"subject": "vendor' in capsys.readouterr().out
