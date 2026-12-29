"""Exercise the real store and MCP reader without installing an agent."""
import json
import runpy
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import REGISTER, selected_input, write_files


@pytest.fixture
def plugin(tmp_path, monkeypatch, sstore):
    home = tmp_path / "profile"
    src = Path(__file__).resolve().parents[1] / "adapters/hermes"
    installed = home / "plugins/tendmemory"
    shutil.copytree(src, installed)
    monkeypatch.setitem(sys.modules, "agent.memory_provider", SimpleNamespace(MemoryProvider=object))
    monkeypatch.setenv("TENDMEMORY_HERMES_STORE", str(sstore.root))
    monkeypatch.setenv("TENDMEMORY_HERMES_SINGLE_USER", "1")
    monkeypatch.setenv("TENDMEM_REMOTE_OFFLINE", "1")
    loaded = runpy.run_path(str(installed / "__init__.py"))
    providers = []
    ctx = SimpleNamespace(register_memory_provider=providers.append)
    loaded["register"](ctx)
    loaded["register"](ctx)
    assert providers[0] is not providers[1]
    return providers[0], {"platform": "cli", "agent_context": "primary", "hermes_home": home}


def call(provider, name, **args):
    return json.loads(provider.handle_tool_call(name, args))


def test_fresh_reads_withhold_changed_evidence(plugin, sstore, src):
    provider, init = plugin
    rid = sstore.capture(selected_input()).id
    assert not provider.get_tool_schemas()
    provider.initialize("local", **init)
    assert {s["name"] for s in provider.get_tool_schemas()} == {"tendmemory_recall", "tendmemory_get"}
    assert "pending approval" in call(provider, "tendmemory_get", id=rid)["result"]
    assert "pending approval" in call(provider, "tendmemory_recall", query="Acme")["result"]
    assert "error" in call(provider, "tendmemory_get", id=rid, fresh=False)
    assert "error" in call(provider, "tendmemory_capture", claim="unsafe")
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    assert "error" in call(provider, "tendmemory_get", id=rid)
    assert "pending approval" not in str(call(provider, "tendmemory_recall", query="Acme"))
    provider.shutdown()
    assert "error" in call(provider, "tendmemory_recall", query="Acme")


def test_no_cross_profile_or_background_access(plugin, tmp_path):
    provider, init = plugin
    for denied in [{"platform": "gateway"}, {"agent_context": "cron"}, {"agent_context": "subagent"},
                   {"hermes_home": tmp_path / "other"}, {"hermes_home": None}]:
        provider.initialize("local", **init)
        assert provider.get_tool_schemas()
        provider.initialize("other", **(init | denied))
        assert not provider.get_tool_schemas()
        assert "error" in call(provider, "tendmemory_recall", query="Acme")


@pytest.mark.parametrize("name,value", [
    ("TENDMEMORY_HERMES_STORE", "relative"),
    ("TENDMEM_REMOTE_OFFLINE", "0"),
    ("TENDMEMORY_HERMES_SINGLE_USER", ""),
])
def test_disable_takes_effect_on_existing_provider(plugin, monkeypatch, name, value):
    provider, init = plugin
    provider.initialize("local", **init)
    assert provider.is_available()
    monkeypatch.setenv(name, value)
    assert not provider.is_available()
    assert not provider.get_tool_schemas()
    assert "error" in call(provider, "tendmemory_recall", query="Acme")
