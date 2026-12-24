"""The runner knows the workspace and nothing else, and stays inside it."""
import ast
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
import types

import pytest
from conftest import RUNNER, wait_until
from fakes import tool

from doudou import runner


@pytest.mark.parametrize("name", ["TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY"])
def test_it_refuses_to_start_with_a_secret(tmp_path, name):
    done = subprocess.run([sys.executable, str(RUNNER), str(tmp_path), str(tmp_path / "s")],
                          env={name: "hidden"}, capture_output=True, text=True, timeout=20)
    assert done.returncode == 1
    assert name in done.stderr and "hidden" not in done.stderr


@pytest.mark.parametrize("paths", [["workspace"], ["workspace", "socket", "data/log.db"]])
def test_it_takes_the_workspace_and_the_socket_and_nothing_else(tmp_path, paths):
    done = subprocess.run([sys.executable, str(RUNNER), *paths], cwd=tmp_path, env={}, capture_output=True, text=True,
                          timeout=20)
    assert done.returncode == 1 and "Usage: python runner.py WORKSPACE SOCKET" in done.stderr


def test_it_makes_the_folder_for_its_socket(tmp_path):
    process = subprocess.Popen([sys.executable, str(RUNNER), ".", "run/s"], cwd=tmp_path, env={},
                               stdout=subprocess.DEVNULL)
    try:
        wait_until((tmp_path / "run" / "s").exists)
    finally:
        process.kill()
        process.wait()


def test_it_needs_no_project_code():
    names = {node.names[0].name.split(".")[0] if isinstance(node, ast.Import) else node.module.split(".")[0]
             for node in ast.walk(ast.parse(RUNNER.read_text())) if isinstance(node, (ast.Import, ast.ImportFrom))}
    assert names <= sys.stdlib_module_names


def test_a_command_sees_a_clean_environment(rig):
    rig.model.will(tool("run_command", command="env"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("#1 approved")
    names = {line.split("=")[0] for line in rig.rows()[0]["result"].splitlines()[1:]}
    assert names <= {"PATH", "HOME", "LANG", "PWD", "SHLVL", "_", "OLDPWD", "__CF_USER_TEXT_ENCODING"}


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "outside.txt").write_text("outside")
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "link").symlink_to(tmp_path / "outside.txt")
    (root / "dangling").symlink_to(tmp_path / "not-there")
    (root / "folder").symlink_to(tmp_path)
    (root / "inner").symlink_to("real.txt")
    (root / "real.txt").write_text("inside")
    return root.resolve()


ESCAPES = ["../outside.txt", "a/../../outside.txt", "link", "dangling", "folder/outside.txt", "folder/new.txt",
           "/etc/passwd", "../workspace-2/x"]


@pytest.mark.parametrize("path", ESCAPES)
def test_paths_outside_the_workspace_are_refused(folder, path):
    before = sorted(folder.parent.rglob("*"))
    expect = {"target": path, "sha256": None}
    for request in ({"tool": "read_file", "args": {"path": path}}, {"tool": "current", "args": {"path": path}},
                    {"tool": "write_file", "args": {"path": path, "content": "x"}, "expect": expect}):
        reply = runner.execute(folder, request, None)
        assert reply == {"ok": False, "text": "Refused: the path is outside the workspace."}
    assert sorted(folder.parent.rglob("*")) == before
    assert (folder.parent / "outside.txt").read_text() == "outside"


@pytest.mark.parametrize("swap", ["folder", "file"])
def test_a_link_swapped_in_after_the_check_does_not_lead_outside(folder, monkeypatch, swap):
    outside = folder.parent / "elsewhere"
    outside.mkdir()
    (outside / "x").write_text("outside")
    (folder / "sub").mkdir()
    (folder / "sub" / "x").write_text("inside")
    expect, _ = runner.current(folder, "sub/x")
    real = runner.resolve

    def resolve_then_swap(root, path, expect=None):
        target = real(root, path, expect)
        if swap == "folder":
            (folder / "sub").rename(folder / "was")
            (folder / "sub").symlink_to(outside)
        else:
            (folder / "sub" / "x").unlink()
            (folder / "sub" / "x").symlink_to(outside / "x")
        monkeypatch.setattr(runner, "resolve", real)
        return target

    for request in ({"tool": "read_file", "args": {"path": "sub/x"}},
                    {"tool": "write_file", "args": {"path": "sub/x", "content": "changed"}, "expect": expect}):
        monkeypatch.setattr(runner, "resolve", resolve_then_swap)
        reply = runner.execute(folder, request, None)
        assert reply["ok"] is False and "outside" not in reply["text"].removeprefix("Refused: the path is outside")
        assert (outside / "x").read_text() == "outside"
        assert not list(folder.rglob(".doudou-*"))
        if swap == "folder":  # put it back for the second request
            (folder / "sub").unlink()
            (folder / "was").rename(folder / "sub")
        else:
            (folder / "sub" / "x").unlink()
            (folder / "sub" / "x").write_text("inside")


def test_a_new_file_does_not_replace_one_that_appeared(folder):
    expect, _ = runner.current(folder, "a/new.txt")
    (folder / "a").mkdir()
    (folder / "a" / "new.txt").write_text("someone else's")
    reply = runner.execute(folder, {"tool": "write_file", "args": {"path": "a/new.txt", "content": "x"},
                                    "expect": expect}, None)
    assert "the file changed after the card was shown" in reply["text"]
    assert (folder / "a" / "new.txt").read_text() == "someone else's"


def write(folder, path, content):
    args, expect = {"path": path, "content": content}, runner.current(folder, path)[0]
    return runner.execute(folder, {"tool": "write_file", "args": args, "expect": expect}, None)


def test_a_write_that_fails_half_way_keeps_the_old_file(folder):
    (folder / "notes").write_text("years of notes\n")
    script = ("import json, resource, sys\nfrom pathlib import Path\nfrom doudou import runner\n"
              "folder = Path(sys.argv[1])\nexpect, _ = runner.current(folder, sys.argv[2])\n"
              "resource.setrlimit(resource.RLIMIT_FSIZE, (20, 20))\n"  # stands in for a full disk
              "args = {'path': sys.argv[2], 'content': 'x' * 500}\n"
              "print(json.dumps(runner.execute(folder, {'tool': 'write_file', 'args': args, 'expect': expect}, None)))")
    before = sorted(folder.iterdir())
    for name in ("notes", "new"):
        done = subprocess.run([sys.executable, "-c", script, str(folder), name], cwd=RUNNER.parent.parent,
                              capture_output=True, text=True, timeout=20)
        assert json.loads(done.stdout)["text"].startswith("Failed: ")
    assert (folder / "notes").read_text() == "years of notes\n"
    assert sorted(folder.iterdir()) == before


def test_a_write_changes_one_name_and_keeps_the_mode(folder):
    """A second name for the same file can be outside the workspace."""
    os.link(folder.parent / "outside.txt", folder / "same")
    (folder / "same").chmod(0o750)
    assert write(folder, "same", "new")["ok"]
    assert (folder / "same").read_text() == "new" and (folder / "same").stat().st_mode & 0o777 == 0o750
    assert (folder.parent / "outside.txt").read_text() == "outside"


def test_nobody_else_can_read_the_draft_of_a_private_file(folder, monkeypatch):
    (folder / "private").write_text("old")
    (folder / "private").chmod(0o600)
    modes, chmod = [], os.fchmod

    def look_first(fd, mode):
        modes.append(os.fstat(fd).st_mode & 0o777)
        chmod(fd, mode)

    monkeypatch.setattr(runner.os, "fchmod", look_first)
    assert write(folder, "private", "new")["ok"]
    assert modes == [0o600]


def test_a_read_only_file_is_not_replaced(folder):
    (folder / "real.txt").chmod(0o444)
    assert write(folder, "real.txt", "new") == {"ok": False, "text": "Failed: Permission denied"}
    assert (folder / "real.txt").read_text() == "inside" and not list(folder.glob(".doudou-*"))


@pytest.mark.parametrize("request_", [
    {"tool": "run_command", "args": {"command": "touch canary"}},
    {"tool": "write_file", "args": {"path": "canary", "content": "x"}, "expect": {"target": "canary", "sha256": None}},
])
def test_a_request_whose_sender_is_gone_does_not_run(rig, request_):
    """The daemon can stop or die while the runner is busy, with an approved call still in the queue."""
    rig.runner.send_signal(signal.SIGSTOP)
    with socket.socket(socket.AF_UNIX) as daemon:
        daemon.connect(str(rig.home / "run/runner.sock"))
        daemon.sendall(json.dumps(request_).encode() + b"\n")
    rig.runner.send_signal(signal.SIGCONT)
    rig.model.will(tool("read_file", path="canary"))  # the runner takes one request at a time, so this comes after
    rig.telegram.message("go")
    rig.said("ok")
    assert not (rig.workspace / "canary").exists()


def test_the_agent_gets_the_refusal_without_a_card(rig):
    (rig.workspace / "link").symlink_to("/etc/passwd")
    rig.model.will(tool("read_file", path="link"), tool("write_file", path="link", content="x"),
                   tool("write_file", path="../data/log.db", content="x"))
    rig.telegram.message("go")
    rig.said("ok")
    assert [result["content"] for result in rig.model.results()] == ["Refused: the path is outside the workspace."] * 3
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")]


def test_a_link_inside_the_workspace_works_and_the_card_shows_its_target(rig, folder):
    assert runner.read_file(folder, "inner") == "inside"
    (rig.workspace / "alias").symlink_to("real.txt")
    rig.model.will(tool("write_file", path="alias", content="x"))
    rig.telegram.message("go")
    assert 'Path: "alias"\nWrites to: "real.txt"' in rig.card()["shown"]


def test_a_named_pipe_does_not_hang_it(folder):
    os.mkfifo(folder / "pipe")
    assert runner.execute(folder, {"tool": "read_file", "args": {"path": "pipe"}}, None)["ok"] is False


def test_long_files_and_long_output_say_that_they_are_cut(folder, monkeypatch):
    monkeypatch.setattr(runner, "OUTPUT_BYTES", 10)
    (folder / "long").write_text("0123456789abc")
    assert runner.read_file(folder, "long") == "0123456789\n[cut: the first 10 of 13 bytes]"
    ours, _theirs = socket.socketpair()
    assert runner.run_command(folder, "printf 0123456789abc", ours) == (
        True, "exit code 0\n0123456789\n[cut: the first 10 of 13 bytes]")


def test_a_command_is_killed_after_the_time_limit(folder, monkeypatch):
    monkeypatch.setattr(runner, "COMMAND_SECONDS", 1)
    ours, _theirs = socket.socketpair()
    ok, text = runner.run_command(folder, "echo begun; sleep 30", ours)
    assert not ok and text == "killed after 1 seconds\nbegun\n"


def test_a_background_child_is_ended_with_its_command(folder):
    ours, _theirs = socket.socketpair()
    ok, text = runner.run_command(folder, "sleep 30 & echo $!", ours)
    assert ok
    pid = int(text.splitlines()[1])

    def gone():
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
    wait_until(gone, seconds=5)


def test_the_last_output_before_the_end_is_not_lost(folder, monkeypatch):
    """A command can write and end between two looks at it. Here that moment is made longer."""
    def slow(*args):
        ready = select.select(*args)
        if not ready[0]:
            time.sleep(0.5)
        return ready
    monkeypatch.setattr(runner, "select", types.SimpleNamespace(select=slow))
    ours, _theirs = socket.socketpair()
    assert runner.run_command(folder, "sleep 0.2; echo result", ours) == (True, "exit code 0\nresult\n")


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_stopping_the_runner_ends_the_running_command(rig, number):
    rig.model.will(tool("run_command", command="touch started; sleep 1; touch late"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    wait_until((rig.workspace / "started").exists)
    rig.runner.send_signal(number)
    rig.runner.wait(timeout=10)
    rig.said("The runner went away.")
    time.sleep(1.2)
    assert not (rig.workspace / "late").exists()
