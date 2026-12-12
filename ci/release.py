"""Check a private 1.0 evidence packet. See docs/RELEASE.md for review limits."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
from datetime import date, datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Reports may cover more than one item. The rubric for each is ROADMAP.md.
GATES = {
    "0.1": ("conformance", "file-store", "demo-and-install", "ci-matrix",
            "eval-protocol", "correction", "attacks", "published-results",
            "private-shadow", "questions-and-budgets"),
    "0.2": ("file-store", "impact", "correction", "attacks", "migration", "questions"),
    "0.3": ("restore", "mcp-and-ui", "adapters"),
    "0.4": ("strict-and-index", "adapters", "python-sdk", "typescript-sdk",
            "curators", "paired-evals", "scale", "longmemeval", "predecessor"),
    "0.5": ("db-conformance", "db-store", "db-portability", "approvals", "identity"),
    "1.0": ("spec-stable", "schemas-stable", "cli-stable", "storage-contract",
            "policy-published", "security-review"),
}
GATE_IDS = tuple(f"{version}/{gate}" for version, gates in GATES.items() for gate in gates)


def template(revision):
    return {"revision": revision, "gates": dict.fromkeys(GATE_IDS), "participants": []}


def unique_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def checked_report(ref, root):
    """Only read named regular files beneath the evidence directory."""
    if not isinstance(ref, dict) or set(ref) != {"file", "sha256"}:
        return False
    name, digest = ref["file"], ref["sha256"]
    if not isinstance(name, str) or not isinstance(digest, str):
        return False
    if not re.fullmatch(r"[a-zA-Z0-9_.-]+(?:/[a-zA-Z0-9_.-]+)*", name):
        return False
    try:
        path = root
        for part in name.split("/"):
            if part in (".", ".."):
                return False
            path = path / part
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                return False
        if not path.is_file() or not path.stat().st_size:
            return False
        hasher = hashlib.sha256()
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(65536), b""):
                hasher.update(chunk)
        return hasher.hexdigest() == digest
    except (OSError, RuntimeError, ValueError):
        return False


def calendar_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError
    return date.fromisoformat(value)


def check(packet, directory, revision, today):
    """Return a log-safe report without names, paths, issue descriptions or store data."""
    if not isinstance(packet, dict) or set(packet) != {"revision", "gates", "participants"}:
        raise ValueError("unexpected packet fields")
    gates, participants = packet["gates"], packet["participants"]
    if not isinstance(gates, dict) or set(gates) - set(GATE_IDS) or not isinstance(participants, list):
        raise ValueError("unexpected gates or participants")
    directory = directory.resolve()
    blockers = []
    if not revision or packet["revision"] != revision:
        blockers.append("The evidence revision must match the candidate commit.")
    missing = [gate for gate in GATE_IDS if not checked_report(gates.get(gate), directory)]
    seen = set()
    qualifying = database = 0
    for number, member in enumerate(participants, 1):
        label = f"Participant {number}"
        if not isinstance(member, dict) or set(member) != {
            "alias", "outside", "backend", "start", "through", "report", "issues"
        }:
            blockers.append(f"{label} needs all participant fields.")
            continue
        alias = member["alias"]
        valid = isinstance(alias, str) and bool(re.fullmatch(r"[a-z0-9_-]{1,64}", alias))
        if not valid or alias in seen:
            blockers.append(f"{label} needs a distinct lowercase alias.")
            continue
        seen.add(alias)
        backend = member["backend"]
        if member["outside"] is not True or backend not in ("file", "db-backend"):
            blockers.append(f"{label} needs an outside user or team and a known backend.")
        elif not checked_report(member["report"], directory):
            blockers.append(f"{label} needs a matching usage report.")
        else:
            try:
                start = calendar_date(member["start"])
                through = calendar_date(member["through"])
                if not start <= through <= today:
                    raise ValueError
            except ValueError:
                blockers.append(f"{label} needs an ordered interval ending by today.")
            else:
                if (through - start).days >= 28:
                    qualifying += 1
                    database += int(backend == "db-backend")

        # Triage includes early feedback, even from a store under four weeks old.
        if not isinstance(member["issues"], list):
            blockers.append(f"{label} needs an issues list.")
            continue
        for index, issue in enumerate(member["issues"], 1):
            prefix = f"{label}, issue {index}"
            if not isinstance(issue, dict) or type(issue.get("breaking")) is not bool:
                blockers.append(f"{prefix} needs a breaking-change decision.")
                continue
            required = {"triage", "breaking"}
            if issue["breaking"]:
                required.update(("change", "migration"))
            if set(issue) - required:
                blockers.append(f"{prefix} has unexpected fields.")
            for field in sorted(required - {"breaking"}):
                if not checked_report(issue.get(field), directory):
                    blockers.append(f"{prefix} needs a matching {field} report.")

    if qualifying < 5:
        blockers.append("Five outside users or teams need 28 elapsed days each.")
    if not database:
        blockers.append("At least one qualifying participant must use db-backend.")
    return {
        "revision": revision, "as_of": today.isoformat(),
        "reports_checked": len(GATE_IDS) - len(missing), "reports_required": len(GATE_IDS),
        "qualifying_participants": qualifying, "qualifying_db_participants": database,
        "missing_or_invalid_reports": missing, "blockers": blockers,
        "packet_complete": not (blockers or missing),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("packet", type=Path, nargs="?", help="private JSON packet, defaults to empty")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--template", action="store_true", help="print an empty packet for this revision")
    mode.add_argument("--json", action="store_true", help="print aggregate counts and diagnostics as JSON")
    args = parser.parse_args(argv)
    if args.template and args.packet:
        parser.error("--template takes no packet")
    try:
        revision = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"],
                                           cwd=ROOT, stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        parser.error("run in a Git checkout of the candidate")
    packet = template(revision)
    if args.template:
        print(json.dumps(packet, indent=2))
        return 0
    try:
        directory = ROOT
        if args.packet:
            directory = args.packet.resolve().parent
            packet = json.loads(args.packet.read_text(encoding="utf-8"), object_pairs_hook=unique_keys)
        report = check(packet, directory, revision, datetime.now(timezone.utc).date())
    except (OSError, RuntimeError, ValueError):
        parser.error("cannot read packet or invalid JSON structure. See docs/RELEASE.md")
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"Candidate {revision} on {report['as_of']}")
        print(f"Gate reports checked {report['reports_checked']}/{report['reports_required']}")
        print(f"Four-week participants {report['qualifying_participants']}/5 "
              f"({report['qualifying_db_participants']} using db-backend)")
        for gate in report["missing_or_invalid_reports"]:
            print(f"  Missing or invalid report for {gate}")
        for item in report["blockers"]:
            print(f"  {item}")
        print("Packet complete. Review the evidence before release." if report["packet_complete"]
              else "Incomplete evidence packet.")
    return 0 if report["packet_complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
