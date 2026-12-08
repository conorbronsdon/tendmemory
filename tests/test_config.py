"""Module toggles, dependencies, loosening and the person tripwire."""
import pytest

from tendmemory import config as cfg
from tendmemory import person
from tendmemory.person import PersonRequired
from tendmemory.store import Store, StoreError

from conftest import basic_input


@pytest.fixture
def at_terminal(monkeypatch):
    """A person at an interactive terminal who types whatever is asked."""
    asked = {}

    def ask(prompt):
        asked["prompt"] = prompt
        return prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]

    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", ask)
    return asked


def test_dependencies_turn_on_with_notes():
    new, notes = cfg.apply_change(cfg.default_config("minimal"), "modules.remote-readers", "on")
    assert new["modules"]["remote-readers"] and new["modules"]["source-registry"] and new["modules"]["authority"]
    assert len(notes) == 2


def test_module_cannot_go_off_under_a_dependent():
    with pytest.raises(cfg.ConfigError, match="source-registry"):
        cfg.apply_change(cfg.default_config("standard"), "modules.authority", "off")


def test_classification():
    std = cfg.default_config("standard")
    tighter, _ = cfg.apply_change(std, "profile", "strict")
    assert cfg.loosening_reasons(std, tighter) == []
    looser, _ = cfg.apply_change(std, "profile", "minimal")
    assert cfg.loosening_reasons(std, looser)
    risky, _ = cfg.apply_change(std, "modules.model-reviewers", "on")
    assert cfg.loosening_reasons(std, risky)
    feature, _ = cfg.apply_change(std, "modules.ui", "off")
    assert cfg.loosening_reasons(std, feature) == []
    longer, _ = cfg.apply_change(std, "review_days.slow.low", "400")
    assert cfg.loosening_reasons(std, longer)
    shorter, _ = cfg.apply_change(std, "review_days.slow.low", "10")
    assert cfg.loosening_reasons(std, shorter) == []
    labeled, _ = cfg.apply_change(std, "import.mode", "active_labeled")
    assert cfg.loosening_reasons(std, labeled)


def test_unknown_difference_is_loosening():
    std = cfg.default_config("standard")
    odd = dict(cfg.effective(std), something_new=True)
    assert cfg.loosening_reasons(std, odd)


def test_tightening_applies_at_once(minimal):
    result = minimal.config_change("modules.authority", "on")
    assert result["status"] == "applied"
    assert Store(minimal.root).config["modules"]["authority"] is True


def test_loosening_is_pending_and_has_no_effect(standard):
    result = standard.config_change("modules.sensitive-sidecar", "off")
    assert result["status"] == "pending"
    reloaded = Store(standard.root)
    assert reloaded.config["modules"]["sensitive-sidecar"] is True
    assert [r["id"] for r in reloaded.config["pending"]] == [result["request_id"]]
    assert "pending" not in cfg.effective(reloaded.config)


def test_loosened_profile_keeps_validating_strictly(standard):
    standard.config_change("profile", "minimal")
    from tendmemory.store import CaptureRejected

    with pytest.raises(CaptureRejected):
        standard.capture(basic_input(invalidated_if=[]))


def test_confirm_needs_the_flag(standard, at_terminal):
    req = standard.config_change("profile", "minimal")["request_id"]
    with pytest.raises(PersonRequired, match="--confirm-as-person"):
        standard.config_confirm(req, confirm_as_person=False)
    assert Store(standard.root).config["profile"] == "standard"


def test_confirm_needs_a_terminal(standard, monkeypatch):
    req = standard.config_change("profile", "minimal")["request_id"]
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    monkeypatch.setattr(person, "ask", lambda prompt: req)
    with pytest.raises(PersonRequired, match="interactive terminal"):
        standard.config_confirm(req, confirm_as_person=True)
    assert Store(standard.root).config["profile"] == "standard"


def test_confirm_needs_the_typed_phrase(standard, monkeypatch):
    req = standard.config_change("profile", "minimal")["request_id"]
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: "yes")
    with pytest.raises(PersonRequired, match="did not match"):
        standard.config_confirm(req, confirm_as_person=True)


def test_person_confirms(standard, at_terminal):
    req = standard.config_change("profile", "minimal")["request_id"]
    standard.config_confirm(req, confirm_as_person=True)
    reloaded = Store(standard.root)
    assert reloaded.config["profile"] == "minimal"
    assert reloaded.config["pending"] == []
    reloaded.capture(basic_input(invalidated_if=[]))


def test_active_labeled_from_init_needs_a_person(tmp_path, clock, at_terminal):
    store, pending = Store.init(tmp_path / "s", import_mode="active_labeled", clock=clock)
    assert store.config["import"]["mode"] == "propose"
    store.config_confirm(pending[0], confirm_as_person=True)
    assert Store(store.root).config["import"]["mode"] == "active_labeled"


def test_confirm_rechecks_dependencies(standard, at_terminal):
    assert standard.config_change("modules.remote-readers", "off")["status"] == "applied"
    req = standard.config_change("modules.source-registry", "off")["request_id"]
    assert standard.config_change("modules.remote-readers", "on")["status"] == "applied"
    with pytest.raises(StoreError, match="remote-readers"):
        standard.config_confirm(req, confirm_as_person=True)
    assert Store(standard.root).config["modules"]["source-registry"] is True


def test_hand_edit_is_not_honoured(standard, at_terminal):
    path = standard.root / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("profile: standard", "profile: minimal"),
                    encoding="utf-8", newline="\n")
    reloaded = Store(standard.root)
    assert reloaded.config_warning
    assert reloaded.config["profile"] == "standard"
    assert reloaded.doctor().errors
    with pytest.raises(StoreError):
        reloaded.capture(basic_input())
    reloaded.accept_hand_edit(confirm_as_person=True)
    assert Store(standard.root).config["profile"] == "minimal"


def test_hand_edit_accept_needs_a_person(standard):
    path = standard.root / "config.yaml"
    path.write_text(path.read_text(encoding="utf-8").replace("profile: standard", "profile: minimal"),
                    encoding="utf-8", newline="\n")
    with pytest.raises(PersonRequired):
        Store(standard.root).accept_hand_edit(confirm_as_person=True)


def test_failed_commit_leaves_config_unchanged(standard, monkeypatch):
    before = (standard.root / "config.yaml").read_bytes()
    receipts = sorted((standard.root / "receipts").glob("*.json"))

    def boom(paths, message):
        raise StoreError("git commit failed: simulated")

    monkeypatch.setattr(standard, "_commit", boom)
    with pytest.raises(StoreError):
        standard.config_change("modules.sensitive-sidecar", "off")
    assert (standard.root / "config.yaml").read_bytes() == before
    assert sorted((standard.root / "receipts").glob("*.json")) == receipts
    assert Store(standard.root).config["pending"] == []
