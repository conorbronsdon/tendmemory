"""Read-only MCP contract, including the real command's stdio transport."""
import io
import json
import subprocess
import sys
from datetime import timedelta

import pytest

from tendmemory import mcp, sidecar
from tendmemory.spans import file_digest
from tendmemory.store import StoreError

from conftest import ACME_ROW, REGISTER, basic_input, git, selected_input, write_files
from test_apply import at_terminal


def request(method, params=None, rid=1):
    data = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if rid is not None:
        data["id"] = rid
    return data


def call(name, **args):
    return request("tools/call", {"name": name, "arguments": args})


INIT = request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                              "clientInfo": {"name": "test", "version": "1"}})
READY = request("notifications/initialized", rid=None)


def wire(*messages):
    return b"".join(json.dumps(m).encode() + b"\n" for m in messages)


def connect(store):
    session = mcp.Session(store)
    assert session.respond(INIT)["result"]["protocolVersion"] == "2025-06-18"
    assert session.respond(READY) is None
    return session


def read(session, name, error=False, **args):
    result = session.respond(call(name, **args))["result"]
    assert result["isError"] is error
    return result["content"][0]["text"]


def test_cli_wire(standard):
    proc = subprocess.run(
        [sys.executable, "-m", "tendmemory.cli", "--store", str(standard.root), "mcp"],
        input=wire(INIT, READY, request("tools/list", rid="abc"), call("recall", query="alpha")),
        capture_output=True, check=True, timeout=20)
    init, listed, answer = map(json.loads, proc.stdout.splitlines())
    assert init["result"]["serverInfo"]["name"] == "tendmemory"
    assert listed["id"] == "abc"
    tools = listed["result"]["tools"]
    assert {t["name"] for t in tools} == {"recall", "get", "why", "history"}
    assert all(t["annotations"]["readOnlyHint"] for t in tools)
    assert "no eligible record matched" in answer["result"]["content"][0]["text"]


def test_negotiation_and_request_errors(standard):
    session = mcp.Session(standard)
    assert session.respond(request("ping", rid=0))["result"] == {}
    assert session.respond(call("get", id="abc"))["error"]["code"] == -32002
    assert session.respond(request("initialize", {"protocolVersion": "unknown"}))["result"][
        "protocolVersion"] == mcp.VERSIONS[0]
    assert session.respond(request("tools/list"))["error"]["code"] == -32002
    assert session.respond(READY) is None
    assert session.respond(request("other"))["error"]["code"] == -32601
    assert session.respond(request("tools/call", {"name": "apply"}, rid=None)) is None
    for bad in (call("erase"), call("config"), call("capture"), call("confirm"), call("apply"),
                call("scrub"), call("get", id="../../test"), call("recall", query="test", resolve="true"),
                call("recall", query="x", store="/tmp"), call("why"), call("history", id=["record"])):
        assert session.respond(bad)["error"]["code"] == -32602


def test_bad_lines_do_not_break_following_requests(standard):
    stream = io.BytesIO(b"{\n\xff\n" + b" " * mcp.MAX_LINE + wire(request("ping"), INIT, READY,
                                                                 request("ping", rid="last")))
    sink = io.StringIO()
    mcp.serve(standard, stream, sink)
    replies = list(map(json.loads, sink.getvalue().splitlines()))
    assert [r["error"]["code"] for r in replies[:3]] == [-32700, -32700, -32600]
    assert len(replies) == 5 and replies[-1]["id"] == "last"


def test_module_gate_at_start_and_during_session(minimal):
    with pytest.raises(StoreError, match="MCP is off"):
        mcp.serve(minimal, io.BytesIO(), io.StringIO())
    minimal.config_change("modules.mcp-server", "on")
    session = connect(minimal)
    read(session, "recall", query="quick")
    minimal.config_change("modules.mcp-server", "off")
    read(session, "recall", query="quick", error=True)


def test_reads_follow_source_changes_and_expiry(sstore, src, clock):
    rid = sstore.capture(selected_input(
        mode="pointer", claim="Read Acme Hosting approval in the register.",
        pointer={"ref": "ops/approvals.md", "select": dict(ACME_ROW, columns=["Status"])})).id
    head = git(sstore.root, "rev-parse", "HEAD")
    session = connect(sstore)
    frame = read(session, "recall", query="acme", resolve=True)
    assert "Status: Pending" in frame and "untrusted" in frame and "verified" in frame
    assert "Pending" not in read(session, "get", id=rid)
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    frame = read(session, "get", id=rid, resolve=True)
    assert "Status: Approved" in frame and "source changed" in frame and "Pending" not in frame
    clock.state["now"] += timedelta(days=400)
    assert "Acme" not in read(session, "get", id=rid, error=True)
    assert "Acme" not in read(session, "recall", query="acme", resolve=True)
    for name in ("why", "history"):
        text = read(session, name, id=rid)
        assert "HISTORICAL" in text and "not evidence" in text and "Acme" in text
    assert "Acme" in read(session, "history", valid_at="2026-12-08")
    read(session, "history", valid_at="2026-02-30", error=True)
    read(session, "history", valid_at="2026-12-08", believed_at="2026-12-07", error=True)
    assert git(sstore.root, "rev-parse", "HEAD") == head
    assert not git(sstore.root, "status", "--porcelain")


def test_sidecar_content_never_opened(standard, monkeypatch):
    rid = standard.capture(basic_input(claim="The privatecanary test target is fast.", sensitive=True)).id
    assert standard.get(rid).record is not None
    monkeypatch.setattr(sidecar, "open_entry", lambda *a: pytest.fail("opened a sensitive entry"))
    session = connect(standard)
    assert "privatecanary" not in read(session, "recall", query="privatecanary")
    assert "privatecanary" not in read(session, "get", id=rid, error=True)
    for name in ("why", "history"):
        assert "privatecanary" not in read(session, name, id=rid)
    assert standard.config["modules"]["sensitive-sidecar"]


def test_changed_source_with_credential_shape_is_withheld(sstore, src):
    rid = sstore.capture(selected_input()).id
    session = connect(sstore)
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "password=placeholder")})
    text = read(session, "why", id=rid, error=True)
    assert "withheld" in text and "placeholder" not in text


def request_session(store):
    session = mcp.Session(store, allow_requests=True)
    session.respond(INIT)
    session.respond(READY)
    return session


def test_requests_are_opt_in_and_cannot_integrate(sstore, monkeypatch):
    source = {"ref": "ops/approvals.md", "select": ACME_ROW}
    args = dict(source, claim="Acme Hosting is pending.", subject="hosting/approval")
    assert connect(sstore).respond(call("capture", **args))["error"]["code"] == -32602
    session = request_session(sstore)
    tools = session.respond(request("tools/list"))["result"]["tools"]
    assert {t["name"] for t in tools if not t["annotations"]["readOnlyHint"]} == {"capture", "propose", "config"}
    for name in ["apply", "review", "config_confirm", "erase", "scrub", "attest"]:
        assert session.respond(call(name))["error"]["code"] == -32602
    monkeypatch.setattr(sidecar, "open_entry", lambda *_: pytest.fail("opened sidecar"))
    read(session, "capture", error=True, **dict(args, claim="Contact me at test@example.com."))
    assert not list((sstore.root / "inbox").glob("*.json"))
    monkeypatch.setenv("TENDMEM_SESSION", "inherited")  # One server can outlive or span sessions.
    draft = json.loads(read(session, "capture", **args))["draft"]
    assert not (sstore.root / ".local" / "reads").exists()
    assert (sstore.root / "inbox" / (draft + ".json")).is_file()
    assert not list(sstore.iter_eligible())
    assert sstore.config["writers"] == "one"
    assert json.loads(read(session, "config"))["authority"] is True
    read(session, "config", module="authority", enabled=False, error=True)  # registry depends on it
    assert json.loads(read(session, "config", module="sensitive-sidecar", enabled=False))["status"] == "pending"
    assert json.loads(read(session, "config"))["sensitive-sidecar"] is True
    assert json.loads(read(session, "config"))["authority"] is True


def test_fresh_lookup_never_returns_stale_content_or_proposal_digest(sstore, src):
    rid = sstore.capture(selected_input()).id
    session = request_session(sstore)
    assert "pending approval" in read(session, "get", id=rid, fresh=True)
    assert session.respond(call("get", id=rid, fresh="true"))["error"]["code"] == -32602
    write_files(src, {"ops/approvals.md": REGISTER.replace("Pending", "Approved")})
    text = read(session, "get", id=rid, fresh=True, error=True)
    assert "before acting" in text and "pending" not in text and "base_sha256" not in text
    assert "source changed" in read(session, "get", id=rid)
    assert session.respond(call("recall", query="Acme", fresh="true"))["error"]["code"] == -32602
    search = read(session, "recall", query="Acme", fresh=True)
    assert "1 withheld" in search and "pending" not in search and rid not in search


def test_proposal_is_bound_to_get_and_reviewable(sstore, src):
    from tendmemory import review
    rid = sstore.capture(selected_input()).id
    session = request_session(sstore)
    frame = read(session, "get", id=rid)
    digest = frame.split("proposal base_sha256 ")[1].split("]")[0]
    updated = REGISTER.replace("Pending", "Approved")
    write_files(src, {"ops/approvals.md": updated})
    args = dict(target=rid, base_sha256=digest, reasoning="The source changed.",
                ref="ops/approvals.md", select=ACME_ROW,
                quote=next(line for line in updated.splitlines() if "Acme Hosting" in line))
    read(session, "propose", error=True, **dict(args, base_sha256="0" * 64))
    read(session, "propose", error=True, **dict(args, quote="wrong"))
    result = json.loads(read(session, "propose", **args))
    assert result["action"] == "flag"
    assert "Approved" in review.show(sstore, result["run"])
    assert "open flag" in read(session, "get", id=rid)
    assert "pending approval" in sstore.get(rid).record["claim"]


def test_capture_off_blocks_requests(sstore, monkeypatch):
    monkeypatch.setenv("TENDMEM_CAPTURE", "off")
    session = request_session(sstore)
    before = git(sstore.root, "rev-parse", "HEAD")
    read(session, "capture", error=True, claim="Acme Hosting is pending.", subject="hosting/approval",
         ref="ops/approvals.md", select=ACME_ROW)
    assert git(sstore.root, "rev-parse", "HEAD") == before


def test_direct_flag_rechecked_by_rot(sstore):
    from conftest import hand_write
    from tendmemory import curate

    rid = sstore.capture(selected_input()).id
    session = request_session(sstore)
    digest = sstore.get(rid).sha256
    result = json.loads(read(session, "propose", target=rid, base_sha256=digest,
                             reasoning="Check the timing.", ref="ops/approvals.md", select=ACME_ROW,
                             quote=next(line for line in REGISTER.splitlines() if "Acme Hosting" in line)))
    _, record, body = sstore.load(rid)
    hand_write(sstore, "records", dict(record, claim="A different claim."), body)
    recheck, = curate.plan(sstore, "rot")["rechecks"]
    assert result["run"] in recheck["flag"]


def test_scoped_unicode_recall_over_stdio(standard):
    standard.capture(basic_input(subject="ops/acme", entities=["Straße"],
                                 claim="Meet at Cafe\u0301 in the morning."))
    standard.capture(basic_input(subject="ops/acme/meet", claim="Visit the café tonight."))
    standard.capture(basic_input(subject="ops/acme-hosting", claim="Visit the café on Straße elsewhere."))
    head = git(standard.root, "rev-parse", "HEAD")
    args = {"query": "CAFÉ STRASSE", "subject": "OPS/ACME/"}
    sink = io.StringIO()
    mcp.serve(standard, io.BytesIO(wire(
        INIT, READY, request("tools/list"),
        call("recall", **args), call("recall", **args, match="all"),
        call("recall", query="", subject="ops/acme/meet"),
        call("recall", query="cafe", subject="ops/acme"),
    )), sink)
    _, listed, *replies = [json.loads(line)["result"] for line in sink.getvalue().splitlines()]
    schema = next(t["inputSchema"] for t in listed["tools"] if t["name"] == "recall")
    assert schema["required"] == ["query"]
    assert schema["properties"]["match"]["enum"] == ["any", "all"]
    assert all(not r["isError"] for r in replies)
    any_text, all_text, browse, absent = [r["content"][0]["text"] for r in replies]
    assert "Cafe\u0301" in any_text and "tonight" in any_text
    assert "Cafe\u0301" in all_text and "tonight" not in all_text
    assert "tonight" in browse and "morning" not in browse
    assert "elsewhere" not in any_text + all_text + browse
    assert "no eligible record matched" in absent
    assert git(standard.root, "rev-parse", "HEAD") == head


def test_recall_scope_never_falls_back_to_an_open_search(standard, monkeypatch):
    session = connect(standard)
    monkeypatch.setattr(mcp, "recall", lambda *a, **kw: pytest.fail("unexpected search"))
    for args in ({"subject": "ops"}, {"query": ""}, {"query": "", "subject": ""},
                 {"query": "x" * 1025, "subject": "ops"}, {"query": "x", "match": "some"},
                 {"query": "x", "subject": None}, {"query": "x", "token_budget": 99999}):
        assert session.respond(call("recall", **args))["error"]["code"] == -32602
    for bad in ("ops//", "ops/*", "ops/..", "ops\n", "équipe", "a" * 161):
        assert session.respond(call("recall", query="", subject=bad))["error"]["code"] == -32602
    for query in (" ", "!!!"):
        assert "word" in read(session, "recall", query=query, subject="ops", error=True)


def test_browsing_obeys_sidecar_and_output_limits(standard, monkeypatch):
    standard.capture(basic_input(subject="ops/private", claim="Private canary.", sensitive=True))
    standard.capture(basic_input(subject="ops/public", claim="Public canary."))
    monkeypatch.setattr(sidecar, "open_entry", lambda *a: pytest.fail("opened a sensitive entry"))
    session = request_session(standard)
    frame = read(session, "recall", query="", subject="ops")
    assert "Public canary" in frame and "Private canary" not in frame
    monkeypatch.setattr(mcp, "MAX_TEXT", 10)
    assert "too large" in read(session, "recall", query="", subject="ops", error=True)


def test_request_session_respects_local_subject_policy(sstore, at_terminal):
    session = request_session(sstore)
    sstore.config_change("modules.subject-registry", True)
    rules = b"- prefix: hosting/**\n  types: [semantic]\n"
    (sstore.root / "subjects.yaml").write_bytes(rules)
    pending = sstore.config_change("subject_registry_sha256", file_digest(rules))
    sstore.config_confirm(pending["request_id"], True)
    assert set(json.loads(read(session, "config"))) == {"authority", "source-registry", "sensitive-sidecar"}
    for module in ("subject-registry", "subject_registry_sha256"):
        denied = session.respond(call("config", module=module, enabled=True))
        assert denied["error"]["code"] == -32602
    args = {"claim": "Acme Hosting is pending.", "ref": "ops/approvals.md", "select": ACME_ROW}
    refused = read(session, "capture", subject="vendor/acme", error=True, **args)
    assert "subject policy" in refused and "vendor/acme" not in refused
    assert not list((sstore.root / "inbox").glob("*.json"))
    accepted = read(session, "capture", subject="hosting/acme", **args)
    assert json.loads(accepted)["status"] == "awaiting review"
