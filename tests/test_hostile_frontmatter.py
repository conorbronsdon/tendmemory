"""Hostile and malformed frontmatter never reaches the output.

A record file is data: its keys and values can hold private text. Generated
record files, with bad tags, bad scalars, huge keys, and keys and values
carrying a marker, go through get, lint and renew on the command line,
and the marker never appears in stdout or stderr. Every generated file is
invalid, so no command has a reason to show its content."""
import random
import secrets
import string

import pytest

from tendmemory.cli import main
from tendmemory.schema import fingerprint

from conftest import git

# A fresh marker each run; upper case, so no id, subject or enum pattern
# can accept it and let a record through.
MARK = "ZQX" + "".join(secrets.choice(string.ascii_uppercase) for _ in range(9))

VALID = """schema_version: 1
id: {rid}
type: semantic
mode: value
subject: project/tests/{rid}
claim: Run make test-fast for quick tests.
stance: asserted
scope:
  level: private
  name: owner
status: active
valid_from: '2026-01-08'
recorded_at: '2026-01-08T23:00:41Z'
sources:
  - ref: session:a/turn-1
    observed_at: '2026-01-08T23:00:41Z'
    authority: agent_report
authority: agent_report
review:
  volatility: slow
  consequence: low
  next_review: '2026-02-08'
created_by:
  runtime: cli
  principal: owner
"""

# Each piece makes the file invalid on its own, and carries the marker.
LINES = [
    MARK + ": 1",
    MARK + "A" * 5000 + ": x",
    MARK + ": 'api_key=abcdefgh12345678'",
    "password_" + MARK + ": hunter2hunter2",
    "notes: '" + MARK + " api_key=abcdefgh12345678'",
    "retrieval: {" + MARK + ": 1}",
    "? [" + MARK + "]\n: 1",
    MARK + ": [",
    MARK + ": *" + MARK,
    MARK + ": &" + MARK + " x",
    MARK + ": '2026-02-31'",
    "valid_to: '2026-02-30'\n" + MARK + "_at: '2026-04-31T10:00:00Z'",
    "notes: 'ghp_" + "a" * 36 + " " + MARK + "'",
    MARK + ": 'Bearer " + "b" * 30 + "'",
    "retrieval: {hot: !!bool " + MARK + "}",
    "review: {next_review: !!timestamp 2026-99-" + MARK + "}",
]
CLAIMS = [
    "claim: !!int " + MARK,
    "claim: !!float " + MARK,
    "claim: !!bool " + MARK,
    "claim: !!binary " + MARK + "!!",
    "claim: !!timestamp 2026-13-" + MARK,
    "claim: !" + MARK + " x",
    "claim: !!python/object:" + MARK + " {}",
    "claim: '" + MARK + " never closed",
    "claim: *" + MARK,
    "claim: \"" + MARK + " \\q bad escape\"",
    "claim:\n\t- " + MARK,
    "claim: " + MARK + " one: two: three",
    "claim: " + "[" * 300 + MARK,
    "claim: " + MARK + "\nstatus: " + MARK,
    "claim: " + MARK + "\nmode: " + MARK.lower(),
]


def _cases(n=24, seed=20261208):
    rng = random.Random(seed)
    out = []
    for i in range(n):
        rid = "hostile-%03d" % i
        lines = VALID.format(rid=rid).splitlines()
        bad_claim = rng.random() < 0.6
        if bad_claim:
            claim_at = next(j for j, ln in enumerate(lines) if ln.startswith("claim:"))
            lines[claim_at] = rng.choice(CLAIMS)
        for _ in range(rng.randint(0 if bad_claim else 1, 2)):
            lines.insert(rng.randint(1, len(lines)), rng.choice(LINES))
        out.append((rid, "---\n" + "\n".join(lines) + "\n---\nbody\n"))
    # Every piece at least once, alone.
    for j, piece in enumerate(LINES):
        rid = "hostile-line-%02d" % j
        out.append((rid, "---\n" + VALID.format(rid=rid) + piece + "\n---\n"))
    for j, piece in enumerate(CLAIMS):
        rid = "hostile-claim-%02d" % j
        text = VALID.format(rid=rid).replace("claim: Run make test-fast for quick tests.", piece)
        out.append((rid, "---\n" + text + "---\n"))
    return out


CASES = _cases()


@pytest.fixture(scope="module")
def hostile_store(tmp_path_factory):
    # Module scope runs before the autouse isolated_git fixture, so it sets
    # the same isolated git config and identity itself (CI has none).
    with pytest.MonkeyPatch.context() as mp:
        empty = tmp_path_factory.mktemp("hostile-gitcfg") / "gitconfig"
        empty.write_text("", encoding="utf-8")
        mp.setenv("GIT_CONFIG_GLOBAL", str(empty))
        mp.setenv("GIT_CONFIG_NOSYSTEM", "1")
        for k in ("GIT_AUTHOR", "GIT_COMMITTER"):
            mp.setenv(k + "_NAME", "Test Author")
            mp.setenv(k + "_EMAIL", "author@example.invalid")
        mp.delenv("TENDMEM_STORE", raising=False)
        mp.delenv("TENDMEM_RUNTIME", raising=False)
        root = tmp_path_factory.mktemp("hostile") / "store"
        assert main(["init", str(root), "--profile", "standard"]) == 0
        for rid, text in CASES:
            (root / "records" / (rid + ".md")).write_bytes(text.encode("utf-8"))
        git(root, "add", "-A")
        git(root, "commit", "-q", "-m", "hostile")
    return str(root)


def _run(capsys, *argv):
    capsys.readouterr()
    try:
        main(list(argv))
    except SystemExit:
        pass
    out = capsys.readouterr()
    return out.out + out.err


@pytest.mark.parametrize("rid", [c[0] for c in CASES])
def test_get_never_shows_hostile_text(hostile_store, capsys, rid):
    text = _run(capsys, "--store", hostile_store, "get", rid)
    assert MARK not in text and MARK.lower() not in text, text[:500]


# doctor is left out: it opens no record frontmatter unless a held restore
# receipt names one, so it would pass here without reading these files.
@pytest.mark.parametrize("command", ["lint", "renew"])
def test_store_wide_commands_never_show_hostile_text(hostile_store, capsys, command):
    text = _run(capsys, "--store", hostile_store, command)
    assert text, "the command printed nothing, so it checked nothing"
    assert MARK not in text and MARK.lower() not in text, [
        ln for ln in text.splitlines() if MARK in ln or MARK.lower() in ln][:5]


def test_every_generated_file_is_refused(hostile_store, capsys):
    for rid, _ in CASES:
        text = _run(capsys, "--store", hostile_store, "get", rid)
        assert text.startswith("no content for") or "refused" in text, (rid, text[:200])


def test_an_undeclared_key_in_an_error_path_is_labelled():
    """No shipped schema puts an undeclared key in an error path today; a
    schema that maps arbitrary keys would, and the path must still hide it."""
    import jsonschema

    from tendmemory.schema import _messages, key_label

    v = jsonschema.Draft202012Validator({"type": "object", "additionalProperties": {"type": "integer"}})
    msgs = _messages(v.iter_errors({MARK + " private": "x"}))
    assert msgs and not any(MARK in m for m in msgs), msgs
    assert key_label(MARK + " private") in msgs[0]
    assert key_label("claim") == "claim"
    assert key_label(MARK) == fingerprint(MARK) and "(%d chars)" % len(MARK) in key_label(MARK)


def test_an_undeclared_key_shows_as_its_fingerprint(hostile_store, capsys):
    text = _run(capsys, "--store", hostile_store, "lint")
    assert fingerprint(MARK) in text  # the `MARK: 1` record, named by label
    assert "key#" in text and "(%d chars)" % len(MARK) in text
