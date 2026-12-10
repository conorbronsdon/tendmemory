"""The stored-document sweep (round 18): every key of every document a run
stores, deleted and set in turn to a wrong value, refuses the run whole.

The matrix runs against the loader directly. The corpus is what the kernel
writes: a pass with changes and a downgraded flag (with its original), a
contradiction pass with a bound flag, a gone report and its rechecks, the
same flag as an older version wrote it (no `bound`), decision records with
an accepted change, an accepted gone report, a person's own resolution and
an `original` resolution, and an apply receipt. After every edit to a
decision entry its digest is recomputed, so the edit is caught by the shape
check and not by the digest. A short list, written out below, names the
edits that leave a document valid; every other edit must refuse the run,
and nothing reads a record while the loader decides. A few end-to-end cases
run the CLI."""

import json
import shutil

import pytest

from conftest import basic_input, git, selected_input
from test_slice_c_fixes3 import at_terminal, change_validity, contradiction, down, plan_id, two_rules  # noqa: F401
from tendmemory import curate, proposals, review
from tendmemory.cli import main
from tendmemory.proposals import RunRefused, digest, file_digest, load_run, record_digest
from tendmemory.store import Store

SAID = "They no longer conflict."
# Wrong values for any field. "../../outside" is also tried on every field
# that names a record.
VALUES = [None, 5, True, [], {}, [5]]
RECORD_FIELDS = ("target", "survivor", "id")


def build(store):
    """Runs and decision records as the kernel writes them."""
    a, b = two_rules(store)
    c = store.capture(basic_input(id="third-rule", subject="x/third", claim="Tabs, not spaces.")).id
    d = store.capture(selected_input()).id
    run, flag = contradiction(store, a, b)
    change_validity(store, a)
    new_flag = {"action": "flag", "target": c, "base_sha256": record_digest(store, c), "reasoning": "Clash.",
                "cites": [{"id": c, "sha256": record_digest(store, c)}, {"id": b, "sha256": record_digest(store, b)}]}
    ref = "%s#%s" % (run, flag["id"])
    flags = curate.curate(store, "contradiction", proposals=[new_flag], gone=[ref], plan_id=plan_id(store)).run
    unread = dict(down(store, d, 2), evidence=[{"ref": "ops/nothing-here.md", "select": {"kind": "whole"}}])
    wrong = {"action": "down_weight", "target": d}           # rejected by the gate
    changes = curate.curate(store, "rot", proposals=[dict(down(store, d, 0), confidence="low"), down(store, b, 1),
                                                     unread, wrong]).run
    data = load_run(store, changes)
    assert [i["action"] for i in data["items"]] == ["down_weight", "down_weight", "flag"], data["items"]
    assert data["items"][2].get("original"), data["items"][2]
    review.decide(store, changes, accept=["rot-001"], resolve={"rot-003": "original"},
                  statements={"rot-003": "Rarely used now."}, confirm_as_person=True)
    review.decide(store, flags, accept=["contradiction-002"], resolve={"contradiction-001": "retract:never_true@" + b},
                  statements={"contradiction-002": SAID, "contradiction-001": "Tabs is wrong."},
                  confirm_as_person=True)
    out = review.decide(store, changes, accept=["rot-002"], confirm_as_person=True)
    review.apply(store, changes, out["review_sha256"])
    return {"changes": changes, "flags": flags}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    """The corpus, built once; each test works on its own copy."""
    from conftest import NOW, REGISTER, make_repo, store_on
    from tendmemory import person

    base = tmp_path_factory.mktemp("sweep")
    state = {"now": NOW}

    def clock():
        return state["now"]
    clock.state = state
    with pytest.MonkeyPatch.context() as mp:
        # What conftest's function-scoped isolated_git and no_network give
        # every test, for a fixture that runs before them.
        empty = base / "gitconfig"
        empty.write_text("", encoding="utf-8")
        mp.setenv("GIT_CONFIG_GLOBAL", str(empty))
        mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
        for k in ("GIT_AUTHOR", "GIT_COMMITTER"):
            mp.setenv(k + "_NAME", "Test Author")
            mp.setenv(k + "_EMAIL", "author@example.invalid")
        for name in ("TENDMEM_STORE", "TENDMEM_RUNTIME", "TENDMEM_CAPTURE", "TENDMEM_SESSION",
                     "TENDMEM_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN"):
            mp.delenv(name, raising=False)
        mp.setenv("TENDMEM_REMOTE_OFFLINE", "1")
        mp.setenv("TENDMEM_KEYS", "dir")
        mp.setenv("TENDMEM_KEY_DIR", str(base / "keys"))
        mp.setattr(person, "is_interactive", lambda: True)
        mp.setattr(person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0])
        src = make_repo(base / "src", {"ops/approvals.md": REGISTER})
        store = store_on(base, clock, src, "minimal")
        runs = build(store)
    return store.root, clock, runs


@pytest.fixture
def corpus(built, tmp_path, at_terminal):
    root, clock, runs = built
    shutil.copytree(root, tmp_path / "store", symlinks=True)
    return Store(tmp_path / "store", clock=clock, runtime="test-runtime"), runs


def paths(doc, prefix=()):
    """Every JSON path in a document. A selector and a pointer are any JSON
    object until the gate reads them at apply, so the walk stops at them."""
    if isinstance(doc, dict):
        for k, v in doc.items():
            yield prefix + (k,)
            if k not in ("select", "pointer"):
                yield from paths(v, prefix + (k,))
    elif isinstance(doc, list):
        for n, v in enumerate(doc):
            yield prefix + (n,)
            yield from paths(v, prefix + (n,))


def get(doc, path):
    for k in path:
        doc = doc[k]
    return doc


def edits(doc, name):
    """(path, op, value): every key deleted, every value replaced, and a key
    no table lists added to every object. In an apply receipt (the kernel
    audit's format), only the fields read here."""
    if name != "receipt":
        yield (), "add", None
    for path in paths(doc):
        if name == "receipt" and path[0] not in ("review_seq", "stale", "refused"):
            continue
        if name != "receipt" and isinstance(get(doc, path), dict) and path[-1] not in ("select", "pointer"):
            yield path, "add", None
        if isinstance(path[-1], str):
            yield path, "delete", None
        for value in VALUES:
            yield path, "set", value
        if path[-1] in RECORD_FIELDS or "records" in path or "cites" in path or "bound" in path:
            yield path, "set", "../../outside"


def apply_edit(doc, path, op, value):
    import copy

    doc = copy.deepcopy(doc)
    if op == "add":
        path = path + ("unlisted",)
        get(doc, path[:-1])["unlisted"] = 1
    elif op == "delete":
        del get(doc, path[:-1])[path[-1]]
    else:
        get(doc, path[:-1])[path[-1]] = value
    if "accepted" in path and len(path) > 3 and path[2] == "item":
        # The edit is caught by the shape check, not by the entry digest.
        entry = get(doc, path[:2])
        if isinstance(entry, dict) and isinstance(entry.get("item"), dict):
            entry["digest"] = digest(entry["item"])
    return doc


def label(path, op, value):
    """A path with list positions and item ids written generically."""
    parts = []
    for k in path:
        parts.append("[]" if isinstance(k, int) else k)
    return "/".join(parts), op, json.dumps(value)


# Edits that leave a document valid: an optional key removed, or a value the
# table allows (an empty list, any object as a selector, any text or none as
# the target the gate's rejection summary names). Every other edit refuses
# the run.
STILL_VALID = {
    # proposals.json
    ("items", "set", "[]"), ("rejected", "set", "[]"), ("rechecks", "delete", "null"), ("rechecks", "set", "[]"),
    ("rechecks/[]/items", "set", "[]"),
    ("rejected/[]/action", "set", "null"), ("rejected/[]/target", "set", "null"),
    ("rejected/[]/target", "set", '"../../outside"'), ("rejected/[]/index", "set", "5"),
    ("rejected/[]/reasons", "set", "[]"),
    ("items/[]/confidence", "delete", "null"), ("items/[]/gate", "delete", "null"), ("items/[]/gate", "set", "[]"),
    ("items/[]/cites", "delete", "null"),                # a flag about evidence, not records (legacy flag)
    ("items/[]/bound", "delete", "null"),                # a flag written before material binding
    ("items/[]/evidence", "set", "[]"),
    ("items/[]/evidence/[]/select", "delete", "null"), ("items/[]/evidence/[]/select", "set", "{}"),
    ("items/[]/evidence/[]/sha256", "delete", "null"), ("items/[]/evidence/[]/authority", "delete", "null"),
    ("items/[]/evidence/[]/observed_at", "delete", "null"), ("items/[]/evidence/[]/unverified", "delete", "null"),
    ("items/[]/original/id", "delete", "null"), ("items/[]/original/evidence", "set", "[]"),
    ("items/[]/original/evidence/[]/select", "delete", "null"),
    ("items/[]/original/evidence/[]/select", "set", "{}"),
    ("items/[]/original/evidence/[]/unverified", "delete", "null"),
    # decision records
    ("accepted", "set", "[]"),
    ("accepted/[]/item/confidence", "delete", "null"), ("accepted/[]/item/evidence", "set", "[]"),
    ("accepted/[]/item/evidence/[]/select", "delete", "null"),
    ("accepted/[]/item/evidence/[]/select", "set", "{}"),
    ("accepted/[]/item/evidence/[]/sha256", "delete", "null"),
    ("accepted/[]/item/evidence/[]/authority", "delete", "null"),
    ("accepted/[]/item/evidence/[]/observed_at", "delete", "null"),
    ("accepted/[]/item/evidence/[]/unverified", "delete", "null"),
    # an apply receipt
    ("review_seq", "set", "5"),
}


def documents(store, runs):
    """(name, path, parsed) for every stored document of the two runs."""
    out = []
    for run in runs.values():
        base = store.root / "proposals" / run
        out.append(("proposals", base / "proposals.json"))
        out += [("decision", p) for p in sorted((base / "decisions").glob("*.json"))]
    out += [("receipt", p) for p in store._receipt_paths() if p.name.endswith("-apply.json")]
    docs = [(name, path, json.loads(path.read_text(encoding="utf-8"))) for name, path in out]
    # The contradiction run as an older version wrote its flag: no `bound`.
    path = store.root / "proposals" / runs["flags"] / "proposals.json"
    legacy = json.loads(path.read_text(encoding="utf-8"))
    for item in legacy["items"]:
        if item["action"] == "flag":
            del item["bound"]
    return docs + [("legacy", path, legacy)]


def run_of(store, runs, path):
    for run in runs.values():
        if run in str(path) or run in path.read_text(encoding="utf-8"):
            return run
    raise AssertionError(path)


def test_the_corpus_is_valid_and_covers_every_kind_of_item(corpus):
    store, runs = corpus
    for run in runs.values():
        load_run(store, run)
    seen = set()
    [(_, path, legacy)] = [d for d in documents(store, runs) if d[0] == "legacy"]
    original = path.read_bytes()
    path.write_text(json.dumps(legacy), encoding="utf-8")
    load_run(store, runs["flags"])
    path.write_bytes(original)
    for name, _, doc in documents(store, runs):
        for item in doc.get("items", []) + [e["item"] for e in doc.get("accepted", [])]:
            seen.add((name, item["action"], "bound" in item, "original" in item, "resolved_from" in item))
    assert ("proposals", "flag", True, False, False) in seen and ("proposals", "flag", True, True, False) in seen
    assert ("legacy", "flag", False, False, False) in seen
    assert ("proposals", "conflict_gone", True, False, False) in seen
    assert ("decision", "down_weight", False, False, True) in seen        # an original resolution
    assert ("decision", "retract", False, False, True) in seen           # a person's own resolution
    assert ("decision", "conflict_gone", True, False, False) in seen
    assert any(name == "receipt" for name, _, _ in documents(store, runs))


def test_a_legacy_flag_without_bound_is_valid(corpus):
    store, runs = corpus
    path = store.root / "proposals" / runs["flags"] / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    [flag] = [i for i in data["items"] if i["action"] == "flag"]
    del flag["bound"]
    path.write_text(json.dumps(data), encoding="utf-8")
    load_run(store, runs["flags"])
    flag["base_sha256"] = 5
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(RunRefused):
        load_run(store, runs["flags"])


def test_every_edit_to_a_stored_document_refuses_the_run(corpus, monkeypatch):
    store, runs = corpus
    read = []
    monkeypatch.setattr(Store, "_record_path", lambda self, rid: read.append(rid) or (None, None))
    valid, missed = set(), []
    for name, path, doc in documents(store, runs):
        run = run_of(store, runs, path)
        original = path.read_bytes()
        try:
            for edit in edits(doc, name):
                changed = apply_edit(doc, *edit)
                if changed == doc:
                    continue
                path.write_text(json.dumps(changed), encoding="utf-8")
                try:
                    load_run(store, run)
                except RunRefused as exc:
                    assert str(exc).startswith("run %s is refused" % run), exc
                    continue
                key = label(*edit)
                valid.add(key)
                if key not in STILL_VALID:
                    missed.append((name, key))
        finally:
            path.write_bytes(original)
    assert read == []                       # the loader reads no record
    assert missed == [], sorted(set(missed))
    # Each listed edit was seen and left its document valid.
    assert STILL_VALID <= valid, sorted(STILL_VALID - valid)


def test_an_edit_that_leaves_a_document_valid_still_shows_and_plans(corpus):
    """The edits the table allows are pushed through show and both plans."""
    store, runs = corpus
    path = store.root / "proposals" / runs["changes"] / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    for item in data["items"]:
        item["evidence"] = [dict(e, select={}) for e in item["evidence"]]
        item.pop("confidence", None)
    path.write_text(json.dumps(data), encoding="utf-8")
    for fmt in ("text", "diff", "json"):
        review.show(store, runs["changes"], fmt)
    curate.plan(store, "rot")
    curate.plan(store, "contradiction")


def test_a_failure_inside_the_check_refuses_the_run(corpus, monkeypatch):
    store, runs = corpus

    def boom(*a, **kw):
        raise RecursionError("deep")
    monkeypatch.setattr(proposals, "_item_shape", boom)
    with pytest.raises(RunRefused):
        load_run(store, runs["changes"])


# ------------------------------------------------------------ end to end


def cli(store, *args):
    return main(["--store", str(store.root)] + list(args))


def break_item(store, run):
    path = store.root / "proposals" / run / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["items"][0]["evidence"] = [{"quote": "no ref"}]
    path.write_text(json.dumps(data), encoding="utf-8")
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "-m", "notes: by hand")


@pytest.fixture
def inside(monkeypatch):
    """Every path _record_path returns is a file inside the store."""
    real = Store._record_path

    def checked(self, rid):
        d, p = real(self, rid)
        if p is not None:
            assert self.root.resolve() in p.resolve().parents, (rid, p)
        return d, p
    monkeypatch.setattr(Store, "_record_path", checked)


def test_cli_review_of_a_refused_run_prints_one_line(corpus, inside, capsys):
    store, runs = corpus
    break_item(store, runs["changes"])
    capsys.readouterr()
    for args in ((), ("--format", "json"), ("--format", "diff")):
        assert cli(store, "review", runs["changes"], *args) != 0
        out, err = capsys.readouterr()
        assert out == "" and err.count("\n") == 1 and "is refused" in err, (out, err)


def test_cli_decide_on_a_refused_run_writes_nothing(corpus, inside, capsys):
    store, runs = corpus
    break_item(store, runs["changes"])
    before = git(store.root, "rev-parse", "HEAD")
    assert cli(store, "review", runs["changes"], "--reject", "rot-002", "--confirm-as-person") != 0
    assert git(store.root, "rev-parse", "HEAD") == before
    assert git(store.root, "status", "--porcelain") == ""


def test_cli_apply_of_a_refused_run_writes_nothing(corpus, inside, capsys):
    store, runs = corpus
    [(_, dpath)] = proposals.decision_files(store, runs["flags"])
    decision = json.loads(dpath.read_text(encoding="utf-8"))
    entry = decision["accepted"][0]
    entry["item"]["records"] = [5]
    entry["digest"] = digest(entry["item"])
    dpath.write_text(json.dumps(decision), encoding="utf-8")
    git(store.root, "add", "-A")
    git(store.root, "commit", "-q", "-m", "notes: by hand")
    receipts = sorted(store._receipt_paths())
    before = git(store.root, "rev-parse", "HEAD")
    assert cli(store, "apply", runs["flags"], "--confirm", file_digest(dpath)) != 0
    assert sorted(store._receipt_paths()) == receipts and git(store.root, "rev-parse", "HEAD") == before


def test_cli_curation_treats_a_refused_run_as_absent_and_doctor_warns(corpus, inside, capsys):
    store, runs = corpus
    break_item(store, runs["flags"])
    assert cli(store, "curate", "contradiction", "--plan") == 0
    assert any(runs["flags"] in w and "is refused" in w for w in store.doctor().warnings)


def test_cli_the_other_run_is_unaffected(corpus, inside, capsys):
    store, runs = corpus
    break_item(store, runs["flags"])
    assert cli(store, "review", runs["changes"], "--format", "diff") == 0
    assert "rot-001" in capsys.readouterr().out


def test_cli_a_malformed_apply_receipt_for_the_run_refuses_it(corpus, inside, capsys):
    store, runs = corpus
    [receipt] = [p for p in store._receipt_paths() if p.name.endswith("-apply.json")]
    data = json.loads(receipt.read_text(encoding="utf-8"))
    data["refused"] = [{"id": 5, "count": 1}]
    receipt.write_text(json.dumps(data), encoding="utf-8")
    capsys.readouterr()
    assert cli(store, "review", runs["changes"]) != 0
    assert "is refused" in capsys.readouterr().err


def test_a_run_copied_elsewhere_is_not_read_through_a_record_path_outside(corpus):
    """No path the loader is given reaches outside the store."""
    store, runs = corpus
    outside = store.root.parent / "outside.md"
    shutil.copy(next((store.root / "records").glob("*.md")), outside)
    path = store.root / "proposals" / runs["changes"] / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["items"][0]["target"] = "../../outside"
    path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(RunRefused):
        load_run(store, runs["changes"])
