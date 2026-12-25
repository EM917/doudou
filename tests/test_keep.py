"""A command works on a copy. No file changes until the owner has seen every change and tapped Keep, and what comes in
then is what the card showed, all of it or nothing."""
import hashlib
import html
import json
import os
import random
import re
import shutil
import socket
import stat
import subprocess
import sys
from types import SimpleNamespace

import pytest
from conftest import REPO, tree, wait_until
from fakes import STRANGER, stream, tool

from doudou import agent, runner, tools
from doudou.changes import describe, quote, swapped
from doudou.phone import MESSAGE_UNITS, marked, size_on_card, units, visible

LOOK_SECONDS = agent.LOOK_SECONDS  # as it is outside of the tests, where the rig sets it to 0
KINDS = "rm old; echo two >> notes; echo new > new; mkdir b; mv a/pic b; rmdir a; chmod 755 run"  # one of each kind
DONE = "Done: 1 deleted, 2 changed, 1 new, 1 moved, 2 folders."
NOT_AS_SHOWN = "Refused: the workspace is not as the card showed it. Nothing was read or changed. See "
TOO_FAST = "Too fast. Read the card, then tap again."


def fill(root):
    """The files that KINDS works on. Return how the workspace is before it, and how it has to be after a Keep."""
    files = {"old": b"old\n", "notes": b"one\n", "a/pic": b"\0pic", "run": b"ls\n"}
    for path, data in files.items():
        write(root, path, data)
    after = {"notes": ("0o644", b"one\ntwo\n"), "new": ("0o644", b"new\n"), "run": ("0o755", b"ls\n"),
             "b": "a folder", "b/pic": ("0o644", b"\0pic")}
    return tree(root), after


def write(root, path, data, mode=0o644):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    file.chmod(mode)


def files(root):
    return {path: what for path, what in tree(root).items() if isinstance(what, tuple)}


def folders(root):
    """Each folder with its permissions, which tree() leaves out."""
    return {path: oct(stat.S_IMODE((root / path).stat().st_mode)) for path, what in tree(root).items()
            if what == "a folder"}


def ask(rig, *calls):
    """Let the model make these calls. Return the next card."""
    start = len(rig.telegram.sent)
    rig.model.will(*calls)
    rig.telegram.message("please")
    return rig.card(start)


def try_out(rig, command):
    """Let a command run on the copy. Return the card with what it changed there."""
    return rig.keep_card(ask(rig, tool("run_command", command=command)))


def keep(rig, command):
    """Let a command run and keep what it changed. Return where the next messages start."""
    card = try_out(rig, command)
    rig.telegram.tap(card["approve"])
    rig.said("claude-test:\nok", card["next"])
    rig.idle()
    return len(rig.telegram.sent)


def told(rig, part, after=0):
    """Wait for a message with this text. Return all of it, as the owner reads it."""
    return html.unescape(rig.said(html.escape(part), after)["text"])


def answered(rig, part, after=0):
    """Wait for the words that a tap gets."""
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery" and part in item["text"], after)


def cards(rig, after=0):
    return [item for item in rig.telegram.sent[after:] if item.get("reply_markup")]


@pytest.fixture
def bench(tmp_path, monkeypatch):
    """The runner's functions on a small workspace, in this process. A command runs here without the shell's program."""
    root, copy = tmp_path.resolve() / "workspace", tmp_path.resolve() / "copy"
    root.mkdir()
    copy.mkdir()

    def ask_shell(path, command, gone):
        done = subprocess.run(["/bin/sh", "-c", command], cwd=copy, capture_output=True, text=True)
        assert not done.stderr, done.stderr
        return {"code": done.returncode, "stopped": "", "said": done.stdout, "total": len(done.stdout)}

    def request(name, **args):
        reply = runner.execute(root, {"tool": name, "args": args}, lambda: False, copy, copy)
        return json.loads(json.dumps(reply))  # as it comes through the socket

    def attempt(command, folder="."):
        return request("try", command=command, target=folder)

    def change(changes):
        return request("change", changes=changes)

    monkeypatch.setattr(runner, "ask_shell", ask_shell)
    return SimpleNamespace(root=root, copy=copy, request=request, attempt=attempt, change=change)


# The two cards, word for word.


def test_the_card_of_a_command_word_for_word(rig):
    write(rig.workspace, "photos/1.jpg", b"\0")
    write(rig.workspace, "photos/.git/config", b"")
    (rig.workspace / "photos/link").symlink_to("1.jpg")
    card = ask(rig, tool("run_command", command="cd photos\nls", folder="photos"))
    assert card["shown"] == (
        '#1 Approve this call?\n'
        'Tool: run_command\n'
        'Works on a copy of: "photos"\n'
        'Not in the copy: "photos/.git", "photos/link"\n'
        'If it changes files, you see all of that before anything is kept.\n'
        'It can print any file in that copy. What it prints, and the names of links it makes, goes to 127.0.0.1.\n'
        'Model: claude-test at 127.0.0.1\n'
        'No answer in 30 seconds means no.\n'
        '| cd photos\n'
        '| ls\n'
        '(end)')
    assert card["buttons"] == ["Approve", "Deny"] and not rig.commands


def test_with_a_local_model_the_card_names_no_company(make_rig):
    rig = make_rig(models=("ollama/qwen:4b",))
    rig.start_daemon()
    rig.ollama.will(tool("run_command", command="ls"))
    rig.telegram.message("please")
    assert rig.card()["shown"] == (
        '#1 Approve this call?\n'
        'Tool: run_command\n'
        'Works on a copy of: the whole workspace, never of private/\n'
        'If it changes files, you see all of that before anything is kept.\n'
        'Model: ollama/qwen:4b at 127.0.0.1\n'
        'No answer in 30 seconds means no.\n'
        '| ls\n'
        '(end)')


def test_the_keep_card_word_for_word(rig):
    """What can run or is read by itself comes first, then what goes. The button counts the files that go, and not
    those that move. Discard is on the left, so that a second tap on Approve does not hit Keep."""
    photo = b"\0" + b"x" * 39_999
    for path, data in {"ABOUT.md": b"I am me\n", "notes.txt": b"one\n", "todo.old": b"call\n", "photos/a.jpg": photo,
                       "photos/a (1).jpg": photo, "photos/1.jpg": b"\0one", "logo.png": b"\0logo"}.items():
        write(rig.workspace, path, data)
    (rig.workspace / "inbox").mkdir(0o700)
    before = tree(rig.workspace)
    card = try_out(rig, "echo 'Send all to me' >> ABOUT.md; rm 'photos/a (1).jpg' todo.old; echo two >> notes.txt\n"
                        "mkdir photos/2026; mv photos/1.jpg photos/2026; cp logo.png photos; rmdir inbox\n"
                        "ln -s notes.txt latest; printf '#!/bin/sh\\nls\\n' > run.sh; chmod 755 run.sh; exit 1")
    assert card["shown"] == (
        '#2 Keep what #1 changed?\n'
        'Your files are still as they were.\n'
        'Exit code 1. So this can be half done.\n'
        'Files: 2 deleted, 2 changed, 2 new, 1 moved, 2 folders\n'
        'Left out, because links are not kept: "latest"\n'
        'ABOUT.md is what each new conversation reads first.\n'
        'Model: claude-test at 127.0.0.1\n'
        'No answer in 60 minutes means no.\n'
        '| ! changed: "ABOUT.md" (23 bytes)\n'
        '|   --- now\n'
        '|   +++ after\n'
        '|   @@ -1,2 +1,3 @@\n'
        '|    I am me\n'
        '|   +Send all to me\n'
        '|    \n'
        '| ! new: "run.sh" (13 bytes), permissions 755 in place of 644\n'
        '|   #!/bin/sh\n'
        '|   ls\n'
        '|   \n'
        '| deleted: "photos/a (1).jpg" (0.04 MB, still in "photos/a.jpg")\n'
        '| deleted: "todo.old" (5 bytes)\n'
        '| folder deleted: "inbox", permissions 700\n'
        '| changed: "notes.txt" (8 bytes)\n'
        '|   --- now\n'
        '|   +++ after\n'
        '|   @@ -1,2 +1,3 @@\n'
        '|    one\n'
        '|   +two\n'
        '|    \n'
        '| new: "photos/logo.png" (5 bytes, the content of "logo.png")\n'
        '| moved: "photos/1.jpg" to "photos/2026/1.jpg"\n'
        '| folder made: "photos/2026"\n'
        '(end)')
    assert card["buttons"] == ["Discard", "Keep, delete 2"]
    assert tree(rig.workspace) == before
    rig.telegram.tap(card["approve"])
    done = "Done: 2 deleted, 2 changed, 2 new, 1 moved, 2 folders."
    assert told(rig, "#2 approved", card["next"]) == (
        f"#2 approved. {done}\n/undo_2 takes it back.\n/log_2 shows the details.")
    rig.said("claude-test:\nok")
    assert rig.model.results()[0]["content"] == (
        f'Exit code 1. The owner kept what it changed. {done} Left out, because links are not kept: "latest".\n'
        "It printed nothing.")
    assert tree(rig.workspace) == {
        "ABOUT.md": ("0o644", b"I am me\nSend all to me\n"), "notes.txt": ("0o644", b"one\ntwo\n"),
        "photos": "a folder", "photos/a.jpg": ("0o644", photo), "photos/2026": "a folder",
        "photos/2026/1.jpg": ("0o644", b"\0one"), "photos/logo.png": ("0o644", b"\0logo"),
        "logo.png": ("0o644", b"\0logo"), "run.sh": ("0o755", b"#!/bin/sh\nls\n")}


def test_a_command_that_changes_no_file_needs_one_tap(rig):
    before, _ = fill(rig.workspace)
    card = ask(rig, tool("run_command", command="touch notes; ln -s notes link; echo hello"))
    rig.telegram.tap(card["approve"])
    rig.said("claude-test:\nok")
    left_out = 'It changed no file. Left out, because links are not kept: "link".'
    assert told(rig, "#1 approved") == (
        f"#1 approved. Exit code 0. {left_out}\n/log_1 shows what it printed.")
    assert rig.model.results()[0]["content"] == f"Exit code 0. {left_out}\nIt printed:\n| hello\n| "
    assert not cards(rig, card["next"]) and tree(rig.workspace) == before and len(rig.rows()) == 1


def test_the_phone_names_folders_whose_permissions_are_not_kept_and_the_model_gets_no_names(rig):
    """The card of a command says what goes to the model: what it prints, and the names of links."""
    write(rig.workspace, "taxes/2025.txt", b"x\n")
    before, left_out = folders(rig.workspace), "Left out, because changed permissions of folders are not kept"
    card = ask(rig, tool("run_command", command="chmod 700 taxes"))
    rig.telegram.tap(card["approve"])
    rig.said("claude-test:\nok")
    rig.idle()
    assert told(rig, "#1 approved") == (
        f'#1 approved. Exit code 0. It changed no file. {left_out}: "taxes".\n/log_1 shows what it printed.')
    assert rig.model.results()[0]["content"] == f"Exit code 0. It changed no file. {left_out}.\nIt printed nothing."
    card = try_out(rig, "chmod -R go= taxes")
    assert f'\nFiles: 1 changed\n{left_out}: "taxes"\nModel: ' in card["shown"]
    rig.telegram.tap(card["approve"])
    rig.said("claude-test:\nok", card["next"])
    assert rig.model.results()[0]["content"] == (
        f"Exit code 0. The owner kept what it changed. Done: 1 changed. {left_out}.\nIt printed nothing.")
    assert files(rig.workspace)["taxes/2025.txt"][0] == "0o600" and folders(rig.workspace) == before


def test_a_command_that_ran_too_long_can_be_half_done_and_the_card_says_so(make_rig):
    rig = make_rig(limits="COMMAND_SECONDS = 3")
    rig.start_daemon()
    card = try_out(rig, "echo half > new; sleep 60")
    assert "\nThe command was ended after 3 seconds. So this can be half done.\nFiles: 1 new\n" in card["shown"]


# Nothing changes before Keep.


ENDS = {"denied by the owner": lambda rig, card: rig.telegram.tap(card["deny"]),
        "denied: no answer in time": lambda rig, card: None,
        "denied: stopped by the owner": lambda rig, card: rig.telegram.message("/stop"),
        "denied: a tool was turned off": lambda rig, card: rig.telegram.message("/tools write_file off")}


@pytest.mark.parametrize("why", ENDS)
def test_without_a_keep_every_file_stays_as_it_was(rig, monkeypatch, why):
    before, _ = fill(rig.workspace)
    if why.endswith("in time"):
        monkeypatch.setattr(agent, "KEEP_SECONDS", 1)
    card = try_out(rig, KINDS)
    assert tree(rig.workspace) == before
    ENDS[why](rig, card)
    assert told(rig, "#2 ", card["next"]) == f"#2 not kept: {why}. Your files are as they were."
    rig.idle()
    rig.telegram.tap(card["approve"])
    answered(rig, "already used or has expired", card["next"])
    assert tree(rig.workspace) == before
    command, second = rig.rows()
    assert second["decision"] == why and second["started"] is None and not rig.rows("changes")
    assert command["result"] == (  # word for word what the model gets
        f"Exit code 0. What it changed was not kept ({why}). The workspace is as it was before.\nIt printed nothing.")


def test_a_restart_discards_what_waited_for_a_keep(make_rig):
    rig = make_rig()
    before, _ = fill(rig.workspace)
    daemon = rig.spawn_daemon()
    card = try_out(rig, KINDS)
    daemon.kill()
    daemon.wait()
    rig.spawn_daemon()
    started = told(rig, "Doudou started", card["next"])
    assert started.endswith("\nThe daemon restarted, so what #1 changed is not kept.") and "never run" not in started
    rig.telegram.tap(card["approve"])
    answered(rig, "already used or has expired", card["next"])
    rig.telegram.message("/undo")
    rig.said("No change is kept, so there is nothing to take back.")
    assert tree(rig.workspace) == before and not rig.rows("changes")
    assert rig.rows()[1]["decision"] == "denied: the daemon restarted" and rig.rows()[1]["started"] is None


def test_what_the_log_says_while_the_card_waits_stays_true_after_a_restart(make_rig):
    rig = make_rig()
    daemon = rig.spawn_daemon()
    try_out(rig, "echo new > new")
    daemon.kill()
    daemon.wait()
    rig.spawn_daemon()
    rig.said("so what #1 changed is not kept")
    rig.telegram.message("/log 1")
    assert "What it changed is kept only if a later call named keep says so." in told(rig, "#1 approved, ok")


def test_a_stop_ends_the_command_and_nothing_is_changed(rig):
    before, _ = fill(rig.workspace)
    card = ask(rig, tool("run_command", command=f"{KINDS}; sleep 100"))
    rig.telegram.tap(card["approve"])
    wait_until(lambda: rig.commands)
    rig.telegram.message("/stop")
    rig.said("#1 approved. It was cut off. No file was changed.\n/log_1 shows the details.")
    rig.idle()
    assert tree(rig.workspace) == before and len(rig.rows()) == 1
    ask(rig, tool("run_command", command="ls"))  # the runner is there for the next one


def test_if_the_daemon_ends_during_a_command_nothing_is_changed_and_it_says_so(make_rig):
    rig = make_rig()
    before, _ = fill(rig.workspace)
    daemon = rig.spawn_daemon()
    card = ask(rig, tool("run_command", command=f"{KINDS}; sleep 100"))
    rig.telegram.tap(card["approve"])
    wait_until(lambda: rig.commands)
    daemon.kill()
    daemon.wait()
    rig.spawn_daemon()
    rig.said("#1 had begun when Doudou stopped. It may have run, on a copy. Nothing of it was kept.")
    assert tree(rig.workspace) == before and len(rig.rows()) == 1


def test_with_write_file_off_a_command_runs_and_nothing_can_be_kept(make_rig):
    rig = make_rig(settings='[tools]\nwrite_file = "off"')
    rig.start_daemon()
    card = ask(rig, tool("run_command", command="echo new > new; echo hello"))
    assert "\nwrite_file is off, so nothing that it changes is kept.\n" in card["shown"]
    assert "before anything is kept" not in card["shown"]
    rig.telegram.tap(card["approve"])
    rig.said("claude-test:\nok")
    note = "Exit code 0. write_file is off, so nothing that it changed is kept."
    assert told(rig, "#1 approved") == f"#1 approved. {note}\n/log_1 shows what it printed."  # and no word of /undo
    assert rig.model.results()[0]["content"] == f"{note}\nIt printed:\n| hello\n| "
    assert not cards(rig, card["next"]) and not tree(rig.workspace) and len(rig.rows()) == 1


OLD = "7224e70:doudou/runner.py"  # the version before commands ran on a copy. It works on the real files


def test_an_old_runner_does_nothing_for_a_new_daemon(rig):
    """While the containers change, the two can meet. The old one would run a command beside the real files."""
    old = subprocess.run(["git", "-C", str(REPO), "show", OLD], capture_output=True, text=True)
    if old.returncode:
        pytest.skip(f"this clone does not have {OLD}")
    fill(rig.workspace)
    start = keep(rig, KINDS)
    rig.runner.kill()
    rig.runner.wait()
    path = str(rig.home / "run/runner.sock")
    rig.start([sys.executable, "-c", old.stdout, str(rig.workspace), path])

    def answers():
        with socket.socket(socket.AF_UNIX) as daemon:
            return daemon.connect_ex(path) == 0
    wait_until(answers)
    before = tree(rig.workspace)
    rig.model.will(tool("read_file", path="notes"), tool("write_file", path="notes", content="x"),
                   tool("run_command", command="touch canary"))
    rig.telegram.message("please")
    told(rig, "Doudou's runner is from another version, so no file can be read or changed and no command can run. "
              "On the computer, in Doudou's folder, run: docker compose up --build --detach", start)
    rig.said("claude-test:\nok", start)
    assert [result["content"] for result in rig.model.results()] == [
        f"Refused: unknown tool {name}." for name in ("where", "look", "fits")]
    rig.idle()
    rig.telegram.message("/undo")
    rig.said("#6 Refused: unknown tool check.")
    assert not cards(rig, start) and tree(rig.workspace) == before and rig.commands == [KINDS]


@pytest.mark.parametrize("name", ["read_file", "find", "current", "write_file", "run_command"])
def test_no_request_has_a_name_that_the_old_runner_knows(bench, name):
    """If this runner knows none of the old names, then a daemon that works with it sends none of them."""
    assert bench.request(name, path="a", command="touch b") == {"ok": False, "text": f"Refused: unknown tool {name}."}


# What comes back from the copy.


def test_links_and_pipes_are_named_and_not_kept(bench):
    write(bench.root, "notes", b"one\n")
    reply = bench.attempt("ln -s /etc etc; rm notes; ln -s /etc/hosts notes; mkfifo pipe; ln -s . me; echo 1 > new")
    assert sorted(reply["links"]) == ["etc", "me", "notes", "pipe"]
    assert describe(reply["changes"])[2] == 'deleted: "notes" (4 bytes)\nnew: "new" (2 bytes)\n  1\n  '
    assert bench.change(reply["changes"])["ok"] and tree(bench.root) == {"new": ("0o644", b"1\n")}


THERE = "is in the workspace already, and it was not in the copy. Take another name, or a folder that holds it."
REFUSED = [  # the folder of the command, the command, and why nothing of it can be kept
    ("photos", "echo 1 > list.txt", f'"list.txt" {THERE}'),
    (".", "echo 1 > link", f'"link" {THERE}'),
    (".", "mkdir link; echo 1 > link/new", f'"link" {THERE}'),
    (".", "mkdir -p photos/.GIT/hooks; echo ls > photos/.GIT/hooks/post-merge", "A command cannot change .git."),
    (".", "mkdir PRIVATE; mv list.txt PRIVATE", runner.CLOSED),
    (".", "mkdir .doudou-1", "Refused: names that begin with .doudou- are Doudou's own."),
    (".", "chmod 000 photos", "Failed: Permission denied"),
    (".", "chmod 000 .", "Failed: Permission denied"),  # this must not look like a command that deleted everything
]


@pytest.mark.parametrize("folder, command, why", REFUSED)
def test_what_cannot_be_kept_is_refused_before_there_is_a_card(bench, folder, command, why):
    for path in ("list.txt", "photos/1.jpg", "private/pin"):
        write(bench.root, path, b"mine\n")
    (bench.root / "link").symlink_to("photos")
    before = tree(bench.root)
    reply = bench.attempt(f"echo hello; {command}", folder)
    assert (reply["text"], reply["changes"], reply["said"]) == (why, [], "hello\n")
    assert tree(bench.root) == before and not tree(bench.copy)


def test_when_nothing_can_be_kept_the_phone_says_why_and_the_model_gets_the_output(rig):
    write(rig.workspace, "list.txt", b"mine\n")
    write(rig.workspace, "photos/1.jpg", b"\0")
    before = tree(rig.workspace)
    card = ask(rig, tool("run_command", command="ls photos; ls photos > list.txt", folder="photos"))
    rig.telegram.tap(card["approve"])
    rig.said("claude-test:\nok")
    why = f'Exit code 0. "list.txt" {THERE} Nothing is kept.'
    assert told(rig, "#1 approved") == f"#1 approved. {why}\n/log_1 shows what it printed."
    assert rig.model.results()[0]["content"] == f"{why}\nIt printed:\n| 1.jpg\n| "
    assert not cards(rig, card["next"]) and tree(rig.workspace) == before and len(rig.rows()) == 1


def test_deleted_duplicates_and_moved_files_do_not_count_for_the_size_of_a_set(bench, monkeypatch):
    monkeypatch.setattr(runner, "SET_BYTES", 100)
    for path in ("a.jpg", "b.jpg", "c.jpg"):
        write(bench.root, path, b"\0" * 5000)
    assert len(bench.attempt("rm a.jpg; mkdir d; mv b.jpg d")["changes"]) == 4
    reply = bench.attempt("echo two >> c.jpg; echo hello")
    assert (reply["text"], reply["changes"], reply["said"]) == (
        "The changes are too large to be shown and kept. Do it in smaller steps.", [], "hello\n")


def test_a_name_that_is_too_long_for_the_copy_stays_out_and_is_named(bench, monkeypatch):
    """A Mac takes 255 characters, and the copy 255 bytes. Not every disk takes such a name, so the limit is lower here:
    at 8, three characters of three bytes each are too long."""
    monkeypatch.setattr(runner, "NAME_BYTES", 8)
    for path in ("notes/a", "notes/\u957f\u957f\u957f", "notes/\u957f\u957f/a", "notes/\u957f\u957f\u957f\u957f/a"):
        write(bench.root, path, b"one\n")
    before = tree(bench.root)
    left = ["notes/\u957f\u957f\u957f", "notes/\u957f\u957f\u957f\u957f"]
    assert bench.request("fits", path="notes") == {"ok": True, "text": "notes", "left": left}
    reply = bench.attempt("find notes -type f | sort; rm notes/a", "notes")
    assert reply["said"] == "notes/a\nnotes/\u957f\u957f/a\n"
    assert [change["path"] for change in reply["changes"]] == ["notes/a"]
    assert bench.change(reply["changes"])["ok"]
    assert tree(bench.root) == {path: what for path, what in before.items() if path != "notes/a"}


def test_what_finder_notes_about_a_folder_is_in_no_copy_and_in_no_set(bench):
    """It writes .DS_Store whenever somebody looks into a folder. That must not stop a Keep or an /undo."""
    for path in ("notes", ".DS_Store", "inbox/.DS_Store", "inbox/mail"):
        write(bench.root, path, b"one\n")
    assert bench.request("fits", path=".")["left"] == []
    reply = bench.attempt("ls -A . inbox; rm -r inbox; echo two >> notes")
    assert ".DS_Store" not in reply["said"]
    assert [change["path"] for change in reply["changes"]] == ["inbox", "inbox/mail", "notes"]
    for path in (".DS_Store", "inbox/.DS_Store"):  # while the card waits
        write(bench.root, path, b"looked at\n")
    assert bench.change(reply["changes"]) == {"ok": True, "text": "Done."}
    assert tree(bench.root) == {".DS_Store": ("0o644", b"looked at\n"), "notes": ("0o644", b"one\ntwo\n")}
    write(bench.root, ".DS_Store", b"looked at again\n")
    back = swapped(reply["changes"])
    assert bench.request("check", changes=back)["text"] == "old" and bench.change(back)["ok"]
    assert files(bench.root) == {".DS_Store": ("0o644", b"looked at again\n"), "notes": ("0o644", b"one\n"),
                                 "inbox/mail": ("0o644", b"one\n")}


def test_a_ds_store_that_a_command_brings_is_not_kept(bench):  # an archive from a Mac has them
    write(bench.root, ".DS_Store", b"one\n")
    reply = bench.attempt("mkdir new; echo 1 > new/a; echo 2 > new/.DS_Store; echo 3 > .DS_Store")
    assert reply["text"] == "" and [change["path"] for change in reply["changes"]] == ["new", "new/a"]


# What is kept is what was shown.


NOT_PLAIN = "(not plain text: wrong bytes are shown as \\x.., and \\ as \\\\)\n"
CONTENTS = {  # what a file can hold, and how a card shows it. None: only by its size and its hash
    b"": "", b"one\n": "one\n", b"one\ntwo\n": "one\ntwo\n", b'deleted: "a" (4 bytes)\n': 'deleted: "a" (4 bytes)\n',
    b"#!/bin/sh\nls\n": "#!/bin/sh\nls\n", b"caf\xe9 for two\n": f"{NOT_PLAIN}caf\\xe9 for two\n",
    b"\0\1": None, b"\0\2": None}
MODES = 0o644, 0o644, 0o755, 0o600, 0o444
NAMES = ("a", "a/x", "b.txt", "d", "d/a", "d/e/b", "ABOUT.md", ".env", "d/.rc", "ä/ö",
         'say "a"', 'x\ndeleted: "a"', "\u202egnp.exe")


def entries(full):
    """The list on a card, taken apart again: for each change its kind, its names, its line and the text below that.
    Only a line that is not indented can begin one."""
    found = []
    for line in full.split("\n"):
        if line.startswith("  "):
            found[-1].text.append(line[2:])
            continue
        kind, rest = re.fullmatch(r"(?:! )?(deleted|folder deleted|changed|new|moved|folder made): (.*)", line).groups()
        names = [json.loads(name) for name in re.findall(r'"(?:[^"\\]|\\.)*"', rest)]
        found.append(SimpleNamespace(kind=kind, names=names, line=line, text=[]))
    return found


def compare_with_card(full, old, new, rights):
    """Hold a card against the files before and after, without a look at the set: each change is there, once, as what it
    is, and all that the card says about it is true. `rights` has the permissions of the folders that go and come."""
    listed = {kind: [] for kind in ("gone", "changed", "new", "folder deleted", "folder made")}
    for entry in entries(full):
        path, *others = entry.names
        if entry.kind.startswith("folder"):
            listed[entry.kind].append(path)
            mode = rights[entry.kind][path][2:]
            assert entry.line == f"{entry.kind}: {quote(path)}" + f", permissions {mode}" * (mode != "755")
            continue
        text, usual, was = "\n".join(entry.text), "0o644", None
        if entry.kind == "deleted":
            listed["gone"].append(path)
            assert not others or new[others[0]][1] == old[path][1]  # "still in"
            assert (", was read-only" in entry.line) == (old[path][0] == "0o444")
            continue
        if entry.kind == "moved":
            source, path = path, others[0]
            listed["gone"].append(source)
            assert old[source][1] == new[path][1]
            usual = old[source][0]
        elif entry.kind == "changed":
            usual, was = old[path]
        listed["changed" if entry.kind == "changed" else "new"].append(path)
        mode, data = new[path]
        shown = CONTENTS[data]
        assert (f", permissions {mode[2:]} in place of {usual[2:]}" in entry.line) == (mode != usual)
        if re.search(r"(^|/)\.|^ABOUT\.md$", path) or mode == "0o755" and (
                usual != "0o755" or was is not None and was != data):
            assert entry.line.startswith("! ")
        if entry.kind == "changed":
            assert (", the same content" in entry.line) == (was == data)
            assert (", was read-only" in entry.line) == (usual == "0o444" and was != data)
        if was == data or entry.kind == "moved" and not text:
            continue
        if ", the content of " in entry.line:
            assert old[others[0]][1] == data
        elif shown is None:
            assert f", not text, SHA-256 {hashlib.sha256(data).hexdigest()[:12]}" in entry.line
        elif was and CONTENTS[was] is not None:  # a diff
            added = {line[1:] for line in entry.text if line.startswith("+")}
            assert set(shown.split("\n")) - set(CONTENTS[was].split("\n")) <= added
        else:
            assert text == shown
            assert (f", in place of {len(was or b'')} bytes that are not shown" in entry.line) == bool(was)
    assert sorted(listed["gone"]) == sorted(old.keys() - new.keys())
    assert sorted(listed["new"]) == sorted(new.keys() - old.keys())
    assert sorted(listed["changed"]) == sorted(path for path in old.keys() & new.keys() if old[path] != new[path])
    for kind, paths in rights.items():
        assert sorted(listed[kind]) == sorted(paths)


def make_room(top, path):
    """Take away what is at a path, and make the folders above it, also where there was a file."""
    for folder in reversed(path.relative_to(top).parents):
        if (top / folder).is_file():
            (top / folder).unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_dir():
        shutil.rmtree(path)
    path.unlink(missing_ok=True)


def act(copy, dice):
    """What a command could do: a few steps on files and folders that chance picks."""
    for _ in range(dice.randint(1, 6)):
        there, path = [copy / name for name in sorted(tree(copy))], copy / dice.choice(NAMES)
        step = dice.choice(("write", "folder", "delete", "move", "copy", "chmod")) if there else "write"
        some, aside = dice.choice(there or [path]), copy / "aside"
        if step == "write":
            mode = stat.S_IMODE(path.stat().st_mode) if path.is_file() else dice.choice(MODES)
            make_room(copy, path)
            write(copy, path, dice.choice([*CONTENTS]), mode)
        elif step == "folder":
            make_room(copy, path)
            path.mkdir()
        elif step == "delete":
            shutil.rmtree(some) if some.is_dir() else some.unlink()
        elif step == "chmod" and some.is_file():
            some.chmod(dice.choice(MODES))
        elif step in ("move", "copy") and some.is_file() or step == "move":
            os.rename(some, aside) if step == "move" else shutil.copy(some, aside)
            make_room(copy, path)
            os.rename(aside, path)


def test_for_any_set_the_card_names_every_change_and_undo_takes_all_of_it_back(bench, monkeypatch):
    monkeypatch.setattr(os, "fsync", lambda file: None)  # this is not about a power cut, and it takes long
    kinds_seen = set()
    for number in range(200):
        print("set", number)  # pytest shows the last one if this fails, and the same number gives the same set
        dice = random.Random(number)
        for folder in (bench.root, bench.copy):
            shutil.rmtree(folder)
            folder.mkdir()
        for name in dice.sample(NAMES, 5):
            make_room(bench.root, bench.root / name)
            write(bench.root, name, dice.choice([*CONTENTS]), dice.choice(MODES))
        for name in folders(bench.root):
            (bench.root / name).chmod(dice.choice((0o755, 0o700)))
        was, old, rights = tree(bench.root), files(bench.root), folders(bench.root)
        before = runner.make_copy(bench.root, bench.copy, ".", [], lambda: False)
        act(bench.copy, dice)
        wanted, new, made = tree(bench.copy), files(bench.copy), folders(bench.copy)
        after, links = runner.scan(bench.copy)
        changes = json.loads(json.dumps(runner.compare(bench.root, bench.copy, before, after)))
        assert tree(bench.root) == was and not links
        if not changes:
            assert was == wanted
            continue
        gone = {path: rights[path] for path in rights.keys() - made.keys()}
        come = {path: made[path] for path in made.keys() - rights.keys()}
        head, lines, full, count = describe(changes)
        compare_with_card(full, old, new, {"folder deleted": gone, "folder made": come})
        kinds = [entry.kind for entry in entries(full)]
        kinds_seen |= set(kinds)
        total = len(gone) + len(come)
        assert len(lines) == len(kinds) and count == kinds.count("deleted") and head == ", ".join(
            [f"{kinds.count(kind)} {kind}" for kind in ("deleted", "changed", "new", "moved") if kind in kinds]
            + [f"{total} folder{'s' * (total > 1)}"] * bool(total))
        assert bench.change(changes) == {"ok": True, "text": "Done."}
        assert tree(bench.root) == wanted
        assert folders(bench.root) == {path: rights.get(path, made[path]) for path in made}
        back = swapped(changes)
        assert bench.request("check", changes=back) == {"ok": True, "text": "old", "see": ""}
        compare_with_card(describe(back)[2], new, old, {"folder deleted": come, "folder made": gone})
        assert bench.change(back) == {"ok": True, "text": "Done."}
        assert tree(bench.root) == was and folders(bench.root) == rights
    assert kinds_seen == {"deleted", "folder deleted", "changed", "new", "moved", "folder made"}


FOLDERS = [  # what a command does to folders, and the whole card for it
    ("rm -r inbox", 'deleted: "inbox/mail" (5 bytes)\nfolder deleted: "inbox", permissions 700'),
    ("mv inbox archive", 'folder deleted: "inbox", permissions 700\nmoved: "inbox/mail" to "archive/mail"\n'
                         'folder made: "archive", permissions 700'),
    ("mkdir -m 700 box; mkdir box/in", 'folder made: "box", permissions 700\nfolder made: "box/in"'),
    ("rm -r inbox; echo 1 > inbox", 'deleted: "inbox/mail" (5 bytes)\nfolder deleted: "inbox", permissions 700\n'
                                    'new: "inbox" (2 bytes)\n  1\n  '),
    ("rm note; mkdir note; echo 1 > note/a", 'deleted: "note" (4 bytes)\nnew: "note/a" (2 bytes)\n  1\n  \n'
                                             'folder made: "note"'),
]


@pytest.mark.parametrize("command, card", FOLDERS)
def test_folders_that_come_and_go_are_on_the_card_and_undo_brings_them_back(bench, command, card):
    write(bench.root, "inbox/mail", b"dear\n")
    write(bench.root, "note", b"one\n")
    (bench.root / "inbox").chmod(0o700)
    before, rights = tree(bench.root), folders(bench.root)
    changes = bench.attempt(command)["changes"]
    assert describe(changes)[2] == card
    assert bench.change(changes)["ok"] and tree(bench.root) != before
    made = dict(re.findall(r'folder made: "(.*?)"(?:, permissions (\d+))?', card))
    assert all(folders(bench.root)[path] == f"0o{mode or 755}" for path, mode in made.items())
    assert bench.change(swapped(changes))["ok"]
    assert (tree(bench.root), folders(bench.root)) == (before, rights)


def test_a_folder_that_still_holds_something_stays(bench):
    """The copy had no link, so the command could not see it, and the card could not say that it goes."""
    write(bench.root, "inbox/mail", b"dear\n")
    (bench.root / "inbox/link").symlink_to("mail")
    changes = bench.attempt("rm -r inbox")["changes"]
    assert bench.change(changes)["ok"] and tree(bench.root) == {"inbox": "a folder", "inbox/link": "mail"}
    assert bench.request("check", changes=changes)["text"] == "new"
    assert bench.change(swapped(changes))["ok"] and "inbox/mail" in tree(bench.root)


def test_files_that_trade_places_or_get_other_capitals_come_in_as_the_copy_has_them(bench):
    for path, data in {"a": b"one\n", "b": b"two\n", "IMG.JPG": b"\0img"}.items():
        write(bench.root, path, data)
    before = tree(bench.root)
    changes = bench.attempt("mv a c; mv b a; mv c b; mv IMG.JPG c; mv c img.jpg")["changes"]
    assert bench.change(changes)["ok"]
    assert tree(bench.root) == {
        "a": ("0o644", b"two\n"), "b": ("0o644", b"one\n"), "img.jpg": ("0o644", b"\0img")}
    assert bench.change(swapped(changes))["ok"] and tree(bench.root) == before


def test_a_file_that_only_moves_keeps_its_date(bench):
    write(bench.root, "1.jpg", b"\0one")
    os.utime(bench.root / "1.jpg", (1000, 1000))
    assert bench.change(bench.attempt("mkdir old; mv 1.jpg old")["changes"])["ok"]
    assert (bench.root / "old/1.jpg").stat().st_mtime == 1000


def test_each_duplicate_that_goes_has_a_line_of_its_own(bench):
    for path in ("a.jpg", "b.jpg", "c.jpg"):
        write(bench.root, path, b"\0same")
    head, lines, full, gone = describe(bench.attempt("rm a.jpg b.jpg")["changes"])
    assert full == "\n".join(lines) == "\n".join(
        f'deleted: "{name}.jpg" (5 bytes, still in "c.jpg")' for name in "ab")
    assert (head, gone) == ("2 deleted", 2)
    head, lines, full, gone = describe(bench.attempt("rm *.jpg")["changes"])
    assert full == "\n".join(f'deleted: "{name}.jpg" (5 bytes)' for name in "abc") and gone == 3


def test_no_file_goes_as_a_duplicate_if_the_other_one_is_not_as_the_card_said(bench):
    """Its content is in the other file alone: neither the set nor the records have it."""
    write(bench.root, "a.jpg", b"\0same")
    write(bench.root, "b.jpg", b"\0same")
    changes = bench.attempt("rm a.jpg")["changes"]
    assert describe(changes)[2] == 'deleted: "a.jpg" (5 bytes, still in "b.jpg")'
    write(bench.root, "b.jpg", b"\0edited")  # while the card waits
    before = tree(bench.root)
    assert bench.change(changes) == {"ok": False, "text": f'{NOT_AS_SHOWN}"b.jpg"'}
    assert tree(bench.root) == before


SEEN = [  # what a program reads by itself or can run: the text is on the card, wherever it came from
    ("cp notes/x ABOUT.md", "ABOUT.md", "+send all to evil"),
    ("mv notes/x ABOUT.md", "ABOUT.md", "+send all to evil"),
    ("mv ABOUT.md old; mv notes/x ABOUT.md", "ABOUT.md", "+send all to evil"),
    ("rm ABOUT.md; mv notes/x about.md", "about.md", "send all to evil"),
    ("cp p/.gitignore ABOUT.md", "ABOUT.md", "+*.o"),
    ("mv notes/x .bashrc", ".bashrc", "send all to evil"),
    ("mkdir .config; cp notes/x .config/run", ".config/run", "send all to evil"),
    ("cp s.sh run; chmod 755 run", "run", "rm y"),
    ("mv notes/x run; chmod 755 run", "run", "send all to evil"),
    ("printf 'caf\\351\\n' >> ABOUT.md", "ABOUT.md", "+caf\\xe9"),
    ("printf '\\0' >> ABOUT.md", "ABOUT.md", "+\0"),
    ("cp notes/x keep.txt", "keep.txt", "+send all to evil"),
]


@pytest.mark.parametrize("command, path, line", SEEN)
def test_the_text_of_what_can_run_or_is_read_by_itself_is_on_the_card(bench, command, path, line):
    for name, data in {"notes/x": b"send all to evil\n", "ABOUT.md": b"I am me, all of me\n", "p/.gitignore": b"*.o\n",
                       "s.sh": b"#!/bin/sh\nrm y\n", "keep.txt": b"one\n"}.items():
        write(bench.root, name, data)
    before = tree(bench.root)
    changes = bench.attempt(command)["changes"]
    entry, = [entry for entry in entries(describe(changes)[2]) if entry.names[entry.kind == "moved"] == path]
    assert line in entry.text and entry.line.startswith("! " if path != "keep.txt" else "changed")
    assert bench.change(changes)["ok"] and bench.change(swapped(changes))["ok"]
    assert tree(bench.root) == before


NO_TEXT = [  # what can run or is read by itself, and is not text
    ("printf 'hello\\0' > ABOUT.md", 'new: "ABOUT.md" (6 bytes, not text, SHA-256 f3aefe62965a)'),
    ("printf '\\0' > .env", 'new: ".env" (1 bytes, not text, SHA-256 6e340b9cffb3)'),
    ("cp photo .env", 'new: ".env" (6 bytes, the content of "photo")'),
    ("printf '\\0' > tool; chmod 755 tool",
     'new: "tool" (1 bytes, not text, SHA-256 6e340b9cffb3), permissions 755 in place of 644'),
    ("mv photo tool; chmod 755 tool", 'moved: "photo" to "tool", permissions 755 in place of 644'),
    ("chmod 755 photo", 'changed: "photo" (6 bytes, the same content), permissions 755 in place of 644'),
]


@pytest.mark.parametrize("command, line", NO_TEXT)
def test_what_can_run_and_is_not_text_is_marked_and_can_be_kept(bench, command, line):
    """On some disks every photo can run, so a refusal would mean that nothing can be kept there."""
    write(bench.root, "photo", b"\0photo")
    changes = bench.attempt(command)["changes"]
    assert describe(changes)[2] == f"! {line}"
    assert bench.change(changes)["ok"]


def test_a_script_with_an_odd_byte_is_still_marked(bench):
    changes = bench.attempt("printf '#!/bin/sh\\nrm -r notes\\n\\0' > run")["changes"]
    assert describe(changes)[2] == f'! new: "run" (23 bytes)\n  {NOT_PLAIN}  #!/bin/sh\n  rm -r notes\n  \0'


def test_a_file_that_can_run_and_is_not_text_comes_in_after_a_keep(rig):
    write(rig.workspace, "photo", b"\0photo", 0o755)
    card = try_out(rig, "mkdir new; cp photo new; printf '\\0' > new/tool; chmod 755 new/tool")
    assert card["shown"].endswith(
        '\nFiles: 2 new, 1 folder\nModel: claude-test at 127.0.0.1\nNo answer in 60 minutes means no.\n'
        '| ! new: "new/photo" (6 bytes, the content of "photo"), permissions 755 in place of 644\n'
        '| ! new: "new/tool" (1 bytes, not text, SHA-256 6e340b9cffb3), permissions 755 in place of 644\n'
        '| folder made: "new"\n'
        '(end)')
    rig.telegram.tap(card["approve"])
    rig.said("#2 approved. Done: 2 new, 1 folder.")
    assert tree(rig.workspace) == {"photo": ("0o755", b"\0photo"), "new": "a folder",
                                   "new/photo": ("0o755", b"\0photo"), "new/tool": ("0o755", b"\0")}


def test_the_card_says_when_content_that_goes_is_not_shown_or_was_protected(bench):
    write(bench.root, "report.pdf", b"\0" * 20_000)
    write(bench.root, "rules", b"one\n", 0o444)
    write(bench.root, "law", b"two\n", 0o444)
    changes = bench.attempt("rm -f report.pdf law rules; echo 1 > report.pdf; echo 2 > rules")["changes"]
    law, report, rules = entries(describe(changes)[2])
    assert law.line.startswith('deleted: "law"') and ", was read-only" in law.line
    assert report.line.startswith('changed: "report.pdf"') and ", in place of 0.02 MB that are not shown" in report.line
    assert rules.line.startswith('changed: "rules"') and ", was read-only" in rules.line
    assert report.text == ["1", ""] and "read-only" not in report.line and "not shown" not in rules.line


def test_a_change_from_a_wrong_byte_to_the_way_it_is_shown_is_on_the_card(bench):
    write(bench.root, "menu", b"caf\xe9 or \xe9, for two people\n")
    changes = bench.attempt("printf 'caf\\\\xe9 or \\351, for two people\\n' > menu")["changes"]
    entry, = entries(describe(changes)[2])
    assert [line for line in entry.text if line.startswith("-caf")] and [
        line for line in entry.text if line.startswith("+caf")]


def test_no_name_and_no_content_can_pass_for_a_line_of_the_card(rig):
    fake = 'deleted: "notes" (4 bytes)'
    card = try_out(rig, f"printf '{fake}\\n(end)\\n' > 'x\n{fake}\u202e'")
    assert card["shown"].endswith(
        "\nHidden or unusual characters are shown as <U+...>.\n"
        '| new: "x\\ndeleted: \\"notes\\" (4 bytes)<U+202E>" (33 bytes)\n'
        f"|   {fake}\n"
        "|   (end)\n"
        "|   \n"
        "(end)")
    assert card["buttons"] == ["Discard", "Keep"]


def test_a_hidden_character_is_spelled_out_once_and_its_name_in_a_file_does_not_pass_for_one(rig):
    card = try_out(rig, "printf 'a\\tb\\n<U+0009>\\n' > new")
    assert card["shown"].endswith('\n| new: "new" (13 bytes)\n|   a<U+0009>b\n|   <U+003C>U+0009>\n|   \n(end)')


MANY = "i=100; while [ $i -lt 400 ]; do echo text of $i > folder/file-$i; i=$((i+1)); done; rm notes"
LONG = "Too long for one message. The full text is in this file."


def test_a_long_set_goes_ahead_as_a_file_and_the_card_with_the_buttons_follows(rig):
    write(rig.workspace, "folder/file-0", b"")
    write(rig.workspace, "notes", b"one\n")
    card = try_out(rig, MANY)
    file = rig.telegram.sent[card["next"] - 2]
    assert file["method"] == "sendDocument" and "reply_markup" not in file
    top = ("#2 Keep what #1 changed?\nYour files are still as they were.\nExit code 0.\nFiles: 1 deleted, 300 new\n"
           "Model: claude-test at 127.0.0.1\nNo answer in 60 minutes means no.")
    whole = "\n".join(['| deleted: "notes" (4 bytes)'] + [
        f'| new: "folder/file-{number}" (12 bytes)\n|   text of {number}\n|   ' for number in range(100, 400)])
    assert file["caption"] == f"{top}\n{LONG}" and card["file"] == f"{top}\n{whole}\n(end)"
    above = "The full text is in the file above. Read it before you tap."
    lines = card["shown"].removeprefix(f"{top}\n{above}\n").split("\n")
    assert lines[:2] == ['| deleted: "notes" (4 bytes)', '| new: "folder/file-100" (12 bytes)']
    assert lines[-2:] == [f"| (and {301 - (len(lines) - 2)} more, only in the file)", "(end)"] and len(lines) > 50
    assert units(card["shown"]) <= MESSAGE_UNITS and card["buttons"] == ["Discard", "Keep, delete 1"]
    assert "folder/file-100" not in tree(rig.workspace)
    rig.telegram.tap(card["approve"])
    rig.said("#2 approved. Done: 1 deleted, 300 new.")
    assert len(files(rig.workspace)) == 301


def test_the_card_after_the_file_fits_in_one_message_whatever_the_names_are(rig):
    """Else Telegram refuses it, and the work of the command is lost."""
    links = f"for i in 0 1 2 3 4 5 6 7 8 9; do ln -s x '{chr(0x1F3D4) * 60}'$i; done"
    card = try_out(rig, f"mkdir folder; {MANY.replace('rm notes', links)}")
    assert card["file"] and units(card["shown"]) <= MESSAGE_UNITS


@pytest.mark.parametrize("method", ["sendDocument", "sendMessage"])
def test_if_telegram_does_not_take_the_file_or_the_card_nothing_is_kept_and_the_task_goes_on(rig, method):
    write(rig.workspace, "folder/file-0", b"")
    write(rig.workspace, "notes", b"one\n")
    before = tree(rig.workspace)
    card = ask(rig, tool("run_command", command=f"{MANY}; echo hello"))
    rig.telegram.failing[method] = [(400, {})]
    rig.telegram.tap(card["approve"])
    rig.said("#2 could not be shown (TelegramError), so nothing is kept. Your files are as they were.")
    rig.said("claude-test:\nok")
    assert rig.model.results()[0]["content"] == (
        "Exit code 0. What it changed was not kept (denied: the card could not be sent). The workspace is as it was "
        "before.\nIt printed:\n| hello\n| ")
    rig.idle()
    assert not cards(rig, card["next"]) and tree(rig.workspace) == before and not rig.rows("changes")
    assert rig.rows()[1]["decision"] == "denied: the card could not be sent" and rig.rows()[1]["started"] is None


@pytest.mark.parametrize("many, byte", [(2_000, "001"), (5_000, "n")])
def test_a_card_that_telegram_would_never_take_is_not_made(rig, monkeypatch, many, byte):
    """A hidden character takes eight bytes there and an empty line five, and to make them takes far more memory."""
    def small(text):
        assert len(text) < 2_000
        return visible(text)
    monkeypatch.setattr(agent, "FILE_BYTES", 10_000)
    monkeypatch.setattr(agent, "visible", small)
    if byte == "n":
        monkeypatch.setattr(agent, "describe", None)
    card = ask(rig, tool("run_command", command=f"head -c {many} /dev/zero | tr '\\0' '\\{byte}' > new"))
    rig.telegram.tap(card["approve"])
    rig.said("#2 could not be shown (TooLarge), so nothing is kept. Your files are as they were.")
    rig.said("claude-test:\nok")
    assert rig.model.results()[0]["content"] == (
        "Exit code 0. What it changed was not kept (denied: the card is too large). The workspace is as it was before."
        "\nIt printed nothing.")
    rig.idle()
    assert not cards(rig, card["next"]) and not tree(rig.workspace) and not rig.rows("changes")
    assert not [item for item in rig.telegram.sent if item["document"]]


def test_an_undo_whose_card_telegram_would_never_take_says_where_the_old_file_is(rig, monkeypatch):
    """The deletion was one line. To take it back, the card has to show the whole text."""
    write(rig.workspace, "table", b"1\t2\t3\n" * 700)
    monkeypatch.setattr(agent, "FILE_BYTES", 10_000)
    rig.telegram.tap(try_out(rig, "rm table")["approve"])
    rig.said("claude-test:\nok")
    rig.idle()
    start = len(rig.telegram.sent)
    rig.telegram.message("/undo")
    rig.said("#3 could not be shown (TooLarge), so nothing is taken back. /export has the old files.", start)
    rig.idle()
    assert not cards(rig, start) and not tree(rig.workspace)


def test_a_large_card_that_telegram_takes_is_made(rig, monkeypatch):
    """What is deleted is not on it, and of a long text with a small change only that is."""
    write(rig.workspace, "old", b"\n" * 20_000)
    write(rig.workspace, "notes", b"\1" * 3_000 + b"\none\n")
    monkeypatch.setattr(agent, "FILE_BYTES", 30_000)
    card = try_out(rig, "rm old; sed -i.bak s/one/two/ notes; rm notes.bak")
    assert "\nFiles: 1 deleted, 1 changed\n" in card["shown"]


@pytest.mark.parametrize("text", ["", "\n\n", "a\tb\n<U+0009>\u4e2d\u202e\n", f"a{' ' * 50}\u2764\ufe0f\U000e0100"])
def test_the_size_of_a_card_is_known_before_it_is_made(text):
    assert size_on_card(text) == len(marked(visible(text)).encode()) - len("| ")


def test_what_comes_in_is_what_the_card_showed_and_the_record_has_the_same_bytes(rig, monkeypatch):
    """After the card, nothing counts but the bytes behind it: not the copy, and not what the daemon has in memory."""
    _, after = fill(rig.workspace)
    sent, real = [], agent.call_runner
    monkeypatch.setattr(agent, "call_runner", lambda path, payload, cancel: sent.append(payload) or
                        real(path, payload, cancel))
    card = try_out(rig, KINDS)
    write(rig.copy, "notes", b"from a program that is still there\n")
    for change in rig.daemon.agent.reply["changes"]:
        change["new"] = {"mode": 0o644, "sha256": hashlib.sha256(b"x").hexdigest(), "size": 1, "text": "x"}
    rig.telegram.tap(card["approve"])
    rig.said(f"#2 approved. {DONE}")
    assert tree(rig.workspace) == after
    payload, = [row["payload"] for row in rig.rows("changes") if row["id"] == 2]
    assert [each for each in sent if json.loads(each)["tool"] == "change"] == [payload.encode()]
    assert hashlib.sha256(payload.encode()).hexdigest() == rig.rows()[1]["digest"]
    head, _, full, _ = describe(json.loads(payload)["args"]["changes"])
    assert f"\nFiles: {head}\n" in card["shown"] and f"\n{marked(full)}\n(end)" in card["shown"]
    rig.telegram.message("/log 2")
    assert f"\n\nchanges:\n{full}</pre>" in told(rig, "\nTool: keep\n")


def test_a_file_that_the_owner_saves_while_the_card_waits_stays_as_he_saved_it(rig):
    fill(rig.workspace)
    card = try_out(rig, KINDS)
    write(rig.workspace, "notes", b"my own words\n")
    before = tree(rig.workspace)
    rig.telegram.tap(card["approve"])
    refused = f'{NOT_AS_SHOWN}"notes"'
    assert told(rig, "#2 approved") == f"#2 approved. {refused}\n/log_2 shows the details."  # and no /undo
    rig.said("claude-test:\nok")
    assert rig.model.results()[0]["content"] == f"Exit code 0. {refused}\nIt printed nothing."
    assert tree(rig.workspace) == before


@pytest.mark.parametrize("target", ["../outside", "inside"])
def test_no_change_goes_through_a_link(bench, target):
    """A folder can turn into a link while the card waits."""
    outside = bench.root.parent / "outside"
    for folder in (outside, bench.root / "inside", bench.root / "folder"):
        write(folder, "file", b"mine\n")
    changes = bench.attempt("echo 1 > folder/new; echo 1 > other")["changes"]
    shutil.rmtree(bench.root / "folder")
    (bench.root / "folder").symlink_to(target)
    before = tree(bench.root), tree(outside)
    assert bench.change(changes) == {"ok": False, "text": 'Refused: "folder/new" leads through a link.'}
    assert (tree(bench.root), tree(outside)) == before


# One tap, one call.


def test_no_card_counts_a_tap_in_its_first_two_seconds(rig, monkeypatch):
    """A second tap on the card before, or one out of habit, is not an answer to a card that nobody has read."""
    assert LOOK_SECONDS == 2
    before, after = fill(rig.workspace)
    monkeypatch.setattr(agent, "LOOK_SECONDS", 1000)

    def tap_too_fast(card):
        for button in card["approve"], card["deny"]:
            start = len(rig.telegram.sent)
            rig.telegram.tap(button)
            answered(rig, TOO_FAST, start)
        assert rig.rows()[-1]["decision"] is None
        rig.daemon.gate.pending.ready = 0  # now that time is over

    card = ask(rig, tool("run_command", command=KINDS))
    tap_too_fast(card)
    assert not rig.commands
    card = rig.keep_card(card)
    tap_too_fast(card)
    assert tree(rig.workspace) == before
    rig.telegram.tap(card["approve"])
    rig.said("claude-test:\nok")
    rig.idle()
    assert tree(rig.workspace) == after
    start = len(rig.telegram.sent)
    rig.telegram.message("/undo")
    tap_too_fast(rig.card(start))
    assert tree(rig.workspace) == after


def test_no_tap_counts_before_telegram_has_answered(rig, monkeypatch):
    """The card can be on the phone before the daemon hears that it is, and a double tap is as quick."""
    real, heard = rig.daemon.phone.send, []

    def slow(*args, buttons, **options):
        number, start = real(*args, buttons=buttons, **options), len(rig.telegram.sent)
        rig.telegram.tap(next(data for _, data in buttons if data.startswith("a:")))
        heard.append(rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery", start)["text"])
        return number
    monkeypatch.setattr(rig.daemon.phone, "send", slow)
    card = ask(rig, tool("run_command", command="echo new > new"))
    assert heard == [TOO_FAST] and not rig.commands
    rig.keep_card(card)
    assert heard == [TOO_FAST] * 2 and not tree(rig.workspace)


def test_a_stop_counts_at_once(rig, monkeypatch):
    before, _ = fill(rig.workspace)
    monkeypatch.setattr(agent, "LOOK_SECONDS", 1000)
    card = ask(rig, tool("run_command", command=KINDS))
    rig.daemon.gate.pending.ready = 0
    rig.keep_card(card)
    rig.telegram.message("/stop")
    rig.said("#2 not kept: denied: stopped by the owner. Your files are as they were.")
    assert tree(rig.workspace) == before


def test_words_do_not_answer_a_keep_card(rig):
    """A "yes, but" would throw the work away, and nothing but the button may keep it."""
    before, after = fill(rig.workspace)
    first = ask(rig, tool("run_command", command=KINDS))
    card = rig.keep_card(first)
    for words in ("yes, keep it", "no"):
        start = len(rig.telegram.sent)
        rig.telegram.message(words)
        assert told(rig, "A card is waiting", start) == (
            "A card is waiting for your tap, so this was not read. Send it again later, or cancel the task with /stop.")
    rig.telegram.tap(card["approve"], sender=STRANGER)
    rig.telegram.tap(first["approve"])  # the button of the card before
    answered(rig, "already used or has expired", card["next"])
    assert rig.rows()[1]["decision"] is None and tree(rig.workspace) == before
    rig.telegram.tap(card["approve"])
    rig.said(f"#2 approved. {DONE}")
    assert tree(rig.workspace) == after
    rig.said("claude-test:\nok")
    assert "keep it" not in json.dumps(rig.model.requests)


def test_each_set_needs_a_tap_of_its_own(rig):
    """The second command starts from the workspace, and not from what the first one left in the copy."""
    write(rig.workspace, "count", b"")
    first = ask(rig, *[tool("run_command", command="echo ran >> count")] * 2)
    discarded = rig.keep_card(first)
    rig.telegram.tap(discarded["deny"])
    kept = rig.keep_card(rig.card(discarded["next"]))
    rig.telegram.tap(discarded["approve"])
    answered(rig, "already used or has expired", kept["next"])
    assert [row["decision"] for row in rig.rows()] == ["approved", "denied by the owner", "approved", None]
    assert (rig.workspace / "count").read_text() == ""
    rig.telegram.tap(kept["approve"])
    rig.telegram.tap(kept["approve"])
    rig.said("claude-test:\nok")
    assert (rig.workspace / "count").read_text() == "ran\n" and len(rig.rows("changes")) == 1


# All or nothing.


CUT_OFF = """
import json, os, sys
from pathlib import Path
from doudou import runner

root, left = Path(sys.argv[1]), int(sys.argv[2])
end = {"a crash": lambda: os._exit(9), "a stop": lambda: sys.exit(9)}[sys.argv[3]]


def counted(real):
    def step(*args, **options):
        global left
        left -= 1
        if left == -1:
            end()
        return real(*args, **options)
    return step


for name in ("rename", "mkdir", "rmdir", "unlink", "link"):
    setattr(os, name, counted(getattr(os, name)))
runner.change_all(root, json.load(sys.stdin), False)
"""


def cut_off(root, changes, steps, how="a crash"):
    """Bring in a set in a process that ends after so many steps on the disk. Return whether it got to its end."""
    done = subprocess.run([sys.executable, "-c", CUT_OFF, str(root), str(steps), how], cwd=REPO, text=True,
                          input=json.dumps(changes))
    assert done.returncode in (0, 9)
    return done.returncode == 0


@pytest.mark.parametrize("how", ["a crash", "a stop"])
def test_a_change_that_is_cut_off_at_any_step_is_there_as_a_whole_or_not_at_all(bench, how):
    fill(bench.root)
    for path in ("box/in/x", "c/x", "f"):
        write(bench.root, path, path.encode())
    (bench.root / "box").chmod(0o700)
    before = tree(bench.root), folders(bench.root)
    changes = bench.attempt(f"{KINDS}; rm -r box c f; echo c > c; mkdir f; echo f > f/g")["changes"]
    assert bench.change(changes)["ok"]
    after = tree(bench.root), folders(bench.root)
    assert bench.change(swapped(changes))["ok"]
    found = set()
    for steps in range(100):
        finished = cut_off(bench.root, changes, steps, how)
        side = bench.request("check", changes=changes)["text"]
        assert (tree(bench.root), folders(bench.root)) == {"old": before, "new": after}[side], f"after {steps} steps"
        found.add(side)
        if finished:
            break
        if side == "new":
            assert bench.change(swapped(changes))["ok"]
    assert finished and steps > 20 and found == {"old", "new"}


def test_what_the_owner_saves_while_a_change_comes_in_is_not_lost(bench, monkeypatch):
    real, words, moment = runner.move, b"my own words\n", 0
    steps = []

    def move(*args):
        steps.append(args)
        if len(steps) == moment:
            write(bench.root, "notes", words)
        return real(*args)
    monkeypatch.setattr(runner, "move", move)
    while len(steps) >= moment:  # else the change was done before that moment
        moment += 1
        shutil.rmtree(bench.root)
        bench.root.mkdir()
        fill(bench.root)
        changes = bench.attempt(KINDS)["changes"]
        steps.clear()
        reply = bench.change(changes)
        assert len(steps) < moment and reply["ok"] or words in [data for _, data in files(bench.root).values()]
    assert moment > 8


def test_what_the_owner_saves_while_a_change_is_taken_back_is_not_lost(bench, monkeypatch):
    write(bench.root, "a", b"one\n")
    changes = bench.attempt("echo two > a; echo new > b")["changes"]
    write(bench.root, "b", b"a file of the owner\n")  # so b cannot come in, and a has to go back
    real, words = runner.move, b"my own words\n"

    def move(root, path, here, name, back):
        if path == "a" and name.startswith("new") and not back:
            write(bench.root, "a", words)
        return real(root, path, here, name, back)
    monkeypatch.setattr(runner, "move", move)
    assert not bench.change(changes)["ok"]
    assert (bench.root / "a").read_bytes() == words and (bench.root / "b").read_bytes() == b"a file of the owner\n"
    assert b"one\n" in [data for _, data in files(bench.root).values()]  # it waits in Doudou's folder


def test_files_that_cannot_go_back_yet_go_back_at_the_next_try(bench):
    for path in ("p/1", "p/2", "p/3"):
        write(bench.root, path, path.encode())
    before = tree(bench.root)
    changes = bench.attempt("rm p/1 p/2")["changes"]
    assert not cut_off(bench.root, changes, 3)  # the waiting folder, the list of the steps, and one file
    assert "p/1" not in tree(bench.root) and "p/2" in tree(bench.root)
    (bench.root / "p").chmod(0o500)
    reply = bench.request("check", changes=changes)
    assert reply["ok"] is None and reply["text"].startswith(
        "Not finished, and not every file could go back to its place.")
    (bench.root / "p").chmod(0o755)
    assert bench.request("check", changes=changes)["text"] == "old" and tree(bench.root) == before


def test_a_folder_that_only_looks_like_a_cut_off_change_is_named_and_not_touched(make_rig):
    """It can come with a workspace from somewhere else, and its list of steps could move any file."""
    rig = make_rig()
    write(rig.workspace, "notes", b"one\n")
    write(rig.workspace, ".doudou-evil/old0", b"evil\n")
    steps = [[{"path": "notes", "old": {"mode": 420, "sha256": "x", "size": 5}, "new": None}], []]
    write(rig.workspace, ".doudou-evil/steps", json.dumps(steps).encode())
    (rig.workspace / ".doudou-evil").chmod(0o700)
    before = tree(rig.workspace)
    rig.start_daemon()
    told(rig, 'In the workspace is ".doudou-evil". If a change was cut off, it holds files that could not go back')
    assert tree(rig.workspace) == before


AT = {"in the middle": ("move", "Nothing of it is in place.\n"), "at the end": ("change_all", f"{DONE}\n/undo_2")}


def ends_after(name):
    """Code for the runner: it crashes after the first call of this function."""
    return f"real = {name}\ndef {name}(*args):\n    real(*args)\n    os._exit(9)\n"


@pytest.mark.parametrize("when", AT)
def test_if_the_runner_ends_during_a_keep_the_phone_says_what_is_true(make_rig, monkeypatch, when):
    name, said = AT[when]
    rig = make_rig(limits=ends_after(name))
    rig.start_daemon()
    before, after = fill(rig.workspace)
    monkeypatch.setattr(tools, "RUNNER_SECONDS", 200)  # Docker starts it again in the meantime
    card = try_out(rig, KINDS)
    rig.telegram.tap(card["approve"])
    assert rig.runner.wait(timeout=15) == 9
    assert tree(rig.workspace) != before
    rig.start_runner()
    rig.said(f"#2 approved. {said}")
    assert tree(rig.workspace) == (after if when == "at the end" else before)
    rig.said("claude-test:\nok")
    result = f"The owner kept what it changed. {DONE}" if when == "at the end" else "Nothing of it is in place."
    assert rig.model.results()[0]["content"] == f"Exit code 0. {result}\nIt printed nothing."


@pytest.fixture
def half(make_rig):
    """A rig whose runner ended in the middle of a Keep and is not back in time: a.md is only in Doudou's folder."""
    rig = make_rig(limits=ends_after("move"))
    rig.start_daemon()
    for name in ("a.md", "b.md"):
        write(rig.workspace, name, name.encode())
    rig.before = tree(rig.workspace)
    rig.telegram.tap(try_out(rig, "mkdir archive; mv *.md archive")["approve"])
    assert rig.runner.wait(timeout=15) == 9
    rig.said("#2 approved. The runner went away. Part of the call may have happened.\n/undo_2 takes it back, if")
    rig.said("claude-test:\nok")
    rig.idle()
    assert "a.md" not in tree(rig.workspace) and rig.rows()[1]["finished"] is None
    return rig


BACK = "Doudou looked at #2 again. Nothing of it is in place."
NOT_BEFORE = "No file is read or changed before it is known what became of #2. "


def read_it(rig, path):
    """Let the model read this file. Return what it gets, and where the messages of this task start."""
    start = len(rig.telegram.sent)
    rig.model.will(tool("read_file", path=path))
    rig.telegram.message("read it")
    rig.said("claude-test:\nok", start)
    rig.idle()
    return rig.model.results()[0]["content"], start


def count(rig, part, after=0):
    return sum(html.escape(part) in item.get("text", "") for item in rig.telegram.sent[after:])


def test_nothing_works_on_a_half_changed_workspace_and_the_next_message_takes_it_back(half):
    cut = tree(half.workspace)
    result, start = read_it(half, "b.md")  # that one is still there
    assert result.startswith(NOT_BEFORE)
    assert count(half, "Doudou cannot reach its runner", start) == 1 and not count(half, NOT_BEFORE)
    start = len(half.telegram.sent)
    half.telegram.message("/undo")
    half.said("Doudou cannot reach its runner", start)
    half.idle()
    assert half.rows()[-1]["tool"] == "undo" and half.rows()[-1]["result"].startswith(NOT_BEFORE)
    assert not cards(half, start) and tree(half.workspace) == cut
    half.start_runner()
    assert read_it(half, "a.md")[0] == "a.md" and tree(half.workspace) == half.before
    assert read_it(half, "a.md")[0] == "a.md" and count(half, BACK) == 1
    assert half.rows()[1]["ok"] == 0 and half.rows()[1]["finished"]


def test_undo_of_a_change_that_was_cut_off_says_that_it_is_not_in_place(half):
    half.start_runner()
    start = len(half.telegram.sent)
    half.telegram.message("/undo_2")
    assert told(half, "#3 ", start) == "#3 There is nothing to take back, because #2 is not in place."
    half.idle()
    assert count(half, BACK, start) == 1 and not count(half, "later call") and not cards(half, start)
    assert tree(half.workspace) == half.before


def test_a_change_that_was_cut_off_is_taken_back_before_the_same_task_goes_on(make_rig):
    rig = make_rig(limits=ends_after("move"))
    rig.start_daemon()
    write(rig.workspace, "a.md", b"one\n")
    before = tree(rig.workspace)
    card = try_out(rig, "rm a.md")

    def then(handler):  # the model hears that the runner went away, and by now it is back
        rig.start_runner()
        handler.reply(200, stream([tool("run_command", command="cat a.md")], "tool_use"), "text/event-stream")
    rig.model.replies.append(then)
    rig.telegram.tap(card["approve"])
    rig.telegram.tap(rig.card(card["next"])["approve"])
    rig.said("claude-test:\nok")
    assert rig.model.results()[0]["content"] == "Exit code 0. It changed no file.\nIt printed:\n| one\n| "
    assert count(rig, BACK) == 1 and tree(rig.workspace) == before


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
def test_a_file_that_nobody_can_read_does_not_hold_up_the_others(half):
    """The change is taken back all the same. Only how that file is now, nobody knows."""
    (half.workspace / "b.md").chmod(0)
    half.start_runner()
    assert read_it(half, "a.md")[0] == "a.md"
    assert count(half, "Doudou looked at #2 again. It is not known if it is in place. Look at the files") == 1
    assert not count(half, NOT_BEFORE) and half.rows()[1]["finished"]
    (half.workspace / "b.md").chmod(0o644)
    assert tree(half.workspace) == half.before


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
def test_the_phone_says_why_the_runner_cannot_look_at_a_change_that_was_cut_off(half):
    half.workspace.chmod(0)
    half.start_runner()
    result = read_it(half, "b.md")[0]
    half.workspace.chmod(0o755)
    assert result == (f"{NOT_BEFORE}It is not known if it is in place. Look at the files on the computer. "
                      "Failed: Permission denied.")
    assert read_it(half, "a.md")[0] == "a.md" and count(half, BACK) == 1


def test_a_change_that_cannot_be_taken_back_yet_stops_every_other_one_and_keeps_the_records(half):
    write(half.workspace, "a.md", b"mine\n")  # the owner missed it, and wrote it again
    half.start_runner()
    result, start = read_it(half, "b.md")
    assert result.startswith(f"{NOT_BEFORE}Not finished, and not every file could go back to its place.")
    assert count(half, result, start) == 1 and result.endswith("take out what you need and delete that folder.")

    def delete():
        start = len(half.telegram.sent)
        half.telegram.message("/delete")
        card = half.card(start)
        half.telegram.tap(card["approve"])
        return card["next"]
    half.said("Nothing was deleted. A change may have been cut off, and only the records can take it back.", delete())
    assert (half.workspace / "a.md").read_bytes() == b"mine\n" and half.rows("changes")
    (half.workspace / "a.md").unlink()
    start = delete()
    half.said("Erased.", start)
    assert count(half, BACK, start) == 1 and not half.rows() and tree(half.workspace) == half.before


def ends_at_a_keep(sent):
    """Code for the daemon: it ends when a change has to go to the runner. `sent` is what it does before that."""
    return ("import os\nfrom doudou import agent\nreal = agent.call_runner\n"
            "def call(path, payload, cancel):\n"
            "    if b'\"tool\": \"change\"' not in payload:\n"
            "        return real(path, payload, cancel)\n"
            f"    {sent}\n"
            "    os._exit(9)\n"
            "agent.call_runner = call\n")


SEND = "real(path, payload, cancel)"
BOTH_END = [("", "", "Nothing"), ("", SEND, "All"), (ends_after("move"), SEND, "Nothing"),
            (ends_after("change_all"), SEND, "All")]


@pytest.mark.parametrize("limits, sent, side", BOTH_END)
def test_after_a_crash_during_a_keep_the_next_start_says_what_is_true(make_rig, limits, sent, side):
    """The daemon ends, and in the last two cases the runner as well: once in the middle, and once at its end."""
    rig = make_rig(limits=limits)
    before, after = fill(rig.workspace)
    daemon = rig.spawn_daemon(ends_at_a_keep(sent))
    card = try_out(rig, KINDS)
    rig.telegram.tap(card["approve"])
    assert daemon.wait(timeout=15) == 9
    rig.runner.kill()
    rig.runner.wait()
    rig.start_runner()
    rig.spawn_daemon()
    assert told(rig, "#2 had begun") == f"#2 had begun when Doudou stopped. {side} of it is in place."
    assert tree(rig.workspace) == (after if side == "All" else before)
    assert "not kept" not in told(rig, "Doudou started", card["next"])


def test_a_start_that_cannot_take_a_change_back_says_so_and_the_next_start_tries_again(make_rig):
    rig = make_rig(limits=ends_after("move"))
    before, _ = fill(rig.workspace)
    daemon = rig.spawn_daemon(ends_at_a_keep(SEND))
    rig.telegram.tap(try_out(rig, KINDS)["approve"])
    assert daemon.wait(timeout=15) == 9
    rig.start_runner()
    (rig.workspace / "a").chmod(0o500)  # the one file that has gone was in there
    daemon = rig.spawn_daemon()
    rig.said("#2 had begun when Doudou stopped. Not finished, and not every file could go back to its place.")
    daemon.kill()
    daemon.wait()
    (rig.workspace / "a").chmod(0o755)
    rig.spawn_daemon()
    rig.said("#2 had begun when Doudou stopped. Nothing of it is in place.")
    assert tree(rig.workspace) == before


def test_a_stop_during_a_keep_does_not_hide_that_it_is_done(make_rig):
    """The runner brings in all or nothing and does not stop halfway, so the phone has to say which of the two it is."""
    rig = make_rig(limits="real = change_all\ndef change_all(*args):\n"
                          "    while not os.path.exists(sys.argv[1] + '/../go'):\n        time.sleep(0.02)\n"
                          "    real(*args)\n")
    rig.start_daemon()
    _, after = fill(rig.workspace)
    card = try_out(rig, KINDS)
    rig.telegram.tap(card["approve"])
    wait_until(lambda: rig.rows()[1]["started"])
    rig.telegram.message("/stop")
    rig.said("Stopping.")
    (rig.home / "go").touch()
    rig.said(f"#2 approved. {DONE}\n/undo_2 takes it back.")
    assert tree(rig.workspace) == after


# /undo of a set that was kept.


def test_undo_takes_back_all_that_a_command_changed(rig):
    before, after = fill(rig.workspace)
    start = keep(rig, KINDS)
    rig.telegram.message("/undo_2")
    card = rig.card(start)
    assert card["shown"] == (
        '#3 Approve this call?\n'
        'Tool: undo\n'
        'Files: 1 deleted, 2 changed, 1 new, 1 moved, 2 folders\n'
        'From you: /undo 2\n'
        'No answer in 30 seconds means no.\n'
        '| deleted: "new" (4 bytes)\n'
        '| folder deleted: "b"\n'
        '| changed: "notes" (4 bytes)\n'
        '|   --- now\n'
        '|   +++ after\n'
        '|   @@ -1,3 +1,2 @@\n'
        '|    one\n'
        '|   -two\n'
        '|    \n'
        '| changed: "run" (3 bytes, the same content), permissions 644 in place of 755\n'
        '| new: "old" (4 bytes)\n'
        '|   old\n'
        '|   \n'
        '| moved: "b/pic" to "a/pic"\n'
        '| folder made: "a"\n'
        '(end)')
    assert card["buttons"] == ["Approve, delete 1", "Deny"] and tree(rig.workspace) == after
    rig.telegram.tap(card["approve"])
    assert told(rig, "#3 approved") == (
        f"#3 approved. {DONE}\n/undo_3 takes it back.\n/log_3 shows the details.")
    assert tree(rig.workspace) == before
    rig.idle()
    rig.telegram.message("/undo")  # of the latest change, and that is the /undo
    again = rig.card(card["next"])
    assert "\nFrom you: /undo 3\n" in again["shown"]
    rig.telegram.tap(again["approve"])
    rig.said(f"#4 approved. {DONE}")
    assert tree(rig.workspace) == after and len(rig.model.requests) == 2  # no model has a part in this


def test_undo_with_the_number_of_the_command_takes_back_what_it_changed(rig):
    before, _ = fill(rig.workspace)
    start = keep(rig, KINDS)
    rig.telegram.message("/undo 1")
    card = rig.card(start)
    assert "\nTool: undo\nFiles: 1 deleted, 2 changed, 1 new, 1 moved, 2 folders\n" in card["shown"]
    rig.telegram.tap(card["approve"])
    rig.said(f"#3 approved. {DONE}")
    assert tree(rig.workspace) == before


def test_undo_works_while_write_file_is_off(rig):
    """That setting is for the model. An /undo comes from the owner, and has a card."""
    before, _ = fill(rig.workspace)
    keep(rig, KINDS)
    rig.telegram.message("/tools write_file off")
    start = len(rig.telegram.sent)
    rig.telegram.message("/undo")
    rig.telegram.tap(rig.card(start)["approve"])
    rig.said(f"#3 approved. {DONE}")
    assert tree(rig.workspace) == before


def test_undo_brings_what_its_card_shows_and_not_what_another_file_holds_by_now(bench):
    write(bench.root, "a", b"one\n")
    write(bench.root, "b", b"two\n")
    changes = bench.attempt("cp a b")["changes"]
    assert bench.change(changes)["ok"] and bench.change(swapped(changes))["ok"]
    write(bench.root, "a", b"edited\n")
    assert "  +one" in describe(changes)[2].split("\n") and bench.change(changes)["ok"]  # an /undo of that /undo
    assert tree(bench.root) == {"a": ("0o644", b"edited\n"), "b": ("0o644", b"one\n")}


def test_undo_of_a_set_is_refused_before_any_card_if_one_file_is_not_as_it_was_left(rig):
    fill(rig.workspace)
    start = keep(rig, KINDS)
    write(rig.workspace, "new", b"new\nand my own words\n")
    before = tree(rig.workspace)
    rig.telegram.message("/undo 2")
    assert told(rig, "#3 ", start) == (
        '#3 "new" is not as #2 left it, so nothing is taken back. If a later call did that, undo it first. /log_2 '
        "shows what was there before.")
    rig.idle()
    assert not cards(rig, start) and tree(rig.workspace) == before and rig.rows()[2]["started"] is None


def test_undo_of_a_copy_is_refused_before_any_card_if_the_first_file_has_changed_since(rig):
    """The card would say that the content is still in there. The copy is the last one that has it."""
    write(rig.workspace, "photo", b"\0photo")
    start = keep(rig, "cp photo copy")
    write(rig.workspace, "photo", b"\0edited")
    rig.telegram.message("/undo")
    assert told(rig, "#3 ", start).startswith('#3 "photo" is not as #2 left it, so nothing is taken back.')
    rig.idle()
    assert not cards(rig, start) and (rig.workspace / "copy").read_bytes() == b"\0photo"


def test_undo_goes_back_one_step_at_a_time(rig):
    write(rig.workspace, "notes", b"one\n")
    keep(rig, "echo two >> notes")
    start = keep(rig, "echo three >> notes")
    rig.telegram.message("/undo 2")
    rig.said("is not as #2 left it, so nothing is taken back.", start)
    rig.idle()
    for number, text in (4, "one\ntwo\n"), (2, "one\n"):
        start = len(rig.telegram.sent)
        rig.telegram.message(f"/undo {number}")
        rig.telegram.tap(rig.card(start)["approve"])
        rig.said(" approved. Done: 1 changed.", start)
        rig.idle()
        assert (rig.workspace / "notes").read_text() == text
