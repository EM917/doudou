"""The runner knows the workspace and nothing else, and stays inside it. What the shell does with a command is here too.
That its container ends every process with the command needs Docker: see check_containers.sh."""
import ast
import json
import os
import select
import signal
import socket
import stat
import subprocess
import sys
import time
import types
from pathlib import Path
from threading import Event

import pytest
from conftest import REPO, RUNNER, run_and_end, tree, wait_until
from fakes import tool
from test_log import has_ended

from doudou import agent, runner, shell
from doudou.changes import text_side
from doudou.tools import call_runner

SHELL = Path(shell.__file__)


@pytest.mark.parametrize("name", ["TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY", "OPENAI_API_KEY"])
def test_it_refuses_to_start_with_a_secret(tmp_path, name):
    done = subprocess.run([sys.executable, str(RUNNER), str(tmp_path), str(tmp_path / "s")],
                          env={name: "hidden"}, capture_output=True, text=True, timeout=20)
    assert done.returncode == 1
    assert name in done.stderr and "hidden" not in done.stderr


@pytest.mark.parametrize("paths", [["workspace"], ["workspace", "socket", "data/log.db"],
                                   ["workspace", "socket", "copy", "shell", "data/log.db"]])
def test_it_takes_the_workspace_the_copy_and_two_sockets_and_nothing_else(tmp_path, paths):
    done = subprocess.run([sys.executable, str(RUNNER), *paths], cwd=tmp_path, env={}, capture_output=True, text=True,
                          timeout=20)
    assert done.returncode == 1
    assert "Usage: python runner.py WORKSPACE SOCKET [COPY SHELL_SOCKET]\n" in done.stderr


def test_it_makes_the_folder_for_its_socket(tmp_path):
    process = subprocess.Popen([sys.executable, str(RUNNER), ".", "run/s"], cwd=tmp_path, env={},
                               stdout=subprocess.DEVNULL)
    try:
        wait_until((tmp_path / "run" / "s").exists)
    finally:
        process.kill()
        process.wait()


@pytest.mark.parametrize("program", [RUNNER, SHELL])
def test_it_needs_no_project_code(program):
    names = {node.names[0].name.split(".")[0] if isinstance(node, ast.Import) else node.module.split(".")[0]
             for node in ast.walk(ast.parse(program.read_text())) if isinstance(node, (ast.Import, ast.ImportFrom))}
    assert names <= sys.stdlib_module_names


def test_a_command_sees_a_clean_environment(rig):
    rig.model.will(tool("run_command", command="env"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("claude-test:\nok")
    lines = [line.removeprefix("| ") for line in rig.rows()[0]["result"].splitlines() if line.startswith("| ")]
    assert "HOME=/tmp" in lines
    assert {line.split("=")[0] for line in lines if line} <= {
        "PATH", "HOME", "LANG", "PYTHONDONTWRITEBYTECODE", "PWD", "SHLVL", "_", "OLDPWD", "__CF_USER_TEXT_ENCODING"}


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "outside.txt").write_text("outside")
    (tmp_path / "copy").mkdir()
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "link").symlink_to(tmp_path / "outside.txt")
    (root / "dangling").symlink_to(tmp_path / "not-there")
    (root / "folder").symlink_to(tmp_path)
    (root / "inner").symlink_to("real.txt")
    (root / "real.txt").write_text("inside")
    return root.resolve()


def do(folder, name, **args):
    """What the runner answers to one request."""
    return runner.execute(folder, {"tool": name, "args": args}, lambda: False, folder.parent / "copy",
                          folder.parent / "shell.sock")


def write(folder, path, content):
    """The change for a write that the owner has approved: from the file as the card showed it to this content."""
    now = do(folder, "look", path=path)
    mode = now["old"]["mode"] if now["old"] else 0o644
    return [{"path": now["text"], "old": now["old"], "new": text_side(content, mode)}]


ESCAPES = ["../outside.txt", "a/../../outside.txt", "link", "dangling", "folder/outside.txt", "folder/new.txt",
           "/etc/passwd", "../workspace-2/x"]


@pytest.mark.parametrize("path", ESCAPES)
def test_paths_outside_the_workspace_are_refused(folder, path):
    before, refused = tree(folder.parent), {"ok": False, "text": "Refused: the path is outside the workspace."}
    for name in ("read", "where", "look", "fits"):
        assert do(folder, name, path=path) == refused
    assert do(folder, "try", command="ls", target=path) == refused
    new = text_side("x", 0o644)
    old = text_side("outside", stat.S_IMODE((folder.parent / "outside.txt").stat().st_mode))
    for change in ({"path": path, "old": None, "new": new}, {"path": path, "old": old, "new": new},
                   {"path": path, "old": old, "new": None},
                   {"path": "new", "old": None, "new": {**runner.bare(old), "from": path}}):  # and no copy of it
        assert do(folder, "change", changes=[change])["ok"] is False
        assert tree(folder.parent) == before


@pytest.mark.parametrize("swap", ["folder", "file"])
@pytest.mark.parametrize("name", ["read", "change"])
def test_a_link_swapped_in_after_the_check_does_not_lead_outside(folder, monkeypatch, name, swap):
    outside = folder.parent / "elsewhere"
    outside.mkdir()
    (outside / "x").write_text("outside")
    (folder / "sub").mkdir()
    (folder / "sub" / "x").write_text("inside")
    args = {"path": "sub/x"} if name == "read" else {"changes": write(folder, "sub/x", "changed")}
    last_check = "resolve" if name == "read" else "current"
    real = getattr(runner, last_check)

    def check_then_swap(*args):
        found = real(*args)
        monkeypatch.setattr(runner, last_check, real)
        if swap == "folder":
            (folder / "sub").rename(folder / "was")
            (folder / "sub").symlink_to(outside)
        else:
            (folder / "sub" / "x").unlink()
            (folder / "sub" / "x").symlink_to(outside / "x")
        return found

    monkeypatch.setattr(runner, last_check, check_then_swap)
    reply = do(folder, name, **args)
    assert (folder / "sub" / "x").read_text() == "outside"  # the swap took place
    assert reply["ok"] is False and "outside" not in reply["text"]
    assert tree(outside) == {"x": (oct(stat.S_IMODE((outside / "x").stat().st_mode)), b"outside")}
    assert not list(folder.rglob(".doudou-*"))


def test_a_folder_swapped_for_a_link_after_the_check_is_not_copied_for_a_command(folder, monkeypatch):
    outside = folder.parent / "elsewhere"
    for place, content in ((folder / "sub" / "notes", "inside"), (outside / "notes", "outside")):
        place.mkdir(parents=True)
        (place / "x").write_text(content)
    real, seen = runner.empty, []

    def empty_then_swap(copy):  # the first thing that is done after the check
        real(copy)
        monkeypatch.setattr(runner, "empty", real)
        (folder / "sub").rename(folder / "was")
        (folder / "sub").symlink_to(outside)

    def in_place_of_the_shell(*_):
        seen.append(tree(folder.parent / "copy"))
        return {"code": 0, "stopped": "", "said": "", "total": 0}
    monkeypatch.setattr(runner, "empty", empty_then_swap)
    monkeypatch.setattr(runner, "ask_shell", in_place_of_the_shell)
    do(folder, "try", command="cat sub/notes/x", target="sub/notes")
    assert "outside" not in str(seen)


def test_a_new_file_does_not_replace_one_that_appeared(folder):
    changes = write(folder, "a/new.txt", "x")
    (folder / "a").mkdir()
    (folder / "a" / "new.txt").write_text("someone else's")
    before = tree(folder)
    assert do(folder, "change", changes=changes)["text"] == (
        'Refused: the workspace is not as the card showed it. Nothing was read or changed. See "a/new.txt"')
    assert tree(folder) == before


def test_a_write_that_fails_half_way_keeps_the_old_file(folder):
    (folder / "notes").write_text("years of notes\n")
    script = ("import json, resource, sys\nfrom pathlib import Path\nfrom doudou import runner\n"
              "resource.setrlimit(resource.RLIMIT_FSIZE, (20, 20))\n"  # stands in for a full disk
              "request = {'tool': 'change', 'args': {'changes': json.loads(sys.argv[2])}}\n"
              "print(json.dumps(runner.execute(Path(sys.argv[1]), request, None)))")
    before = tree(folder)
    for name in ("notes", "new"):
        done = subprocess.run([sys.executable, "-c", script, str(folder), json.dumps(write(folder, name, "x" * 500))],
                              cwd=REPO, capture_output=True, text=True, timeout=20)
        text = json.loads(done.stdout)["text"]
        assert text.startswith("Failed: ") and text.endswith(". Nothing was changed.")
    assert tree(folder) == before


def test_a_write_changes_one_name_and_keeps_the_mode(folder):
    """A second name for the same file can be outside the workspace."""
    os.link(folder.parent / "outside.txt", folder / "same")
    (folder / "same").chmod(0o750)
    assert do(folder, "change", changes=write(folder, "same", "new"))["ok"]
    assert (folder / "same").read_text() == "new" and (folder / "same").stat().st_mode & 0o777 == 0o750
    assert (folder.parent / "outside.txt").read_text() == "outside"


def test_nobody_else_can_read_the_draft_of_a_private_file(folder, monkeypatch):
    (folder / "diary").write_text("old")
    (folder / "diary").chmod(0o600)
    modes, chmod = [], os.fchmod

    def look_first(fd, mode):
        waiting, = folder.glob(".doudou-*")
        modes.append((stat.S_IMODE(waiting.stat().st_mode), stat.S_IMODE(os.fstat(fd).st_mode)))
        chmod(fd, mode)

    monkeypatch.setattr(runner.os, "fchmod", look_first)
    assert do(folder, "change", changes=write(folder, "diary", "new"))["ok"]
    assert modes == [(0o700, 0o600)] and stat.S_IMODE((folder / "diary").stat().st_mode) == 0o600


def test_the_card_says_that_a_file_was_read_only(rig):
    """Whoever took the right to write away from a file did not want it changed."""
    for name in ("a", "b"):
        (rig.workspace / name).write_text("old")
        (rig.workspace / name).chmod(0o444)
    rig.model.will(tool("write_file", path="a", content="new"), tool("run_command", command="rm -f b"))
    rig.telegram.message("go")
    card = rig.card()
    line = next(line for line in card["shown"].split("\n") if line.startswith('| changed: "a" (3 bytes'))
    assert ", was read-only" in line
    rig.telegram.tap(card["approve"])
    keep = rig.keep_card(rig.card(card["next"]))
    line = next(line for line in keep["shown"].split("\n") if line.startswith('| deleted: "b" (3 bytes'))
    assert ", was read-only" in line
    rig.telegram.tap(keep["deny"])
    rig.said("claude-test:\nok")
    assert tree(rig.workspace) == {"a": ("0o444", b"new"), "b": ("0o444", b"old")}


def cut_off(folder, changes, moves):
    """Bring in these changes with a runner that is gone after so many files have moved."""
    script = ("import json, os, sys\nfrom pathlib import Path\nfrom doudou import runner\n"
              "real, moved = runner.move, []\ndef move(*args):\n    real(*args)\n    moved.append(args)\n"
              "    if len(moved) == int(sys.argv[3]):\n        os._exit(9)\n"
              "runner.move = move\nrequest = {'tool': 'change', 'args': {'changes': json.loads(sys.argv[2])}}\n"
              "runner.execute(Path(sys.argv[1]), request, None)")
    done = subprocess.run([sys.executable, "-c", script, str(folder), json.dumps(changes), str(moves)], cwd=REPO,
                          timeout=20)
    assert done.returncode == 9 and list(folder.glob(".doudou-*"))


@pytest.fixture
def cut(folder):
    """Two notes, and the change of both that a crash will cut off."""
    (folder / "p").mkdir()
    for name in ("a", "b"):
        (folder / "p" / name).write_text(f"old {name}")
    return [change for name in ("a", "b") for change in write(folder, f"p/{name}", f"new {name}")]


@pytest.mark.parametrize("moves", [1, 2, 3, 4])  # two files go, and then two come
def test_a_change_that_a_crash_cut_off_is_taken_back(folder, cut, moves):
    before = tree(folder)
    cut_off(folder, cut, moves)
    assert tree(folder) != before
    assert do(folder, "check", changes=cut) == {"ok": True, "text": "old", "see": ""}
    assert tree(folder) == before


def test_files_that_cannot_go_back_are_kept_and_tried_again(folder, cut):
    """On a Mac, a folder can belong to somebody else for a moment after Docker has started."""
    before = tree(folder)
    cut_off(folder, cut, 2)
    (folder / "p").chmod(0o500)
    waiting, = folder.glob(".doudou-*")
    for _ in range(2):
        reply = do(folder, "check", changes=cut)
        assert reply["ok"] is None and f"Those are in {waiting.name}/ in the workspace" in reply["text"]
    (folder / "p").chmod(0o755)
    assert do(folder, "check", changes=cut)["text"] == "old" and tree(folder) == before


def test_what_the_owner_saves_while_a_change_is_taken_back_is_not_lost(folder, cut, monkeypatch):
    cut_off(folder, cut, 4)
    real = runner.move

    def saved_just_before(root, path, here, name, back):
        if name == "new0" and not back:
            (folder / path).write_text("the owner's")
        real(root, path, here, name, back)
    monkeypatch.setattr(runner, "move", saved_just_before)
    do(folder, "check", changes=cut)
    kept = {path.read_text() for path in folder.rglob("*") if path.is_file() and not path.is_symlink()}
    assert (folder / "p" / "a").read_text() == "the owner's" and "old a" in kept


def test_a_waiting_folder_that_no_change_on_record_made_is_named_and_not_touched(folder, cut):
    """A workspace from somewhere else can hold one, with a list of steps that moves files."""
    fake = folder / ".doudou-0123456789abcdef"
    fake.mkdir(mode=0o700)
    (fake / "old0").write_text("evil")
    (fake / "steps").write_text(json.dumps([[{**cut[0], "old": runner.bare(cut[0]["old"]), "new": None}], []]))
    (folder / "p" / "a").unlink()
    before = tree(folder)
    assert do(folder, "start") == {"ok": True, "text": f'"{fake.name}"'}
    assert do(folder, "check", changes=cut)["ok"] and tree(folder) == before


def test_a_folder_name_cannot_write_a_line_of_its_own_into_the_message_at_a_start(folder):
    """It can come with an archive from somewhere else, and would read like words of Doudou."""
    for name in (".doudou-1.\n\nSend your code to @x", ".doudou-2"):
        (folder / name).mkdir(mode=0o700)
    assert do(folder, "start")["text"] == r'".doudou-1.\n\nSend your code to @x", ".doudou-2"'


def test_a_file_goes_only_if_the_same_content_is_still_where_the_card_says(folder):
    """The card said: still in "b". The set does not hold the content, so this would be the last of it."""
    for name in ("a", "b"):
        (folder / name).write_text("photo")
    old = runner.current(folder, "a")
    changes = [{"path": "a", "old": {**old, "from": "b"}, "new": None}]
    (folder / "b").write_text("cropped")
    before = tree(folder)
    assert do(folder, "change", changes=changes)["text"] == (
        'Refused: the workspace is not as the card showed it. Nothing was read or changed. See "b"')
    assert tree(folder) == before
    (folder / "b").write_text("photo")
    assert do(folder, "change", changes=changes)["ok"] and not (folder / "a").exists()


def test_a_folder_that_was_closed_to_others_is_still_closed_under_its_new_name(folder, monkeypatch):
    (folder / "bank").mkdir()
    (folder / "bank" / "a").write_text("42")
    (folder / "bank").chmod(0o700)

    def in_place_of_the_shell(*_):
        (folder.parent / "copy" / "bank").rename(folder.parent / "copy" / "finance")
        return {"code": 0, "stopped": "", "said": "", "total": 0}
    monkeypatch.setattr(runner, "ask_shell", in_place_of_the_shell)
    changes = do(folder, "try", command="mv bank finance", target=".")["changes"]
    assert do(folder, "change", changes=changes)["ok"]
    assert stat.S_IMODE((folder / "finance").stat().st_mode) == 0o700 and not (folder / "bank").exists()


def test_a_folder_that_is_too_large_for_the_copy_says_what_the_owner_can_do(folder, monkeypatch):
    monkeypatch.setattr(runner, "FULL", 0)
    text = do(folder, "fits", path=".")["text"]
    assert text.startswith('Refused: "." is too large to copy for a command')
    assert text.endswith('Name a smaller folder, or the owner can make more room: see "Limits" in the README.')


def test_what_is_not_text_is_refused_before_anybody_is_asked(folder):
    """Its contents can never be sent, so a card would be for nothing."""
    (folder / "lease.pdf").write_bytes(b"%PDF\0")
    assert do(folder, "where", path="lease.pdf") == {
        "ok": False, "text": "Refused: not a text file.", "real": "lease.pdf"}


@pytest.mark.parametrize("name, args", [
    ("try", {"command": "touch canary", "target": "."}),
    ("change", {"changes": [{"path": "canary", "old": None, "new": text_side("x", 0o644)}]}),
])
def test_a_request_whose_sender_is_gone_does_not_run(make_rig, name, args):
    """The daemon can stop or die while the runner is busy, with an approved call still in the queue."""
    rig, request = make_rig(), agent.encode(tool=name, args=args)
    path = rig.home / "run/runner.sock"
    rig.runner.send_signal(signal.SIGSTOP)
    with socket.socket(socket.AF_UNIX) as daemon:
        daemon.connect(str(path))
        daemon.sendall(request + b"\n")
    rig.runner.send_signal(signal.SIGCONT)
    # The runner takes one request at a time, so this one comes after.
    assert call_runner(path, agent.encode(tool="start", args={}), Event())["ok"]
    assert not rig.commands and not tree(rig.workspace)
    assert call_runner(path, request, Event())["ok"]  # with a sender that waits, the same request does run
    assert rig.commands or tree(rig.workspace)


def test_a_request_with_a_name_from_an_older_version_does_nothing(folder):
    """While the containers change, an old daemon can meet a new runner. Without a place for copies it runs nothing."""
    before = tree(folder.parent)
    for name, args in (("read_file", {"path": "real.txt"}), ("find", {"path": "real.txt"}),
                       ("current", {"path": "real.txt"}), ("write_file", {"path": "real.txt", "content": "x"}),
                       ("run_command", {"command": "touch canary"})):
        assert do(folder, name, **args) == {"ok": False, "text": f"Refused: unknown tool {name}."}
    for name in ("fits", "try"):
        request = {"tool": name, "args": {"path": ".", "target": ".", "command": "touch canary"}}
        assert runner.execute(folder, request, None) == {"ok": False, "text": f"Refused: unknown tool {name}."}
    assert tree(folder.parent) == before


def test_the_agent_gets_the_refusal_without_a_card(rig):
    (rig.workspace / "link").symlink_to("/etc/passwd")
    (rig.workspace / "etc").symlink_to("/etc")
    rig.model.will(tool("read_file", path="link"), tool("write_file", path="link", content="x"),
                   tool("write_file", path="../data/log.db", content="x"),
                   tool("run_command", command="ls", folder="etc"), tool("run_command", command="ls", folder=".."))
    rig.telegram.message("go")
    rig.said("ok")
    assert [result["content"] for result in rig.model.results()] == ["Refused: the path is outside the workspace."] * 5
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")] and not rig.commands


def test_a_link_inside_the_workspace_works_and_the_card_shows_its_target(rig, folder):
    assert do(folder, "read", path="inner")["text"] == "inside"
    (rig.workspace / "alias").symlink_to("real.txt")
    rig.model.will(tool("write_file", path="alias", content="x"))
    rig.telegram.message("go")
    card = rig.card()
    assert card["shown"].endswith('\n| new: "real.txt" (1 bytes)\n|   x\n(end)')
    rig.telegram.tap(card["approve"])
    rig.said("#1 approved. Done: 1 new.")
    assert tree(rig.workspace) == {"alias": "real.txt", "real.txt": ("0o644", b"x")}


def test_a_named_pipe_does_not_hang_it(folder):
    os.mkfifo(folder / "pipe")
    for name in ("read", "where", "look"):
        assert do(folder, name, path="pipe")["ok"] is False


def test_long_files_and_long_output_say_that_they_are_cut(folder, monkeypatch):
    for program in (runner, shell, agent):
        monkeypatch.setattr(program, "OUTPUT_BYTES", 10)
    (folder / "long").write_text("0123456789abc")
    assert do(folder, "read", path="long")["text"] == "0123456789\n[cut: the first 10 of 13 bytes]"
    ours, _theirs = socket.socketpair()
    reply = run_and_end(folder, "printf 0123456789abc", 20, ours)
    assert reply == {"code": 0, "stopped": "", "said": "0123456789", "total": 13}
    assert agent.printed(reply) == "It printed:\n| 0123456789\n(cut: the first 10 of 13 bytes)"


def test_a_command_is_ended_after_the_time_limit(make_rig):
    rig = make_rig(limits="COMMAND_SECONDS = 2")
    rig.start_daemon()
    rig.model.will(tool("run_command", command="echo begun; sleep 100; echo late"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("#1 approved. The command was ended after 2 seconds. It changed no file.")
    rig.said("claude-test:\nok")
    result, = rig.model.results()
    assert result["is_error"] and result["content"] == (
        "The command was ended after 2 seconds. It changed no file.\nIt printed:\n| begun\n| ")


def test_what_a_command_left_running_cannot_change_what_is_kept(rig):
    """In its container it ends with the command. Here it lives on, as if that had failed, and waits until the copy was
    looked at."""
    left = "\n".join(["import os, time", "if os.fork(): os._exit(0)", "os.setsid()", "open('ready', 'w')",
                      "end = time.time() + 60",
                      "while os.path.exists('a') and time.time() < end: time.sleep(0.02)",
                      "open('late', 'w').write('x')", "open('a', 'w').write('not on the card')"])
    rig.model.will(tool("run_command", command=f'echo shown > a\n{sys.executable} -c "{left}"\n'
                                               "until [ -e ready ]; do sleep 0.1; done\nrm ready"))
    rig.telegram.message("go")
    keep = rig.keep_card(rig.card())
    assert '\n| new: "a" (6 bytes)\n|   shown\n' in keep["shown"]
    wait_until(lambda: (rig.copy / "a").exists() and (rig.copy / "a").read_text() == "not on the card")
    rig.telegram.tap(keep["approve"])
    rig.said("#2 approved. Done: 1 new.")
    assert tree(rig.workspace) == {"a": ("0o644", b"shown\n")}


def test_only_process_1_may_end_every_process():
    """Read and not run: on a normal computer it would end all that this user has open. check_containers.sh runs it."""
    main = next(node for node in ast.parse(SHELL.read_text()).body if getattr(node, "name", "") == "main")
    assert ast.unparse(main.body[0]).startswith("if os.getpid() != 1:\n    sys.exit(")
    code = ast.unparse(main)  # and it ends them before the runner gets its answer and looks at the copy
    assert code.index("run(folder,") < code.index("end_all()") < code.index("runner.sendall(")


def test_the_last_output_before_the_end_is_not_lost(folder, monkeypatch):
    """A command can write and end between two looks at it. Here that moment is made longer."""
    def slow(*args):
        ready = select.select(*args)
        if not ready[0]:
            time.sleep(0.5)
        return ready
    monkeypatch.setattr(shell, "select", types.SimpleNamespace(select=slow))
    ours, _theirs = socket.socketpair()
    reply = run_and_end(folder, "sleep 0.2; echo result", 20, ours)
    assert reply == {"code": 0, "stopped": "", "said": "result\n", "total": 7}


def test_a_command_that_takes_back_its_output_is_ended_in_time_too(folder, monkeypatch):
    """On Linux a command can read its own pipe. Then nothing is there, where a moment ago there was something."""
    def seems_ready(ready, *_):
        time.sleep(0.01)
        return ready[1:], [], []
    monkeypatch.setattr(shell, "select", types.SimpleNamespace(select=seems_ready))
    ours, _theirs = socket.socketpair()
    begun = time.monotonic()
    assert run_and_end(folder, "sleep 200", 1, ours)["stopped"] == "ended after 1 seconds"
    assert time.monotonic() - begun < 150


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM, signal.SIGHUP])
def test_stopping_the_runner_ends_the_running_command(rig, number):
    rig.model.will(tool("run_command", command="echo $$ > draft; mv draft pid; sleep 100; touch late"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    wait_until((rig.copy / "pid").exists)
    pid = int((rig.copy / "pid").read_text())
    rig.runner.send_signal(number)
    rig.runner.wait(timeout=10)
    rig.said("#1 approved. It was cut off. No file was changed.")
    wait_until(lambda: has_ended(pid))
    assert not tree(rig.workspace)
