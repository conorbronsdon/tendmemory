"""Recall starts without the parts it does not use, and answers the same."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import tendmemory
from conftest import basic_input, git
from tendmemory import cli
from tendmemory import store as store_module
from tendmemory.checks import ChecksFile


@pytest.mark.parametrize("argv", [
    ["recall", "deploy"],
    ["recall"],
    ["--store", "x", "--runtime", "r", "recall", "deploy", "window", "--match", "all"],
    ["--store=x", "recall", "--hot", "--budget=5", "--read-budget", "0", "--json"],
    ["recall", "--subject", "service.a", "--fresh", "--resolve", "a", "--", "--json"],
    ["recall", "--batch", "--json"],
])
def test_the_short_parser_reads_recall_as_the_full_one_does(argv, monkeypatch):
    full = cli.build_parser().parse_args(argv)
    monkeypatch.setattr(cli, "build_parser", lambda: pytest.fail("built the full parser"))
    assert vars(cli._parse(argv)) == vars(full)


@pytest.mark.parametrize("argv", [
    [], ["--help"], ["--version"], ["recall", "--help"], ["recall", "--budget", "many"], ["recall", "--budget"],
    ["recall", "--match", "some"], ["recall", "--nope"], ["--nope", "recall"], ["recal", "deploy"],
    ["recall", "--store", "x"], ["status", "--nope"],
])
def test_help_and_errors_come_from_the_full_parser(argv, capsys):
    with pytest.raises(SystemExit) as full:
        cli.build_parser().parse_args(argv)
    expected = capsys.readouterr()
    with pytest.raises(SystemExit) as short:
        cli._parse(argv)
    assert (short.value.code, capsys.readouterr()) == (full.value.code, expected)


@pytest.mark.parametrize("argv", [["recall", "--jso", "deploy"], ["--stor", "x", "recall"], ["status", "--json"]])
def test_other_command_lines_still_parse(argv):
    assert vars(cli._parse(argv)) == vars(cli.build_parser().parse_args(argv))


def test_recall_of_valid_local_records_loads_no_optional_part(standard):
    rid = standard.capture(basic_input()).id
    # At the test clock: at the wall clock the record's review date arrives.
    code = ("import sys\nfrom datetime import datetime\nfrom tendmemory import cli, store\n"
            "store.utcnow = lambda: datetime.fromisoformat(%r)\ncode = cli.main(sys.argv[1:])\n"
            "print(sorted({'jsonschema', 'cryptography', 'http.client', 'difflib'} & set(sys.modules)),"
            " file=sys.stderr)\nsys.exit(code)") % standard.clock().isoformat()
    env = dict(os.environ, PYTHONPATH=str(Path(tendmemory.__file__).parents[1]))
    done = subprocess.run([sys.executable, "-c", code, "--store", str(standard.root), "recall", "test", "--json"],
                          capture_output=True, text=True, encoding="utf-8", env=env)
    assert done.returncode == 0, done.stderr
    assert rid in json.dumps(json.loads(done.stdout))
    assert done.stderr.splitlines()[-1] == "[]"


def test_one_git_call_finds_both_check_files_untracked(standard, monkeypatch):
    calls, original = [], store_module._git
    monkeypatch.setattr(store_module, "_git", lambda *a, **kw: calls.append(a[1:]) or original(*a, **kw))
    checks = ChecksFile(standard.root)
    paths = [checks.path, checks.queue_path]
    assert store_module.derived_write_problems(standard.root, paths) == dict.fromkeys(paths)
    assert len(calls) == 1


@pytest.mark.parametrize("which", [0, 1])
def test_a_tracked_check_file_is_never_written_and_the_other_is(standard, which):
    checks = ChecksFile(standard.root)
    paths = [checks.path, checks.queue_path]
    paths[which].parent.mkdir(parents=True, exist_ok=True)
    paths[which].write_text("{}", encoding="utf-8")
    git(standard.root, "add", "-f", "--", str(paths[which]))
    problems = store_module.derived_write_problems(standard.root, paths)
    assert problems[paths[1 - which]] is None
    assert problems[paths[which]] == "%s is tracked by git" % paths[which].relative_to(standard.root).as_posix()
    checks.data["records"]["r"], checks.queue["r"] = {}, "2026-01-01"
    checks.save()
    assert paths[which].read_text(encoding="utf-8") == "{}"
    assert '"r"' in paths[1 - which].read_text(encoding="utf-8")
