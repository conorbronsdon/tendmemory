"""Slice C configuration: the pass budget (`curation`) and the per-curator
toggles of the extra-curators module (`curators`)."""
import pytest

from tendmemory import config as cfg

from conftest import make_store


def test_new_stores_carry_the_pass_budget_and_curator_toggles():
    c = cfg.default_config("standard")
    assert c["curation"] == {"records": 40, "source_reads": 60, "proposals": 20, "tokens": 20000}
    assert c["curators"] == {"contradiction": False, "pattern": False, "lineage": False}
    assert cfg.shape_problems(c) == []


def test_a_store_written_before_these_keys_still_runs_on_defaults():
    c = cfg.default_config("standard")
    del c["curation"], c["curators"]
    assert cfg.shape_problems(c) == []
    assert cfg.curation(c)["proposals"] == 20
    assert cfg.curators(c) == {"contradiction": False, "pattern": False, "lineage": False}


@pytest.mark.parametrize("bad", [
    {"records": 0}, {"proposals": "many"}, {"unknown": 3}, {"tokens": True},
])
def test_malformed_budget_is_a_shape_problem(bad):
    c = cfg.default_config("standard")
    c["curation"] = dict(c["curation"], **bad)
    assert cfg.shape_problems(c)


def test_malformed_curator_toggles_are_a_shape_problem():
    c = cfg.default_config("standard")
    c["curators"] = {"contradiction": "yes", "pattern": False, "lineage": False}
    assert cfg.shape_problems(c)
    c["curators"] = {"contradiction": False, "pattern": False, "lineage": False, "other": True}
    assert cfg.shape_problems(c)


def test_contradiction_is_toggled_apart_and_turns_on_extra_curators():
    std = cfg.default_config("standard")
    new, notes = cfg.apply_change(std, "curators.contradiction", "on")
    assert new["curators"]["contradiction"] is True
    assert new["modules"]["extra-curators"] is True
    assert new["curators"]["pattern"] is False and new["curators"]["lineage"] is False
    assert any("extra-curators" in n for n in notes)
    # A feature toggle: neither direction lowers protection.
    assert cfg.loosening_reasons(std, new) == []
    off, _ = cfg.apply_change(new, "curators.contradiction", "off")
    assert cfg.loosening_reasons(new, off) == []


@pytest.mark.parametrize("name", ["pattern", "lineage"])
def test_pattern_and_lineage_are_toggled_apart_and_off_in_every_preset(name):
    for profile in ("minimal", "standard", "strict"):
        assert cfg.default_config(profile)["curators"] == {"contradiction": False, "pattern": False,
                                                           "lineage": False}
    std = cfg.default_config("standard")
    new, notes = cfg.apply_change(std, "curators." + name, "on")
    assert new["curators"][name] is True and new["modules"]["extra-curators"] is True
    assert [n for n, on in new["curators"].items() if on] == [name]
    assert cfg.loosening_reasons(std, new) == []


def test_extra_curators_cannot_go_off_under_an_enabled_curator():
    new, _ = cfg.apply_change(cfg.default_config("standard"), "curators.contradiction", "on")
    with pytest.raises(cfg.ConfigError, match="contradiction"):
        cfg.apply_change(new, "modules.extra-curators", "off")


def test_extra_curators_is_provided():
    new, _ = cfg.apply_change(cfg.default_config("standard"), "curators.contradiction", "on")
    assert "extra-curators" not in cfg.on_but_not_provided(new)


@pytest.mark.parametrize("key,value,loosens", [
    ("curation.proposals", "30", True),
    ("curation.proposals", "10", False),
    ("curation.records", "50", True),
    ("curation.source_reads", "10", False),
    ("curation.tokens", "90000", True),
])
def test_raising_a_cap_needs_a_person(key, value, loosens):
    std = cfg.default_config("standard")
    new, _ = cfg.apply_change(std, key, value)
    assert bool(cfg.loosening_reasons(std, new)) is loosens


def test_loosening_is_judged_against_defaults_when_the_key_was_absent():
    old = cfg.default_config("standard")
    del old["curation"]
    new, _ = cfg.apply_change(old, "curation.proposals", "30")
    assert cfg.loosening_reasons(old, new)
    new, _ = cfg.apply_change(old, "curation.proposals", "5")
    assert cfg.loosening_reasons(old, new) == []


def test_safest_has_every_extra_curator_off_and_the_default_budget():
    s = cfg.safest({"curators": {"contradiction": True, "pattern": False, "lineage": False},
                    "curation": {"records": 400, "source_reads": 60, "proposals": 200, "tokens": 1}})
    assert s["curators"]["contradiction"] is False
    assert s["curation"]["proposals"] == 20 and "accept_floor" not in s["curation"]


def test_store_change_through_the_kernel(tmp_path, clock):
    store = make_store(tmp_path, clock)
    assert store.config_change("curators.contradiction", "on")["status"] == "applied"
    assert store.config["modules"]["extra-curators"] is True
    assert store.config_change("curation.proposals", "50")["status"] == "pending"
    assert store.config_change("curation.proposals", "5")["status"] == "applied"
    assert cfg.curation(store.config)["proposals"] == 5
