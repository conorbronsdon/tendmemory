"""Loopback-only explorer. No file serving from the store.

Without --approve the explorer is read-only and no action in it counts as
a person check. With --approve (DESIGN decision 53) a person who started it
at an interactive terminal, and typed the confirmation there, can accept or
reject review items and apply the result from the page. The page signs in
once with a one-time code printed to that terminal, carried in the link's
fragment so it never reaches a server log or a Referer. The page trades it
once, over a same-origin POST, for a session token it keeps in its own
sessionStorage and sends in a header. Browsers keep sessionStorage per
origin, port included, so another service on 127.0.0.1 never receives it,
which a cookie would not ensure. A duplicate of the signed-in tab inherits a
copy; a tab opened fresh does not. No token is served in a page or obtainable
without the terminal's code. Every decision shows the same warnings the terminal
would and needs the run id typed, as `tendmem review` does.

The origin checks protect against other websites in the browser. A process
on this machine can read the same data, and one that controls the terminal
or the browser can approve. Like the terminal check, this is a tripwire,
not authentication. Run it only on a trusted machine.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from urllib.parse import parse_qs, urlsplit

from . import explorer
from .person import PersonRequired
from .store import Store, StoreError, unsafe_id, valid_id
from .credentials import credential_findings
from .textsafe import visible

_HOST = "127.0.0.1"
_ASSETS = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/app.js": ("app.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; "
        "base-uri 'none'; form-action 'none'")
_MAX_BODY = 16 * 1024
SESSION_HEADER = "X-Tendmem-Session"
APPROVE_PHRASE = "approve"


IDLE_SECONDS = 30 * 60
SESSION_SECONDS = 8 * 60 * 60


class _Approval:
    """A one-time sign-in code and the session secret it trades for. The
    session ends after IDLE_SECONDS without a signed-in request, after
    SESSION_SECONDS in all, or at sign-out; none of them can be renewed
    without a new terminal start."""

    def __init__(self, port: int, clock=time.monotonic):
        self.code = secrets.token_urlsafe(32)
        self.secret = secrets.token_urlsafe(32)
        self._clock = clock
        self._used = False
        self._ended = False
        self._started = self._seen = None
        # {(run, review_sha256): item} of decisions this session recorded: the
        # only ones its apply may run. The item is None when there is nothing
        # to apply.
        self._recorded = {}
        self._lock = threading.Lock()
        # Held for a whole decide or apply, and by end(): a write that started
        # before sign-out finishes first, and none starts after it.
        self._write = threading.Lock()

    def recorded(self, run, digest, item=None):
        with self._lock:
            self._recorded[(run, digest)] = item

    def to_apply(self) -> list:
        """(run, review_sha256, item) of each change accepted here, in order."""
        with self._lock:
            return [(run, digest, item) for (run, digest), item in self._recorded.items() if item is not None]

    def recorded_here(self, run, digest) -> bool:
        with self._lock:
            return (run, digest) in self._recorded

    def redeem(self, code) -> bool:
        with self._lock:
            if (self._used or not isinstance(code, str) or not code.isascii()
                    or not hmac.compare_digest(code, self.code)):
                return False
            self._used = True
            self._started = self._seen = self._clock()
            return True

    def end(self):
        with self._write, self._lock:
            self._ended = True

    def _live(self, now) -> bool:
        if (self._ended or self._started is None or now - self._seen > IDLE_SECONDS
                or now - self._started > SESSION_SECONDS):
            self._ended = True
            return False
        return True

    def holds(self, token) -> bool:
        if not isinstance(token, str) or not token.isascii() or not hmac.compare_digest(token, self.secret):
            return False
        with self._lock:
            now = self._clock()
            if not self._live(now):
                return False
            self._seen = now
            return True

    def write(self, run):
        """Run one decide or apply, checking again after the body was read
        that the session has not ended; sign-out waits for it to finish."""
        with self._write:
            with self._lock:
                live = self._live(self._clock())
            return run() if live else None


class _ConfirmFirst(Exception):
    """The person has not yet seen this detail and typed the phrase."""

    def __init__(self, phrase, what, detail):
        super().__init__(what)
        self.phrase, self.what, self.detail = phrase, what, detail or ""


def _detail_digest(detail) -> str:
    return hashlib.sha256((detail or "").encode("utf-8")).hexdigest()


def browser_person(typed, shown_sha256):
    """review.decide's person check for one browser request: the page must
    have shown the detail (its digest echoes back) and the person must have
    typed the phrase, as the terminal asks."""

    def check(phrase, what, detail):
        if typed is None or shown_sha256 != _detail_digest(detail):
            raise _ConfirmFirst(phrase, what, detail)
        if not isinstance(typed, str) or typed.strip() != phrase:
            raise PersonRequired("confirmation text did not match; nothing changed")

    return check


class _Handler(BaseHTTPRequestHandler):
    timeout = 10

    def handle(self):
        try:
            super().handle()
        except ConnectionError:
            # Closing a tab can cancel an in-flight check.
            pass

    def log_message(self, *args):
        # A request line can contain a private record ID.
        pass

    def _reply(self, status, kind, body):
        self.send_response(status)
        self.send_header("Content-Type", kind + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Cross-Origin-Opener-Policy", "same-origin")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status, payload):
        self._reply(status, "application/json", json.dumps(payload, allow_nan=False).encode("utf-8"))

    def send_error(self, code, message=None, explain=None):
        # Never reflect a request, a path, or the text of a store exception.
        self._reply(code, "text/plain", self.responses[code][0].encode("ascii"))

    def _host(self):
        return f"{_HOST}:{self.server.server_port}"

    def _approval(self):
        return getattr(self.server, "approval", None)

    def _signed_in(self) -> bool:
        approval = self._approval()
        tokens = self.headers.get_all(SESSION_HEADER) or []
        return approval is not None and len(tokens) == 1 and approval.holds(tokens[0])

    def do_GET(self):
        host = self._host()
        if (self.headers.get_all("Host") != [host]
                or self.headers.get_all("Origin", []) not in ([], ["http://" + host])
                or self.headers.get("Sec-Fetch-Site", "none") not in ("none", "same-origin")):
            return self.send_error(403)

        if self.path in _ASSETS:
            name, kind = _ASSETS[self.path]
            try:
                data = resources.files("tendmemory").joinpath("web", name).read_bytes()
            except OSError:
                return self.send_error(500)
            return self._reply(200, kind, data)

        if not self.path.startswith("/api/"):
            return self.send_error(404)
        # Requires a preflight cross-origin. We never grant CORS permission.
        if self.headers.get_all("X-Tendmem") != ["1"]:
            return self.send_error(403)
        if self.path.startswith("/api/review/"):
            return self._show_item(self.path.removeprefix("/api/review/"))
        try:
            if self.path == "/api/snapshot":
                # A copy: never write into what the explorer returned.
                payload = {**explorer.snapshot(self.server.store), "approve": self._signed_in()}
                if payload["approve"]:
                    payload["waiting"], payload["left_out"] = self._waiting()
            elif self.path.startswith("/api/history/"):
                rid = self.path.removeprefix("/api/history/")
                if not valid_id(rid) or unsafe_id(rid):
                    return self.send_error(404)
                payload = explorer.timeline(self.server.store, rid)
            else:
                return self.send_error(404)
            data = json.dumps(payload, allow_nan=False).encode("utf-8")
        except explorer.RecordUnavailable:
            return self.send_error(404)
        except Exception:
            # The service boundary must keep malformed store data out of
            # tracebacks and error pages, including serialization failures.
            return self.send_error(500)
        self._reply(200, "application/json", data)

    def _sign_in(self, body):
        """Trade the one-time code for the session token, once."""
        code = body.get("code")
        if not self._approval().redeem(code):
            return self.send_error(403)
        return self._json(200, {"token": self._approval().secret})

    def _withheld(self, text) -> bool:
        return bool(credential_findings(text, ""))

    def _visible_item(self, run, item) -> bool:
        """Whether the explorer itself would list this pending item: its
        record, cited records and survivor are all eligible to show."""
        return explorer.listed(self.server.store, run, item)

    def _replaced(self, run, digest, item) -> bool:
        """Whether a later decision, made at the terminal, covers this item:
        nothing can apply the one made here then."""
        from . import proposals

        observed = {}
        try:
            rows = proposals.load_run(self.server.store, run, observed=observed)["decisions"]
        except (StoreError, proposals.ProposalError):
            return False
        mine = [seq for seq, path, _ in rows if observed[path] == digest]
        return bool(mine) and any(seq > mine[0] and item in {
            *d["acknowledged"], *d["rejected"], *(e["id"] for e in d["accepted"])} for seq, _, d in rows)

    def _waiting(self) -> tuple:
        """(changes accepted in this session and not applied yet, those an
        apply left out), so a page that never got a reply still says both."""
        accepted = [row for row in self._approval().to_apply() if not self._replaced(*row)]
        applies = {(data.get("run"), data.get("review_sha256")): data["applied"]
                   for _, data in (self.server.store.counted_receipts()[0] if accepted else [])
                   if isinstance(data, dict) and data.get("kind") == "apply"}
        return ([self._to_apply(run, digest, item) for run, digest, item in accepted if (run, digest) not in applies],
                [{"run": run, "item": item, "review_sha256": digest} for run, digest, item in accepted
                 if item not in applies.get((run, digest), [item])])

    def _to_apply(self, run, digest, item) -> dict:
        # The path is shown as text, never quoted into a command for a shell
        # we cannot know.
        return {"run": run, "item": item, "review_sha256": digest, "store": visible(str(self.server.store.root)),
                "apply_command": "tendmem apply %s --confirm %s" % (run, digest)}

    def _show_item(self, rest):
        from . import proposals, review

        if not self._signed_in():
            return self.send_error(403)
        run, _, item = rest.partition("/")
        if not proposals.RUN_RE.fullmatch(run) or not proposals.ITEM_RE.fullmatch(item):
            return self.send_error(404)
        try:
            if not self._visible_item(run, item):
                return self.send_error(404)
            # The summary, never the record diff: a diff carries the whole
            # record file, body included, which the explorer does not show.
            # One read gives both the text and the digest a decision must echo.
            data = proposals.load_run(self.server.store, run)
            text = review.show(self.server.store, run, fmt="text", only=item, data=data)
            [shown] = [proposals.digest(i) for i in data["items"] if i["id"] == item]
            if self._withheld(text):
                text = ("This proposal holds credential-shaped text, so the page does not show it. "
                        "Read and decide it at the terminal: tendmem review %s" % run)
                return self._json(200, {"run": run, "item": item, "text": text, "withheld": True})
        except StoreError:
            return self.send_error(404)
        except Exception:
            return self.send_error(500)
        self._json(200, {"run": run, "item": item, "text": text, "item_sha256": shown})

    def do_POST(self):
        """Approval only. Every request must come from the signed-in page."""
        host = self._host()
        if (self._approval() is None
                or self.headers.get_all("Host") != [host]
                or self.headers.get_all("Origin") != ["http://" + host]
                or self.headers.get_all("Sec-Fetch-Site") != ["same-origin"]
                or self.headers.get_all("X-Tendmem") != ["1"]
                or self.headers.get_content_type() != "application/json"
                or self.path != "/api/sign-in" and not self._signed_in()):
            return self.send_error(403)
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            return self.send_error(411)
        if not 0 < size <= _MAX_BODY:
            return self.send_error(413)
        try:
            body = json.loads(self.rfile.read(size).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return self.send_error(400)
        if not isinstance(body, dict):
            return self.send_error(400)
        if self.path == "/api/sign-in":
            return self._sign_in(body)
        if self.path in ("/api/decide", "/api/apply"):
            handler = self._decide if self.path == "/api/decide" else self._apply
            if self._approval().write(lambda: handler(body) or True) is None:
                return self.send_error(403)
            return None
        if self.path == "/api/sign-out":
            self._approval().end()
            return self._json(200, {"signed_out": True})
        return self.send_error(404)

    def _decide(self, body):
        from . import proposals, review

        run, item, choice = body.get("run"), body.get("item"), body.get("decision")
        statement, wording = body.get("statement"), body.get("confirm_successor", False)
        shown = body.get("item_sha256")
        if (not isinstance(run, str) or not proposals.RUN_RE.fullmatch(run) or not isinstance(item, str)
                or not proposals.ITEM_RE.fullmatch(item) or choice not in ("accept", "reject", "acknowledge")
                or not isinstance(shown, str) or not proposals._HEX64.fullmatch(shown)
                or statement is not None and not isinstance(statement, str)
                or not isinstance(wording, bool)):
            return self.send_error(400)
        if wording and choice == "accept" and not statement:
            return self._json(400, {"error": "write a statement in your own words to confirm the wording"})
        check = browser_person(body.get("confirm"), body.get("detail_sha256"))
        try:
            # Only an item the explorer itself lists: a decision's warnings
            # name the records it touches.
            if not self._visible_item(run, item):
                return self.send_error(404)
            # The page withholds a credential-shaped proposal; it is decided
            # only at the terminal, where the person can read it.
            if self._withheld(review.show(self.server.store, run, fmt="text", only=item)):
                return self._json(400, {"error": "this proposal holds credential-shaped text; "
                                                 "decide it at the terminal"})
            out = review.decide(self.server.store, run,
                                accept=[item] if choice == "accept" else [],
                                reject=[item] if choice == "reject" else [],
                                acknowledge=[item] if choice == "acknowledge" else [],
                                statements={item: statement} if statement else None, person=check,
                                confirm_successors=[item] if wording and choice == "accept" else (),
                                via="browser", shown={item: shown})
        except _ConfirmFirst as ask:
            return self._json(409, {"phrase": visible(ask.phrase), "what": visible(ask.what),
                                    "detail": visible(ask.detail), "detail_sha256": _detail_digest(ask.detail)})
        except (StoreError, PersonRequired) as exc:
            return self._json(400, {"error": visible(str(exc))})
        except Exception:
            return self.send_error(500)
        report = bool(out.get("report"))
        self._approval().recorded(run, out["review_sha256"], item if choice == "accept" and not report else None)
        return self._json(200, {"seq": out["seq"], "report": report,
                                **self._to_apply(run, out["review_sha256"], item)})

    def _apply(self, body):
        from . import proposals, review

        run, digest = body.get("run"), body.get("review_sha256")
        if (not isinstance(run, str) or not proposals.RUN_RE.fullmatch(run) or not isinstance(digest, str)
                or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest)):
            return self.send_error(400)
        # Only a decision this page recorded in this session: an earlier
        # terminal decision may accept items the page never showed.
        if not self._approval().recorded_here(run, digest):
            return self._json(400, {"error": "the page applies only decisions it recorded; "
                                             "apply others at the terminal"})
        try:
            result = review.apply(self.server.store, run, digest)
        except StoreError as exc:
            return self._json(400, {"error": visible(str(exc))})
        except Exception:
            return self.send_error(500)
        return self._json(200, {
            "applied": [visible(i) for i in result.applied if isinstance(i, str)],
            "stale": [visible(" ".join(map(str, s.get("reasons") or []))) for s in result.stale],
            "refused": [visible(" ".join(map(str, s.get("reasons") or []))) for s in result.refused]})


class _Server(ThreadingHTTPServer):
    def __init__(self, store: Store, port: int):
        if not 0 <= port <= 65535:
            raise StoreError("choose a port from 0 to 65535 (0 chooses a free port)")
        self.store = store
        self.approval = None
        super().__init__((_HOST, port), _Handler)


def serve(store: Store, port: int = 0, approve: bool = False) -> int:
    """Print the chosen URL and serve until Ctrl-C. With approve, first
    require a person at an interactive terminal (person.require_person),
    then print a one-time sign-in link for the browser.

    Approval always takes a free port. A service worker left in the browser
    by an earlier page on a port can answer for the next one there, code
    and all, so the port must not be one that could be known ahead."""
    if approve and port:
        raise StoreError("--approve always uses a free port: leave out --port")
    if approve:
        from .person import require_person

        require_person(True, APPROVE_PHRASE, "Approving review items in the browser",
                       consequence="lets the page you sign in to record review decisions as yours")
    try:
        server = _Server(store, port)
    except OSError as exc:
        raise StoreError(f"cannot start the local explorer on {_HOST}: {exc}") from exc
    with server:
        base = f"http://{_HOST}:{server.server_port}/"
        if approve:
            server.approval = _Approval(server.server_port)
            print(f"Explorer with approval at {base}", flush=True)
            print("Open this link once in your browser to sign in. It stops working after one use:",
                  flush=True)
            print(f"{base}#approve={server.approval.code}", flush=True)
        else:
            print(f"Read-only explorer at {base}", flush=True)
        print("Press Ctrl-C to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
