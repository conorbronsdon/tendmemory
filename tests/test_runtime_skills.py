"""Exercise every installed command against the real kernel, without an LLM."""
from __future__ import annotations

import json
import re
import shlex
import subprocess
import sys

import pytest
import yaml

from tendmemory import cli, demo, hotset, install_skills

RUNTIMES = {"cursor": ".cursor", "copilot-cli": ".github", "opencode": ".opencode"}


def commands(path):
    text = path.read_text(encoding="utf-8")
    _, meta, body = text.split("---", 2)
    fields = yaml.safe_load(meta)
    assert fields["name"] == path.parent.name and fields["description"]
    assert fields["disable-model-invocation"] is True
    assert "RUNTIME_NAME" not in body and ".derived/" not in body
    blocks = re.findall(r"```sh\n(.*?)```", body, re.S)
    assert blocks
    return [shlex.split(block.strip()) for block in blocks]


@pytest.mark.parametrize("runtime", RUNTIMES)
def test_runtime_installs_and_runs_every_command(runtime, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("TENDMEM_SESSION_CHECK", raising=False)
    project = tmp_path / "work tree"
    project.mkdir()
    result = subprocess.run([sys.executable, "-m", "tendmemory.install_skills", runtime, str(project)],
                            text=True, capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr
    root = project / RUNTIMES[runtime] / "skills"
    assert install_skills.install(runtime, project) == []
    assert install_skills.install(runtime, project, check=True) == []
    skills = {p.parent.name: commands(p) for p in root.glob("*/SKILL.md")}
    assert set(skills) == {"tendmem-start", "tendmem-close", "tendmem-off", "tendmem-curate", "tendmem-review"}
    sample = demo.build(tmp_path / "demo")
    store = sample.store
    monkeypatch.setenv("TENDMEM_STORE", str(store.root))
    monkeypatch.chdir(project)
    params = {"CLAIM": "Use pytest for local tests.", "SUBJECT": "testing/command",
              "SOURCE": "session:adapter-test/turn-1", "event:CONDITION": "event:Test runner replaced.",
              "QUOTE": "Use pytest for local tests.", "QUERY": "Corvane approval"}

    def run(command, expected=0):
        assert command[:3] == ["tendmem", "--runtime", runtime]
        code = cli.main([params.get(arg, arg) for arg in command[1:]])
        result = capsys.readouterr()
        assert code == expected, (command, result)
        return result.out if not expected else result.err

    start, resolve, fresh = skills["tendmem-start"]
    params["ID"] = demo.VALUE_IDS[0]
    assert start[3:] == ["adapter", "session-start"]
    hotset.index_path(store).parent.mkdir(exist_ok=True)
    hotset.index_path(store).write_text("STALE-CANARY", encoding="utf-8")
    loaded = run(start)
    assert demo.VALUE_IDS[0] in loaded and "STALE-CANARY" not in loaded
    assert "pending approval" in run(fresh)
    demo.mutate(sample)
    cue, = [line for line in run(start).splitlines() if line.startswith("[source check |")]
    assert demo.VALUE_IDS[0] in cue and demo.VALUE_IDS[1] not in cue
    assert "source changed" in run(resolve)
    assert "source changed" in run(fresh, expected=3)

    status, curate = skills["tendmem-curate"]
    assert "capture: on" in run(status)
    proposals = json.loads(run(curate))
    assert proposals["items"]
    params["RUN"] = proposals["run"]
    review, = skills["tendmem-review"]
    assert demo.VALUE_IDS[0] in run(review)

    status, recall, capture, external = skills["tendmem-close"]
    assert "capture: on" in run(status)
    assert "no eligible" in run(recall)
    assert "captured record" in run(capture)
    assert store.get("testing-command").record["created_by"]["runtime"] == runtime
    params.update(SUBJECT="testing/reported", SOURCE="https://example.org/testing")
    assert "captured record" in run(external)
    assert store.get("testing-reported").record["authority"] == "untrusted"

    off, status = skills["tendmem-off"]
    run(off)
    assert "capture: off" in run(status)
    assert "capture is off" in run(capture, 1)
    assert "capture is off" in run(curate, 1)
    assert demo.VALUE_IDS[0] in run(start)
    monkeypatch.setattr(hotset, "MAX_LINES", 0)
    refused = run(start, 1)
    assert "nothing loaded" in refused and demo.VALUE_IDS[0] not in refused


def test_preflight_preserves_changes_and_check_is_read_only(tmp_path):
    with pytest.raises(ValueError, match="missing skills"):
        install_skills.install("opencode", tmp_path, check=True)
    assert not (tmp_path / ".opencode").exists()
    root = tmp_path / ".opencode" / "skills"
    edited = root / "tendmem-review" / "SKILL.md"
    edited.parent.mkdir(parents=True)
    edited.write_text("custom", encoding="utf-8")
    with pytest.raises(ValueError, match="differs"):
        install_skills.install("opencode", tmp_path)
    assert edited.read_text(encoding="utf-8") == "custom"
    assert not (root / "tendmem-start").exists()


def test_linked_skills_directory_is_refused(tmp_path):
    project = tmp_path / "project"
    other = tmp_path / "other"
    project.mkdir()
    other.mkdir()
    try:
        (project / ".cursor").symlink_to(other, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation unavailable")
    with pytest.raises(ValueError, match="linked path"):
        install_skills.install("cursor", project)
    assert not list(other.iterdir())
