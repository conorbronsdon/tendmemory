"""Browser approval (DESIGN decision 53): `tendmem ui --approve`.

Wire-format requests against the handler, as test_ui.py does. Approval is
off unless the server was started at an interactive terminal; the page
signs in once with a one-time code and then needs its HttpOnly cookie,
its own origin and the run ID typed after seeing the warnings, for every
decision."""
from http.client import HTTPResponse
from io import BytesIO
import json

from tendmemory.store import StoreError
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tendmemory import curate, explorer, person, review, ui
from tendmemory.person import PersonRequired
from tendmemory.proposals import load_run, record_digest

from conftest import ACME_ROW, REGISTER, selected_input, store_on, write_files

PORT = 46123
HOST = "127.0.0.1:%d" % PORT
ORIGIN = "Origin: http://" + HOST
SAME = "Sec-Fetch-Site: same-origin"
API = "X-Tendmem: 1"
JSON = "Content-Type: application/json"
APPROVED = REGISTER.replace("| Acme Hosting | Pending | 2026-10-05 |", "| Acme Hosting | Approved | 2026-11-30 |")


def call(path, *headers, method="GET", body=None, server):
    data = b"" if body is None else json.dumps(body).encode("utf-8")
    lines = ["%s %s HTTP/1.1" % (method, path), "Host: " + HOST, *headers]
    if body is not None:
        lines.append("Content-Length: %d" % len(data))
    wire = ("\r\n".join([*lines, "", ""])).encode("ascii") + data
    sock = Mock()
    sock.makefile.return_value = BytesIO(wire)
    reply = BytesIO()
    sock.sendall.side_effect = reply.write
    ui._Handler(sock, ("127.0.0.1", 12345), server)
    reply.seek(0)
    sock.makefile.return_value = reply
    response = HTTPResponse(sock)
    response.begin()
    return response, response.read()


def server_for(store, approve=True):
    return SimpleNamespace(server_port=PORT, store=store, approval=ui._Approval(PORT) if approve else None)


def sign_in(server):
    response, body = call("/approve-login?code=" + server.approval.code, server=server)
    assert response.status == 303 and body == b""
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
    return "Cookie: " + cookie.split(";", 1)[0]


def post(server, path, body, *headers):
    response, data = call(path, *(headers or (ORIGIN, SAME, API, JSON, sign_in_cookie(server))),
                          method="POST", body=body, server=server)
    return response.status, (json.loads(data) if response.headers.get_content_type() == "application/json"
                             else None)


def sign_in_cookie(server):
    if not hasattr(server, "cookie"):
        server.cookie = sign_in(server)
    return server.cookie


@pytest.fixture
def mstore(tmp_path, clock, src):
    store = store_on(tmp_path, clock, src, "minimal")
    # The page runs only with the ui module on, as `tendmem ui` needs.
    store.config_change("modules.ui", True)
    return store


def supersede_run(store, src):
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    proposal = {"action": "supersede", "target": rid, "base_sha256": record_digest(store, rid),
                "reasoning": "The register shows Approved.", "confidence": "high",
                "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW),
                              "quote": "| Acme Hosting | Approved | 2026-11-30 |"}],
                "valid_to": "2026-12-07",
                "successor": {"claim": "The Acme Hosting migration was approved on 2026-11-30."}}
    run = curate.curate(store, "rot", proposals=[proposal]).run
    [sid] = [i["id"] for i in load_run(store, run)["items"] if i["action"] == "supersede"]
    return rid, run, sid


# ------------------------------------------------------------ sign-in


def test_the_code_works_once_and_never_appears_in_a_body(mstore):
    server = server_for(mstore)
    cookie = sign_in(server)
    assert server.approval.secret in cookie and server.approval.code not in cookie
    again, _ = call("/approve-login?code=" + server.approval.code, server=server)
    assert again.status == 403


@pytest.mark.parametrize("path", ["/approve-login?code=wrong", "/approve-login?code=", "/approve-login?x=1"])
def test_a_wrong_code_signs_nobody_in(mstore, path):
    server = server_for(mstore)
    response, _ = call(path, server=server)
    assert response.status == 403 and "Set-Cookie" not in response.headers
    ok, _ = call("/approve-login?code=" + server.approval.code, server=server)
    assert ok.status == 303  # a wrong guess does not burn the real code


def test_without_approve_there_is_no_sign_in_and_no_write(mstore):
    server = server_for(mstore, approve=False)
    assert call("/approve-login?code=x", server=server)[0].status == 404
    status, _ = post(server, "/api/decide", {"run": "x"}, ORIGIN, SAME, API, JSON)
    assert status == 403
    assert call("/api/review/20261207T120000Z-rot-abcdef/rot-001", API, server=server)[0].status == 403


# ------------------------------------------------------------ request checks


@pytest.mark.parametrize("drop", [ORIGIN, SAME, API, JSON, "Cookie"])
def test_every_post_needs_origin_fetch_site_header_type_and_cookie(mstore, drop):
    server = server_for(mstore)
    headers = [h for h in (ORIGIN, SAME, API, JSON, sign_in_cookie(server)) if not h.startswith(drop)]
    status, _ = post(server, "/api/decide", {"run": "x"}, *headers)
    assert status == 403


@pytest.mark.parametrize("bad", [
    "Origin: http://localhost:%d" % PORT, "Origin: null", "Sec-Fetch-Site: same-site",
    "Sec-Fetch-Site: none", "Cookie: tendmem_approve_%d=guess" % PORT,
])
def test_a_wrong_origin_fetch_site_or_cookie_is_refused(mstore, bad):
    server = server_for(mstore)
    name = bad.split(":", 1)[0]
    headers = [h for h in (ORIGIN, SAME, API, JSON, sign_in_cookie(server)) if not h.startswith(name)] + [bad]
    status, _ = post(server, "/api/decide", {"run": "x"}, *headers)
    assert status == 403


def test_snapshot_says_whether_this_page_may_approve(mstore, monkeypatch):
    from tendmemory import explorer

    monkeypatch.setattr(explorer, "snapshot", Mock(side_effect=lambda store: {"records": []}))
    server = server_for(mstore)
    plain = json.loads(call("/api/snapshot", API, SAME, server=server)[1])
    signed = json.loads(call("/api/snapshot", API, SAME, sign_in_cookie(server), server=server)[1])
    assert plain["approve"] is False and signed["approve"] is True
    assert server.approval.secret not in json.dumps(signed)


# ------------------------------------------------------------ decide and apply


def test_accept_shows_the_warnings_then_needs_the_run_typed_then_applies(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    shown, _ = call("/api/review/%s/%s" % (run, sid), API, SAME, sign_in_cookie(server), server=server)
    assert shown.status == 200
    body = {"run": run, "item": sid, "decision": "accept"}
    status, ask = post(server, "/api/decide", body)
    assert status == 409 and ask["phrase"] == run and "detail_sha256" in ask
    assert not list((mstore.root / "proposals" / run).glob("decisions/*.json"))
    status, wrong = post(server, "/api/decide", dict(body, confirm="nope", detail_sha256=ask["detail_sha256"]))
    assert status == 400 and "did not match" in wrong["error"]
    status, stale = post(server, "/api/decide", dict(body, confirm=run, detail_sha256="0" * 64))
    assert status == 409
    status, done = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 200 and len(done["review_sha256"]) == 64
    status, applied = post(server, "/api/apply", {"run": run, "review_sha256": done["review_sha256"]})
    assert status == 200 and applied["applied"] == [sid]
    assert not (mstore.root / "records" / (rid + ".md")).exists()


def test_reject_records_through_the_same_check(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    body = {"run": run, "item": sid, "decision": "reject"}
    status, ask = post(server, "/api/decide", body)
    assert status == 409
    status, done = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 200
    assert (mstore.root / "records" / (rid + ".md")).exists()


@pytest.mark.parametrize("body", [
    {"run": "not a run", "item": "rot-001", "decision": "accept"},
    {"run": "20261207T120000Z-rot-abcdef", "item": "../x", "decision": "accept"},
    {"run": "20261207T120000Z-rot-abcdef", "item": "rot-001", "decision": "resolve"},
    {"run": "20261207T120000Z-rot-abcdef", "item": "rot-001", "decision": "accept", "statement": 5},
])
def test_only_accept_or_reject_of_one_valid_item(mstore, body):
    status, _ = post(server_for(mstore), "/api/decide", body)
    assert status == 400


def test_the_terminal_path_is_unchanged(mstore, src, monkeypatch):
    _, run, sid = supersede_run(mstore, src)
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    with pytest.raises(PersonRequired):
        review.decide(mstore, run, accept=[sid], confirm_as_person=True)


# ------------------------------------------------------------ starting it


def test_approve_needs_a_person_at_a_terminal_before_anything_binds(monkeypatch):
    bind = Mock()
    monkeypatch.setattr(ui.ThreadingHTTPServer, "__init__", bind)
    monkeypatch.setattr(person, "is_interactive", lambda: False)
    with pytest.raises(PersonRequired):
        ui.serve(None, approve=True)
    bind.assert_not_called()
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: "no")
    with pytest.raises(PersonRequired):
        ui.serve(None, approve=True)
    bind.assert_not_called()


def test_approve_prints_a_one_time_link_after_the_typed_confirmation(monkeypatch, capsys):
    monkeypatch.setattr(ui.ThreadingHTTPServer, "__init__", Mock())
    monkeypatch.setattr(ui._Server, "server_port", PORT, raising=False)
    monkeypatch.setattr(ui._Server, "serve_forever", Mock(side_effect=KeyboardInterrupt))
    monkeypatch.setattr(ui._Server, "server_close", Mock())
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: ui.APPROVE_PHRASE)
    assert ui.serve(None, approve=True) == 0
    out = capsys.readouterr().out
    assert "http://%s/approve-login?code=" % HOST in out


def test_a_flag_can_be_acknowledged_but_not_accepted_in_the_page(tmp_path, clock, src):
    from conftest import store_on as standard_store

    store = standard_store(tmp_path, clock, src)
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(store, "rot").run
    [fid] = [i["id"] for i in load_run(store, run)["items"] if i["action"] == "flag"]
    server = server_for(store)
    body = {"run": run, "item": fid, "decision": "acknowledge"}
    status, ask = post(server, "/api/decide", body)
    assert status == 409
    status, done = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 200
    assert (store.root / "records" / (rid + ".md")).exists()


# ------------------------------------------------------------ session end and channel


def test_a_browser_decision_says_so_in_its_record_and_commit(mstore, src):
    from tendmemory.proposals import load_run
    from tendmemory.store import _git

    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    body = {"run": run, "item": sid, "decision": "reject"}
    _, ask = post(server, "/api/decide", body)
    status, _ = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 200
    [(_, _, decision)] = load_run(mstore, run)["decisions"]
    # The record keeps the shape older versions read; the commit says how.
    assert "via" not in decision
    assert "via: browser" in _git(mstore.root, "log", "-1", "--format=%B").stdout
    assert not mstore.doctor().errors and not mstore.doctor().warnings


def test_a_terminal_decision_records_no_channel(mstore, src):
    from tendmemory import review
    from tendmemory.proposals import load_run

    rid, run, sid = supersede_run(mstore, src)
    with pytest.raises(StoreError, match="decision channel"):
        review.decide(mstore, run, reject=[sid], via="browser")
    review.decide(mstore, run, reject=[sid], person=lambda *a: None)
    from tendmemory.store import _git
    assert "via:" not in _git(mstore.root, "log", "-1", "--format=%B").stdout


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _timed(mstore, monkeypatch):
    monkeypatch.setattr(explorer, "snapshot", lambda store: {"records": []})
    clock = _Clock()
    server = server_for(mstore)
    server.approval = ui._Approval(PORT, clock=clock)
    return server, clock


def _snapshot_approve(server):
    response, data = call("/api/snapshot", API, SAME, sign_in_cookie(server), server=server)
    assert response.status == 200, response.status
    return json.loads(data)["approve"]


def test_a_session_ends_after_idle_time(mstore, monkeypatch):
    server, clock = _timed(mstore, monkeypatch)
    assert _snapshot_approve(server)
    clock.now += ui.IDLE_SECONDS - 1
    assert _snapshot_approve(server)
    clock.now += ui.IDLE_SECONDS + 1
    assert not _snapshot_approve(server)
    # Once ended it stays ended, even back within the window.
    clock.now -= ui.IDLE_SECONDS
    assert not _snapshot_approve(server)


def test_a_session_ends_after_its_lifetime_however_active(mstore, monkeypatch):
    server, clock = _timed(mstore, monkeypatch)
    assert _snapshot_approve(server)
    while clock.now + ui.IDLE_SECONDS - 60 < 1000 + ui.SESSION_SECONDS:
        clock.now += ui.IDLE_SECONDS - 60
        assert _snapshot_approve(server)
    clock.now = 1000 + ui.SESSION_SECONDS + 1
    assert not _snapshot_approve(server)


def test_sign_out_ends_the_session_and_writes_are_refused(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    status, out = post(server, "/api/sign-out", {})
    assert status == 200 and out["signed_out"]
    status, _ = post(server, "/api/decide", {"run": run, "item": sid, "decision": "reject"})
    assert status == 403
    # The one-time code cannot start a new session.
    response, _ = call("/approve-login?code=" + server.approval.code, server=server)
    assert response.status == 403


# ------------------------------------------------------------ review findings


def two_item_run(store, src):
    first = store.capture(selected_input()).id
    second = store.capture(selected_input(subject="vendor/acme-hosting/migration-status")).id
    write_files(src, {"ops/approvals.md": APPROVED})

    def supersede(rid):
        return {"action": "supersede", "target": rid, "base_sha256": record_digest(store, rid),
                "reasoning": "The register shows Approved.", "confidence": "high",
                "evidence": [{"ref": "ops/approvals.md", "select": dict(ACME_ROW),
                              "quote": "| Acme Hosting | Approved | 2026-11-30 |"}],
                "valid_to": "2026-12-07",
                "successor": {"claim": "The Acme Hosting migration was approved on 2026-11-30."}}

    run = curate.curate(store, "rot", proposals=[supersede(first), supersede(second)]).run
    items = {i["target"]: i["id"] for i in load_run(store, run)["items"] if i["action"] == "supersede"}
    return run, (first, items[first]), (second, items[second])


def test_the_page_reads_and_decides_only_items_the_explorer_lists(mstore, src, monkeypatch):
    run, (shown_rid, shown), (hidden_rid, hidden) = two_item_run(mstore, src)
    # The explorer lists only the first record's item, as it would when the
    # second record is withheld (sensitive, ineligible or restricted).
    monkeypatch.setattr(explorer, "snapshot", lambda store: {"records": [
        {"id": shown_rid, "reviews": [{"run": run, "id": shown, "action": "supersede"}]}]})
    server = server_for(mstore)
    cookie = sign_in_cookie(server)
    ok, data = call("/api/review/%s/%s" % (run, shown), API, SAME, cookie, server=server)
    text = json.loads(data)["text"]
    assert ok.status == 200 and shown in text and hidden not in text and hidden_rid not in text
    no, _ = call("/api/review/%s/%s" % (run, hidden), API, SAME, cookie, server=server)
    assert no.status == 404
    status, _ = post(server, "/api/decide", {"run": run, "item": hidden, "decision": "reject"})
    assert status == 404
    assert not list((mstore.root / "proposals" / run).glob("decisions/*.json"))


def test_show_of_one_item_leaves_out_the_rest_of_the_run(mstore, src):
    run, (first_rid, first), (second_rid, second) = two_item_run(mstore, src)
    text = review.show(mstore, run, fmt="diff", only=first)
    assert first in text and second not in text and second_rid not in text
    with pytest.raises(StoreError):
        review.show(mstore, run, only="rot-999")


def test_a_flag_cannot_be_accepted_in_the_page(tmp_path, clock, src):
    from conftest import store_on as standard_store

    store = standard_store(tmp_path, clock, src)
    store.capture(selected_input())
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(store, "rot").run
    [fid] = [i["id"] for i in load_run(store, run)["items"] if i["action"] == "flag"]
    server = server_for(store)
    body = {"run": run, "item": fid, "decision": "accept"}
    status, ask = post(server, "/api/decide", body)
    if status == 409:
        status, _ = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 400
    assert not list((store.root / "proposals" / run).glob("decisions/*.json"))


@pytest.mark.parametrize("cookie", ["Cookie: tendmem_approve_%d=\u00e9" % PORT])
def test_non_ascii_codes_and_cookies_are_refused_not_crashed(mstore, cookie):
    server = server_for(mstore)
    response, _ = call("/approve-login?code=%C3%A9", server=server)
    assert response.status == 403
    assert server.approval.holds("tendmem_approve_%d=\u00e9" % PORT) is False



def _retraction(store, **capture):
    rid = store.capture(selected_input(**capture)).id
    run = curate.retract(store, rid, "withdrawn", reason="The vendor asked us to drop it.").run
    [iid] = [i["id"] for i in load_run(store, run)["items"]]
    return rid, run, iid


def test_a_withheld_record_s_proposal_is_never_shown_or_decided(sstore, clock):
    from datetime import timedelta

    from tendmemory import explorer as real

    # A memory whose review date has passed leaves recall and the explorer,
    # while a retraction of it can still be proposed.
    old, run, iid = _retraction(sstore, subject="vendor/old-project/status",
                                claim="The old project is pending approval as of 2026-10-05.")
    clock.state["now"] = clock.state["now"] + timedelta(days=800)
    assert all(r["id"] != old for r in real.snapshot(sstore)["records"])
    server = server_for(sstore)
    cookie = sign_in_cookie(server)
    shown, data = call("/api/review/%s/%s" % (run, iid), API, SAME, cookie, server=server)
    assert shown.status == 404 and b"old project" not in data
    status, _ = post(server, "/api/decide", {"run": run, "item": iid, "decision": "reject"})
    assert status == 404
    assert not list((sstore.root / "proposals" / run).glob("decisions/*.json"))


def test_a_retraction_shows_its_kind_and_reason_not_the_record_file(sstore):
    rid, run, iid = _retraction(sstore)
    server = server_for(sstore)
    shown, data = call("/api/review/%s/%s" % (run, iid), API, SAME, sign_in_cookie(server), server=server)
    text = json.loads(data)["text"]
    assert shown.status == 200
    assert "retraction: withdrawn" in text and "The vendor asked us to drop it." in text
    assert "---" not in text and "invalidated_if" not in text  # no record file or diff


def test_the_page_applies_only_decisions_it_recorded(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    out = review.decide(mstore, run, reject=[sid], person=lambda *a: None)
    server = server_for(mstore)
    status, data = post(server, "/api/apply", {"run": run, "review_sha256": out["review_sha256"]})
    assert status == 400 and "only decisions it recorded" in data["error"]


def test_the_fallback_command_names_the_store(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    body = {"run": run, "item": sid, "decision": "accept", "statement": "The register shows it approved."}
    _, ask = post(server, "/api/decide", body)
    status, done = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 200
    assert done["apply_command"] == 'tendmem --store "%s" apply %s --confirm %s' % (
        mstore.root, run, done["review_sha256"])


def test_confirm_successor_must_be_a_flag(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    status, _ = post(server_for(mstore), "/api/decide",
                     {"run": run, "item": sid, "decision": "accept", "confirm_successor": "yes"})
    assert status == 400
