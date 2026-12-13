"""Read-only selector suggestions, checked against real source files."""
import json
import shlex

import pytest

from conftest import REGISTER, git, write_files
from tendmemory import selectors
from tendmemory.cli import main
from tendmemory.reader import MAX_BYTES, SourceRoot
from tendmemory.suggest import suggest


def only(result):
    [item] = result["suggestions"]
    return item["select"]


def invoke(store, capsys, *args, status=0):
    assert main(["--store", str(store.root), "suggest", *args]) == status
    return capsys.readouterr().out


def test_make_recipe_can_be_reviewed_and_attached_to_capture(sstore, src, capsys):
    original = ".PHONY: test-fast\ntest-fast: setup\n\tpytest -x\n\techo finished\nslow:\n\tpytest\n"
    write_files(src, {"Makefile": original})
    claim = "Run the fast tests with make test-fast."
    head = git(sstore.root, "rev-parse", "HEAD")
    found = invoke(sstore, capsys, "--claim", claim)
    assert "pytest" not in found and "nothing written" in found
    pair = shlex.split(next(line for line in found.splitlines() if "--source" in line))
    assert pair[:3] == ["--source", "Makefile", "--select"]
    selector = json.loads(pair[3])
    assert selectors.select(original, selector).span == "test-fast: setup\n\tpytest -x\n\techo finished"
    assert git(sstore.root, "rev-parse", "HEAD") == head
    assert not git(sstore.root, "status", "--porcelain")
    assert main(["--store", str(sstore.root), "capture", "--id", "fast-test", "--claim", claim,
                 "--subject", "testing/fast", "--invalidated-if", "event:The command is retired.", *pair]) == 0

    def state():
        capsys.readouterr()
        assert main(["--store", str(sstore.root), "recall", "fast", "--json"]) == 0
        return json.loads(capsys.readouterr().out)["results"][0]["read_state"]

    assert state() == "verified"
    write_files(src, {"Makefile": "# comment\n" + original.replace("slow:", "slow-test:")})
    assert state() == "verified"
    write_files(src, {"Makefile": original.replace("pytest -x", "pytest -q")})
    assert state() == "source changed"


@pytest.mark.parametrize("command", ["npm run test:ci", "pnpm run test:ci", "yarn test:ci", "bun run test:ci"])
def test_package_script_uses_one_json_key(sstore, src, command):
    write_files(src, {"package.json": '{"scripts":{"test:ci":"private command","test":"other"}}'})
    result = suggest(sstore, command)
    assert only(result) == {"kind": "json_path", "path": '$.scripts["test:ci"]'}
    assert "private command" not in json.dumps(result)


def test_nested_script_and_yaml_path(sstore, src):
    write_files(src, {"client/package.json": '{"scripts":{"test":"run tests"}}',
                      "config/dev.yml": "service:\n  port: 7000\n"})
    result = suggest(sstore, "Use npm test as defined in client/package.json.")
    assert only(result)["path"] == "$.scripts.test"
    assert result["suggestions"][0]["ref"] == "client/package.json"
    assert only(suggest(sstore, "Read $.service.port in config/dev.yml."))["path"] == "$.service.port"


def test_template_names_only_and_no_project_environment(sstore, src, monkeypatch):
    write_files(src, {".env.example": "export TEST_MODE=preview\nPORT=1000\n", ".env": "TEST_MODE=private\n"})
    seen = []
    read = SourceRoot.read

    def watch(self, ref, *args):
        seen.append(ref)
        return read(self, ref, *args)

    monkeypatch.setattr(SourceRoot, "read", watch)
    result = suggest(sstore, "Use TEST_MODE and $PORT.")
    assert [item["ref"] for item in result["suggestions"]] == [".env.example"] * 2
    assert "preview" not in json.dumps(result)
    assert not suggest(sstore, source=".env", selector={"kind": "whole"})["suggestions"]
    assert ".env" not in seen


def test_markdown_works_with_case_and_skips_fenced_headings(sstore, src, capsys):
    result = json.loads(invoke(sstore, capsys, "--claim", "Review acme hosting in ops/approvals.md.", "--json"))
    assert only(result) == {"kind": "table_row", "key": "Acme Hosting"}
    assert "Pending" not in json.dumps(result)
    text = "~~~\n## Setup\n~~~\n## Setup\nDo the setup.\n"
    write_files(src, {"docs/how to.md": text})
    assert only(suggest(sstore, "See setup.", source="docs/how to.md")) == {"kind": "heading", "heading": "Setup"}


def test_more_than_one_match_needs_review(sstore, src):
    write_files(src, {
        "README.md": "## Setup\none\n### Setup\ntwo\n",
        "Makefile": "prepare:\n\tone\nprepare:\n\ttwo\n",
        "package.json": '{"scripts":{"test":"first","test":"second"}}',
        "ops/approvals.md": REGISTER.replace("Nimbrel Analytics", "Acme Hosting"),
    })
    for claim, hint in [("See Setup in README.md", "level"), ("make prepare", "Several"),
                        ("npm test", "duplicate key"), ("Acme Hosting in ops/approvals.md", "key_column")]:
        report = suggest(sstore, claim)
        assert not report["suggestions"]
        assert hint in " ".join(report["notes"])
    more_specific = {"kind": "heading", "heading": "### Setup"}
    assert only(suggest(sstore, source="README.md", selector=more_specific)) == more_specific


@pytest.mark.parametrize("selector, hint", [
    ({"kind": "unknown"}, "selector kind"),
    ({"kind": "heading"}, "heading text"),
    ({"kind": "lines", "from": 4, "to": 1}, "range"),
    ({"kind": "regex", "pattern": "no group"}, "capture group"),
    ({"kind": "json_path", "path": "$.*"}, "Wildcards"),
    ({"kind": "table_row", "key": "Acme Hosting", "columns": ["no-such-column"]}, "column"),
    ({"kind": "table_row", "key": "Missing"}, "No matching"),
    ({"kind": "heading", "heading": "Absent"}, "not found"),
    ({"kind": "lines", "from": 1000, "to": 1001}, "endpoints"),
])
def test_explicit_selector_feedback(sstore, capsys, selector, hint):
    output = invoke(sstore, capsys, "--source", "ops/approvals.md", "--select", json.dumps(selector),
                    "--json", status=1)
    assert not json.loads(output)["suggestions"]
    assert hint in output and "Pending" not in output


def test_no_remote_no_links_no_stores(sstore, src, monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail("unsafe source reached the reader")

    monkeypatch.setattr(SourceRoot, "read", refuse)
    other = src / "other"
    (other / "records").mkdir(parents=True)
    (other / "receipts").mkdir()
    (other / "config.yaml").write_text("profile: standard\n", encoding="utf-8")
    for ref in ("github:org/repo/issues/3", "https://example.com", "other/config.yaml",
                ".git/config", "../ops/approvals.md", "/tmp/example", "a\\file"):
        assert not suggest(sstore, source=ref, selector={"kind": "whole"})["suggestions"]


def test_links_refused_before_read(sstore, src):
    try:
        (src / "register.md").symlink_to(src / "ops" / "approvals.md")
    except OSError:
        pytest.skip("creating symlinks is not supported")
    result = suggest(sstore, "Acme Hosting in register.md")
    assert not result["suggestions"] and "link" in result["notes"][0]


def test_refuse_private_spans_without_echoing_them(sstore, src):
    write_files(src, {"notes.txt": "private.person@example.invalid", "sample.txt": "password=placeholder"})
    for source, marker in [("notes.txt", "private.person"), ("sample.txt", "placeholder")]:
        report = suggest(sstore, source=source)
        assert not report["suggestions"] and marker not in json.dumps(report)
    claim = "A private.person@example.invalid email"
    assert "private.person" not in json.dumps(suggest(sstore, claim))


def test_hints_for_missing_root_empty_binary_and_unreadable_files(minimal, sstore, src):
    assert "source_root" in suggest(minimal, "make build")["notes"][0]
    write_files(src, {"empty.txt": "", "binary.txt": b"\x00", "huge.txt": b"x" * (MAX_BYTES + 1),
                      "text.txt": "A small file."})
    assert only(suggest(sstore, "Read text.txt")) == {"kind": "whole"}
    for ref in ("empty.txt", "binary.txt", "huge.txt", "missing.txt"):
        report = suggest(sstore, source=ref)
        assert not report["suggestions"] and report["notes"]


def test_explicit_json_stays_narrow(sstore, src, capsys):
    write_files(src, {"settings.json": '{"services":[{"port":123}]}', "tools/Makefile": "fast:\n\trun\n"})
    report = suggest(sstore, "See $.services[*].port in settings.json.")
    assert not report["suggestions"] and "Wildcards" in report["notes"][0]
    assert only(suggest(sstore, "See $.services[0].port in settings.json."))["path"] == "$.services[0].port"
    assert suggest(sstore, "Use make fast in tools/Makefile")["suggestions"][0]["ref"] == "tools/Makefile"
    output = invoke(sstore, capsys, "--source", "settings.json", "--select",
                    '{"kind":"whole","path":"$.services"}', status=1)
    assert "unsupported fields" in output


def test_duplicate_argument_keys_rejected_before_running(sstore, capsys):
    with pytest.raises(SystemExit) as error:
        main(["--store", str(sstore.root), "suggest", "--source", "ops/approvals.md", "--select",
              '{"kind":"lines","kind":"whole","key":"never-print-me"}'])
    assert error.value.code == 2
    err = capsys.readouterr().err
    assert "unique keys" in err and "never-print-me" not in err


def test_does_not_run_when_store_is_mid_restore(sstore, monkeypatch):
    from tendmemory.store import StoreError

    monkeypatch.setattr(sstore, "_unfinished_restore", lambda: "unfinished restore")
    with pytest.raises(StoreError, match="unfinished restore"):
        suggest(sstore, "make build")


def test_documented_demo(tmp_path, capsys):
    from tendmemory import demo

    example = demo.build(tmp_path / "demo")
    demo.mutate(example)
    output = invoke(example.store, capsys, "--claim", "Check Corvane Hosting in ops/approvals.md.", "--json")
    assert only(json.loads(output)) == {"kind": "table_row", "key": "Corvane Hosting"}
    selector = {"kind": "table_row", "key_column": "Vendor", "key": "Corvane Hosting",
                "columns": ["Status", "Date"]}
    output = invoke(example.store, capsys, "--source", "ops/approvals.md", "--select", json.dumps(selector))
    assert "Approved" not in output
