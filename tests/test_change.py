"""A command works on a copy, and a set of changes comes in as a whole or not at all, also if the program ends in the
middle. Here the runner's functions work on small folders, in this process."""
import contextlib
import errno
import hashlib
import itertools
import json
import os
import random
import shutil
import socket
import stat
from types import SimpleNamespace

import pytest
from conftest import run_and_end

from doudou import runner
from doudou.changes import swapped, text_side

STEPS = "rename", "mkdir", "rmdir", "unlink", "link"  # all calls that move, make or remove something in the workspace
NOT_AS_SHOWN = "Refused: the workspace is not as the card showed it. Nothing was read or changed. See "


def everything(top):
    """All that is in a folder, to compare it with later: each path with its permissions and its content."""
    return {str(path.relative_to(top)): (stat.S_IMODE(path.lstat().st_mode), os.readlink(path) if path.is_symlink()
                                         else None if path.is_dir() else path.read_bytes()) for path in top.rglob("*")}


def contents(top):
    return [content for _, content in everything(top).values()]


def copy_of(folder, to):
    return shutil.copytree(folder, to, symlinks=True)


def ask(root, name, copy=None, **args):
    """One request to the runner, through JSON as on the socket."""
    request = json.loads(json.dumps({"tool": name, "args": args}))
    return json.loads(json.dumps(runner.execute(root, request, lambda: False, copy, copy)))


def change(root, changes, **args):
    return ask(root, "change", changes=changes, **args)


def check(root, changes):
    return ask(root, "check", changes=changes)


class Box:
    """A workspace, and the folder for the copy."""
    def __init__(self, base):
        self.base, self.root, self.copy = base, base / "workspace", base / "copy"
        self.root.mkdir()
        self.copy.mkdir()

    def write(self, path, content, mode=0o644):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content.encode() if isinstance(content, str) else content)
        file.chmod(mode)

    def attempt(self, what, folder="."):
        """Let a command, or a function that gets the folder, work on a copy. Return the whole answer."""
        def ask_shell(path, command, gone):
            if callable(what):
                what(self.copy)
                return {"code": 0, "stopped": "", "said": "", "total": 0}
            ours, theirs = socket.socketpair()
            with ours, theirs:
                return run_and_end(self.copy, what, 60, ours)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(runner, "ask_shell", ask_shell)
            return ask(self.root, "try", self.copy, command="", target=folder)

    def changes(self, command, folder="."):
        """The set of changes of a command that has to work."""
        reply = self.attempt(command, folder)
        assert reply["ok"] and not reply["text"] and not reply["code"], reply
        return reply["changes"]


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path.resolve())


# The copy.


def test_a_command_gets_the_files_as_they_are(box):
    box.write("notes/a.txt", "one\n", 0o600)
    box.write("run.sh", "ls\n", 0o755)
    box.write("photo", b"\xff\0")
    os.utime(box.root / "photo", (1e9, 1e9))
    seen = {}
    assert not box.changes(lambda copy: seen.update(everything(copy), date=(copy / "photo").stat().st_mtime))
    assert seen.pop("date") == 1e9
    assert seen == everything(box.root)


def test_a_command_gets_only_the_folder_that_its_card_names(box):
    box.write("notes/deep/a.txt", "a\n")
    box.write("diary.txt", "mine\n")
    said = box.attempt("find . | sort", "notes")["said"]
    assert said.split() == [".", "./notes", "./notes/deep", "./notes/deep/a.txt"]


def test_what_stays_out_of_the_copy_is_named_but_for_private_files(box):
    for path in "a.txt", "private/tax", ".DS_Store", ".git/config", "deep/.GIT/config":
        box.write(path, "x")
    (box.root / "link").symlink_to("a.txt")
    os.mkfifo(box.root / "pipe")
    reply = ask(box.root, "fits", box.copy, path=".")
    assert reply == {"ok": True, "text": ".", "left": [".git", "deep/.GIT", "link", "pipe"]}
    assert not any(box.copy.iterdir())  # so far it is only a question
    assert sorted(box.attempt("find . -type f")["said"].split()) == ["./a.txt"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read every file")
def test_a_file_that_cannot_be_read_is_named_and_does_not_stop_the_command(box):
    box.write("a.txt", "a\n")
    box.write("closed", "x", 0)
    assert ask(box.root, "fits", box.copy, path=".")["left"] == ["closed"]
    assert box.attempt("cat a.txt")["said"] == "a\n"


@pytest.mark.parametrize("name", ["private", "Private"])
def test_the_folder_that_private_leads_to_is_not_in_the_copy(box, name):
    box.write("diary/pin", "CANARY\n")
    (box.root / name).symlink_to("diary")
    assert "CANARY" not in box.attempt("cat diary/pin private/pin Private/pin; true")["said"]
    assert ask(box.root, "fits", box.copy, path="diary")["text"] == runner.CLOSED


@pytest.mark.parametrize("files, size, fits", [(1, 800, True), (1, 801, False), (8, 1, True), (9, 1, False)])
def test_a_folder_that_would_fill_the_copy_is_refused_before_there_is_a_card(box, monkeypatch, files, size, fits):
    for number in range(files):
        box.write(f"photos/{number}", "x" * size)
    monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(f_blocks=1000, f_frsize=1, f_files=10))
    reply = ask(box.root, "fits", box.copy, path="photos")
    assert reply["ok"] == fits
    if not fits:
        assert reply["text"].startswith('Refused: "photos" is too large to copy for a command')
        assert reply["text"].endswith('Name a smaller folder, or the owner can make more room: see "Limits" in the '
                                      'README.')


@pytest.mark.parametrize("command", [
    "mkdir -p a/b; touch a/b/c; chmod 000 a/b a", "chmod 000 .", "ln -s ../outside out",
    "n=$(printf %200s | tr ' ' x); for i in 1 2 3 4 5 6 7 8; do mkdir $n && cd $n; done"])
def test_nothing_that_a_command_leaves_in_the_copy_is_there_for_the_next_one(box, command):
    (box.base / "outside").mkdir(0o500)
    box.attempt(command)
    assert box.copy.is_dir() and not any(box.copy.iterdir())
    assert (box.base / "outside").stat().st_mode & 0o777 == 0o500  # a link in the copy does not lead there
    assert box.attempt("ls -A; echo works > new")["said"] == ""


# What a command changed.


def test_a_set_has_both_sides_of_each_change(box):
    box.write("notes.txt", "one\n", 0o600)
    box.write("same.txt", "same\n")
    assert box.changes("echo two >> notes.txt; touch same.txt; mkdir -m 700 new; printf '\\377\\000' > new/pic") == [
        {"path": "new", "old": None, "new": {"mode": 0o700, "sha256": "folder", "size": 0}},
        {"path": "new/pic", "old": None, "new": {
            "mode": 0o644, "sha256": hashlib.sha256(b"\xff\0").hexdigest(), "size": 2, "base64": "/wA="}},
        {"path": "notes.txt", "old": text_side("one\n", 0o600), "new": text_side("one\ntwo\n", 0o600)}]


def test_a_command_alone_changes_nothing_in_the_workspace(box):
    box.write("a/b.txt", "b\n")
    box.write("run.sh", "ls\n")
    was = everything(box.root)
    assert box.changes("rm -r a; chmod 755 run.sh; echo x > x; mkdir c")
    assert everything(box.root) == was


def test_a_deleted_duplicate_is_named_with_the_file_that_still_has_its_content(box):
    for name in "a.jpg", "b.jpg", "c.jpg":
        box.write(name, b"\0photo")
    side = {"mode": 0o644, "sha256": hashlib.sha256(b"\0photo").hexdigest(), "size": 6, "from": "a.jpg"}
    assert box.changes("rm b.jpg c.jpg") == [{"path": path, "old": side, "new": None} for path in ("b.jpg", "c.jpg")]


@pytest.mark.parametrize("command, path", [
    ("cp x ABOUT.md", "ABOUT.md"), ("mv x about.md", "about.md"), ("mv x .bashrc", ".bashrc"),
    ("mkdir .ssh; cp x .ssh/config", ".ssh/config"), ("cp x run; chmod 755 run", "run")])
def test_a_set_carries_the_text_of_what_can_run_or_is_read_by_itself(box, command, path):
    box.write("x", "text\n")
    new = {entry["path"]: entry["new"] for entry in box.changes(command)}[path]
    assert (new["from"], new["text"]) == ("x", "text\n")


def test_a_set_has_a_limit_and_what_only_moves_does_not_count(box, monkeypatch):
    monkeypatch.setattr(runner, "SET_BYTES", 100)
    box.write("a.jpg", b"\0" + b"x" * 500)
    assert len(box.changes("mkdir b; mv a.jpg b/a.jpg; cp b/a.jpg c.jpg")) == 4
    reply = box.attempt("printf %60s > one; printf %60s > two; echo said")
    assert reply["text"] == "The changes are too large to be shown and kept. Do it in smaller steps."
    assert reply["changes"] == [] and reply["said"] == "said\n"


IS_THERE = " is in the workspace already, and it was not in the copy. Take another name, or a folder that holds it."


@pytest.mark.parametrize("command, folder, why", [
    ("mkdir private; echo x > private/x", ".", runner.CLOSED),
    ("mkdir PRIVATE; mv a.txt PRIVATE/a.txt", ".", runner.CLOSED),
    ("echo x > .doudou-x", ".", "Refused: names that begin with .doudou- are Doudou's own."),
    ("mkdir .git; echo x > .git/config", ".", "A command cannot change .git."),
    ("mkdir -p b/.GIT/hooks; echo x > b/.GIT/hooks/x", ".", "A command cannot change .git."),
    ("echo x > link", ".", '"link"' + IS_THERE),
    ("echo x > a.txt", "notes", '"a.txt"' + IS_THERE)])
def test_a_change_at_a_place_that_is_closed_or_was_not_copied_is_refused_before_there_is_a_card(
        box, command, folder, why):
    box.write("a.txt", "a\n")
    box.write("notes/b.txt", "b\n")
    box.write("private/tax", "CANARY")
    (box.root / "link").symlink_to("private/tax")
    was = everything(box.root)
    reply = box.attempt(f"{command}; echo said", folder)
    assert (reply["text"], reply["changes"], reply["said"]) == (why, [], "said\n")
    assert everything(box.root) == was


def test_a_copy_that_cannot_be_read_any_more_does_not_look_like_all_deleted(box):
    box.write("a.txt", "a\n")
    assert box.attempt("chmod 000 .")["changes"] == []


def test_a_file_with_a_hole_is_refused_by_its_size_and_not_read(box, monkeypatch):
    def make(copy):
        with open(copy / "big", "wb") as file:
            file.truncate(4 << 30)
        monkeypatch.setattr(os, "statvfs", lambda path: SimpleNamespace(f_blocks=1000, f_frsize=1, f_files=10))
        monkeypatch.setattr(runner, "describe", lambda *_: pytest.fail("it was read"))
    assert box.attempt(make)["text"] == "The command made files that are too large."


def test_a_path_that_is_too_long_for_a_card_is_refused(box):
    command = "n=$(printf %200s | tr ' ' x); for i in 1 2 3 4 5 6; do mkdir $n && cd $n; done"
    assert box.attempt(command)["text"] == "A path is longer than 1000 bytes."


def test_nothing_can_be_kept_if_the_owner_changes_a_file_while_the_command_runs(box):
    def both(copy):
        (copy / "notes.txt").write_text("command\n")
        (box.root / "notes.txt").write_text("owner\n")
    box.write("notes.txt", "one\n")
    reply = box.attempt(both)
    assert reply["text"] == '"notes.txt" changed while the command ran, so nothing can be kept.'
    assert reply["changes"] == [] and (box.root / "notes.txt").read_text() == "owner\n"


def test_the_shell_cannot_say_what_changed(box, monkeypatch):
    """What it answers can come from the command. The runner looks for itself."""
    answer = {"code": 0, "stopped": "", "said": "", "total": 0, "ok": None, "text": "x", "links": ["x"],
              "rights": ["x"], "changes": [{"path": "a", "old": None, "new": text_side("x", 0o644)}]}
    monkeypatch.setattr(runner, "ask_shell", lambda path, command, gone: answer)
    assert ask(box.root, "try", box.copy, command="", target=".") == {
        "code": 0, "stopped": "", "said": "", "total": 0, "ok": True, "text": "", "links": [], "rights": [],
        "changes": []}


def test_a_folder_whose_permissions_a_command_changed_is_named(box):
    box.write("taxes/2025.txt", "x\n")
    box.write("shut/deep/a.txt", "a\n")
    (box.root / "shut").chmod(0o500)  # the copy is open to the command, and that is no change
    was = everything(box.root)
    for command, named in {"chmod 700 taxes": ["taxes"], "chmod 700 . shut/deep": [".", "shut/deep"], "true": [],
                           "rm -r taxes; mkdir -m 700 new; chmod 700 shut": []}.items():
        assert box.attempt(command)["rights"] == named
    reply = box.attempt("chmod -R go= taxes")
    assert reply["rights"] == ["taxes"] and [entry["path"] for entry in reply["changes"]] == ["taxes/2025.txt"]
    assert everything(box.root) == was
    (box.root / "shut").chmod(0o700)  # or nobody could delete it


# Keep, and the way back.


def fill(box):
    """The files that JOB works on."""
    for number in range(3):
        box.write(f"photos/{number}.jpg", b"\xff\0 photo %d" % number)
    (box.root / "photos").chmod(0o700)
    for path, text in {"notes.txt": "one\n", "old.txt": "gone soon\n", "same": "S\n", "twin": "S\n", "third": "S\n",
                       "sub/x": "X\n"}.items():
        box.write(path, text)


# A command with every kind of change: files that move, go, come, are copied and changed, a folder that goes and one
# that comes, a folder that becomes a file and a file that becomes a folder.
JOB = ("mkdir -p 2026/a; mv photos/* 2026/a/; rmdir photos; echo two >> notes.txt; rm old.txt twin; cp third copy; "
       "rm sub/x; rmdir sub; echo now a file > sub; rm same; mkdir same; echo in > same/x; mkdir -p new/empty")
PLACES = "2026", "2026/a", "new", "new/empty", "same"  # the folders after it


def test_a_kept_set_gives_what_the_command_left_and_its_undo_gives_the_first_state(box):
    fill(box)
    was, changes = everything(box.root), box.changes(JOB)
    assert change(box.root, changes) == {"ok": True, "text": "Done."}
    now = everything(box.root)
    assert {path for path, (_, content) in now.items() if content is None} == set(PLACES)
    assert {path: content for path, (_, content) in now.items() if content is not None} == {
        "2026/a/0.jpg": b"\xff\0 photo 0", "2026/a/1.jpg": b"\xff\0 photo 1", "2026/a/2.jpg": b"\xff\0 photo 2",
        "copy": b"S\n", "notes.txt": b"one\ntwo\n", "same/x": b"in\n", "sub": b"now a file\n", "third": b"S\n"}
    assert change(box.root, swapped(changes))["ok"]
    assert everything(box.root) == was


def test_a_file_that_moves_stays_the_same_file(box):
    box.write("a.jpg", b"\0photo")
    os.utime(box.root / "a.jpg", (1e9, 1e9))
    was = (box.root / "a.jpg").stat()
    assert change(box.root, box.changes("mkdir b; mv a.jpg b/c.jpg"))["ok"]
    now = (box.root / "b/c.jpg").stat()
    assert (now.st_ino, now.st_mtime, now.st_nlink) == (was.st_ino, 1e9, 1)


@pytest.mark.parametrize("command", [
    "mv a t; mv b a; mv t b", "mv IMG.JPG img.jpg", "mv a t; mkdir a; mv t a/b", "rm -r d; echo x > d",
    "mv d/a t; rm -r d; mv t d", "rm d/a", "rm -r d", "rmdir empty", "rm -r *", "chmod 755 a; chmod 600 b"])
def test_every_kept_set_can_be_undone(box, command):
    for path, text in {"a": "A\n", "b": "B\n", "IMG.JPG": "I\n", "d/a": "D\n"}.items():
        box.write(path, text)
    (box.root / "d").chmod(0o700)
    (box.root / "empty").mkdir(0o700)
    was, changes = everything(box.root), box.changes(f"{command}; find . > ../left")
    left = {line[2:] for line in (box.base / "left").read_text().splitlines()} - {""}
    assert change(box.root, changes)["ok"]
    assert everything(box.root).keys() == left and box.root.is_dir()
    assert change(box.root, swapped(changes))["ok"]
    assert everything(box.root) == was


NAMES = [folder + name for folder in ("a", "b/", "b/c/", "d/", "d/e/") for name in "xyz"]


def anything(copy, dice):
    """What a command could do: a few steps that chance picks."""
    for _ in range(dice.randint(1, 8)):
        paths = sorted(copy.rglob("*"))
        file, folder = (dice.choice(some) if some else None for some in (
            [path for path in paths if path.is_file()], [path for path in paths if path.is_dir()]))
        to = copy / dice.choice([*NAMES, "new/deep/x", "Q"])
        free = not to.exists() and not any(parent.is_file() for parent in to.parents)
        step = dice.choice(["delete", "move", "write", "chmod", "copy", "delete all", "make", "to folder", "to file"])
        if step == "make" and free:
            to.mkdir(parents=True)
        elif step == "delete all" and folder:
            shutil.rmtree(folder)
        elif step == "to file" and folder:
            shutil.rmtree(folder)
            folder.write_text("now a file")
        elif not file:
            continue
        elif step == "delete":
            file.unlink()
        elif step in ("move", "copy") and free:
            to.parent.mkdir(parents=True, exist_ok=True)
            (os.rename if step == "move" else shutil.copy)(file, to)
        elif step == "write":
            file.write_bytes(dice.choice([b"three\n", b"one\n", b"\0bin"]))
        elif step == "chmod":
            file.chmod(dice.choice([0o644, 0o700]))
        elif step == "to folder":
            file.unlink()
            file.mkdir()
            (file / "in").write_text("now a folder")


@pytest.mark.parametrize("number", range(24))  # the same number gives the same set
def test_any_set_comes_in_as_the_command_left_it_and_can_be_undone(box, number):
    dice, left = random.Random(number), {}
    for name in dice.sample(NAMES, dice.randint(1, 9)):
        box.write(name, dice.choice([b"one\n", b"two\n", b"\0bin", b"\0other"]), dice.choice([0o644, 0o600, 0o755]))
    (box.root / "empty").mkdir()
    for path in sorted(box.root.rglob("*")):
        if path.is_dir():
            path.chmod(dice.choice([0o755, 0o700]))
    was = everything(box.root)

    def command(copy):
        anything(copy, dice)
        left.update(everything(copy))
    changes = box.changes(command)
    assert everything(box.root) == was
    assert change(box.root, changes)["ok"]
    now = everything(box.root)
    assert now.keys() == left.keys()
    assert all(now[path] == left[path] for path in left if left[path][1] is not None)  # so, all files
    assert check(box.root, changes)["text"] == ("new" if changes else "old")
    assert change(box.root, swapped(changes))["ok"]
    assert everything(box.root) == was


def test_new_folders_get_the_permissions_that_the_card_shows(box):
    changes = box.changes("mkdir -m 700 safe; mkdir open; chmod 755 open; touch safe/x")
    assert change(box.root, changes)["ok"]
    assert everything(box.root)["safe"][0] == 0o700 and everything(box.root)["open"][0] == 0o755
    write = [{"path": "a/b/c.txt", "old": None, "new": text_side("c\n", 0o644)}]  # what write_file asks for
    assert change(box.root, write)["ok"]
    assert everything(box.root)["a"][0] == everything(box.root)["a/b"][0] == 0o755


@pytest.mark.parametrize("rights, comes", [("555", 0o755), ("500", 0o700)])
def test_a_new_folder_that_nobody_may_write_to_comes_in_and_can_be_undone(box, rights, comes):
    box.write("a.md", "one\n")
    was = everything(box.root)
    changes = box.changes(f"mkdir final; cp a.md final; chmod a-w final/a.md; chmod {rights} final")
    assert changes[0]["path"] == "final" and changes[0]["new"]["mode"] == comes  # what the card shows
    assert change(box.root, changes)["ok"]
    assert everything(box.root) == {**was, "final": (comes, None), "final/a.md": (0o444, b"one\n")}
    assert change(box.root, swapped(changes))["ok"] and everything(box.root) == was


def test_a_folder_that_only_the_owner_can_open_is_not_open_to_others_after_a_move(box):
    box.write("bank/1.pdf", b"\0")
    (box.root / "bank").chmod(0o700)
    assert change(box.root, box.changes("mv bank finance"))["ok"]
    assert everything(box.root)["finance"][0] == 0o700


def test_a_folder_that_still_holds_something_stays(box):
    """A link was not in the copy, so the command could not delete it, and no card named it."""
    box.write("notes/a.txt", "a\n")
    (box.root / "notes/link").symlink_to("a.txt")
    was = everything(box.root)
    changes = box.changes("rm -r notes")
    assert change(box.root, changes)["ok"]
    assert sorted(everything(box.root)) == ["notes", "notes/link"]
    assert check(box.root, changes)["text"] == "new"
    assert change(box.root, swapped(changes))["ok"]
    assert everything(box.root) == was


@pytest.mark.parametrize("path, act", [
    ("inbox", lambda folder: folder.rmdir()), ("inbox", lambda folder: folder.chmod(0o700)),
    ("archive", lambda folder: folder.chmod(0o700))])
def test_undo_goes_by_the_files_and_not_by_what_became_of_a_folder(box, path, act):
    box.write("a.md", "one\n")
    was = everything(box.root)
    back = swapped(box.changes("mkdir inbox archive; mv a.md archive"))
    assert change(box.root, swapped(back))["ok"]
    act(box.root / path)
    now = everything(box.root)
    assert check(box.root, back) == {"ok": True, "text": "old", "see": ""}  # so there is a card
    real = runner.move

    def move(root, path, here, name, back):  # the disk refuses the last step
        if name.startswith("new") and back:
            raise OSError(errno.ENOSPC, "No space left on device")
        real(root, path, here, name, back)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runner, "move", move)
        assert not change(box.root, back)["ok"]
    assert everything(box.root) == now  # with the permissions that the owner gave it, and without what is gone
    assert change(box.root, back)["ok"] and everything(box.root) == was


def test_what_finder_notes_about_a_folder_stops_nothing(box):
    box.write("photos/1.jpg", b"\0")
    box.write("photos/.DS_Store", "view")
    changes = box.changes("mkdir all; mv photos/* all; rmdir photos")
    assert [entry["path"] for entry in changes] == ["all", "all/1.jpg", "photos", "photos/1.jpg"]
    box.write("photos/.DS_Store", "another view")  # the owner looked into the folder while the card waited
    assert change(box.root, changes)["ok"]
    assert sorted(everything(box.root)) == ["all", "all/1.jpg"]


# What is refused. Then every file is as before.


@pytest.mark.parametrize("path, act", [
    ("notes.txt", lambda root: (root / "notes.txt").write_text("saved\n")),
    ("notes.txt", lambda root: (root / "notes.txt").chmod(0o600)),
    ("notes.txt", lambda root: (root / "notes.txt").unlink()),
    ("old.txt", lambda root: (root / "old.txt").write_text("still of use\n")),
    ("sub/new.txt", lambda root: ((root / "sub").mkdir(), (root / "sub/new.txt").write_text("mine\n"))),
    ("sub", lambda root: (root / "sub").write_text("mine\n"))])
def test_a_set_is_refused_as_a_whole_if_one_file_is_not_as_the_card_showed_it(box, path, act):
    box.write("a.txt", "a\n")
    box.write("notes.txt", "one\n")
    box.write("old.txt", "old\n")
    changes = box.changes("echo x > a.txt; echo x > notes.txt; rm old.txt; mkdir sub; echo x > sub/new.txt")
    act(box.root)
    was = everything(box.root)
    reply = change(box.root, changes)
    assert not reply["ok"] and everything(box.root) == was
    if path != "sub":  # a file where a folder has to be: the disk says no
        assert reply["text"] == f'{NOT_AS_SHOWN}"{path}"'


@pytest.mark.parametrize("act", [lambda file: file.write_text("cropped"), lambda file: file.unlink()])
def test_a_file_that_is_still_in_another_one_goes_only_while_that_one_has_it(box, act):
    """The card says 'still in "a.jpg"', and the set does not carry the content. So it would be lost for good."""
    box.write("a.jpg", b"\0photo")
    box.write("a (1).jpg", b"\0photo")
    changes = box.changes("rm 'a (1).jpg'")
    act(box.root / "a.jpg")
    was = everything(box.root)
    assert change(box.root, changes) == {"ok": False, "text": f'{NOT_AS_SHOWN}"a.jpg"'}
    assert everything(box.root) == was


def test_undo_of_a_copy_is_refused_if_the_first_file_has_changed_since(box):
    box.write("notes.md", "monday\n")
    changes = box.changes("cp notes.md notes.bak")
    assert change(box.root, changes)["ok"]
    box.write("notes.md", "wednesday\n")
    assert check(box.root, swapped(changes))["see"] == "notes.md"  # so /undo can say it before there is a card
    assert change(box.root, swapped(changes)) == {"ok": False, "text": f'{NOT_AS_SHOWN}"notes.md"'}
    assert (box.root / "notes.bak").read_text() == "monday\n"


def test_duplicates_can_go_in_the_same_set_that_moves_the_one_that_stays(box):
    for name in "a", "b", "c":
        box.write(name, b"\0photo")
    was = everything(box.root)
    changes = box.changes("rm b c; mkdir d; mv a d/a")
    assert change(box.root, changes)["ok"] and contents(box.root) == [None, b"\0photo"]
    assert change(box.root, swapped(changes))["ok"] and everything(box.root) == was


@pytest.mark.parametrize("path", ["../x", "a/../../x", "{base}/x", "out/x", "link", "a/./x", "a//x", "", ".",
                                  "private/x", "PRIVATE/x", "way/x", ".doudou-1/x", ".doudou-1"])
def test_no_set_reaches_a_place_that_is_closed_or_outside(box, path):
    box.write("a/b", "b\n")
    box.write("private/tax", "CANARY")
    (box.base / "file").write_text("outside")
    for name, target in {"out": "..", "link": "../file", "way": "private"}.items():
        (box.root / name).symlink_to(target)
    was = everything(box.base)
    path = path.format(base=box.base)
    assert change(box.root, [{"path": path, "old": None, "new": text_side("x", 0o644)}])["ok"] is False
    assert everything(box.base) == was


def test_no_set_takes_a_content_out_of_the_private_folder(box):
    box.write("private/tax", "CANARY")
    side = {key: value for key, value in text_side("CANARY", 0o644).items() if key != "text"}
    out = [{"path": "tax", "old": None, "new": {**side, "from": "private/tax"}}]
    assert change(box.root, out) == {"ok": False, "text": runner.CLOSED}
    assert not (box.root / "tax").exists()
    assert change(box.root, out, private=True)["ok"] and (box.root / "tax").read_text() == "CANARY"


def test_no_change_goes_through_a_folder_that_became_a_link(box):
    box.write("notes/a.txt", "one\n")
    changes = box.changes("echo two > notes/a.txt")
    (box.root / "notes").rename(box.base / "elsewhere")
    (box.root / "notes").symlink_to(box.base / "elsewhere")
    assert change(box.root, changes) == {"ok": False, "text": 'Refused: "notes/a.txt" leads through a link.'}
    assert (box.base / "elsewhere/a.txt").read_text() == "one\n"


def test_a_content_that_is_not_the_one_of_its_hash_does_not_come_in(box):
    side = {**text_side("shown\n", 0o644), "text": "other\n"}
    assert change(box.root, [{"path": "a.txt", "old": None, "new": side}])["ok"] is False
    assert not everything(box.root)


# All or nothing, whatever happens in between.


@contextlib.contextmanager
def after_each_step(act):
    """Call act(1), act(2) and so on, after each call that moves, makes or removes something on the disk."""
    numbers, busy = itertools.count(1), []

    def counted(real):
        def step(*args, **options):
            result = real(*args, **options)
            if not busy:  # not for what act does itself
                busy.append(True)
                try:
                    act(next(numbers))
                finally:
                    busy.clear()
            return result
        return step

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "fsync", lambda file: None)  # it takes long, and no program sees a difference
        for name in STEPS:
            patch.setattr(os, name, counted(getattr(os, name)))
        yield


@pytest.fixture(params=["keep", "undo"])
def job(box, request):
    """The set of JOB, or the way back from it. With the states before and after it, and with new(), which makes a
    workspace that is ready for it."""
    fill(box)
    changes = box.changes(JOB)
    if request.param == "undo":
        assert change(box.root, changes)["ok"]
        changes = swapped(changes)
    before, start = everything(box.root), copy_of(box.root, box.base / "start")
    assert change(box.root, changes)["ok"]
    numbers = itertools.count()
    return SimpleNamespace(changes=changes, before=before, after=everything(box.root), base=box.base,
                           new=lambda: copy_of(start, box.base / f"new{next(numbers)}"))


def test_if_the_power_goes_at_any_step_the_next_start_finds_all_or_nothing(job):
    """What is on the disk after a step is what a start would find if the runner had ended there."""
    root, found = job.new(), []
    with after_each_step(lambda number: found.append(copy_of(root, job.base / f"found{number}"))):
        assert change(root, job.changes)["ok"]
    sides = []
    for folder in found:
        reply = check(folder, job.changes)
        sides.append(reply["text"])
        assert reply["ok"] and everything(folder) == {"old": job.before, "new": job.after}[reply["text"]]
    assert sides == sorted(sides, reverse=True) and {*sides} == {"old", "new"}  # first the one, then the other


def test_if_the_power_goes_while_a_change_is_taken_back_the_next_start_goes_on_with_it(job):
    late, root, found = "copy" if "copy" in job.after else "twin", job.new(), []
    (root / late).write_text("mine\n")  # so this new file cannot come in, and what came in before it has to go back
    was = everything(root)
    with after_each_step(lambda number: found.append(copy_of(root, job.base / f"found{number}"))):
        assert change(root, job.changes) == {"ok": False, "text": f'{NOT_AS_SHOWN}"{late}"'}
    assert everything(root) == was
    for folder in found:
        assert check(folder, job.changes)["ok"] and everything(folder) == was


def test_if_the_runner_is_told_to_stop_at_any_step_it_leaves_all_or_nothing(job):
    """The signal ends it by an exception, as runner.py sets it up. So it can still take the change back itself."""
    for last in itertools.count(1):
        root = job.new()

        def stop(number):
            if number == last:
                raise SystemExit(1)
        try:
            with after_each_step(stop):
                assert change(root, job.changes)["ok"], last
            break  # there are no more steps
        except SystemExit:
            now = everything(root)
        assert {path: what for path, what in now.items() if ".doudou-" not in path} in (job.before, job.after), last
        assert check(root, job.changes)["ok"] and everything(root) in (job.before, job.after), last
    assert last > 20


def test_if_the_disk_refuses_any_of_the_moves_nothing_is_changed(job):
    real = os.rename
    for last in itertools.count(1):
        root, numbers = job.new(), itertools.count(1)

        def rename(*args, **options):
            if next(numbers) == last:
                raise OSError(errno.ENOSPC, "No space left on device")
            real(*args, **options)
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(os, "rename", rename)
            reply = change(root, job.changes)
        if reply["ok"]:
            break  # there are no more moves
        assert reply["text"] == "Failed: No space left on device. Nothing was changed."
        assert everything(root) == job.before, last
    assert last > 10


def test_a_disk_without_hard_links_gets_the_same_files(job, monkeypatch):
    def link(*args, **options):
        raise OSError(errno.ENOTSUP, "Operation not supported")
    monkeypatch.setattr(os, "link", link)
    root = job.new()
    assert change(root, job.changes)["ok"] and everything(root) == job.after


def saves_the_note(root):
    (root / "notes.txt").write_text("MINE")
    return "notes.txt"


def saves_a_photo(root):
    for path in "photos/1.jpg", "2026/a/1.jpg":
        if (root / path).exists():
            (root / path).write_text("MINE")
            return path


def puts_a_file_there(root):
    for path in "copy", "old.txt":  # one is new in the set, the other in its undo
        if not (root / path).exists():
            (root / path).write_text("MINE")
            return path


@pytest.mark.parametrize("act", [saves_the_note, saves_a_photo, puts_a_file_there])
def test_what_the_owner_saves_while_a_change_comes_in_is_never_lost(job, act):
    """After any step. His file stays as he saved it, and the rest is as before or as after."""
    for last in itertools.count(1):
        root, saved, steps = job.new(), [], []

        def save(number):
            steps.append(number)
            if number == last:
                saved.append(act(root))
        with after_each_step(save):
            reply = change(root, job.changes)
        if len(steps) < last:
            break  # there are no more steps
        now, (his,) = everything(root), saved
        assert not his or now[his][1] == b"MINE", (last, reply)
        if reply["ok"] is None:  # the version before his cannot go back to its place, and is not thrown away
            assert job.before[his][1] in contents(root), last
        else:
            whole = job.after if reply["ok"] else job.before
            assert {**now, his: 0} == {**whole, his: 0}, (last, reply)
    assert last > 20


def test_what_the_owner_saves_while_a_change_is_taken_back_is_never_lost(box, monkeypatch):
    box.write("b.txt", "one\n")
    changes, real = box.changes("echo new > a.txt; echo two > b.txt"), os.rename

    def rename(old, new, **options):
        if old == "new1":  # b.txt cannot come in, so a.txt has to go again
            raise OSError(errno.EIO, "Input/output error")
        if new == "new0":  # he saves it at the last moment before that
            (box.root / "a.txt").write_text("mine\n")
        real(old, new, **options)
    monkeypatch.setattr(os, "rename", rename)
    assert not change(box.root, changes)["ok"]
    assert (box.root / "a.txt").read_text() == "mine\n" and (box.root / "b.txt").read_text() == "one\n"


def test_everything_is_on_the_disk_before_the_first_file_moves(box, monkeypatch):
    """Else a power cut could leave an empty file in place of the old one."""
    box.write("a.txt", "one\n")
    changes, events, sync, rename = box.changes("echo two > a.txt; echo new > b.txt"), [], os.fsync, os.rename
    monkeypatch.setattr(os, "fsync", lambda file: (events.append(os.fstat(file).st_ino), sync(file)))
    monkeypatch.setattr(os, "rename", lambda old, new, **more: (events.append(new), rename(old, new, **more)))
    assert change(box.root, changes)["ok"]
    before = events[:events.index("old0")]
    assert {(box.root / name).stat().st_ino for name in ("a.txt", "b.txt")} < set(before)
    for name in "steps", "done":  # the folder that holds this name
        assert isinstance(events[events.index(name) + 1], int)
    assert "steps" in before


# After a crash, and the folders that files wait in.


def test_check_says_which_side_is_in_place_and_names_the_first_other_file(box):
    box.write("a.txt", "one\n")
    changes = box.changes("echo two > a.txt; echo new > b.txt")
    assert check(box.root, changes) == {"ok": True, "text": "old", "see": ""}
    assert change(box.root, changes)["ok"]
    assert check(box.root, changes) == {"ok": True, "text": "new", "see": "a.txt"}
    assert check(box.root, swapped(changes)) == {"ok": True, "text": "old", "see": ""}  # as /undo asks it
    box.write("b.txt", "more\n")
    assert check(box.root, changes) == {"ok": True, "text": "neither", "see": "a.txt"}
    assert check(box.root, swapped(changes)) == {"ok": True, "text": "neither", "see": "b.txt"}


def test_check_goes_by_the_folders_if_a_set_has_no_file(box):
    changes = box.changes("mkdir -p a/b")
    assert check(box.root, changes)["text"] == "old"
    assert change(box.root, changes)["ok"] and check(box.root, changes)["text"] == "new"


def test_a_file_that_cannot_go_back_now_goes_back_once_its_place_is_free(box):
    box.write("a.txt", "a\n")
    box.write("b.txt", "b\n")
    was, cut = everything(box.root), box.base / "cut"
    changes = box.changes("echo 2 > a.txt; echo 2 > b.txt")
    folder = runner.waiting_folder(changes)

    def cut_off(number):
        if (box.root / folder / "old1").exists() and not cut.exists():  # both are out, and no new one is in
            copy_of(box.root, cut)
    with after_each_step(cut_off):
        assert change(box.root, changes)["ok"]
    (cut / "a.txt").write_text("mine\n")
    for _ in range(2):  # and it does not give up after the first time
        reply = check(cut, changes)
        assert reply["ok"] is None and reply["text"].startswith("Not finished") and f"{folder}/" in reply["text"]
        assert (cut / "a.txt").read_text() == "mine\n" and (cut / "b.txt").read_text() == "b\n"
        assert (cut / folder / "old0").read_text() == "a\n"
    (cut / "a.txt").unlink()
    assert check(cut, changes) == {"ok": True, "text": "old", "see": ""}
    assert everything(cut) == was


def test_a_waiting_folder_that_came_with_the_workspace_is_named_and_never_touched(box):
    """It can come from somebody else, with a list of steps that would move files."""
    box.write("a.txt", "one\n")
    evil = ".doudou-0123456789abcdef"
    (box.root / evil).mkdir(0o700)
    box.write(f"{evil}/old0", "x")
    box.write(f"{evil}/steps", json.dumps([[{"path": "z", "old": text_side("x", 0o644), "new": None}], []]))
    was, changes = everything(box.root), box.changes("rm a.txt; echo new > b.txt")
    assert ask(box.root, "start") == {"ok": True, "text": f'"{evil}"'}
    assert check(box.root, changes)["text"] == "old" and everything(box.root) == was
    assert change(box.root, changes)["ok"] and change(box.root, swapped(changes))["ok"]
    assert everything(box.root) == was


def test_what_the_owner_named_like_that_is_not_taken_for_a_change_that_was_cut_off(box):
    box.write(".doudou-notes/a.txt", "a\n")  # Doudou's own is closed to others
    box.write(".doudou-list", "x")
    assert ask(box.root, "start") == {"ok": True, "text": ""}


# One disk can take several names for one file. A Mac does not mind capitals, and Linux does.


@pytest.fixture
def any_capitals(box):
    box.write("Notes/A.txt", "a\n")
    if not (box.root / "NOTES/a.TXT").exists():
        pytest.skip("on this disk, names in other capitals are other files")
    return box


def test_a_path_in_other_capitals_gets_the_name_that_its_folder_lists(any_capitals):
    assert ask(any_capitals.root, "look", path="notes/a.txt")["text"] == "Notes/A.txt"


def test_a_command_cannot_write_over_a_file_by_a_name_in_other_capitals(any_capitals):
    """The copy is on a disk of Linux, where both names can be there. In the workspace they are one file."""
    before = {"Notes/A.txt": {"mode": 0o644, "sha256": hashlib.sha256(b"a\n").hexdigest(), "size": 2}}
    with pytest.raises(runner.Refused, match="Notes/a.txt.* is in the workspace already"):
        runner.compare(any_capitals.root, any_capitals.copy, before,
                       {**before, "Notes/a.txt": {"mode": 0o644, "sha256": "0" * 64, "size": 1}})
