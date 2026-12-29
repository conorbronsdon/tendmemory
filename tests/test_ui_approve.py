"""Browser approval (DESIGN decision 53): `tendmem ui --approve`.

Wire-format requests against the handler, as test_ui.py does. Approval is
off unless the server was started at an interactive terminal; the page
signs in once with a one-time code and then needs its session header,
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
from tendmemory.proposals import digest, load_run, record_digest

from conftest import ACME_ROW, REGISTER, git, selected_input, store_on, write_files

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


def redeem(server, code):
    return call("/api/sign-in", ORIGIN, SAME, API, JSON, method="POST", body={"code": code}, server=server)


def sign_in(server):
    response, body = redeem(server, server.approval.code)
    assert response.status == 200 and "Set-Cookie" not in response.headers
    assert response.headers["Cache-Control"] == "no-store"
    return "X-Tendmem-Session: " + json.loads(body)["token"]


def item_sha256(store, run, item):
    return digest([i for i in load_run(store, run)["items"] if i["id"] == item][0])


def as_read(store, run, item, decision, **extra):
    """A decision on the proposal as it stands now, as the page sends it."""
    return {"run": run, "item": item, "decision": decision, "item_sha256": item_sha256(store, run, item), **extra}


def post(server, path, body, *headers):
    response, data = call(path, *(headers or (ORIGIN, SAME, API, JSON, sign_in_token(server))),
                          method="POST", body=body, server=server)
    return response.status, (json.loads(data) if response.headers.get_content_type() == "application/json"
                             else None)


def sign_in_token(server):
    if not hasattr(server, "token"):
        server.token = sign_in(server)
    return server.token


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


def test_the_code_works_once_and_the_token_is_issued_once(mstore):
    server = server_for(mstore)
    token = sign_in(server)
    assert server.approval.secret in token and server.approval.code not in token
    again, data = redeem(server, server.approval.code)
    assert again.status == 403 and server.approval.secret.encode() not in data


@pytest.mark.parametrize("code", ["wrong", "", None, 7, "\u00e9"])
def test_a_wrong_code_signs_nobody_in(mstore, code):
    server = server_for(mstore)
    response, data = redeem(server, code)
    assert response.status == 403 and server.approval.secret.encode() not in data
    ok, _ = redeem(server, server.approval.code)
    assert ok.status == 200  # a wrong guess does not burn the real code


def test_sign_in_needs_the_page_s_own_origin(mstore):
    server = server_for(mstore)
    response, _ = call("/api/sign-in", "Origin: http://127.0.0.1:9999", SAME, API, JSON, method="POST",
                       body={"code": server.approval.code}, server=server)
    assert response.status == 403
    assert redeem(server, server.approval.code)[0].status == 200


def test_a_cookie_holding_the_secret_signs_nothing_in(mstore):
    # Cookies are not kept apart by port; the session is never read from one.
    server = server_for(mstore)
    sign_in(server)
    status, _ = post(server, "/api/decide", {"run": "x"}, ORIGIN, SAME, API, JSON,
                     "Cookie: tendmem_approve_%d=%s" % (PORT, server.approval.secret))
    assert status == 403
    response, data = call("/api/snapshot", API, SAME, "Cookie: x=%s" % server.approval.secret, server=server)
    assert response.status == 200 and json.loads(data)["approve"] is False


def test_the_link_carries_the_code_in_the_fragment(mstore, monkeypatch, capsys):
    monkeypatch.setattr(ui._Server, "serve_forever", lambda self: None)
    monkeypatch.setattr("tendmemory.person.require_person", lambda *a, **k: None)
    ui.serve(mstore, approve=True)
    out = capsys.readouterr().out
    assert "/#approve=" in out and "?code=" not in out


def test_without_approve_there_is_no_sign_in_and_no_write(mstore):
    server = server_for(mstore, approve=False)
    assert redeem(server, "x")[0].status == 403
    status, _ = post(server, "/api/decide", {"run": "x"}, ORIGIN, SAME, API, JSON)
    assert status == 403
    assert call("/api/review/20261207T120000Z-rot-abcdef/rot-001", API, server=server)[0].status == 403


# ------------------------------------------------------------ request checks


@pytest.mark.parametrize("drop", [ORIGIN, SAME, API, JSON, "X-Tendmem-Session"])
def test_every_post_needs_origin_fetch_site_header_type_and_token(mstore, drop):
    server = server_for(mstore)
    headers = [h for h in (ORIGIN, SAME, API, JSON, sign_in_token(server)) if not h.startswith(drop)]
    status, _ = post(server, "/api/decide", {"run": "x"}, *headers)
    assert status == 403


@pytest.mark.parametrize("bad", [
    "Origin: http://localhost:%d" % PORT, "Origin: null", "Sec-Fetch-Site: same-site",
    "Sec-Fetch-Site: none", "X-Tendmem-Session: guess",
])
def test_a_wrong_origin_fetch_site_or_token_is_refused(mstore, bad):
    server = server_for(mstore)
    name = bad.split(":", 1)[0]
    headers = [h for h in (ORIGIN, SAME, API, JSON, sign_in_token(server)) if not h.startswith(name)] + [bad]
    status, _ = post(server, "/api/decide", {"run": "x"}, *headers)
    assert status == 403


def test_snapshot_says_whether_this_page_may_approve(mstore, monkeypatch):
    from tendmemory import explorer

    monkeypatch.setattr(explorer, "snapshot", Mock(side_effect=lambda store: {"records": []}))
    server = server_for(mstore)
    plain = json.loads(call("/api/snapshot", API, SAME, server=server)[1])
    signed = json.loads(call("/api/snapshot", API, SAME, sign_in_token(server), server=server)[1])
    assert plain["approve"] is False and signed["approve"] is True
    assert server.approval.secret not in json.dumps(signed)


# ------------------------------------------------------------ decide and apply


def test_accept_shows_the_warnings_then_needs_the_run_typed_then_applies(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    shown, data = call("/api/review/%s/%s" % (run, sid), API, SAME, sign_in_token(server), server=server)
    assert shown.status == 200
    body = {"run": run, "item": sid, "decision": "accept", "item_sha256": json.loads(data)["item_sha256"]}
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
    body = as_read(mstore, run, sid, "reject")
    status, ask = post(server, "/api/decide", body)
    assert status == 409
    status, done = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 200
    assert (mstore.root / "records" / (rid + ".md")).exists()


@pytest.mark.parametrize("body", [
    {"run": "not a run", "item": "rot-001", "decision": "accept", "item_sha256": "0" * 64},
    {"run": "20261207T120000Z-rot-abcdef", "item": "../x", "decision": "accept", "item_sha256": "0" * 64},
    {"run": "20261207T120000Z-rot-abcdef", "item": "rot-001", "decision": "resolve", "item_sha256": "0" * 64},
    {"run": "20261207T120000Z-rot-abcdef", "item": "rot-001", "decision": "accept", "statement": 5, "item_sha256": "0" * 64},
])
def test_only_accept_or_reject_of_one_valid_item(mstore, body):
    status, _ = post(server_for(mstore), "/api/decide", body)
    assert status == 400


@pytest.mark.parametrize("sha", [None, 5, "", "0" * 63, "0" * 64 + "\n", "Z" * 64])
def test_a_decision_must_name_the_proposal_it_read(mstore, src, sha):
    _, run, sid = supersede_run(mstore, src)
    body = as_read(mstore, run, sid, "reject")
    body.pop("item_sha256")
    status, _ = post(server_for(mstore), "/api/decide", body if sha is None else dict(body, item_sha256=sha))
    assert status == 400


def edit_successor(store, run, sid, claim):
    """Change what the proposal says and leave its warnings as they were."""
    path = store.root / "proposals" / run / "proposals.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    [item] = [i for i in data["items"] if i["id"] == sid]
    item["successor"]["claim"] = claim
    path.write_text(json.dumps(data), encoding="utf-8", newline="\n")


@pytest.mark.parametrize("when", ["before the warnings", "after the warnings"])
@pytest.mark.parametrize("decision", ["accept", "reject"])
def test_a_proposal_changed_after_it_was_shown_is_not_decided(mstore, src, when, decision):
    _, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    body = as_read(mstore, run, sid, decision)
    changed = "The Acme Hosting migration was approved on 2026-11-29."
    if when == "before the warnings":
        edit_successor(mstore, run, sid, changed)
        status, out = post(server, "/api/decide", body)
    else:
        status, ask = post(server, "/api/decide", body)
        assert status == 409
        edit_successor(mstore, run, sid, changed)
        # The warnings are the same, so only the proposal digest can tell.
        again, same = post(server, "/api/decide", as_read(mstore, run, sid, decision))
        assert again == 409 and same["detail_sha256"] == ask["detail_sha256"]
        status, out = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 400 and "changed after it was shown" in out["error"]
    assert not list((mstore.root / "proposals" / run).glob("decisions/*.json"))


def test_the_shown_digest_and_text_come_from_one_read(mstore, src, monkeypatch):
    _, run, sid = supersede_run(mstore, src)
    before = item_sha256(mstore, run, sid)
    show = review.show

    def swapped(store, *args, **kwargs):
        edit_successor(store, run, sid, "A different claim.")
        return show(store, *args, **kwargs)

    monkeypatch.setattr(review, "show", swapped)
    server = server_for(mstore)
    _, data = call("/api/review/%s/%s" % (run, sid), API, SAME, sign_in_token(server), server=server)
    reply = json.loads(data)
    assert reply["item_sha256"] == before and "A different claim" not in reply["text"]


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


def test_approve_refuses_a_chosen_port_before_asking_or_binding(monkeypatch):
    bind, ask = Mock(), Mock()
    monkeypatch.setattr(ui, "_Server", bind)
    monkeypatch.setattr(person, "require_person", ask)
    with pytest.raises(StoreError, match="free port"):
        ui.serve(None, port=PORT, approve=True)
    assert not bind.called and not ask.called


def test_approve_prints_a_one_time_link_after_the_typed_confirmation(monkeypatch, capsys):
    monkeypatch.setattr(ui.ThreadingHTTPServer, "__init__", Mock())
    monkeypatch.setattr(ui._Server, "server_port", PORT, raising=False)
    monkeypatch.setattr(ui._Server, "serve_forever", Mock(side_effect=KeyboardInterrupt))
    monkeypatch.setattr(ui._Server, "server_close", Mock())
    monkeypatch.setattr(person, "is_interactive", lambda: True)
    monkeypatch.setattr(person, "ask", lambda prompt: ui.APPROVE_PHRASE)
    assert ui.serve(None, approve=True) == 0
    out = capsys.readouterr().out
    assert "http://%s/#approve=" % HOST in out


def test_a_flag_can_be_acknowledged_but_not_accepted_in_the_page(tmp_path, clock, src):
    from conftest import store_on as standard_store

    store = standard_store(tmp_path, clock, src)
    rid = store.capture(selected_input()).id
    write_files(src, {"ops/approvals.md": APPROVED})
    run = curate.curate(store, "rot").run
    [fid] = [i["id"] for i in load_run(store, run)["items"] if i["action"] == "flag"]
    server = server_for(store)
    body = as_read(store, run, fid, "acknowledge")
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
    body = as_read(mstore, run, sid, "reject")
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
    response, data = call("/api/snapshot", API, SAME, sign_in_token(server), server=server)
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
    status, _ = post(server, "/api/decide", as_read(mstore, run, sid, "reject"))
    assert status == 403
    # The one-time code cannot start a new session.
    assert redeem(server, server.approval.code)[0].status == 403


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
    real = explorer._Public._judge
    monkeypatch.setattr(explorer._Public, "_judge", lambda self, rid: rid != hidden_rid and real(self, rid))
    server = server_for(mstore)
    cookie = sign_in_token(server)
    ok, data = call("/api/review/%s/%s" % (run, shown), API, SAME, cookie, server=server)
    text = json.loads(data)["text"]
    assert ok.status == 200 and shown in text and hidden not in text and hidden_rid not in text
    no, _ = call("/api/review/%s/%s" % (run, hidden), API, SAME, cookie, server=server)
    assert no.status == 404
    status, _ = post(server, "/api/decide", as_read(mstore, run, hidden, "reject"))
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
    body = as_read(store, run, fid, "accept")
    status, ask = post(server, "/api/decide", body)
    if status == 409:
        status, _ = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 400
    assert not list((store.root / "proposals" / run).glob("decisions/*.json"))


def test_non_ascii_tokens_are_refused_not_crashed(mstore):
    server = server_for(mstore)
    sign_in(server)
    assert server.approval.holds("\u00e9") is False
    assert server.approval.holds(None) is False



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
    cookie = sign_in_token(server)
    shown, data = call("/api/review/%s/%s" % (run, iid), API, SAME, cookie, server=server)
    assert shown.status == 404 and b"old project" not in data
    status, _ = post(server, "/api/decide", as_read(sstore, run, iid, "reject"))
    assert status == 404
    assert not list((sstore.root / "proposals" / run).glob("decisions/*.json"))


def test_a_retraction_shows_its_kind_and_reason_not_the_record_file(sstore):
    rid, run, iid = _retraction(sstore)
    server = server_for(sstore)
    shown, data = call("/api/review/%s/%s" % (run, iid), API, SAME, sign_in_token(server), server=server)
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


def test_the_fallback_command_runs_in_the_named_store_folder(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    body = as_read(mstore, run, sid, "accept", statement="The register shows it approved.")
    _, ask = post(server, "/api/decide", body)
    status, done = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 200
    # The path is shown as text, never quoted into a command for an unknown shell.
    assert done["apply_command"] == "tendmem apply %s --confirm %s" % (run, done["review_sha256"])
    assert done["store"] == str(mstore.root)


def test_confirm_successor_must_be_a_flag(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    status, _ = post(server_for(mstore), "/api/decide",
                     as_read(mstore, run, sid, "accept", confirm_successor="yes"))
    assert status == 400


def test_a_credential_shaped_proposal_is_withheld_and_decided_only_at_the_terminal(sstore, monkeypatch):
    from tendmemory import credentials

    rid, run, iid = _retraction(sstore)
    text = review.show(sstore, run, fmt="text", only=iid)
    # Mark this proposal's text as credential-shaped, as a real key in a
    # reason would be, without writing one into the store.
    real = credentials.credential_findings
    monkeypatch.setattr(ui, "credential_findings",
                        lambda value, body: ["key"] if value == text else real(value, body))
    server = server_for(sstore)
    shown, data = call("/api/review/%s/%s" % (run, iid), API, SAME, sign_in_token(server), server=server)
    reply = json.loads(data)
    assert shown.status == 200 and reply["withheld"] is True and "vendor asked" not in reply["text"]
    assert reply["text"].endswith("tendmem review %s" % reply["run"])
    status, out = post(server, "/api/decide", as_read(sstore, run, iid, "reject"))
    assert status == 400 and "terminal" in out["error"]
    assert not list((sstore.root / "proposals" / run).glob("decisions/*.json"))


def test_credential_findings_flags_a_key_in_bare_text():
    from tendmemory.credentials import credential_findings

    assert credential_findings("reason given: ghp_" + "a1B2c3D4e5" * 4, "")
    assert not credential_findings("reason given: The vendor asked us to drop it.", "")


def test_sign_out_waits_for_a_write_in_flight_and_none_starts_after_it():
    import threading

    approval = ui._Approval(0)
    assert approval.redeem(approval.code)
    inside, release, ended = threading.Event(), threading.Event(), threading.Event()

    def slow():
        inside.set()
        release.wait(5)
        return "done"

    results = []
    writer = threading.Thread(target=lambda: results.append(approval.write(slow)))
    writer.start()
    assert inside.wait(5)
    signer = threading.Thread(target=lambda: (approval.end(), ended.set()))
    signer.start()
    assert not ended.wait(0.2), "sign-out must wait for the write that started first"
    release.set()
    writer.join(5)
    signer.join(5)
    assert results == ["done"] and ended.is_set()
    assert approval.write(lambda: "late") is None
    assert not approval.holds(approval.secret)


def test_a_write_after_the_session_expires_does_not_run():
    now = [0.0]
    approval = ui._Approval(0, clock=lambda: now[0])
    assert approval.redeem(approval.code)
    now[0] = ui.IDLE_SECONDS + 1
    assert approval.write(lambda: "late") is None


# ------------------------------------------------------------ after the reply (issue 106)


def _accepted(server, store, run, sid):
    body = as_read(store, run, sid, "accept", statement="The register shows it approved.")
    _, ask = post(server, "/api/decide", body)
    status, done = post(server, "/api/decide", dict(body, confirm=run, detail_sha256=ask["detail_sha256"]))
    assert status == 200
    return done


def _waiting(server):
    _, data = call("/api/snapshot", API, SAME, sign_in_token(server), server=server)
    return json.loads(data).get("waiting")


def test_an_accepted_change_is_listed_until_it_is_applied(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    assert _waiting(server) == []
    done = _accepted(server, mstore, run, sid)
    [row] = _waiting(server)
    assert row == {"run": run, "item": sid, "review_sha256": done["review_sha256"], "store": str(mstore.root),
                   "apply_command": done["apply_command"]}
    # Only the signed-in page is told.
    _, data = call("/api/snapshot", API, SAME, server=server)
    assert "waiting" not in json.loads(data)
    status, out = post(server, "/api/apply", {"run": run, "review_sha256": row["review_sha256"]})
    assert status == 200 and out["applied"] == [sid] and _waiting(server) == []


def test_a_change_applied_at_the_terminal_is_no_longer_listed(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    done = _accepted(server, mstore, run, sid)
    assert review.apply(mstore, run, done["review_sha256"]).applied == [sid]
    assert _waiting(server) == []


def test_a_change_decided_again_at_the_terminal_is_no_longer_listed(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    _accepted(server, mstore, run, sid)
    assert len(_waiting(server)) == 1
    review.decide(mstore, run, reject=[sid], person=lambda *a: None)
    assert _waiting(server) == []


def test_a_change_an_apply_left_out_is_still_reported(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    done = _accepted(server, mstore, run, sid)
    path = mstore.root / "records" / (rid + ".md")
    path.write_text(path.read_text(encoding="utf-8") + "\nAn edit.\n", encoding="utf-8", newline="\n")
    git(mstore.root, "commit", "-qam", "test: edit")
    # The page never gets this reply.
    status, out = post(server, "/api/apply", {"run": run, "review_sha256": done["review_sha256"]})
    assert status == 200 and out["applied"] == []
    assert _waiting(server) == []
    _, data = call("/api/snapshot", API, SAME, sign_in_token(server), server=server)
    assert json.loads(data)["left_out"] == [{"run": run, "item": sid, "review_sha256": done["review_sha256"]}]


def test_a_rejection_leaves_nothing_to_apply(mstore, src):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    body = as_read(mstore, run, sid, "reject")
    status, ask = post(server, "/api/decide", body)
    if status == 409:
        status, _ = post(server, "/api/decide", dict(body, confirm=ask["phrase"], detail_sha256=ask["detail_sha256"]))
    assert status == 200 and _waiting(server) == []


def test_a_decision_does_not_read_the_whole_store(mstore, src, monkeypatch):
    rid, run, sid = supersede_run(mstore, src)
    server = server_for(mstore)
    monkeypatch.setattr(explorer, "snapshot", Mock(side_effect=AssertionError("the whole store was read")))
    response, _ = call("/api/review/%s/%s" % (run, sid), API, SAME, sign_in_token(server), server=server)
    assert response.status == 200
    _accepted(server, mstore, run, sid)


def test_one_item_is_listed_exactly_when_the_snapshot_lists_it(mstore, src):
    run, (first_rid, first), (second_rid, second) = two_item_run(mstore, src)

    def both():
        rows = {(r["run"], r["id"]) for record in explorer.snapshot(mstore)["records"] for r in record["reviews"]}
        ids = [item["id"] for item in load_run(mstore, run)["items"]] + ["rot-999"]
        assert {i for i in ids if explorer.listed(mstore, run, i)} == {i for _, i in rows}
        return {i for _, i in rows} & {first, second}  # the kernel's own flags are in the run too

    assert both() == {first, second}
    path = mstore.root / "records" / (second_rid + ".md")
    path.rename(mstore.root / "history" / path.name)
    moved = both()
    (mstore.root / "records" / path.name).write_bytes((mstore.root / "history" / path.name).read_bytes())
    assert both() == {first} and first in moved  # the same id twice is shown nowhere
    copy = mstore.root / "review" / (first_rid + ".md")
    text = (mstore.root / "records" / copy.name).read_text(encoding="utf-8")
    copy.write_text(text.replace("---\n", "---\nsensitive: true\n", 1), encoding="utf-8")
    assert first not in both()  # nor when one of the two is withheld
    copy.unlink()
    review.decide(mstore, run, reject=[first], person=lambda *a: None)
    assert both() == set()
