"""`tendmem sample` (DESIGN section 7, poisoning resistance): a random sample
of active records for a person to look at, weighted toward low-class and
recent ones, read through the one eligibility check."""

from conftest import basic_input, hand_write
from tendmemory import sample as smp
from tendmemory.cli import main
from tendmemory.recordfile import split_record_file
from tendmemory.store import SourceInput


def run(*args):
    return main(list(args))


def _capture(store, n, external=False, **over):
    src = SourceInput(ref="notes/page-%d.md" % n, channel="external") if external else \
        SourceInput(ref="session:2026-12-07-a/turn-%d" % n)
    kw = dict(claim="Fact number %d about the build." % n, subject="project/infra/fact-%d" % n,
              sources=[src])
    if external:
        kw["stance"] = "reported"
    kw.update(over)
    return store.capture(basic_input(**kw)).id


def test_sample_draws_only_eligible_records(standard):
    live = _capture(standard, 1)
    gone = _capture(standard, 2)
    path = standard.root / "records" / (gone + ".md")
    record, body = split_record_file(path.read_text(encoding="utf-8"))
    record["review"]["next_review"] = "2026-12-01"   # past: not eligible
    hand_write(standard, "records", record, body, commit=True)
    drawn = smp.sample(standard, 10, seed=1)
    assert [e["id"] for e in drawn] == [live]


def test_sample_is_seedable_and_bounded(standard):
    ids = {_capture(standard, i) for i in range(6)}
    a = [e["id"] for e in smp.sample(standard, 3, seed=7)]
    b = [e["id"] for e in smp.sample(standard, 3, seed=7)]
    assert a == b and len(a) == 3 and len(set(a)) == 3 and set(a) <= ids
    assert {e["id"] for e in smp.sample(standard, 50, seed=7)} == ids


def test_sample_weights_toward_low_class_and_recent(standard, clock):
    trusted = _capture(standard, 1)
    low = _capture(standard, 2, external=True)
    assert smp.weight("untrusted", 0) > smp.weight("agent_report", 0) > smp.weight("system_of_record", 0)
    assert smp.weight("agent_report", 0) > smp.weight("agent_report", 400)
    firsts = [smp.sample(standard, 1, seed=s)[0]["id"] for s in range(200)]
    assert firsts.count(low) > firsts.count(trusted)


def test_sample_shows_the_effective_class(standard):
    rid = _capture(standard, 1, external=True)
    entry = smp.sample(standard, 1, seed=0)[0]
    assert entry["id"] == rid and entry["class"] == "untrusted"


def test_cli_sample(standard, capsys):
    _capture(standard, 1)
    _capture(standard, 2, external=True)
    assert run("--store", str(standard.root), "sample", "-n", "5", "--seed", "3") == 0
    out = capsys.readouterr().out
    assert "project-infra-fact-1" in out and "project-infra-fact-2" in out
    assert "untrusted" in out and "sample: 2 of 2 eligible records" in out
    assert run("--store", str(standard.root), "sample", "-n", "0") == 1


def test_cli_sample_escapes_record_text(standard, capsys):
    _capture(standard, 1, claim="Plain claim‮ with a bidi control.")
    assert run("--store", str(standard.root), "sample", "--seed", "1") == 0
    out = capsys.readouterr().out
    assert "‮" not in out


def test_an_id_eligible_twice_is_drawn_once(standard, monkeypatch):
    rid = standard.capture(basic_input()).id
    real = type(standard).iter_eligible

    def twice(self):
        items = list(real(self))
        return iter(items + items)

    monkeypatch.setattr(type(standard), "iter_eligible", twice)
    got = smp.sample(standard, 5, seed=1)
    assert [g["id"] for g in got] == [rid] and smp.total(standard) == 1
