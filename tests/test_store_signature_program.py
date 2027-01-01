"""Reading a store runs no program its git configuration names for checking
signatures (log.showSignature with gpg.program and its relatives)."""
import shutil
import subprocess

import pytest

from conftest import NOW, basic_input, git
from test_recite import LABEL, _grow, _pointer, goals, gstore  # noqa: F401
from tendmemory import store as store_module
from tendmemory.cli import main
from tendmemory.store import Store

FORMATS = {
    "gpg.program": "-----BEGIN PGP SIGNATURE-----\n\nAAAA\n-----END PGP SIGNATURE-----",
    "gpg.x509.program": "-----BEGIN SIGNED MESSAGE-----\nAAAA\n-----END SIGNED MESSAGE-----",
    "gpg.ssh.program": "-----BEGIN SSH SIGNATURE-----\nU1NIU0lH\n-----END SSH SIGNATURE-----",
}


@pytest.fixture(params=FORMATS)
def marked(request, standard, tmp_path):
    """A store whose newest receipt commit is signed, and whose configuration
    names a program that leaves a file behind when git runs it."""
    root, ran = standard.root, tmp_path / "ran"
    standard.capture(basic_input())
    standard.config_change("profile", "minimal")
    _sign(root, FORMATS[request.param])
    _name_program(root, request.param, tmp_path, ran)
    _plain_log(root, "--", "receipts")
    assert ran.exists(), "the program does not run even for plain git, so this proves nothing"
    ran.unlink()
    store_module._RECEIPT_AUDITS.clear()
    return root, ran


def _sign(root, signature):
    head, body = git(root, "cat-file", "commit", "HEAD").split("\n\n", 1)
    raw = head + "\ngpgsig " + signature.replace("\n", "\n ") + "\n\n" + body
    made = subprocess.run(["git", "-C", str(root), "hash-object", "-t", "commit", "-w", "--stdin"],
                          input=raw.encode(), capture_output=True, check=True).stdout.decode().strip()
    git(root, "update-ref", "HEAD", made)


def _plain_log(root, *args):
    subprocess.run(["git", "-C", str(root), "log", "-1", *args], stdin=subprocess.DEVNULL,
                   capture_output=True, check=True)


def _name_program(root, setting, tmp_path, ran):
    program = tmp_path / "program.sh"
    # It reads its input to the end: git can die of a broken pipe otherwise.
    program.write_text('#!/bin/sh\necho ran >> "%s"\ncat > /dev/null\n' % ran.as_posix(),
                       encoding="utf-8", newline="\n")
    program.chmod(0o755)
    signers = tmp_path / "signers"
    signers.write_text("x", encoding="utf-8")
    for key, value in (("log.showSignature", "true"), (setting, program.as_posix()),
                       ("gpg.ssh.allowedSignersFile", signers.as_posix())):
        git(root, "config", key, value)


def test_opening_a_store_runs_no_signature_program(marked):
    root, ran = marked
    audit = Store(root, clock=lambda: NOW)._audit_receipts()
    assert audit and all(why is None for _, why in audit.values())
    assert not ran.exists()


@pytest.mark.parametrize("command", [["recall", "suite"], ["status"], ["lint"], ["doctor"]])
def test_reading_commands_run_no_signature_program(marked, command, capsys):
    root, ran = marked
    assert main(["--store", str(root), *command]) == 0
    capsys.readouterr()
    assert not ran.exists()


@pytest.mark.parametrize("command", [["recall", "suite"], ["status"], ["lint"], ["doctor"]])
def test_a_store_without_its_own_git_folder_runs_none_from_the_repository_around_it(
        standard, command, tmp_path, capsys):
    """Git walks up to the repository around such a folder, and the named
    program is that repository's."""
    standard.capture(basic_input())
    outer, ran = tmp_path / "outer", tmp_path / "ran"
    outer.mkdir()
    root = outer / "memory"
    shutil.copytree(standard.root, root, ignore=shutil.ignore_patterns(".git"))
    git(outer, "init", "-q")
    git(outer, "add", "-A")
    git(outer, "-c", "user.name=someone", "-c", "user.email=someone@example.invalid", "commit", "-qm", "all")
    _sign(outer, FORMATS["gpg.program"])
    _name_program(outer, "gpg.program", tmp_path, ran)
    _plain_log(root)
    assert ran.exists()
    ran.unlink()
    store_module._RECEIPT_AUDITS.clear()
    main(["--store", str(root), *command])
    capsys.readouterr()
    assert not ran.exists()


def test_the_shared_git_call_turns_signature_checks_off(standard):
    asked = store_module._git(standard.root, "config", "--type=bool", "--get", "log.showSignature")
    assert asked.stdout.strip() == "false"


def test_looking_through_a_sources_history_runs_no_signature_program(gstore, goals, tmp_path):
    ran = tmp_path / "ran"
    rid = _pointer(gstore)
    _grow(goals)
    _sign(goals, FORMATS["gpg.program"])
    _name_program(goals, "gpg.program", tmp_path, ran)
    _plain_log(goals)
    assert ran.exists()
    ran.unlink()
    assert gstore.recite(rid, "goals.md", dict(LABEL))["id"] == rid
    assert not ran.exists()
