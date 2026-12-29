"""The GitLab reader (docs/MODULES.md section 6).

Reads two locator forms on gitlab.com through the REST API (v4), with GET
requests only. The project is named by its full path, URL-encoded as the
API's project id (`group%2Fsub%2Fproject`):

- `gitlab:NAMESPACE/PROJECT/-/issues/N`: `GET /projects/ID/issues/N` and its
  comments (`/issues/N/notes?activity_filter=only_comments&sort=asc&order_by=created_at`,
  100 a page, following GitLab's `x-next-page` header, at most 1,000 comments).
  A page that has another after it must be full: a short one had notes
  hidden from the reader filtered out of it, and the order at its boundary
  cannot be checked, so the read fails. An issue with more than 100
  comments and any hidden notes before its last page is therefore
  unreadable. The result:

      {"number": 27, "title": "...", "state": "opened", "labels": ["..."],
       "assignees": ["..."], "closed_at": null, "body": "...",
       "comments": [{"author": "...", "created_at": "...", "body": "..."}]}

  An issue GitLab moved to another project stays behind as a closed stub
  naming where it went (`moved_to_id`); that is a failed read, never its
  closed state. The comments are followed by a second read of the issue,
  which must be unchanged.
  `state` is GitLab's own word (`opened` or `closed`); `labels` are names;
  `assignees` are usernames; `body` is the issue's description. System
  notes (activity such as a label change) are never comments, and neither
  are internal notes (`internal`, or `confidential` on older GitLab): a
  member's token would otherwise copy member-only text into recall output
  and the store. Every comment must carry one of those flags, as a
  boolean. For the same reason a confidential issue (`confidential`, which
  must be given as a boolean) is a failed read, never served.
- `gitlab:NAMESPACE/PROJECT/-/merge_requests/N`: `GET /projects/ID/merge_requests/N`.
  The result:

      {"number": 9, "title": "...", "state": "opened", "merged": false,
       "merged_at": null, "draft": false, "target_branch": "main",
       "source_branch": "fix/..."}

  `state` is `opened`, `closed`, `merged` or `locked`; `merged` is derived
  (the state is `merged`), since the API has no such flag.

N is the number GitLab shows in the project (the `iid`). Every object read
must name itself: its `iid` must equal N, and its `web_url` must be the
gitlab.com page of that issue or merge request in that project (letter case
aside, as GitLab's paths are). gitlab.com now answers an issue's `web_url`
as its work item page (`/-/work_items/N`); that, `/-/issues/N` and an
incident's `/-/issues/incident/N` are all the issue's page. A project that was moved or renamed answers
under its new path, and that is a failed read, as a GitHub redirect is: the
locator no longer names the place the registry approved.

Results are rendered as JSON with two-space indentation, keys in the order
above, and non-ASCII kept as is, so a `whole` or `regex` selector reads the
same text every time.

Failure is unreadable (MODULES section 6): no network, a refused or missing
token, a rate limit, a 404, a redirect, an oversized, too deeply nested or
malformed response, an object that does not name the locator, a moved
issue, a thread that changed while it was read, and a result that holds the
token the request was sent with (a hostile echo, never returned). Each failure
has a fixed reason from a small vocabulary. No reason, result or exception
ever carries the token, a response body or a header value.

gitlab.com answers an anonymous request for an issue's notes with 401, so
an issue (whose result includes its comments) reads only with a token; a
merge request reads anonymously. An anonymous issue read fails with its own
fixed reason, never as a result without its comments.

Credentials: a token is optional for a merge request on a public project. It is read
from the environment at each request (`TENDMEM_GITLAB_TOKEN`, then
`GITLAB_TOKEN`), sent only to gitlab.com in the `PRIVATE-TOKEN` header,
never written anywhere, and never sent on a redirect, because no redirect is
followed. Reading needs only the `read_api` scope. The GitHub variables are
never read here, and these never by the GitHub reader. The host is fixed:
no variable, flag or config key points this reader at another instance.
"""
from __future__ import annotations

import http.client
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from ..reader import MAX_BYTES, Read, _is_link, decode
from . import parse_gitlab
from .github import DEEP, ECHOED, _NoRedirect, _tls_context, token_problem

API_HOST = "gitlab.com"
API = "https://" + API_HOST
API_PREFIX = "/api/v4/projects/"
TOKEN_VARS = ("TENDMEM_GITLAB_TOKEN", "GITLAB_TOKEN")
TOKEN_HEADER = "PRIVATE-TOKEN"
JSON_TYPE = "application/json"
PER_PAGE = 100
MAX_PAGES = 10
# The deepest nesting a response may have. GitLab's objects are a few
# levels deep; anything deeper is not the shape the reader expects, and
# never reaches a recursive parser's limit.
MAX_DEPTH = 32
FAIL = "GitLab read failed: "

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
TOO_DEEP = FAIL + "the response is nested more than %d levels deep" % MAX_DEPTH
NOT_THIS_OBJECT = FAIL + "the response does not name this project's issue or merge request (moved or renamed?)"
COMMENTS_NEED_TOKEN = (FAIL + "gitlab.com reads an issue's comments only with a token (set "
                       "TENDMEM_GITLAB_TOKEN and name the issue in an approved registry entry)")
TOO_MANY_COMMENTS = FAIL + "the issue's comments fill more than %d pages of %d" % (MAX_PAGES, PER_PAGE)
CONFIDENTIAL = FAIL + "the issue is confidential (member-only), so it is never read"
HIDDEN_AT_BOUNDARY = (FAIL + "the issue has hidden notes at a page boundary, so its comments cannot be "
                      "read in full")
NO_NEXT_PAGE = (FAIL + "a page of comments did not say whether another follows (x-next-page), so the "
                "thread cannot be known to be whole")
MOVED = FAIL + "the issue was moved to another project; read it where it now is"
THREAD_CHANGED = FAIL + "the issue or its comments changed while the comments were read"
UNSTABLE_ORDER = (FAIL + "comments created at the same time fall across a page boundary, and GitLab "
                  "orders them by time alone, so paging could repeat one and skip another")
TOKEN_ECHOED, TOKEN_TOO_DEEP = FAIL + ECHOED, FAIL + DEEP
BAD_LOCATOR = FAIL + "not a GitLab locator this reader accepts"
NOT_TEXT = FAIL + "the recorded result is not UTF-8 text"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class Response:
    status: int                 # 0 when no response arrived
    body: bytes | None = None
    rate_limited: bool = False  # a 403 that says the rate limit is spent, or a 429
    credentialed: bool = False  # the request carried a token
    next_page: str | None = None  # the x-next-page header; None when absent

    def __repr__(self) -> str:  # never print a body
        return "Response(status=%d)" % self.status


class LiveTransport:
    """GET requests to gitlab.com's API, with a token from the environment."""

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

    def get(self, path: str, accept: str = JSON_TYPE, authorized: bool = True,
            sent_tokens: list | None = None) -> Response:
        # Only a project path below the API, never a URL: the host is fixed.
        if not path.startswith(API_PREFIX) or "//" in path or "\\" in path or any(
                ord(c) <= 32 or ord(c) == 127 for c in path):
            return Response(0)
        # No dot segment, spelled out or percent-encoded: a server that
        # normalizes it would answer for another path.
        if any(urllib.parse.unquote(seg) in (".", "..") for seg in path.split("?", 1)[0].split("/")):
            return Response(0)
        req = urllib.request.Request(API + path, method="GET", headers={
            "Accept": accept, "User-Agent": "tendmemory-remote-reader"})
        token = self._token() if authorized else None
        sent = bool(token)
        if token:
            if sent_tokens is not None:
                sent_tokens.append(token)
            # Unredirected: urllib never copies it to another request.
            req.add_unredirected_header(TOKEN_HEADER, token)
        # No proxy and no redirect, certificate and host checks on and no TLS
        # key log: the same connection rules as the GitHub reader.
        try:
            opener = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}),
                                                 urllib.request.HTTPSHandler(context=_tls_context()))
            with opener.open(req, timeout=self.timeout) as resp:
                final = urllib.parse.urlsplit(resp.geturl())
                if final.scheme != "https" or final.hostname != API_HOST:
                    return Response(301, credentialed=sent)
                body = resp.read(MAX_BYTES + 1)
                headers = getattr(resp, "headers", None)
                nxt = headers.get("x-next-page") if headers is not None else None
                return Response(resp.status, body, credentialed=sent,
                                next_page=nxt if isinstance(nxt, str) else None)
        except urllib.error.HTTPError as exc:
            spent = False
            if exc.headers is not None:
                spent = exc.headers.get("ratelimit-remaining") == "0"
            code = exc.code
            exc.close()
            return Response(code, None, rate_limited=spent or code == 429, credentialed=sent)
        except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError):
            return Response(0, credentialed=sent)


class OfflineTransport:
    """Every request fails as no network (TENDMEM_REMOTE_OFFLINE)."""

    def get(self, path: str, accept: str = JSON_TYPE, authorized: bool = True) -> Response:
        return Response(0)


class RecordedTransport:
    """API responses recorded as files, for tests: {path: (status, file or
    bytes)}. A path with no recording is a 404. Records every request in
    `requests`, so a test can see what was fetched. A notes page answers
    with the x-next-page header gitlab.com would send: the next page's
    number when that page is recorded, otherwise empty."""

    def __init__(self, responses: dict):
        self.responses = dict(responses)
        self.requests = []

    def get(self, path: str, accept: str = JSON_TYPE, authorized: bool = True) -> Response:
        self.requests.append(("GET", path, accept))
        found = self.responses.get(path)
        if found is None:
            return Response(404)
        status, body = found
        if isinstance(body, (str, Path)):
            body = Path(body).read_bytes()
        nxt = None
        if "/notes?" in path and "&page=" in path:
            head, _, number = path.rpartition("&page=")
            if number.isdigit():
                following = "%s&page=%d" % (head, int(number) + 1)
                nxt = str(int(number) + 1) if following in self.responses else ""
        return Response(status, body, rate_limited=status == 429, next_page=nxt)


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


def _too_deep(body: bytes) -> bool:
    """Whether the JSON text nests arrays or objects deeper than MAX_DEPTH,
    counted without parsing (brackets inside strings are skipped), so a
    hostile body never reaches the parser's recursion limit."""
    if body.count(b"[") + body.count(b"{") <= MAX_DEPTH:
        return False
    depth, in_string, escaped = 0, False, False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:      # backslash
                escaped = True
            elif byte == 0x22:      # quote
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x5B, 0x7B):  # [ {
            depth += 1
            if depth > MAX_DEPTH:
                return True
        elif byte in (0x5D, 0x7D):  # ] }
            depth -= 1
    return False


def _strict_constant(name):
    raise ValueError("not JSON")


def _has_surrogate(text: str) -> bool:
    """Whether the text holds a lone UTF-16 surrogate, which JSON's `\\ud800`
    escape can produce and no UTF-8 text can hold."""
    return any("\ud800" <= c <= "\udfff" for c in text)


def _clean_string(text: str) -> str:
    if _has_surrogate(text):
        raise ValueError("unpaired surrogate")
    return text


def _unique_keys(pairs):
    # A key given twice would let two readers of one body see two values.
    out = {}
    for key, value in pairs:
        _clean_string(key)
        if key in out:
            raise ValueError("duplicate key")
        out[key] = value
    return out


def _surrogates_in(value) -> bool:
    """Whether any string in a parsed (and depth-checked) value holds a lone
    surrogate. Keys are checked as they are parsed."""
    if isinstance(value, str):
        return _has_surrogate(value)
    if isinstance(value, list):
        return any(_surrogates_in(v) for v in value)
    if isinstance(value, dict):
        return any(_surrogates_in(v) for v in value.values())
    return False


def _json(resp: Response):
    if _too_deep(resp.body):
        return None, TOO_DEEP
    try:
        # Strict JSON: NaN and Infinity are not JSON, and a key given twice
        # is ambiguous; both are refused.
        data = json.loads(resp.body.decode("utf-8"), parse_constant=_strict_constant,
                          object_pairs_hook=_unique_keys)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None, MALFORMED
    # A lone surrogate (`"\\ud800"`) parses, but is not text: refused here,
    # so no result ever fails to encode later.
    if _surrogates_in(data):
        return None, MALFORMED
    return data, None


def _int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _str_or_none(v) -> bool:
    return v is None or isinstance(v, str)


def render(result) -> str:
    return json.dumps(result, indent=2, ensure_ascii=False) + "\n"


def web_url(project: str, kind: str, number: int) -> str:
    return "%s/%s/-/%s/%d" % (API, project, kind, number)


# The page kinds whose URL names each locator kind: gitlab.com gives an
# issue's web_url as its work item page, and an incident's as its incident
# page.
PAGE_KINDS = {"issues": ("issues", "work_items", "issues/incident"), "merge_requests": ("merge_requests",)}


def _names_this(data: dict, project: str, kind: str, number: int) -> bool:
    """The object's iid is the number, and its web_url is that issue's or
    merge request's page on gitlab.com: same scheme and host exactly, same
    path but for letter case, no query, fragment, port or user name."""
    if not _int(data.get("iid")) or data["iid"] != number:
        return False
    url = data.get("web_url")
    if not isinstance(url, str) or len(url) > 2048:
        return False
    try:
        got = urllib.parse.urlsplit(url)
        port = got.port
    except ValueError:
        return False
    paths = {urllib.parse.urlsplit(web_url(project, page, number)).path.lower() for page in PAGE_KINDS[kind]}
    return (got.scheme == "https" and got.netloc == API_HOST and port is None and not got.query
            and not got.fragment and got.path.lower() in paths)


_MISSING = object()


def _has(data: dict, *keys) -> bool:
    return all(k in data for k in keys)


def normalize_issue(data, notes, project: str, number: int):
    """(result, reason): the reader's issue result from API objects, or
    None with the reason the objects are refused. Every field that defines
    the result must be present: a missing one is never read as a default,
    since a registry can make it a system-of-record value. Only the fields
    GitLab documents as nullable (`closed_at`, `description`) may be null."""
    if not isinstance(data, dict) or not isinstance(notes, list):
        return None, MALFORMED
    required = ("id", "iid", "project_id", "title", "state", "labels", "assignees", "closed_at", "description",
                "user_notes_count", "web_url")
    if not _has(data, *required):
        return None, MALFORMED
    title, state = data["title"], data["state"]
    if not _int(data["iid"]) or not _int(data["id"]) or not _int(data["project_id"]) \
            or not isinstance(title, str) or not isinstance(state, str) \
            or not isinstance(data["web_url"], str):
        return None, MALFORMED
    if not _names_this(data, project, "issues", number):
        return None, NOT_THIS_OBJECT
    raw_labels, raw_assignees = data["labels"], data["assignees"]
    if not isinstance(raw_labels, list) or not isinstance(raw_assignees, list):
        return None, MALFORMED
    # Labels are names (the API's default form); assignees are user objects.
    if not all(isinstance(name, str) for name in raw_labels):
        return None, MALFORMED
    labels = list(raw_labels)
    assignees = []
    for item in raw_assignees:
        username = item.get("username", _MISSING) if isinstance(item, dict) else _MISSING
        if not isinstance(username, str):
            return None, MALFORMED
        assignees.append(username)
    if not _str_or_none(data["closed_at"]) or not _str_or_none(data["description"]):
        return None, MALFORMED
    count = data["user_notes_count"]
    if not _int(count) or count < 0:
        return None, MALFORMED
    thread = []
    for n in notes:
        if not isinstance(n, dict) or not _has(n, "id", "system", "noteable_type", "noteable_iid", "noteable_id",
                                                "project_id", "author", "created_at", "body"):
            return None, MALFORMED
        if not isinstance(n["system"], bool) or not isinstance(n["noteable_type"], str) \
                or not _int(n["noteable_iid"]) or not _int(n["noteable_id"]) or not _int(n["project_id"]):
            return None, MALFORMED
        # Every note, system notes included, must be on this issue: its
        # type, number, global id and project are the issue's.
        if n["noteable_type"] != "Issue" or n["noteable_iid"] != number or n["noteable_id"] != data["id"] \
                or n["project_id"] != data["project_id"]:
            return None, NOT_THIS_OBJECT
        if n["system"]:
            continue   # activity, not a comment
        # An internal note is for project members only: never a comment of
        # the result, which reaches recall output and the store. A comment
        # must say whether it is one (gitlab.com sends `internal`; older
        # versions `confidential`), as a boolean: a missing flag is never
        # read as public.
        hidden = [n[k] for k in ("internal", "confidential") if k in n]
        if not hidden or any(not isinstance(v, bool) for v in hidden):
            return None, MALFORMED
        if any(hidden):
            continue
        author = n["author"]
        name = author.get("username", _MISSING) if isinstance(author, dict) else _MISSING
        if not isinstance(name, str) or not isinstance(n["created_at"], str) or not isinstance(n["body"], str):
            return None, MALFORMED
        thread.append({"author": name, "created_at": n["created_at"], "body": n["body"]})
    if len(thread) > count:
        # More comments than the issue counts: comments were added between
        # the requests, so the thread read is not the one the issue
        # describes. (Fewer is accepted: internal notes a reader without
        # access cannot see may still be counted.)
        return None, THREAD_CHANGED
    return {"number": data["iid"], "title": title, "state": state, "labels": labels, "assignees": assignees,
            "closed_at": data["closed_at"], "body": data["description"] or "", "comments": thread}, None


def normalize_merge_request(data, project: str, number: int):
    """As normalize_issue: every result-defining field must be present, and
    only `merged_at` (documented nullable) may be null."""
    if not isinstance(data, dict):
        return None, MALFORMED
    if not _has(data, "iid", "title", "state", "merged_at", "draft", "target_branch", "source_branch", "web_url"):
        return None, MALFORMED
    title, state = data["title"], data["state"]
    target, source, draft = data["target_branch"], data["source_branch"], data["draft"]
    if not _int(data["iid"]) or not isinstance(title, str) or not isinstance(state, str) \
            or not _str_or_none(data["merged_at"]) or not isinstance(target, str) \
            or not isinstance(source, str) or not isinstance(draft, bool) \
            or not isinstance(data["web_url"], str):
        return None, MALFORMED
    if not _names_this(data, project, "merge_requests", number):
        return None, NOT_THIS_OBJECT
    return {"number": data["iid"], "title": title, "state": state, "merged": state == "merged",
            "merged_at": data["merged_at"], "draft": draft, "target_branch": target,
            "source_branch": source}, None


def _rendered(result) -> Read:
    """The result as text, under the size cap: indenting and escaping can
    make a response that was under the cap render over it."""
    text = render(result)
    if len(text.encode("utf-8")) > MAX_BYTES:
        return Read(None, TOO_LARGE)
    return Read(text, None, fetched_at=_now())


class GitLabReader:
    """read(locator) -> Read, through a transport (live or recorded)."""

    def __init__(self, transport):
        self.transport = transport

    def __repr__(self) -> str:
        return "GitLabReader(%r)" % (self.transport,)

    def read(self, locator, authorized: bool = True) -> Read:
        """authorized: whether the transport may send credentials; only for
        a locator an approved registry entry names."""
        tokens_sent = []   # this read's own: never shared with another read
        per_call = getattr(self.transport, "accepts_sent_tokens", False) is True
        sent = []

        def get(path):
            if per_call:
                resp = self.transport.get(path, JSON_TYPE, authorized, sent_tokens=tokens_sent)
            else:
                resp = self.transport.get(path, JSON_TYPE, authorized)
            sent.append(getattr(resp, "credentialed", False) is True)
            return resp

        result = self._read(locator, get)
        # A result that holds the token (a hostile server echoing it into a
        # title, a label or a comment) is never returned: the token would
        # reach output, records and receipts.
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
        loc = parse_gitlab(locator)
        if loc is None:
            return Read(None, BAD_LOCATOR)
        base = API_PREFIX + urllib.parse.quote(loc.project, safe="")
        resp = get("%s/%s/%d" % (base, loc.kind, loc.number))
        problem = _failure(resp)
        if problem:
            return Read(None, problem)
        data, problem = _json(resp)
        if problem:
            return Read(None, problem)
        if loc.kind == "merge_requests":
            result, problem = normalize_merge_request(data, loc.project, loc.number)
            if problem:
                return Read(None, problem)
            return _rendered(result)
        if not isinstance(data, dict):
            return Read(None, MALFORMED)
        # Name the object before reading its thread: a moved project's
        # comments are never fetched.
        if not _int(data.get("iid")) or not isinstance(data.get("web_url"), str):
            return Read(None, MALFORMED)
        if not _names_this(data, loc.project, "issues", loc.number):
            return Read(None, NOT_THIS_OBJECT)
        # A moved issue stays behind as a closed stub under its old URL,
        # naming where it went: its state is not the issue's. The field
        # must be given, and null.
        if "moved_to_id" not in data or not (data["moved_to_id"] is None or _int(data["moved_to_id"])):
            return Read(None, MALFORMED)
        if data["moved_to_id"] is not None:
            return Read(None, MOVED)
        # A confidential issue is for project members only, as an internal
        # note is: never read, so a member's token never copies it into
        # recall output or the store. The flag must be given, as a boolean.
        if not isinstance(data.get("confidential", _MISSING), bool):
            return Read(None, MALFORMED)
        if data["confidential"]:
            return Read(None, CONFIDENTIAL)
        notes, total = [], len(resp.body)
        # Pages follow GitLab's own x-next-page header, never the page's
        # length: GitLab pages the notes first and drops those the reader
        # may not see second, so a short page, or even an empty one, can
        # come before pages that still hold comments. Every notes answer
        # must carry the header (digits, or empty on the last page); one
        # without it fails the read. Up to MAX_PAGES pages; a next page
        # after those is too many comments.
        # GitLab orders notes by creation time only (it documents no
        # tiebreak), and pages by offset. So every note needs an integer
        # id, no id may come twice, and notes created at the same time may
        # not straddle a page boundary: an order among them that differs
        # between two requests could repeat one and skip another while the
        # count still matched.
        seen, last_created = set(), None
        for page in range(1, MAX_PAGES + 1):
            nresp = get("%s/issues/%d/notes?activity_filter=only_comments&sort=asc&order_by=created_at"
                        "&per_page=%d&page=%d" % (base, loc.number, PER_PAGE, page))
            if nresp.status == 401 and not getattr(nresp, "credentialed", False):
                return Read(None, COMMENTS_NEED_TOKEN)
            problem = _failure(nresp)
            if problem:
                return Read(None, problem)
            total += len(nresp.body)
            if total > MAX_BYTES:
                return Read(None, TOO_LARGE)
            items, problem = _json(nresp)
            if problem:
                return Read(None, problem)
            if not isinstance(items, list) or len(items) > PER_PAGE:
                return Read(None, MALFORMED)
            following = getattr(nresp, "next_page", None)
            if not isinstance(following, str) or not (following == "" or following == str(page + 1)):
                return Read(None, NO_NEXT_PAGE)
            # A page with another after it that holds fewer than PER_PAGE
            # had notes filtered out of it (hidden from this reader), so the
            # order at its boundary cannot be checked: a hidden note tied
            # with a visible one could swap across it between requests and
            # drop a comment silently. That fails the read. A short final
            # page is only the end of the thread.
            if following and len(items) < PER_PAGE:
                return Read(None, HIDDEN_AT_BOUNDARY)
            for n in items:
                if not isinstance(n, dict) or not _int(n.get("id")) \
                        or not isinstance(n.get("created_at"), str):
                    return Read(None, MALFORMED)
                if n["id"] in seen:
                    return Read(None, THREAD_CHANGED)
                seen.add(n["id"])
            if items and last_created is not None and items[0]["created_at"] == last_created:
                return Read(None, UNSTABLE_ORDER)
            notes.extend(items)
            if items:
                last_created = items[-1]["created_at"]
            if following == "":
                break
        else:
            # MAX_PAGES pages read and GitLab names one more.
            return Read(None, TOO_MANY_COMMENTS)
        # The issue and its comments are separate requests, and paging
        # is by offset: a comment deleted (or added) after the issue was
        # read, or between two pages, could leave a thread that looks
        # complete but is not the one the issue describes. Read the
        # issue again after the comments, one page or many, and require
        # it unchanged (its comment count and update time with it); a
        # change fails the read.
        again = get("%s/issues/%d" % (base, loc.number))
        problem = _failure(again)
        if problem:
            return Read(None, problem)
        data_again, problem = _json(again)
        if problem:
            return Read(None, problem)
        if data_again != data:
            return Read(None, THREAD_CHANGED)
        result, problem = normalize_issue(data, notes, loc.project, loc.number)
        if problem:
            return Read(None, problem)
        return _rendered(result)


class RecordedResults:
    """Recorded reader results, laid out like the locators under a
    directory: `gitlab/NAMESPACE/PROJECT/-/issues/N.json` and
    `gitlab/NAMESPACE/PROJECT/-/merge_requests/N.json`. A missing file is a
    404. The file's text is the result, read as strict UTF-8 under the size
    cap, and never through a link."""

    def __init__(self, directory):
        self.root = Path(directory).resolve()

    def __repr__(self) -> str:
        return "RecordedResults()"

    def path_for(self, locator):
        loc = parse_gitlab(locator)
        if loc is None:
            return None
        return self.root.joinpath("gitlab", *loc.project.split("/"), "-", loc.kind, "%d.json" % loc.number)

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
