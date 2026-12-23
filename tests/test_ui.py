"""Exercise the HTTP handler with wire-format requests, without network access."""
from http.client import HTTPResponse
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tendmemory import explorer, ui
from tendmemory.store import StoreError


HOST = "127.0.0.1:46123"
API = "X-Tendmem: 1"


def request(path, *headers, host=HOST, method="GET", store=None):
    lines = [f"{method} {path} HTTP/1.1"]
    if host:
        lines.append(f"Host: {host}")
    wire = "\r\n".join([*lines, *headers, "", ""]).encode("ascii")
    socket = Mock()
    socket.makefile.return_value = BytesIO(wire)
    reply = BytesIO()
    socket.sendall.side_effect = reply.write
    ui._Handler(socket, ("127.0.0.1", 12345), SimpleNamespace(server_port=46123, store=store))
    reply.seek(0)
    socket.makefile.return_value = reply
    response = HTTPResponse(socket)
    response.begin()
    return response, response.read()


@pytest.mark.parametrize("path,kind", [
    ("/", "text/html"), ("/style.css", "text/css"), ("/app.js", "text/javascript"),
])
def test_packaged_assets_only(path, kind):
    response, body = request(path)
    assert response.status == 200
    assert response.headers.get_content_type() == kind
    assert "default-src 'none'" in response.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert body and len(body) == int(response.headers["Content-Length"])


def test_read_api(monkeypatch):
    store = object()
    snapshot = Mock(return_value={"records": [{"claim": "café"}]})
    timeline = Mock(return_value={"events": []})
    monkeypatch.setattr(explorer, "snapshot", snapshot)
    monkeypatch.setattr(explorer, "timeline", timeline)
    for path, expected in [("/api/snapshot", {"records": [{"claim": "café"}], "approve": False}),
                           ("/api/history/test-id", {"events": []})]:
        response, body = request(path, API, f"Origin: http://{HOST}", "Sec-Fetch-Site: same-origin",
                                 store=store)
        assert response.status == 200
        assert response.headers.get_content_type() == "application/json"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Cross-Origin-Resource-Policy"] == "same-origin"
        assert "Access-Control-Allow-Origin" not in response.headers
        assert json.loads(body) == expected
    assert snapshot.return_value == {"records": [{"claim": "café"}]}
    snapshot.assert_called_once_with(store)
    timeline.assert_called_once_with(store, "test-id")


@pytest.mark.parametrize("host,headers", [
    (None, [API]), ("localhost:46123", [API]), ("127.0.0.1:8000", [API]),
    (HOST, []), (HOST, ["X-Tendmem: 0"]), (HOST, [API, "Origin: null"]),
    (HOST, [API, "Origin: https://example.org"]), (HOST, [API, "Host: example.org"]),
    (HOST, [API, "Sec-Fetch-Site: cross-site"]),
])
def test_only_local_browser_requests(monkeypatch, host, headers):
    read = Mock()
    monkeypatch.setattr(explorer, "snapshot", read)
    response, _ = request("/api/snapshot", *headers, host=host)
    assert response.status == 403
    assert "Access-Control-Allow-Origin" not in response.headers
    read.assert_not_called()


@pytest.mark.parametrize("path", [
    "/../config.yaml", "/.git/config", "/api/erase", "/api/history/../config",
    "/api/history/test%2fid", "/api/history/con", "/api/history/",
])
def test_no_store_paths_or_extra_routes(monkeypatch, path):
    timeline = Mock()
    monkeypatch.setattr(explorer, "timeline", timeline)
    assert request(path, API)[0].status == 404
    timeline.assert_not_called()


@pytest.mark.parametrize("method", ["OPTIONS", "POST", "PUT", "DELETE"])
def test_no_writes_or_preflight(method):
    response, _ = request("/api/snapshot", API, method=method)
    assert response.status >= 400
    assert "Access-Control-Allow-Origin" not in response.headers


@pytest.mark.parametrize("error,status", [(explorer.RecordUnavailable, 404), (StoreError, 500)])
def test_errors_do_not_leak_details(monkeypatch, capsys, error, status):
    monkeypatch.setattr(explorer, "timeline", Mock(side_effect=error("private details")))
    response, body = request("/api/history/private-id", API)
    assert response.status == status
    assert b"private" not in body
    assert not capsys.readouterr().err


def test_server_binds_loopback_and_closes_on_interrupt(monkeypatch, capsys):
    bind = Mock()
    monkeypatch.setattr(ui.ThreadingHTTPServer, "__init__", bind)
    monkeypatch.setattr(ui._Server, "server_port", 46123, raising=False)
    monkeypatch.setattr(ui._Server, "serve_forever", Mock(side_effect=KeyboardInterrupt))
    close = Mock()
    monkeypatch.setattr(ui._Server, "server_close", close)
    assert ui.serve(None) == 0
    bind.assert_called_once_with(("127.0.0.1", 0), ui._Handler)
    close.assert_called_once()
    assert f"http://{HOST}/" in capsys.readouterr().out
    with pytest.raises(StoreError):
        ui.serve(None, 65536)
    bind.side_effect = OSError("address in use")
    with pytest.raises(StoreError, match="address in use"):
        ui.serve(None)


def test_cli_demo_exposes_changed_source_then_cleans_up(monkeypatch):
    from tendmemory import cli

    roots = []

    def inspect(store, port, approve=False):
        assert port == 0
        roots.append(store.root)
        response, body = request("/api/snapshot", API, store=store)
        assert response.status == 200
        changed, = [r for r in json.loads(body)["records"] if r["state"] == "source changed"]
        response, body = request("/api/history/" + changed["id"], API, store=store)
        assert response.status == 200
        assert json.loads(body)["records"][-1]["id"] == changed["id"]
        return 0

    monkeypatch.setattr(ui, "serve", inspect)
    assert cli.main(["ui", "--demo"]) == 0
    assert len(roots) == 1 and not roots[0].exists()


def test_temporary_demo_alone_supplies_a_sample_git_identity(tmp_path, monkeypatch):
    import os
    from tendmemory import cli
    from tendmemory.store import _git, commit_identity

    keys = [f"GIT_{role}_{field}" for role in ("AUTHOR", "COMMITTER") for field in ("NAME", "EMAIL")]
    for key in keys + ["EMAIL"]:
        monkeypatch.delenv(key, raising=False)

    def inspect(store, port, approve=False):
        assert all(k not in os.environ for k in keys)
        log = _git(store.root, "log", "--format=%an <%ae> %cn <%ce>").stdout.splitlines()
        assert set(log) == {"Tend Demo <demo@example.invalid> Tend Demo <demo@example.invalid>"}
        with pytest.raises(StoreError, match="no commit identity"):
            commit_identity(store.root)
        return 0

    monkeypatch.setattr(ui, "serve", inspect)
    assert cli.main(["ui", "--demo"]) == 0
    assert all(k not in os.environ for k in keys)
    assert cli.main(["init", "--demo", str(tmp_path / "persistent")]) == 1
    assert not (tmp_path / "persistent" / "store").exists()
