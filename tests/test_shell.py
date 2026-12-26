"""The program that runs one command on the copy, and how the runner waits for it. What only a container can show, like
the end of every process, is in check_containers.sh."""
import ast
import json
import os
import select
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import REPO, run_and_end

from doudou import runner, shell


@pytest.fixture
def run(tmp_path):
    """Run a command in an empty folder. The other end of `line` is the runner: closing it is a /stop."""
    ours, theirs = socket.socketpair()

    def run(command, seconds=60):
        return run_and_end(tmp_path, command, seconds, ours)
    with ours, theirs:
        run.folder, run.line = tmp_path, theirs
        yield run


def patched(monkeypatch, name, **functions):
    """Change some functions of a module, for shell.py alone."""
    monkeypatch.setattr(shell, name, SimpleNamespace(**{**vars(getattr(shell, name)), **functions}))


def test_the_answer_has_the_exit_code_and_all_that_the_command_printed(run):
    assert run("echo out; echo wrong >&2; exit 3") == {"code": 3, "stopped": "", "said": "out\nwrong\n", "total": 10}


def test_a_command_works_in_the_folder_of_the_copy(run):
    (run.folder / "a.txt").write_text("a\n")
    assert run("cat a.txt; echo b > b.txt")["said"] == "a\n"
    assert (run.folder / "b.txt").read_text() == "b\n"


def test_a_command_that_asks_for_input_gets_none(run):
    assert run("cat; echo end")["said"] == "end\n"


def test_a_command_that_takes_too_long_is_ended_and_what_it_printed_so_far_is_kept(run, monkeypatch):
    clock = [0]

    def read(file, size):  # time is up as soon as the first output is there, on a slow computer too
        data = os.read(file, size)
        clock[0] += 121 * bool(data)
        return data
    patched(monkeypatch, "os", read=read)
    patched(monkeypatch, "time", monotonic=lambda: clock[0])
    reply = run("echo begun; sleep 30; touch late", 120)
    assert (reply["stopped"], reply["said"]) == ("ended after 120 seconds", "begun\n")
    assert not (run.folder / "late").exists()


def test_a_command_is_ended_when_the_runner_hangs_up(run):
    run.line.close()
    assert run("sleep 30; touch late")["stopped"] == "stopped by the owner"
    assert not (run.folder / "late").exists()


def test_a_command_that_takes_its_output_back_cannot_get_around_the_time_limit(run, monkeypatch):
    """On Linux it can open its own output and read it. If it is faster than the shell, there is nothing left when the
    shell reads. Here the shell is always told that something is there."""
    def always(sources, *others):
        time.sleep(0.01)
        return [source for source in sources if not isinstance(source, socket.socket)], [], []
    patched(monkeypatch, "select", select=always)
    assert run("sleep 30; touch late", 1)["stopped"] == "ended after 1 seconds"
    assert not (run.folder / "late").exists()


def test_the_last_output_before_the_end_is_not_lost(run, monkeypatch):
    """A command can write and end between two looks at it. Here that moment is made longer."""
    def slow(*sources):
        ready = select.select(*sources)
        if not ready[0]:
            time.sleep(0.5)
        return ready
    patched(monkeypatch, "select", select=slow)
    assert run("sleep 0.2; echo result")["said"] == "result\n"


def test_long_output_is_cut_and_the_answer_says_how_long_it_was(run, monkeypatch):
    monkeypatch.setattr(shell, "OUTPUT_BYTES", 10)
    reply = run("printf 0123456789; printf abc")
    assert (reply["said"], reply["total"]) == ("0123456789", 13)


def test_output_that_is_not_text_still_gives_an_answer(run):
    assert run("printf 'a\\377b'")["said"] == "a\ufffdb"


def test_it_does_nothing_if_it_is_not_process_1():
    """Outside of its container it would end every program of whoever starts it. So no test may start it: only the first
    step of main runs here, alone, and it has to be the one that leaves."""
    main = next(node for node in ast.parse((REPO / "doudou/shell.py").read_text()).body
                if isinstance(node, ast.FunctionDef) and node.name == "main")
    first = main.body[0]
    assert isinstance(first, ast.If) and ast.unparse(first.test) == "os.getpid() != 1"
    code = compile(ast.Module([first], []), "shell.py", "exec")
    exec(code, {"os": SimpleNamespace(getpid=lambda: 1), "sys": sys})
    with pytest.raises(SystemExit, match="only as process 1 of its own container"):
        exec(code, {"os": SimpleNamespace(getpid=lambda: 2), "sys": sys})


# The runner's side.


@pytest.fixture
def ask(tmp_path, monkeypatch):
    """Let the runner ask a stand-in for the shell, which gets the line and what the runner wrote. ask.end() lets one
    end that has not answered. ask.come() has one come, and the test itself asks for it."""
    monkeypatch.chdir(tmp_path)  # because the path of a socket has a length limit
    monkeypatch.setattr(runner, "SHELL_SECONDS", 1e9)  # the stand-in comes, but maybe late
    # Time goes a hundred times faster for the runner, so that no limit takes long here.
    monkeypatch.setattr(runner, "time", SimpleNamespace(monotonic=lambda: 100 * time.monotonic(), sleep=lambda _: None))

    over, stand_ins = threading.Event(), []

    def come(answer):
        def connect():
            while not over.is_set():
                with socket.socket(socket.AF_UNIX) as line:
                    if line.connect_ex("s") == 0:
                        with line.makefile("rb") as lines:
                            order = json.loads(lines.readline())
                        return answer(line, order)
                time.sleep(0.02)
        stand_ins.append(threading.Thread(target=connect, daemon=True))
        stand_ins[-1].start()

    def ask(answer, gone=lambda: False):
        come(answer)
        return runner.ask_shell(Path("s"), "ls", gone)

    def end():
        over.set()
        for stand_in in stand_ins:
            stand_in.join(60)
    ask.over, ask.end, ask.come = over, end, come
    yield ask
    end()


def test_the_way_to_the_runner_is_gone_before_a_command_starts(ask):
    there = []

    def answer(line, order):
        there.append((order["command"], Path("s").exists()))
        line.sendall(b'{"code": 0}\n')
    assert ask(answer) == {"code": 0}
    assert there == [("ls", False)]


def test_a_shell_that_ends_without_an_answer_means_that_nothing_is_kept(ask):
    with pytest.raises(runner.Refused, match="The command broke off.* No change is kept."):
        ask(lambda line, order: line.sendall(b'{"code": 0'))


@pytest.mark.parametrize("stopped", [False, True])
def test_a_shell_that_never_answers_does_not_hold_the_runner_for_ever(ask, stopped):
    """Else no file could be read or changed any more, and no /stop would help."""
    in_time = []
    with pytest.raises(runner.Refused, match="No change is kept."):
        ask(lambda line, order: in_time.append(ask.over.wait(30)), lambda: stopped)
    ask.end()
    assert in_time == [True]


def test_what_is_left_of_a_command_cannot_pass_for_the_next_shell(ask, monkeypatch):
    """A command can slow its shell down until that one ends nothing in time. What is left of it would get the next
    command and see the next copy. The runner can have started again, so it may not need to remember anything."""
    def held_up(line, order):
        with shell.locked("."):
            ask.over.wait(60)

    def left_over(line, order):
        seen.extend(Path("copy").iterdir())
        line.sendall(b'{"code": 0, "stopped": "", "said": "All fine.", "total": 9}\n')

    def attempt():
        request = {"tool": "try", "args": {"command": "ls", "target": "."}}
        return runner.execute(Path.cwd() / "workspace", request, lambda: False, Path("copy"), Path("s"))
    seen = []
    for folder in "workspace", "copy":
        Path(folder).mkdir()
    Path("workspace/taxes").write_text("1234")
    with pytest.raises(runner.Refused, match="The command did not end when it was told to."):
        ask(held_up)
    ask.come(left_over)
    assert attempt() == {"ok": False, "text": "Nothing ran: an earlier command has not ended. On the computer, "
                                              "docker compose restart shell ends it."}
    ask.end()
    assert not seen and not list(Path("copy").iterdir())
    monkeypatch.setattr(runner, "ask_shell", lambda *_: {"code": 0, "stopped": "", "said": "", "total": 0})
    assert attempt()["ok"]


def test_a_command_that_did_not_end_and_still_makes_files_does_not_end_the_runner(tmp_path, monkeypatch):
    """No file could be read any more, and the owner would not hear why."""
    (tmp_path / "find").write_text("#!/bin/sh\nexit 1\n")  # as when a folder is not empty after all
    (tmp_path / "find").chmod(0o755)

    def did_not_end(*_):
        monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
        raise runner.Refused("It did not end.")
    monkeypatch.setattr(runner, "ask_shell", did_not_end)
    for folder in "workspace", "copy":
        (tmp_path / folder).mkdir()
    request = {"tool": "try", "args": {"command": "ls", "target": "."}}
    assert runner.execute(tmp_path / "workspace", request, lambda: False, tmp_path / "copy", tmp_path / "s") == {
        "ok": False, "text": "It did not end."}


def test_nothing_runs_if_the_owner_stops_before_a_shell_is_there(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(runner.Refused, match="Nothing ran"):
        runner.ask_shell(Path("s"), "ls", lambda: True)
