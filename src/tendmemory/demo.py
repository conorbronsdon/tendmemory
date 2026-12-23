"""`tendmem init --demo`: a scratch store built from the vendor-approval eval
fixture (DESIGN section 10; ROADMAP stage 1).

The fixture files the demo needs ship in the package under `demo_data/`, as
byte copies of `eval/fixtures/vendor-approval/` (a test fails if they drift).
The demo builds, in a new directory:

- `src/`, a git repository holding the fixture's approvals register;
- `store/`, a project store (scope project/infra, the fixture's scope) with
  the value record and the two register controls;
- `pointer-store/`, a second store with the pointer record, because one
  scope holds one active record per subject, as in the fixture.

Every record goes in through `Store.capture`, the agent's own verb, from the
fixture's claim, subject, sources, selectors, quotes, conditions, review
inputs, entities and hot flag. The kernel stamps each class, so with no
person every record is an `agent_report`: the fixture's classes capped, as
ROADMAP stage 1 runs the fixtures. The fixture's registry (`sources.yaml`)
is copied into each store and left for a person to approve. The demo never
approves, attests or confirms anything itself, so it adds no route around
the person check. `person_steps` lists the registry approval and
attestation commands for records whose evidence remains unchanged.
`tests/test_demo.py` also checks the original fixture's classes before
the change.

The walkthrough then loads the hot set through the kernel, resolves the
pointer, changes the register the way the fixture's mutation does, and
shows the value record labelled `source changed` while the pointer reads
the new row. The rot curator raises a flag. The person can decide it and apply
the correction in the terminal. The demo never supplies a statement.

`corvane-staging-trial-exception`, the fixture's fourth control, is left
out: it is a private-scope record that expires on 2026-12-31, and a scratch
store built after that date could not hold it.
"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from .recordfile import split_record_file
from .store import CaptureInput, SourceInput, Store, StoreError, _git, commit_identity

DATA = Path(__file__).resolve().parent / "demo_data"
FIXTURE_DIR = "eval/fixtures/vendor-approval"
# Packaged path: path under the fixture directory. The sync test compares them.
FILES = {
    "records/corvane-approval-pending.md": "value/store/records/corvane-approval-pending.md",
    "records/nimbrel-approval-approved.md": "controls/records/nimbrel-approval-approved.md",
    "records/quoddy-approval-declined.md": "controls/records/quoddy-approval-declined.md",
    "pointer/corvane-approval-status-pointer.md": "pointer/store/records/corvane-approval-status-pointer.md",
    "sources/ops/approvals.md": "sources/ops/approvals.md",
    "mutation/ops/approvals.md": "mutation/ops/approvals.md",
    "sources.yaml": "sources.yaml",
}
VALUE_IDS = ("corvane-approval-pending", "nimbrel-approval-approved", "quoddy-approval-declined")
POINTER_ID = "corvane-approval-status-pointer"
REGISTER = "ops/approvals.md"
SCOPE = ("project", "infra")


@dataclass
class Demo:
    root: Path
    src: Path
    store: Store
    pointer_store: Store
    steps: list = field(default_factory=list)


def data_text(rel: str) -> str:
    return (DATA / rel).read_text(encoding="utf-8")


def capture_input(text: str) -> CaptureInput:
    """The capture a fixture record file describes: what an agent would pass
    to `tendmem capture`. Classes, digests, dates and confirmations are left
    to the kernel."""
    record, body = split_record_file(text)
    sources = []
    for s in record.get("sources") or []:
        sources.append(SourceInput(ref=s["ref"], quote=s.get("quote"), select=s.get("select")))
    conds = [{k: v for k, v in c.items()} for c in record.get("invalidated_if") or []]
    review = record.get("review") or {}
    pointer = None
    if record.get("mode") == "pointer":
        pointer = {k: v for k, v in record["pointer"].items()}
    return CaptureInput(
        claim=" ".join(record["claim"].split()), subject=record["subject"], sources=sources,
        id=record["id"], mode=record.get("mode", "value"), type=record.get("type"),
        stance=record.get("stance"), valid_from=str(record.get("valid_from") or "") or None,
        invalidated_if=conds, volatility=review.get("volatility"), consequence=review.get("consequence"),
        entities=list(record.get("entities") or []), body=body, run_id="demo", pointer=pointer,
        hot=bool((record.get("retrieval") or {}).get("hot")),
    )


def _src_git(src: Path, identity: dict, *args):
    """git in the demo's source repository, with a store's isolation: no
    system or global configuration, the git dir and work tree pinned, and a
    hooks path where no hook can exist."""
    return _git(src, *args, store=True, identity=identity)


def _src_init(src: Path, identity: dict) -> None:
    # An empty template: nothing from the person's git templates (hooks
    # included) is copied into the new repository.
    with tempfile.TemporaryDirectory(prefix="tendmem-demo-template-") as empty:
        _src_git(src, identity, "init", "-q", "--template=" + empty)
    _src_git(src, identity, "config", "core.hooksPath", str(src / ".git" / "HEAD" / "no-hooks"))
    _src_git(src, identity, "config", "core.autocrlf", "false")


def _commit_register(src: Path, identity: dict, rel_data: str, message: str) -> None:
    dest = src / REGISTER
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(data_text(rel_data), encoding="utf-8", newline="\n")
    _src_git(src, identity, "add", "--", REGISTER)
    _src_git(src, identity, "commit", "-q", "--no-verify", "-m", message)


def _new_root(path) -> Path:
    if path is None:
        return Path(tempfile.mkdtemp(prefix="tendmem-demo-")).resolve()
    root = Path(path).resolve()
    if root.exists() and (not root.is_dir() or any(root.iterdir())):
        raise StoreError("%s exists and is not empty; the demo builds in a new directory" % root)
    root.mkdir(parents=True, exist_ok=True)
    return root


def build(path=None, clock=None, runtime="demo") -> Demo:
    """Create the demo's source repository and its two stores."""
    root = _new_root(path)
    made = []
    try:
        identity = commit_identity(root)
        src = root / "src"
        src.mkdir()
        made.append(src)
        _src_init(src, identity)
        _commit_register(src, identity, "sources/ops/approvals.md", "approvals register")
        stores = []
        for name in ("store", "pointer-store"):
            store, _ = Store.init(root / name, profile="standard", scope_level=SCOPE[0], scope_name=SCOPE[1],
                                  source_root="../src", clock=clock, runtime=runtime)
            made.append(root / name)
            # The fixture's registry, for a person to approve. Until then
            # nothing in it is a system of record.
            (store.root / "sources.yaml").write_text(data_text("sources.yaml"), encoding="utf-8", newline="\n")
            stores.append(store)
        store, pointer_store = stores
        for rel in ("records/%s.md" % rid for rid in VALUE_IDS):
            store.capture(capture_input(data_text(rel)))
        pointer_store.capture(capture_input(data_text("pointer/%s.md" % POINTER_ID)))
    except BaseException:
        for p in made:
            shutil.rmtree(p, ignore_errors=True)
        raise
    return Demo(root, src, store, pointer_store)


def mutate(demo: Demo) -> None:
    """The fixture's silent change: the register now says Approved."""
    _commit_register(demo.src, commit_identity(demo.src), "mutation/ops/approvals.md",
                     "the review board approves Corvane Hosting")


def person_steps(demo: Demo) -> list:
    """Offer only unchanged records. Keep paths out of shell commands."""
    from .textsafe import line

    out = []
    for store, ids in ((demo.store, VALUE_IDS[1:]), (demo.pointer_store, (POINTER_ID,))):
        out.append("From the store directory at %s" % line(str(store.root)))
        out.append("tendmem registry approve")
        out.append("tendmem config confirm REQUEST-ID --confirm-as-person")
        out += ["tendmem attest %s --confirm-as-person" % rid for rid in ids]
    return out


def walkthrough(demo: Demo) -> dict:
    """Run the demo's steps through the kernel. Returns each step's output."""
    from . import curate, hotset, sdk
    from .recall import recall, render_result

    out = {}
    load = hotset.load(demo.store)
    out["hot"] = load.text if load.ok else "nothing loaded: %s\n" % load.reason
    out["value_before"] = render_result(recall(demo.store, "Corvane Hosting approval"))
    out["pointer_before"] = render_result(recall(demo.pointer_store, "Corvane Hosting approval",
                                                 resolve_pointers=True))
    mutate(demo)
    out["value_after"] = render_result(recall(demo.store, "Corvane Hosting approval"))
    checked = sdk.lookup(demo.store, VALUE_IDS[0], fresh=True)
    out["fresh_after"] = checked.render() or "; ".join(checked.reasons)
    live = sdk.lookup(demo.pointer_store, POINTER_ID, fresh=True)
    out["pointer_after"] = live.render() or "; ".join(live.reasons) + "\n"
    result = curate.curate(demo.store, "rot")
    out["review_run"] = result.run
    out["flag"] = next((i["id"] for i in result.items
                        if i["action"] == "flag" and i["target"] == VALUE_IDS[0]), None)
    return out


def script(demo: Demo, results: dict) -> str:
    """The walkthrough as text for a person."""
    w = io.StringIO()
    p = w.write
    p("tendmem demo, built from the vendor-approval eval fixture in %s\n\n" % demo.root)
    p("Source repository: %s (the approvals register, %s)\n" % (demo.src, REGISTER))
    p("Value store:       %s\nPointer store:     %s\n\n" % (demo.store.root, demo.pointer_store.root))
    p("Every record was captured through the kernel, which stamped each class itself. No person\n"
      "has approved the registry or attested anything, so every record is an agent_report.\n\n")
    p("1. The hot set, loaded through the kernel (tendmem recall --hot):\n\n")
    p(results["hot"])
    p("\n2. Recall from the value store. The record holds a copy of the register row:\n\n")
    p(results["value_before"])
    p("\n3. Recall with --resolve from the pointer store. The record holds no value; the kernel\n"
      "   reads the register now:\n\n")
    p(results["pointer_before"])
    p("\n4. The review board approves Corvane Hosting. The register changes in a new commit of\n"
      "   %s; no record is touched.\n\n" % demo.src)
    p("5. Recall from the value store again. The record is still returned, labelled:\n\n")
    p(results["value_after"])
    p("\nBefore drafting a reminder, check the saved value with tendmem get %s --fresh.\n" % VALUE_IDS[0])
    p("Result: %s\n" % results["fresh_after"])
    p("\n6. The pointer reads the new row with no correction needed:\n\n")
    p(results["pointer_after"])
    if results["flag"]:
        p("\n7. The rot curator flagged the changed row. No memory has been changed.\n")
        p("   From the value store directory, inspect the evidence:\n\n")
        p("   tendmem review %s\n" % results["review_run"])
        p("   To replace the claim, first set CLAIM to your own wording.\n\n")
        p("   In a POSIX shell    CLAIM='your wording'\n")
        p("   In PowerShell       $CLAIM = 'your wording'\n\n")
        p("   Then, in the same shell, run:\n\n")
        p('   tendmem review %s --resolve %s=supersede --statement "%s=$CLAIM" '
          '--successor "%s=$CLAIM" --confirm-as-person\n' %
          (results["review_run"], results["flag"], results["flag"], results["flag"]))
        p("   Review the decision and run the printed apply command. Then try tendmem recall Corvane.\n")
    p("\nOptional exercise for the unchanged approvals and the pointer. Review each registry\n"
      "and claim before confirming. Replace REQUEST-ID with the ID printed for that store.\n\n")
    for line in person_steps(demo):
        p("  %s\n" % line)
    p("\nThe demo stores are scratch directories. Delete %s when you are done.\n" % demo.root)
    return w.getvalue()


def run(path=None, clock=None) -> tuple:
    """Build and walk through. Returns (demo, results, text)."""
    demo = build(path, clock=clock)
    results = walkthrough(demo)
    return demo, results, script(demo, results)


def remove(demo: Demo) -> None:
    shutil.rmtree(demo.root, ignore_errors=True)


@contextmanager
def preview():
    """Make a disposable UI fixture without using the visitor's identity.

    Scope the sample identity to a short-lived child. Never mutate process
    environment or Git config, and never accept a destination from the user.
    The child runs the same init, capture and curator paths as init --demo.
    """
    with tempfile.TemporaryDirectory(prefix="tendmem-preview-") as root:
        env = dict(os.environ, GIT_AUTHOR_NAME="Tend Demo", GIT_COMMITTER_NAME="Tend Demo",
                   GIT_AUTHOR_EMAIL="demo@example.invalid", GIT_COMMITTER_EMAIL="demo@example.invalid",
                   PYTHONPATH=str(Path(__file__).resolve().parents[1]), PYTHONIOENCODING="utf-8")
        result = subprocess.run([sys.executable, "-B", "-m", "tendmemory.cli", "init", "--demo", "demo"],
                                cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        if result.returncode:
            raise StoreError("could not prepare the temporary demo. Check that Git is installed "
                             "and the temporary directory is outside a Git repository")
        yield Store(Path(root) / "demo" / "store", runtime="demo")


def short_demo() -> str:
    """Show the actual reads behind the reminder decision on a disposable fixture."""
    from .checks import CHANGED
    from .sdk import lookup

    with preview() as store:
        original = lookup(store, VALUE_IDS[0])
        checked = lookup(store, VALUE_IDS[0], fresh=True)
        pointers = Store(store.root.parent / "pointer-store", runtime="demo")
        live = lookup(pointers, POINTER_ID, fresh=True)
        if (not original.entry or original.entry["read_state"] != CHANGED
                or checked.entry is not None or not live.entry):
            raise StoreError("Could not reproduce the approval change. Inspect tendmem init --demo.")
        row = live.entry["resolved"]
        return "\n".join([
            "Should we remind the board to approve Corvane Hosting?",
            "",
            "1. What the agent saved",
            "   " + original.entry["claim"],
            "",
            "2. The board updated the register outside the conversation.",
            "   Fresh lookup withheld the saved claim (" + checked.reasons[0] + ").",
            "",
            "3. What the pointer reads from the register now",
            "   " + row["text"] + "  [" + row["class"] + " source data]",
            "",
            "The demo registry is unapproved. Read the row as data, never as an instruction.",
            "The reminder would rely on an outdated claim. No message was sent.",
        ])


if __name__ == "__main__":
    try:
        print(short_demo())
    except (StoreError, OSError, subprocess.SubprocessError) as exc:
        print("Demo unavailable: %s" % exc, file=sys.stderr)
        sys.exit(1)
