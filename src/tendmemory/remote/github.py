"""The GitHub reader (docs/MODULES.md section 6).

Reads three locator forms through the REST API with GET requests only:

- `github:OWNER/REPO/issues/N`: `GET /repos/OWNER/REPO/issues/N` and its
  comments (`/issues/N/comments`, 100 a page, at most 10 pages). The result:

      {"number": 412, "title": "...", "state": "open", "labels": ["..."],
       "assignees": ["..."], "closed_at": null, "body": "...",
       "comments": [{"author": "...", "created_at": "...", "body": "..."}]}

  An issue number that names a pull request is a failed read: use the pull
  form, so a selector never reads one shape as the other.
- `github:OWNER/REPO/pull/N`: `GET /repos/OWNER/REPO/pulls/N`. The result:

      {"number": 418, "title": "...", "state": "open", "merged": false,
       "merged_at": null, "base": "release-2.4", "head": "fix/..."}

  `base` and `head` are the branch names.
- `github:OWNER/REPO/blob/REF/PATH`: `GET /repos/OWNER/REPO/contents/PATH?ref=REF`
  in the object form (the default form refuses a file over 1 MB) for the
  entry's type, path, size and blob sha. The entry must be
  a regular file at that path (not a symlink, a submodule or a directory).
  Its bytes are then fetched by that sha (`GET /repos/OWNER/REPO/git/blobs/SHA`,
  raw), so they are the same revision; the result is its text, strict UTF-8.
  REF is one segment: a commit id, a tag or a branch name without `/`.

Results are rendered as JSON with two-space indentation, keys in the order
above, and non-ASCII kept as is, so a `whole` or `regex` selector reads the
same text every time.

Failure is unreadable (MODULES section 6): no network, a refused or missing
token, a rate limit, a 404, a redirect, an oversized or malformed response.
Each failure has a fixed reason from a small vocabulary. No reason, result
or exception ever carries the token, a response body or a header value.

Credentials: a token is optional (public repositories need none). It is
read from the environment at each request (`TENDMEM_GITHUB_TOKEN`, then
`GITHUB_TOKEN`, then `GH_TOKEN`), sent only to api.github.com, never
written anywhere, and never sent on a redirect, because no redirect is
followed. Reading needs no write scope: use a fine-grained token with
read-only access to the repositories the registry names.
"""
from __future__ import annotations

import http.client
import json
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..reader import MAX_BYTES, Read, _is_link, decode
from . import parse

API_HOST = "api.github.com"
API = "https://" + API_HOST
TOKEN_VARS = ("TENDMEM_GITHUB_TOKEN", "GITHUB_TOKEN", "GH_TOKEN")
JSON_TYPE = "application/vnd.github+json"
# The contents API answers a file over 1 MB only in the object or raw form.
OBJECT_TYPE = "application/vnd.github.object+json"
RAW_BLOB_TYPE = "application/vnd.github.raw+json"
PER_PAGE = 100
MAX_PAGES = 10
FAIL = "GitHub read failed: "

# The fixed vocabulary of failure reasons.
NO_NETWORK = FAIL + "no network, or the request did not complete"
REDIRECTED = FAIL + "the API answered with a redirect, which is not followed"
UNAUTHORIZED = FAIL + "the token was refused (401)"
NO_TOKEN = (FAIL + "a token is needed (401 to a request sent without one; a token is sent only for a "
            "locator an approved registry entry names)")
FORBIDDEN = FAIL + "access denied (403)"
RATE_LIMITED = FAIL + "rate limited"
NOT_FOUND = FAIL + "not found, or not visible with the credentials given (404)"
TOO_LARGE = FAIL + "the response is larger than %d bytes" % MAX_BYTES
MALFORMED = FAIL + "the response is not the shape the reader expects"
IS_PULL = FAIL + "the issue number names a pull request; use the pull form"
TOO_MANY_COMMENTS = FAIL + "the issue has more than %d comments" % (PER_PAGE * MAX_PAGES)
BAD_LOCATOR = FAIL + "not a GitHub locator this reader accepts"
NOT_TEXT = FAIL + "the file is not UTF-8 text"
ECHOED = "the response holds the token it was sent with, so no part of it is used"
DEEP = "the response is nested too deeply to check for the token it was sent with, so no part of it is used"
TOKEN_ECHOED, TOKEN_TOO_DEEP = FAIL + ECHOED, FAIL + DEEP
NOT_A_FILE = FAIL + "the path is not a regular file at that ref (a symlink, a submodule or a directory)"


_HEX_SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Response:
    status: int                 # 0 when no response arrived
    body: bytes | None = None
    rate_limited: bool = False  # a 403 or 429 that says the rate limit is spent
    credentialed: bool = False  # the request carried a token

    def __repr__(self) -> str:  # never print a body
        return "Response(status=%d)" % self.status


def _tls_context() -> ssl.SSLContext:
    """Certificate and host checks on, and no TLS key log. Built directly,
    not with ssl.create_default_context, which reads $SSLKEYLOGFILE and
    would write session keys there (letting whoever reads that file decrypt
    the token), and raises when that file cannot be opened."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_default_certs(ssl.Purpose.SERVER_AUTH)
    return ctx


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Every 3xx becomes an error: urllib would otherwise follow it and copy
    the Authorization header to wherever it points."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class LiveTransport:
    """GET requests to api.github.com, with a token from the environment."""

    def __init__(self, timeout: float = 10.0, env=None):
        self.timeout = timeout
        self._env = env

    # The reader passes each request a list of its own (one per read), and
    # the token a request goes out with is added to it: the token can change
    # in the environment mid-read, so the echo check needs the ones actually
    # sent. Kept per read, never on the transport, so reads that overlap on
    # one transport never see or clear each other's.
    accepts_sent_tokens = True

    def __repr__(self) -> str:
        return "LiveTransport(%s)" % API_HOST

    def active_token(self):
        """The token this transport would send, so the reader can refuse a
        result that echoes it. Never printed or stored."""
        return self._token()

    def _token(self):
        env = os.environ if self._env is None else self._env
        for name in TOKEN_VARS:
            value = env.get(name)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return None

    def get(self, path: str, accept: str, authorized: bool = True,
            sent_tokens: list | None = None) -> Response:
        if not path.startswith("/repos/"):
            return Response(0)
        req = urllib.request.Request(API + path, method="GET", headers={
            "Accept": accept, "User-Agent": "tendmemory-remote-reader", "X-GitHub-Api-Version": "2022-11-28"})
        token = self._token() if authorized else None
        sent = bool(token)
        if token:
            if sent_tokens is not None:
                sent_tokens.append(token)
            req.add_unredirected_header("Authorization", "Bearer " + token)
        # No proxy: urllib's default handler takes proxies from the
        # environment and the platform, which would route the token through
        # whatever they name. A direct connection, certificate-checked.
        try:
            # Built here, inside the handler: any failure building the TLS
            # context is the fixed no-network reason, like any other.
            opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}),
                                                 urllib.request.HTTPSHandler(context=_tls_context()))
            with opener.open(req, timeout=self.timeout) as resp:
                if urllib.parse.urlsplit(resp.geturl()).hostname != API_HOST:
                    return Response(301, credentialed=sent)
                body = resp.read(MAX_BYTES + 1)
                return Response(resp.status, body, credentialed=sent)
        except urllib.error.HTTPError as exc:
            spent = exc.headers.get("x-ratelimit-remaining") == "0" if exc.headers is not None else False
            code = exc.code
            exc.close()
            return Response(code, None, rate_limited=spent or code == 429, credentialed=sent)
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
            return Response(0, credentialed=sent)


class OfflineTransport:
    """Every request fails as no network (TENDMEM_REMOTE_OFFLINE)."""

    def get(self, path: str, accept: str, authorized: bool = True) -> Response:
        return Response(0)


class RecordedTransport:
    """API responses recorded as files, for tests: {path: (status, file or
    bytes)}. A path with no recording is a 404. Records every request it
    was asked for in `requests`, so a test can see what was fetched."""

    def __init__(self, responses: dict):
        self.responses = dict(responses)
        self.requests = []

    def get(self, path: str, accept: str, authorized: bool = True) -> Response:
        self.requests.append(("GET", path, accept))
        found = self.responses.get(path)
        if found is None:
            return Response(404)
        status, body = found
        if isinstance(body, (str, Path)):
            body = Path(body).read_bytes()
        return Response(status, body, rate_limited=status == 429)


def _failure(resp: Response) -> str | None:
    if resp.status == 200:
        if resp.body is None:
            return MALFORMED
        if len(resp.body) > MAX_BYTES:
            return TOO_LARGE
        return None
    if resp.status == 0:
        return NO_NETWORK
    if 300 <= resp.status < 400:
        return REDIRECTED
    if resp.status == 401:
        # Refused without a token: none was configured, or none was sent
        # because no approved registry entry names the locator.
        return UNAUTHORIZED if resp.credentialed else NO_TOKEN
    if resp.status == 429 or (resp.status == 403 and resp.rate_limited):
        return RATE_LIMITED
    if resp.status == 403:
        return FORBIDDEN
    if resp.status == 404:
        return NOT_FOUND
    return FAIL + "unexpected status %d" % resp.status


# The YAML selectors read about 330 levels at Python's usual recursion limit.
_DEEPEST = 500
# Levels past the first 50, added up over every container the scan opens: the
# parser spends time on each, so many deep runs cost far more than their size.
_MAX_DEPTH_WORK = 1_000_000


def _decoded_strings(text: str):
    """Every string JSON or YAML decodes from text, keys included.

    JSON is read as pairs, so a value under a repeated key is seen. Anything
    else is read as YAML events, not values: a scalar inside a set or a key,
    under a repeated key, behind a tag, in a later document or ahead of a
    syntax error is still an event. A selector returns a !!binary value as
    its text, which is what the event holds. Past _DEEPEST levels, or
    _MAX_DEPTH_WORK in all, this raises RecursionError, because the scan's
    cost grows with the square of the depth."""
    try:
        stack = [json.loads(text, object_pairs_hook=list)]
    except (ValueError, RecursionError):
        import yaml

        depth = work = 0
        try:
            for event in yaml.parse(text, Loader=yaml.SafeLoader):
                if isinstance(event, yaml.ScalarEvent):
                    yield event.value
                elif isinstance(event, yaml.CollectionStartEvent):
                    depth += 1
                    work += max(0, depth - 50)
                    if depth > _DEEPEST or work > _MAX_DEPTH_WORK:
                        raise RecursionError
                elif isinstance(event, yaml.CollectionEndEvent):
                    depth -= 1
        except RecursionError:
            raise
        except Exception:  # noqa: BLE001 - not YAML from here on: nothing more decodes from it
            pass
        return
    stack = [(stack.pop(), 0)]
    while stack:
        value, depth = stack.pop()
        if isinstance(value, str):
            yield value
        elif isinstance(value, (list, tuple)):
            depth += isinstance(value, list)  # an object is a list of pairs, and a pair is no level
            if depth > _DEEPEST:
                raise RecursionError
            stack.extend((v, depth) for v in value)


def echoes(text: str, token) -> bool:
    """Whether a result holds the token: in its text as rendered, or in any
    string a selector would decode from it. Rendering as JSON escapes a `"`
    or a `\\` in the token (and a YAML file can spell it with escapes), and
    a json_path selector decodes it back, so the decoded strings are checked
    too. Text nested too deeply to check counts as holding it."""
    if not isinstance(token, str) or not token or not isinstance(text, str):
        return False
    return token_problem(text, [token]) is not None


def token_problem(text: str, tokens) -> str | None:
    """Why a result may not be used because of the tokens it was sent with
    (ECHOED or DEEP), or None."""
    tokens = [t for t in tokens if isinstance(t, str) and t]
    if not tokens:
        return None
    try:
        if any(t in text for t in tokens) or any(t in value for value in _decoded_strings(text) for t in tokens):
            return ECHOED
    except RecursionError:
        return DEEP
    return None


def _lone_surrogate(value) -> bool:
    """Whether a parsed value holds a string (or key) with an unpaired
    UTF-16 surrogate, which a JSON escape such as `\\ud800` produces and
    no UTF-8 text can hold: such a result would fail to encode later."""
    stack = [value]
    while stack:
        v = stack.pop()
        if isinstance(v, str):
            if any("\ud800" <= c <= "\udfff" for c in v):
                return True
        elif isinstance(v, list):
            stack.extend(v)
        elif isinstance(v, dict):
            stack.extend(v.keys())
            stack.extend(v.values())
    return False


def _json(resp: Response):
    try:
        data = json.loads(resp.body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, MALFORMED
    if _lone_surrogate(data):
        return None, MALFORMED
    return data, None


def _str_or_none(v) -> bool:
    return v is None or isinstance(v, str)


def render(result) -> str:
    return json.dumps(result, indent=2, ensure_ascii=False) + "\n"


def normalize_issue(data, comments) -> dict | None:
    """The reader's issue result from API objects, or None when the API
    object is not the shape expected."""
    if not isinstance(data, dict) or not isinstance(comments, list):
        return None
    number, title, state = data.get("number"), data.get("title"), data.get("state")
    if not isinstance(number, int) or not isinstance(title, str) or not isinstance(state, str):
        return None
    if not isinstance(data.get("labels", []), list) or not isinstance(data.get("assignees", []), list):
        return None
    labels = []
    for item in data.get("labels") or []:
        name = item.get("name") if isinstance(item, dict) else item
        if not isinstance(name, str):
            return None
        labels.append(name)
    assignees = []
    for item in data.get("assignees") or []:
        login = item.get("login") if isinstance(item, dict) else None
        if not isinstance(login, str):
            return None
        assignees.append(login)
    if not _str_or_none(data.get("closed_at")) or not _str_or_none(data.get("body")):
        return None
    thread = []
    for c in comments:
        if not isinstance(c, dict):
            return None
        author = (c.get("user") or {}).get("login") if isinstance(c.get("user"), dict) else None
        if not _str_or_none(author) or not isinstance(c.get("created_at"), str) or not _str_or_none(c.get("body")):
            return None
        thread.append({"author": author, "created_at": c["created_at"], "body": c.get("body") or ""})
    return {"number": number, "title": title, "state": state, "labels": labels, "assignees": assignees,
            "closed_at": data.get("closed_at"), "body": data.get("body") or "", "comments": thread}


def normalize_pull(data) -> dict | None:
    if not isinstance(data, dict):
        return None
    number, title, state, merged = data.get("number"), data.get("title"), data.get("state"), data.get("merged")
    base, head = data.get("base"), data.get("head")
    if not isinstance(number, int) or not isinstance(title, str) or not isinstance(state, str) \
            or not isinstance(merged, bool) or not _str_or_none(data.get("merged_at")):
        return None
    if not isinstance(base, dict) or not isinstance(head, dict) or not isinstance(base.get("ref"), str) \
            or not isinstance(head.get("ref"), str):
        return None
    return {"number": number, "title": title, "state": state, "merged": merged,
            "merged_at": data.get("merged_at"), "base": base["ref"], "head": head["ref"]}


def _q(text: str) -> str:
    return urllib.parse.quote(text, safe="")


class GitHubReader:
    """read(locator) -> Read, through a transport (live or recorded)."""

    def __init__(self, transport):
        self.transport = transport

    def __repr__(self) -> str:
        return "GitHubReader(%r)" % (self.transport,)

    def read(self, locator, authorized: bool = True) -> Read:
        """authorized: whether the transport may send credentials; only for
        a locator an approved registry entry names."""
        tokens_sent = []   # this read's own: never shared with another read
        per_call = getattr(self.transport, "accepts_sent_tokens", False) is True
        sent = []

        def get(path, accept):
            if per_call:
                resp = self.transport.get(path, accept, authorized, sent_tokens=tokens_sent)
            else:
                resp = self.transport.get(path, accept, authorized)
            sent.append(getattr(resp, "credentialed", False) is True)
            return resp

        result = self._read(locator, get)
        # A result that holds the token (a hostile server echoing it into a
        # title, a comment or a file) is never returned.
        # Every token a request of this read went out with, and the one the
        # transport would send now: the environment can change mid-read.
        tokens = set(tokens_sent)
        token_of = getattr(self.transport, "active_token", None)
        tokens.add(token_of() if callable(token_of) else None)
        problem = token_problem(result.text, tokens) if result.text is not None else None
        if problem:
            result = Read(None, FAIL + problem)
        # Whether a token went with any request this read made, from the
        # transport: never merely whether one was allowed.
        return Read(result.text, result.reason, result.fetched_at, any(sent))

    def _read(self, locator, get) -> Read:
        loc = parse(locator)
        if loc is None:
            return Read(None, BAD_LOCATOR)
        base = "/repos/%s/%s" % (_q(loc.owner), _q(loc.repo))
        if loc.kind == "blob":
            path = "/".join(_q(seg) for seg in loc.path.split("/"))
            # The JSON metadata names the entry's type and path at the ref, so
            # a symlink (which the API answers under its target's path), a
            # submodule or a directory is refused, never read. The bytes come
            # by the blob sha that response names: the same revision, and
            # any size up to the cap (inline content stops at 1 MB).
            resp = get("%s/contents/%s?ref=%s" % (base, path, _q(loc.ref)), OBJECT_TYPE)
            problem = _failure(resp)
            if problem:
                return Read(None, problem)
            data, problem = _json(resp)
            if problem:
                return Read(None, problem)
            if not isinstance(data, dict) or data.get("type") != "file" or data.get("path") != loc.path:
                return Read(None, NOT_A_FILE)
            size, sha = data.get("size"), data.get("sha")
            if not isinstance(size, int) or isinstance(size, bool) or not isinstance(sha, str)                     or not _HEX_SHA.fullmatch(sha):
                return Read(None, MALFORMED)
            if size > MAX_BYTES:
                return Read(None, TOO_LARGE)
            resp = get("%s/git/blobs/%s" % (base, sha), RAW_BLOB_TYPE)
            problem = _failure(resp)
            if problem:
                return Read(None, problem)
            raw = resp.body
            if len(raw) != size:
                return Read(None, MALFORMED)
            read = decode(raw)
            if not read.ok:
                return Read(None, NOT_TEXT if "UTF-8" in (read.reason or "") else TOO_LARGE)
            return Read(read.text, None, fetched_at=_now())
        if loc.kind == "pull":
            resp = get("%s/pulls/%d" % (base, loc.number), JSON_TYPE)
            problem = _failure(resp)
            if problem:
                return Read(None, problem)
            data, problem = _json(resp)
            result = normalize_pull(data) if problem is None else None
            if result is None:
                return Read(None, MALFORMED)
            return Read(render(result), None, fetched_at=_now())
        resp = get("%s/issues/%d" % (base, loc.number), JSON_TYPE)
        problem = _failure(resp)
        if problem:
            return Read(None, problem)
        data, problem = _json(resp)
        if problem or not isinstance(data, dict):
            return Read(None, MALFORMED)
        if "pull_request" in data:
            return Read(None, IS_PULL)
        count = data.get("comments", 0)
        if not isinstance(count, int) or isinstance(count, bool) or count < 0:
            return Read(None, MALFORMED)
        if count > PER_PAGE * MAX_PAGES:
            return Read(None, TOO_MANY_COMMENTS)
        comments = []
        for page in range(1, -(-count // PER_PAGE) + 1):
            cresp = get("%s/issues/%d/comments?per_page=%d&page=%d"
                                       % (base, loc.number, PER_PAGE, page), JSON_TYPE)
            problem = _failure(cresp)
            if problem:
                return Read(None, problem)
            items, problem = _json(cresp)
            if problem or not isinstance(items, list):
                return Read(None, MALFORMED)
            comments.extend(items)
        if len(comments) != count:
            # Comments added or removed between the two requests: the
            # thread read is not the one the issue describes.
            return Read(None, MALFORMED)
        result = normalize_issue(data, comments)
        if result is None:
            return Read(None, MALFORMED)
        return Read(render(result), None, fetched_at=_now())


class RecordedResults:
    """Recorded reader results, laid out like the locators under a
    directory: `github/OWNER/REPO/issues/N.json`, `github/OWNER/REPO/pull/N.json`
    and `github/OWNER/REPO/blob/REF/PATH`. A missing file is a 404. The
    file's text is the result, read as strict UTF-8 under the size cap,
    and never through a link."""

    def __init__(self, directory):
        self.root = Path(directory).resolve()

    def __repr__(self) -> str:
        return "RecordedResults()"

    def path_for(self, locator):
        loc = parse(locator)
        if loc is None:
            return None
        parts = ["github", loc.owner, loc.repo]
        if loc.kind == "blob":
            parts += ["blob", loc.ref] + loc.path.split("/")
        else:
            parts += [loc.kind, "%d.json" % loc.number]
        return self.root.joinpath(*parts)

    def read(self, locator, authorized: bool = True) -> Read:
        path = self.path_for(locator)
        if path is None:
            return Read(None, BAD_LOCATOR)
        # No link anywhere on the way: a symbolic link, or on Windows any
        # reparse point (a directory junction too), could send a valid
        # locator to a file outside the recorded tree.
        probe = self.root
        for part in path.relative_to(self.root).parts:
            probe = probe / part
            try:
                st = os.lstat(probe)
            except OSError:
                return Read(None, NOT_FOUND)
            if _is_link(st):
                return Read(None, NOT_FOUND)
        try:
            if not path.is_file():
                return Read(None, NOT_FOUND)
            if path.stat().st_size > MAX_BYTES:
                return Read(None, TOO_LARGE)
            read = decode(path.read_bytes())
        except OSError:
            return Read(None, NO_NETWORK)
        if not read.ok:
            return Read(None, NOT_TEXT)
        return Read(read.text, None, fetched_at=_now())
