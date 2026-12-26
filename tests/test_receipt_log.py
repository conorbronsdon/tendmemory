"""The receipt log a recall starts early is used only when it is what the
audit would have read, and never outlives the command."""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import tendmemory
from conftest import basic_input, git
from tendmemory import __main__ as command
from tendmemory import cli, receipt_log, storelock
from tendmemory import store as store_module
from tendmemory.store import Store, StoreError

POPEN = subprocess.Popen


@pytest.fixture(autouse=True)
def nothing_started():
    yield
    left = receipt_log._started
    receipt_log.discard()
    assert left is None, "a test left a log running"


@pytest.fixture
def logs(monkeypatch):
    """Every git log the audit runs for itself."""
    calls, original = [], store_module._git

    def counted(root, *args, **kw):
        if args == receipt_log.ARGS:
            calls.append(args)
        return original(root, *args, **kw)

    monkeypatch.setattr(store_module, "_git", counted)
    monkeypatch.setattr(store_module, "_RECEIPT_AUDITS", {})
    return calls


def starts(popen, monkeypatch):
    """Replace how the early log starts, and no other call to git."""
    monkeypatch.setattr(receipt_log, "subprocess",
                        SimpleNamespace(Popen=popen, run=subprocess.run, PIPE=subprocess.PIPE,
                                        DEVNULL=subprocess.DEVNULL))


def child(code, monkeypatch):
    """Start this Python code where git would have been started."""
    starts(lambda _, **kw: POPEN([sys.executable, "-c", code], **kw), monkeypatch)


def started():
    assert receipt_log._started is not None
    return receipt_log._started


def test_the_early_command_is_the_one_the_audit_runs(standard, monkeypatch):
    ran, run = [], subprocess.run
    monkeypatch.setattr(store_module.subprocess, "run", lambda cmd, **kw: ran.append((cmd, kw)) or run(cmd, **kw))
    standard._audit_receipts()
    early = []
    starts(lambda cmd, **kw: early.append((cmd, kw)) or POPEN(cmd, **kw), monkeypatch)
    receipt_log.start(standard.root)
    receipt_log.discard()
    (cmd, kw), (early_cmd, early_kw) = ran[0], early[0]
    # The same but for naming the commit HEAD holds, ahead of the paths.
    head, split = git(standard.root, "rev-parse", "HEAD").strip(), cmd.index("--")
    assert early_cmd == [*cmd[:split], head, *cmd[split:]] and cmd[split + 1:] == ["receipts"]
    assert early_kw["env"] == {**kw["env"], **receipt_log._PLAIN_HISTORY} and early_kw["cwd"] == kw["cwd"]


def test_the_audit_takes_an_early_log_and_finds_the_same(standard, logs):
    # One receipt that counts, one in a commit that is not the kernel's.
    forged = standard.root / "receipts" / "000009-20261207T120000Z-config.json"
    forged.write_text(json.dumps({"kind": "config", "config": {}}), encoding="utf-8")
    git(standard.root, "add", "-A")
    git(standard.root, "commit", "-qm", "not the kernel")
    expected = standard._audit_receipts()
    assert {why is None for _, why in expected.values()} == {True, False}
    logs.clear()
    receipt_log.start(standard.root)
    started()
    assert standard._audit_receipts() == expected and logs == []
    # It is used once: the next audit reads the store again.
    assert standard._audit_receipts() == expected and len(logs) == 1


def _refused(standard, logs, before=lambda: None):
    receipt_log.start(standard.root)
    process = started().process
    before()
    logs.clear()
    audit = standard._audit_receipts()
    assert len(logs) == 1 and process.returncode is not None
    logs.clear()
    assert audit == standard._audit_receipts() and audit
    return audit


@pytest.mark.parametrize("code", [
    "import sys; sys.exit(1)",
    "import sys; print('\\x1e' + '0' * 40 + '\\x1ftendmem init'); sys.exit(128)",
    "import sys; sys.stdout.buffer.write(b'\\xff\\xfe')",
])
def test_a_log_that_failed_or_cannot_be_read_is_not_used(standard, logs, monkeypatch, code):
    child(code, monkeypatch)
    _refused(standard, logs)


def test_a_commit_after_the_start_is_seen(standard, logs):
    def forge():
        path = standard.root / "receipts" / "000009-20261207T120000Z-config.json"
        path.write_text("{}", encoding="utf-8")
        git(standard.root, "add", "-A")
        git(standard.root, "commit", "-qm", "not the kernel")

    audit = _refused(standard, logs, forge)
    assert "receipts/000009-20261207T120000Z-config.json" in audit


def test_head_moving_while_git_reads_is_seen(standard, logs, monkeypatch):
    # The same at the start and when the log is taken, then not.
    real, answers = receipt_log.head_key(standard.root), []

    def moving(root):
        answers.append(root)
        return ("0" * 40, 0, 0) if len(answers) == 3 else real

    monkeypatch.setattr(receipt_log, "head_key", moving)
    _refused(standard, logs)


def test_a_head_reached_through_another_ref_is_left_to_git(standard, logs):
    """HEAD -> alias -> branch: moving the branch changes neither alias's own
    file nor the index, so nothing here could tell that HEAD had moved."""
    root = standard.root
    assert receipt_log.head_key(root)
    branch = git(root, "symbolic-ref", "HEAD").strip()
    git(root, "symbolic-ref", "refs/heads/alias", branch)
    git(root, "symbolic-ref", "HEAD", "refs/heads/alias")
    assert (root / ".git" / "refs" / "heads" / "alias").read_text(encoding="utf-8").startswith("ref: ")
    assert receipt_log.head_key(root) is None
    receipt_log.start(root)
    assert receipt_log._started is None
    logs.clear()
    assert standard._audit_receipts() and len(logs) == 1


@pytest.mark.parametrize("where", ["command", "head_key", "wait", "discard"])
@pytest.mark.parametrize("error", [KeyboardInterrupt, StoreError])
def test_no_git_is_left_when_taking_the_log_is_interrupted(standard, monkeypatch, where, error):
    child("import time; time.sleep(600)", monkeypatch)
    seen = []

    def fail(*_, **__):
        monkeypatch.undo()
        raise error("while taking")

    def run(argv):
        log = started()
        seen.append(log.process)
        if where in ("command", "head_key"):
            monkeypatch.setattr(receipt_log, where, fail)
        else:
            if where == "discard":  # Interrupted again while it is being ended.
                monkeypatch.setattr(receipt_log, "git_env", lambda: {})
            monkeypatch.setattr(log, "reader", SimpleNamespace(join=fail))
        receipt_log.take(standard.root)

    monkeypatch.setattr(cli, "main", run)
    with pytest.raises(error):
        command.main(["--store", str(standard.root), "recall", "x"])
    assert seen[0].returncode is not None and receipt_log._started is None


def test_a_head_that_moves_away_and_back_is_not_what_git_reads(standard, monkeypatch):
    """Every look at HEAD finds the first commit, but git runs while it holds
    another one, moved without touching the index."""
    root = standard.root
    first = git(root, "rev-parse", "HEAD").strip()
    expected = git(root, *receipt_log.ARGS)
    # A commit whose log differs: it drops every receipt.
    names = ["receipts/" + p.name for p in (root / "receipts").iterdir()]
    git(root, "rm", "-q", "--cached", *names)
    second = git(root, "commit-tree", git(root, "write-tree").strip(), "-p", first, "-m", "not the kernel").strip()
    git(root, "reset", "-q", first)
    assert git(root, *receipt_log.ARGS[:-2], second, "--", "receipts") != expected

    def popen(cmd, **kw):
        git(root, "update-ref", "HEAD", second)
        process = POPEN(cmd, **kw)
        # Small enough for the pipe, so git ends before HEAD is put back.
        process.wait(timeout=60)
        git(root, "update-ref", "HEAD", first)
        return process

    starts(popen, monkeypatch)
    receipt_log.start(root)
    started()
    assert receipt_log.take(root) == expected


@pytest.mark.skipif(os.name != "nt", reason="git is a launcher on Windows")
def test_ending_a_launcher_ends_the_child_that_does_the_work(standard, tmp_path, monkeypatch):
    ready = tmp_path / "ready"
    work = "import pathlib, time; pathlib.Path(%r).touch(); time.sleep(90)" % str(ready)
    child("import subprocess, sys; subprocess.Popen([sys._base_executable, '-c', %r]).wait()" % work, monkeypatch)
    receipt_log.start(standard.root)
    deadline = time.monotonic() + 30
    while not ready.exists():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    begun = time.monotonic()
    receipt_log.discard()  # Returns at the end of the output, which the child holds open.
    assert time.monotonic() - begun < 45


def _reads_differently(store, how):
    """Change what git reads for HEAD's commit, and nothing head_key sees."""
    root, before = store.root, receipt_log.head_key(store.root)
    dot, first = root / ".git", before[0]  # Not None: the change alone must be what is seen.
    other = git(root, "commit-tree", first + "^{tree}", "-m", "stand-in").strip()
    if how == "replace":
        git(root, "replace", first, other)
    elif how == "packed replace":
        with open(dot / "packed-refs", "a", encoding="utf-8", newline="\n") as f:
            f.write("%s refs/replace/%s\n" % (other, first))
        assert git(root, "replace", "-l").strip() == first
    elif how == "config":
        # The same size and time as before.
        config, stat = dot / "config", os.stat(dot / "config")
        text = config.read_text(encoding="utf-8")
        assert "logallrefupdates = true" in text
        config.write_text(text.replace("logallrefupdates = true", "logallrefupdates = TRUE"),
                          encoding="utf-8", newline="")
        os.utime(config, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    else:
        path = dot / how
        path.parent.mkdir(exist_ok=True)
        path.write_text(first + "\n", encoding="utf-8")
    assert receipt_log.head_key(root) == before


SETTINGS = ["replace", "packed replace", "info/grafts", "shallow"]


@pytest.mark.parametrize("how", [*SETTINGS, "config"])
def test_a_history_git_would_now_read_differently_is_not_used(standard, logs, how):
    receipt_log.start(standard.root)
    log = started()
    log.reader.join()  # Git has read everything before the change.
    _reads_differently(standard, how)
    logs.clear()
    standard._audit_receipts()
    assert len(logs) == 1 and log.process.returncode == 0


@pytest.mark.parametrize("how", SETTINGS)
def test_a_history_changed_only_while_git_reads_is_not_what_it_reads(standard, monkeypatch, how):
    root = standard.root
    standard.config_change("profile", "minimal")  # A second commit with a receipt.
    expected = git(root, *receipt_log.ARGS)
    held = {}

    def popen(cmd, **kw):
        before = {p for p in (root / ".git").rglob("*") if p.is_file()}
        packed = root / ".git" / "packed-refs"
        _reads_differently(standard, how)
        assert git(root, *receipt_log.ARGS) != expected  # What git reads without the pinned history.
        process = POPEN(cmd, **kw)
        process.wait(timeout=60)
        for path in {p for p in (root / ".git").rglob("*") if p.is_file()} - before:
            if "objects" not in path.parts:
                held[path.name] = path.unlink()
        assert not packed.exists() or how != "packed replace"
        return process

    starts(popen, monkeypatch)
    receipt_log.start(root)
    started()
    assert held and receipt_log.take(root) == expected


@pytest.mark.parametrize("name, plain", [
    ("main", True), ("topic/a.b-c_1+x", True), ("main.lock", False), ("a.lock/b", False), (".x", False),
    ("a/.x", False), ("a..b", False), ("x.", False), ("a//b", False), ("a/", False), ("a:b", False), ("a b", False),
    ("a~1", False), ("@{x", False), ("", False),
])
def test_head_is_followed_only_to_names_git_follows(standard, name, plain):
    assert bool(receipt_log._BRANCH.fullmatch("refs/heads/" + name)) is plain
    accepted = subprocess.run(["git", "check-ref-format", "refs/heads/" + name]).returncode == 0
    assert accepted or not plain
    if name in ("main.lock", ".x"):
        root = standard.root
        commit = git(root, "rev-parse", "HEAD")
        (root / ".git" / "refs" / "heads" / name).write_text(commit, encoding="utf-8")
        (root / ".git" / "HEAD").write_text("ref: refs/heads/%s\n" % name, encoding="utf-8")
        receipt_log.start(root)
        assert receipt_log._started is None


@pytest.mark.parametrize("how", SETTINGS)
def test_a_store_that_already_changes_its_history_never_starts_one(standard, how):
    _reads_differently(standard, how)
    receipt_log.start(standard.root)
    assert receipt_log._started is None


def test_an_index_or_environment_that_changed_is_seen(standard, logs, monkeypatch):
    _refused(standard, logs, lambda: os.utime(standard.root / ".git" / "index", ns=(1, 1)))
    _refused(standard, logs, lambda: monkeypatch.setenv("TENDMEM_TEST_CHANGE", "1"))


def test_a_log_for_another_store_is_not_used(standard, logs, tmp_path):
    # A copy: its HEAD and index look the same, so only the command differs.
    other = shutil.copytree(standard.root, tmp_path / "other")
    assert receipt_log.head_key(other) == receipt_log.head_key(standard.root)
    receipt_log.start(other)
    started()
    logs.clear()
    assert standard._audit_receipts() and len(logs) == 1


def test_a_thread_that_holds_the_lock_runs_its_own(standard, logs, monkeypatch):
    receipt_log.start(standard.root)
    monkeypatch.setattr(storelock, "child_kwargs", lambda: {"close_fds": True})
    logs.clear()
    assert standard._audit_receipts() and len(logs) == 1
    receipt_log.discard()


def test_when_git_cannot_run_no_receipt_counts(standard, monkeypatch):
    monkeypatch.setattr(store_module, "_RECEIPT_AUDITS", {})
    monkeypatch.setattr(receipt_log, "ARGS", ("no-such-git-command", "--"))
    receipt_log.start(standard.root)
    started()
    opened = Store(standard.root)
    assert "no config receipt" in opened.config_warning


def test_a_missing_git_is_left_to_the_audit_to_report(standard, monkeypatch):
    def missing(*_, **__):
        raise FileNotFoundError("git")

    starts(missing, monkeypatch)
    receipt_log.start(standard.root)
    assert receipt_log.take(standard.root) is None
    monkeypatch.setattr(store_module, "_RECEIPT_AUDITS", {})
    assert Store(standard.root).config_warning is None
    monkeypatch.setattr(store_module, "_RECEIPT_AUDITS", {})
    monkeypatch.setattr(store_module.subprocess, "run", missing)
    with pytest.raises(FileNotFoundError):
        Store(standard.root)


def test_output_larger_than_a_pipe_does_not_stop_git(standard, monkeypatch):
    child("import sys; sys.stdout.write('line\\n' * 400000)", monkeypatch)
    receipt_log.start(standard.root)
    started().process.wait(timeout=60)  # Finished before anything took it.
    assert receipt_log.take(standard.root) == "line\n" * 400000


@pytest.mark.parametrize("argv", [
    [], ["--version"], ["--help"], ["status"], ["lint"], ["init", "x"], ["recal", "x"], ["recall", "--help"],
    ["recall", "--budget", "many"], ["recall", "x", "--nope"], ["--store"],
])
def test_only_a_recall_that_opens_its_store_starts_one(standard, monkeypatch, argv):
    monkeypatch.setenv("TENDMEM_STORE", str(standard.root))
    starts(lambda *a, **k: pytest.fail("started a log"), monkeypatch)
    monkeypatch.setattr(cli, "main", lambda argv: 7)
    assert command.main(argv) == 7


def test_nothing_starts_where_there_is_no_usable_store(tmp_path, standard, monkeypatch):
    starts(lambda *a, **k: pytest.fail("started a log"), monkeypatch)
    git(tmp_path, "init", "-q", "repo")
    (tmp_path / "repo" / "file").write_text("x", encoding="utf-8")
    git(tmp_path / "repo", "add", "-A")
    git(tmp_path / "repo", "commit", "-qm", "x")
    assert receipt_log.head_key(tmp_path / "repo")
    receipt_log.start(tmp_path / "repo")  # A repository, but not a store.
    receipt_log.start(tmp_path / "absent")
    (standard.root / ".git").rename(tmp_path / "moved")
    receipt_log.start(standard.root)
    (standard.root / ".git").write_text("gitdir: %s\n" % (tmp_path / "moved"), encoding="utf-8")
    receipt_log.start(standard.root)
    assert receipt_log._started is None


@pytest.mark.parametrize("ending", [KeyboardInterrupt, SystemExit, RuntimeError, None])
def test_no_git_is_left_when_the_command_ends_early(standard, monkeypatch, ending):
    child("import time; time.sleep(600)", monkeypatch)
    seen = []

    def run(argv):
        seen.append(started().process)
        assert seen[0].poll() is None
        if ending:
            raise ending

    monkeypatch.setattr(cli, "main", run)
    argv = ["--store", str(standard.root), "recall", "x"]
    if ending:
        with pytest.raises(ending):
            command.main(argv)
    else:
        command.main(argv)
    assert seen[0].returncode is not None and receipt_log._started is None


@pytest.mark.parametrize("name, text", [
    ("config", "[include]\n\tpath = other\n"), ("config", '[includeIf "gitdir:**"]\n\tpath = other\n'),
    ("config.worktree", "[INCLUDE]\n\tpath = other\n"), ("commondir", "../elsewhere\n"),
])
def test_a_store_whose_git_settings_are_kept_elsewhere_is_left_to_the_audit(standard, monkeypatch, name, text):
    starts(lambda *a, **k: pytest.fail("started a log"), monkeypatch)
    with open(standard.root / ".git" / name, "a", encoding="utf-8") as f:
        f.write(text)
    receipt_log.start(standard.root)
    assert receipt_log._started is None and receipt_log.take(standard.root) is None


@pytest.mark.parametrize("step", ["__init__", "start"])
def test_a_log_whose_reader_cannot_start_is_ended(standard, monkeypatch, step):
    seen = []

    def popen(_, **kw):
        seen.append(POPEN([sys.executable, "-c", "import time; time.sleep(600)"], **kw))
        return seen[0]

    class NoThread:
        def __init__(self, **_):
            self.at("__init__")

        def start(self):
            self.at("start")

        def at(self, here):
            if here == step:
                raise RuntimeError("can't start new thread")

    starts(popen, monkeypatch)
    monkeypatch.setattr(receipt_log.threading, "Thread", NoThread)
    receipt_log.start(standard.root)
    assert seen[0].returncode is not None and receipt_log._started is None


@pytest.mark.parametrize("step", ["__init__", "start"])
def test_an_interrupt_while_the_log_starts_leaves_no_git(standard, monkeypatch, step):
    seen = []

    def popen(_, **kw):
        assert receipt_log._started is not None
        seen.append(POPEN([sys.executable, "-c", "import time; time.sleep(600)"], **kw))
        return seen[0]

    class Interrupted(threading.Thread):
        def __init__(self, **kw):
            if step == "__init__":
                raise KeyboardInterrupt
            super().__init__(**kw)

        def start(self):
            raise KeyboardInterrupt

    starts(popen, monkeypatch)
    monkeypatch.setattr(receipt_log, "threading", SimpleNamespace(Thread=Interrupted))
    with pytest.raises(KeyboardInterrupt):
        command.main(["--store", str(standard.root), "recall", "x"])
    assert seen[0].returncode is not None and receipt_log._started is None


def test_the_command_starts_its_log_before_the_package_loads(standard):
    standard.capture(basic_input())
    code = ("import subprocess, sys\nfrom tendmemory import __main__ as m\nearly = []\nreal = subprocess.Popen\n"
            "class Popen(real):\n    def __init__(self, cmd, *a, **k):\n"
            "        if 'log' in cmd: early.append('yaml' in sys.modules)\n        super().__init__(cmd, *a, **k)\n"
            "subprocess.Popen = Popen\ncode = m.main(sys.argv[1:])\nprint(early, file=sys.stderr)\nsys.exit(code)")
    env = dict(os.environ, PYTHONPATH=str(Path(tendmemory.__file__).parents[1]))
    argv = ["--store", str(standard.root), "recall", "test", "--json"]
    run = [subprocess.run([sys.executable, *how, *argv], capture_output=True, text=True, encoding="utf-8", env=env)
           for how in (["-c", code], ["-m", "tendmemory"], ["-m", "tendmemory.cli"])]
    assert [r.returncode for r in run] == [0, 0, 0], [r.stderr for r in run]
    assert run[0].stderr.splitlines()[-1] == "[False]"  # One log in all, before YAML was loaded.
    assert run[0].stdout == run[1].stdout == run[2].stdout


def test_the_installed_command_is_the_one_that_starts_early():
    text = (Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert 'tendmem = "tendmemory.__main__:main"' in text
