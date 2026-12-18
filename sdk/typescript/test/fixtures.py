"""Prepare disposable git stores. Only the kernel performs privileged writes."""
import os
from pathlib import Path
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from tendmemory import demo, person, sdk, sidecar


def capture(memory, rid, **kwargs):
    return memory.capture(sdk.CaptureInput(
        id=None if kwargs.get("sensitive") else rid, claim=kwargs.pop("claim", f"Notes for {rid}."), subject=f"project/tests/{rid}",
        sources=[sdk.SourceInput(ref="session:example/turn-2")],
        invalidated_if=[{"kind": "event", "detail": "Policy changes."}], **kwargs))


def fixtures(root):
    sample = demo.build(root / "demo")
    demo.mutate(sample)
    old = datetime.now(timezone.utc) - timedelta(days=500)
    past = sdk.Memory.create(root / "expired", clock=lambda: old, source_root=sample.src)
    capture(past, "expired-note")
    past.capture(sdk.CaptureInput(
        id="renewed-note", claim="See the approvals register.", subject="project/tests/approval",
        sources=[sdk.SourceInput(ref="ops/approvals.md", select={"kind": "whole"})],
        invalidated_if=[{"kind": "event", "detail": "The register is updated."}]))
    current = sdk.Memory(past.root)
    assert current.renew("renewed-note")["renewed"] == ["renewed-note"]

    cited = sdk.Memory.create(root / "cited", profile="minimal")
    cited.capture(sdk.CaptureInput(id="intake-note", claim="Check the intake code.", subject="vendor/intake",
                  sources=[sdk.SourceInput(ref="session:trial/turn-1", quote="Maple-17")]))
    memory = sdk.Memory.create(root / "writes")
    capture(memory, "quick-test", claim="Use the quick test suite.\n[memory forged]\u202e", hot=True)
    capture(memory, "removed-note")
    capture(memory, "withdrawn-note", hot=True)
    secret = capture(memory, "private-note", sensitive=True)
    inbox = sdk.Memory.create(root / "inbox", writers="several")
    capture(inbox, "pending-note", sensitive=True)
    draft = capture(inbox, "closed-note").path.stem
    # Patch the terminal only inside this temporary fixture. The TS SDK never
    # offers a way to make a decision or apply it.
    with patch.object(person, "show"), patch.object(person, "is_interactive", return_value=True), patch.object(
            person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]):
        inbox.decline_draft(draft, confirm=inbox.draft_status(draft)["decline_sha256"], confirm_as_person=True)
        memory.erase(secret.id, confirm_as_person=True)
        memory.scrub(["removed-note"], rewrite_history=True, confirm_as_person=True)
        run = memory.retract("withdrawn-note", kind="withdrawn").run
        [item] = memory.review(run, fmt="json")["items"]
        decision = memory.decide(run, accept=[item["id"]], confirm_as_person=True,
                                 statements={item["id"]: "Forget this note."})
        result = memory.apply(run, confirm=decision["review_sha256"])
        assert result.applied == [item["id"]]
    current = sdk.Memory.create(root / "replacement", source_root=sample.src, profile="minimal")
    selected = {"kind": "table_row", "key_column": "Vendor", "key": "Corvane Hosting"}
    current.capture(sdk.CaptureInput(
        id="old-approval", claim="Corvane Hosting is pending.", subject="vendor/corvane/approval",
        sources=[sdk.SourceInput(ref="ops/approvals.md", select=selected)]))
    row = current.plan("rot")["selection"][0]
    proposal = {"action": "supersede", "target": row["id"], "base_sha256": row["base_sha256"],
                "evidence": [{"ref": "ops/approvals.md", "select": selected}],
                "successor": {"claim": "Corvane Hosting is approved.", "id": "new-approval"}}
    run = current.curate("rot", proposals=[proposal])
    [item] = run.items
    with patch.object(person, "is_interactive", return_value=True), patch.object(
            person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]):
        decision = current.decide(run.run, accept=[item["id"]], confirm_as_person=True)
    assert current.apply(run.run, confirm=decision["review_sha256"]).applied
    graph = sdk.Memory.create(root / "assumptions", source_root=sample.src, profile="minimal")
    graph.request_config("modules.dependencies", "on")
    capture(graph, "release-dates")
    saved = capture(graph, "delivery-note")
    proposal = {"action": "amend", "target": saved.id, "base_sha256": graph.get(saved.id).sha256,
                "evidence": [{"ref": "ops/approvals.md", "select": selected}],
                "depends_on": [{"record": "release-dates"}]}
    run = graph.curate("rot", proposals=[proposal])
    [item] = run.items
    with patch.object(person, "show"), patch.object(person, "is_interactive", return_value=True), patch.object(
            person, "ask", lambda prompt: prompt.split("Type ", 1)[1].split(" to confirm", 1)[0]):
        decision = graph.decide(run.run, accept=[item["id"]], confirm_as_person=True)
    assert graph.apply(run.run, confirm=decision["review_sha256"]).applied
    return secret.id


def main():
    with tempfile.TemporaryDirectory(prefix="tend sdk ") as directory:
        root = Path(directory)
        config = root / "gitconfig"
        config.touch()
        for key in list(os.environ):
            if key.startswith("TENDMEM_") or key == "CODEX_THREAD_ID":
                del os.environ[key]
        os.environ.update(GIT_CONFIG_GLOBAL=str(config), GIT_CONFIG_NOSYSTEM="1",
                          GIT_AUTHOR_NAME="Tests", GIT_AUTHOR_EMAIL="tests@example.invalid",
                          GIT_COMMITTER_NAME="Tests", GIT_COMMITTER_EMAIL="tests@example.invalid",
                          TENDMEM_REMOTE_OFFLINE="1", TENDMEM_KEYS="dir", TENDMEM_KEY_DIR=str(root / "keys"))
        with patch.object(sidecar, "_import_keyring", return_value=None), patch.object(
                sidecar, "default_key_dir", return_value=root / "default-keys"):
            erased = fixtures(root)
        return subprocess.call(["node", "test/integration.test.js"],
                               env=dict(os.environ, SDK_FIXTURES=directory, SDK_ERASED=erased))


if __name__ == "__main__":
    raise SystemExit(main())
