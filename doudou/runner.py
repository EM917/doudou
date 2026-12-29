"""The runner: the one part that touches the workspace. It reads files, and it brings in a set of changes, all of it or
nothing. It runs no command. For one, it copies a folder to where the shell can work on it (see shell.py), and tells
the daemon what is different then.

It is told the folders and the socket paths, and nothing else. This file uses the standard library alone and imports
nothing from the daemon, so the container image needs no other file. It does not decide what may happen: that is the
daemon's job. Without the last two paths it takes no commands.

Usage: python runner.py WORKSPACE SOCKET [COPY SHELL_SOCKET]
"""
import base64
import collections
import contextlib
import fcntl
import hashlib
import json
import os
import re
import select
import signal
import socket
import stat
import subprocess
import sys
import time
import unicodedata
from pathlib import Path

COMMAND_SECONDS, SHELL_SECONDS = 120, 300  # for a command, and until a fresh shell is there. A busy computer is slow
LAST_SECONDS = 30  # for the answer of a shell that was told to stop
OUTPUT_BYTES = 100_000  # most that a read returns; a cut is always marked
FILE_BYTES = 1_000_000  # largest file that is changed by its text
SET_BYTES = 30_000_000  # most that all contents in one set of changes may hold
PATH_BYTES = 1000  # longest path; a walk keeps one folder open for each level
NAME_BYTES = 255  # longest name in the copy. A Mac takes one of 255 characters, which can be more
FULL = 0.8  # of the copy's space, how much the files may take. The rest is for the command
PRIVATE = "private"  # this folder is closed to commands, and to cloud models
ASIDE = ".doudou-"  # begins the name of a folder in which files wait while changes are brought in
STEPS, DONE = "steps", "done"  # in it: what is being changed, until all of it is in place, and from then on
VIEW = ".DS_Store"  # what Finder on a Mac notes about a folder, and changes when somebody looks into it
A_FOLDER = {"mode": 0o755, "sha256": "folder", "size": 0}
CLOSED = "Refused: private/ is closed to commands and to every cloud model. Nothing was read or changed."
CHANGED = "Refused: the workspace is not as the card showed it. Nothing was read or changed. See "
FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
NEW = os.O_WRONLY | os.O_CREAT | os.O_EXCL


class Refused(Exception):
    pass


class Stuck(Exception):
    pass


def quote(path):
    return json.dumps(path, ensure_ascii=False)


# Reading.


def plain(name):
    return unicodedata.normalize("NFKC", name).casefold()


def checker(root, private):
    """Give a function that refuses a path in the private folder, however its name is written, and in the folders where
    files wait. If private/ is a link, the folder that it leads to is closed as well, and that can have any name."""
    closed = []
    for name in os.listdir(root):
        with contextlib.suppress(OSError):  # a link that leads nowhere
            if plain(name) == PRIVATE:
                closed.append(os.stat(root / name))

    def check_open(path):
        first = plain(path.split("/")[0])
        if first.startswith(ASIDE):
            raise Refused(f"Refused: names that begin with {ASIDE} are Doudou's own.")
        inside = first == PRIVATE
        for part in (*Path(path).parents, path) if closed else ():
            with contextlib.suppress(OSError):  # the path is new from here on
                its = os.stat(root / part)
                inside = inside or any(os.path.samestat(its, place) for place in closed)
        if inside and not private:
            raise Refused(CLOSED)

    return check_open


def as_listed(root, path):
    """The same path, with each name as its folder has it. On a Mac, other capitals or an umlaut typed in another way
    open the same file, and the cards and the records need one name for it."""
    here = root
    for part in Path(path).parts:
        with contextlib.suppress(OSError):
            if part not in (names := os.listdir(here)):
                its = os.lstat(here / part)
                part = next((name for name in names if os.path.samestat(its, os.lstat(here / name))), part)
        here /= part
    return str(here.relative_to(root))


def resolve(root, args):
    """Follow '..' and symlinks, and refuse what left the workspace, what is closed and what the card did not name."""
    check_open = checker(root, args.get("private", False))
    check_open(os.path.normpath(args["path"]))  # first, or another answer would tell that a link is in there
    target = Path(os.path.realpath(root / args["path"]))
    if not target.is_relative_to(root):
        raise Refused("Refused: the path is outside the workspace.")
    path = as_listed(root, str(target.relative_to(root)))
    check_open(path)
    if args.get("target", path) != path:
        raise Refused(CHANGED + quote(args["path"]))
    return path


@contextlib.contextmanager
def folder_of(root, path):
    """Open the folder of a path, one level at a time and following no symlink, so that a folder swapped for a link
    cannot lead outside. Gives the open folder and the name in it."""
    *folders, name = path.split("/")
    if {"", ".", ".."} & {*folders, name}:
        raise Refused("Refused: not a file.")
    here = os.open(root, FOLDER)
    try:
        for folder in folders:
            deeper = os.open(folder, FOLDER, dir_fd=here)
            os.close(here)
            here = deeper
        yield here, name
    finally:
        os.close(here)


def open_file(here, name):
    """Non-blocking, so that a named pipe cannot hang the runner."""
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=here)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Refused("Refused: not a regular file.")
    return open(fd, "rb")


def sync(folder):
    with contextlib.suppress(OSError):  # some file systems cannot do this for a folder
        os.fsync(folder)


def read(root, path):
    with folder_of(root, path) as (here, name), open_file(here, name) as file:
        data, size = file.read(OUTPUT_BYTES), os.fstat(file.fileno()).st_size
    if b"\0" in data:
        raise Refused("Refused: not a text file.")
    return data.decode("utf-8", "replace") + (
        f"\n[cut: the first {len(data)} of {size} bytes]" if size > len(data) else "")


# A file is described by {"mode", "sha256", "size"}, and None means that there is none. A set of changes is a list of
# {"path", "old", "new"}, sorted by path. There a file also has its content: "text", or "base64" if it is not text, or
# "from", a path where the other side has the same content. A folder has "folder" in place of the hash.


def describe(here, name):
    about = os.lstat(name, dir_fd=here)
    side = {"mode": about.st_mode & 0o777, "sha256": "folder" if stat.S_ISDIR(about.st_mode) else "", "size": 0}
    if stat.S_ISREG(about.st_mode):  # a link or a pipe keeps the "", and is like no other thing
        with open_file(here, name) as file:
            side |= {"sha256": hashlib.file_digest(file, "sha256").hexdigest(), "size": file.tell()}
    return side


def current(root, path):
    try:
        with folder_of(root, path) as (here, name):
            return describe(here, name)
    except (FileNotFoundError, NotADirectoryError):
        return None


def seen(root, path):
    """As current, but what cannot be read is like no other thing, as a link is. So it does not hold up the rest."""
    try:
        return current(root, path)
    except OSError:
        return {"mode": 0, "sha256": "", "size": 0}


def bare(side):
    return side and {key: side[key] for key in ("mode", "sha256", "size")}


def is_file(side):
    return bool(side) and side["sha256"] != "folder"


def with_content(root, path, side, elsewhere, room, stays=True):
    """Add the content to one side of a change. `room` holds how many bytes are left for the whole set. What is still
    elsewhere is named and not carried, but the card has to show a file that stays, and one that can run or is read
    without being asked for."""
    if not is_file(side):
        return side and current(root, path)  # a folder, with the permissions that it has
    if side["sha256"] in elsewhere:
        show = stays or side["mode"] & 0o111 or re.search(r"(^|/)\.|^about\.md$", path, re.IGNORECASE)
        side = {**side, "from": elsewhere[side["sha256"]]}
        if not show or side["size"] > FILE_BYTES:
            return side
    room[0] -= side["size"]
    if room[0] < 0:
        raise Refused("The changes are too large to be shown and kept. Do it in smaller steps.")
    with folder_of(root, path) as (here, name), open_file(here, name) as file:
        data = file.read(side["size"] + 1)
    if hashlib.sha256(data).hexdigest() != side["sha256"]:
        raise Refused(f"{quote(path)} changed while the command ran, so nothing can be kept.")
    with contextlib.suppress(UnicodeDecodeError):
        if b"\0" not in data:
            return {**side, "text": data.decode("utf-8")}
    return {**side, "base64": base64.b64encode(data).decode()}


def compare(root, copy, before, after):
    def places(files, others):  # if two paths have one content, take the one that the other side does not have
        return {files[path]["sha256"]: path for path in sorted(files, key=lambda path: (path not in others, path))}

    olds, news, room = places(before, after), places(after, before), [SET_BYTES]
    gone, paths, check_open = [path for path in before if path not in after], [], checker(root, False)
    for path in sorted(before.keys() | after.keys()):
        if before.get(path) == after.get(path):
            continue
        check_open(path)
        if ".git" in path.casefold().split("/"):  # what is in there can run when somebody uses git
            raise Refused("A command cannot change .git.")
        there = path not in before and os.path.lexists(root / path) and as_listed(root, path)
        if there == path and not is_file(after[path]) and not is_file(current(root, path)):
            continue  # a folder that is there and was not copied
        if there and there not in gone:
            raise Refused(f"{quote(path)} is in the workspace already, and it was not in the copy. Take another name, "
                          "or a folder that holds it.")
        paths.append(path)
    changes = [{"path": path, "old": with_content(root, path, before.get(path), news, room, path in after),
                "new": with_content(copy, path, after.get(path), olds, room, path in before)} for path in paths]
    for change in changes:
        if change["new"] and not is_file(change["new"]):
            change["new"]["mode"] |= 0o700  # or nothing could come into it, and no /undo could take that out again
    return changes


# The copy for a command.


def walk(top, leave_out=lambda *_: False, path=""):
    """Every entry below an open folder, a folder before what is in it, as (path, open folder, name, lstat)."""
    for name in sorted(os.listdir(top)):
        inner, about = f"{path}{name}", os.lstat(name, dir_fd=top)
        if leave_out(inner, name, about, top):
            continue
        if len(inner.encode()) > PATH_BYTES:  # or a ValueError, if a name is not UTF-8
            raise Refused(f"A path is longer than {PATH_BYTES} bytes.")
        yield inner, top, name, about
        if stat.S_ISDIR(about.st_mode):
            deeper = os.open(name, FOLDER, dir_fd=top)
            try:
                yield from walk(deeper, leave_out, f"{inner}/")
            finally:
                os.close(deeper)


def copy_file(file, to):
    """Copy an open file, with its mode and date, and describe it as it was read."""
    about, digest = os.fstat(file.fileno()), hashlib.sha256()
    with open(to, "wb") as new:
        while block := file.read(1 << 20):
            digest.update(block)
            new.write(block)
        new.flush()
        os.fchmod(to, about.st_mode & 0o777)
        os.utime(to, ns=(about.st_atime_ns, about.st_mtime_ns))
        return {"mode": about.st_mode & 0o777, "sha256": digest.hexdigest(), "size": new.tell()}


def copy_folder(folder, to):
    """With its permissions, because a command may give it another name, and the new one gets what the copy has."""
    os.mkdir(to)
    os.chmod(to, folder.st_mode & 0o777 | 0o700)


def make_copy(root, copy, folder, left, gone=None):
    """Copy what a command in this folder gets: all but the private folder, links, the history in .git, what cannot be
    read and what has too long a name. Return what each file was like, and add to `left` what stays out. Without
    `gone`, only see if there is room for all of it."""
    def leave_out(path, name, about, top):
        with contextlib.suppress(Refused):
            check_open(path)
            is_folder, printable = stat.S_ISDIR(about.st_mode), os.fsencode(path).decode("utf-8", "backslashreplace")
            if (is_folder or stat.S_ISREG(about.st_mode)) and printable == path and name.casefold() != ".git" and (
                    len(name.encode()) <= NAME_BYTES and name != VIEW
                    and os.access(name, os.R_OK | os.X_OK * is_folder, dir_fd=top)):
                return False
            if name != VIEW:
                left.append(printable)
        return True

    room, size, count, before, check_open = os.statvfs(copy), 0, 0, {}, checker(root, False)
    most, files = FULL * room.f_blocks * room.f_frsize, FULL * room.f_files
    for above in reversed((Path(folder), *Path(folder).parents)[:-1]):
        before[str(above)] = A_FOLDER
        if gone:
            copy_folder(os.stat(root / above), copy / above)
    with folder_of(root, "-" if folder == "." else f"{folder}/-") as (top, _):
        for path, here, name, about in walk(top, leave_out, "" if folder == "." else f"{folder}/"):
            size, count = size + about.st_size, count + 1
            if size > most or count > files:
                raise Refused(f"Refused: {quote(folder)} is too large to copy for a command, which gets at most "
                              f"{most / 1e6:.0f} MB and {files:.0f} files. Name a smaller folder, or the owner can "
                              'make more room: see "Limits" in the README.')
            if gone and gone():
                raise Refused("Stopped.")
            if stat.S_ISDIR(about.st_mode):
                before[path] = A_FOLDER
                if gone:
                    copy_folder(about, copy / path)
            elif gone:
                with open_file(here, name) as file:
                    before[path] = copy_file(file, os.open(copy / path, NEW, 0o600))
    return before


def scan(copy):
    """What is in the copy after the command: its files and folders, and the names of links and the like. These can be
    made to do harm, so go by the sizes first."""
    room, size, after, links, top = os.statvfs(copy), 0, {}, [], os.open(copy, FOLDER)
    try:
        for path, here, name, about in walk(top, lambda path, name, *_: name == VIEW):
            size += about.st_size
            if size > room.f_blocks * room.f_frsize:  # files with holes
                raise Refused("The command made files that are too large.")
            if stat.S_ISREG(about.st_mode) or stat.S_ISDIR(about.st_mode):
                after[path] = A_FOLDER if stat.S_ISDIR(about.st_mode) else describe(here, name)
            else:
                links.append(path)
    finally:
        os.close(top)
    return after, links


def empty(folder, all_of_it=True):
    """With programs that go down one level at a time, because a command can make a path of any length. Only a command
    that has not ended can hinder them, by making new files."""
    with contextlib.suppress(AttributeError, OSError):  # only Linux has these
        for name in os.listxattr(folder):  # text, or rights for each new folder in it, for the next command to find
            with contextlib.suppress(OSError):  # those of the system stay
                os.removexattr(folder, name)
    subprocess.run(["chmod", "-R", "u+rwX", folder], stderr=subprocess.DEVNULL)
    subprocess.run(["find", folder, "-mindepth", "1", "-delete"], check=all_of_it)


def check_ended(folder):
    """Refuse if anything of an earlier command can still run: it could pass for the next shell, and see the next copy.
    The shell keeps this folder locked until it has ended all of it, and a runner that has just started knows that too.
    Without the shell's container the lock is gone, and so is the command."""
    here = os.open(folder, FOLDER)
    try:
        fcntl.flock(here, fcntl.LOCK_EX | fcntl.LOCK_NB)  # until it is closed below
    except BlockingIOError:
        raise Refused("Nothing ran: an earlier command has not ended. On the computer, docker compose restart shell "
                      "ends it.") from None
    finally:
        os.close(here)


def ask_shell(path, command, gone):
    """Wait for the shell, give it one command and return its answer. The shell connects to this socket, which is gone
    before the command starts. So no program that a command starts can pass for the shell or for the runner."""
    path.unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as server:
        listen(server, path)
        end = time.monotonic() + SHELL_SECONDS
        while not select.select([server], [], [], 0.1)[0]:
            if gone() or time.monotonic() > end:
                raise Refused("Nothing ran: the shell, the part that runs commands, did not come. On the computer, "
                              "docker compose ps shows if it is there.")
        shell, _ = server.accept()
        path.unlink()
    with shell:
        shell.sendall(json.dumps({"command": command, "seconds": COMMAND_SECONDS}).encode() + b"\n")
        end, told, answer = time.monotonic() + COMMAND_SECONDS + 10, False, bytearray()
        while not answer.endswith(b"\n") and len(answer) < 10 * OUTPUT_BYTES:
            if time.monotonic() > end or not told and gone():
                if told:
                    raise Refused("The command did not end when it was told to. No change is kept. On the computer, "
                                  "docker compose restart shell ends it.")
                shell.shutdown(socket.SHUT_WR)  # then it ends the command and answers
                end, told = time.monotonic() + LAST_SECONDS, True
            if select.select([shell], [], [], 0.1)[0]:
                if not (block := shell.recv(65536)):
                    break
                answer += block
    if not answer.endswith(b"\n"):
        time.sleep(5)  # its container has ended, and what was left in it ends now
        raise Refused("The command broke off, perhaps because it needed too much memory. No change is kept.")
    return json.loads(answer)


def rights(copy, files):
    """The permissions of each folder in the copy."""
    return {path: os.lstat(copy / path).st_mode & 0o777 for path in (".", *files) if not is_file(files.get(path))}


def try_command(root, copy, shell, folder, command, gone):
    """Run a command on a copy of a folder. Return what it said and what it changed there."""
    check_ended(shell.parent)
    try:
        empty(copy)
        before = make_copy(root, copy, folder, [], gone)
        had = rights(copy, before)
        answer = ask_shell(shell, command, gone)
        reply = {"ok": True, "text": "", "changes": [], "links": [], "rights": [],
                 **{key: answer[key] for key in ("code", "stopped", "said", "total")}}
        try:
            after, reply["links"] = scan(copy)
            has = rights(copy, after)
            reply["rights"] = [path for path in has if path in had and has[path] != had[path]]
            reply["changes"] = compare(root, copy, before, after)
        except (Refused, OSError, ValueError) as error:  # what it said is still worth something
            reply["text"] = reason(error)
        return reply
    finally:
        empty(copy, all_of_it=False)  # the next command begins with this again


# Changing the workspace. What goes or is replaced waits in a folder until everything else is in place.


def waiting_folder(changes):
    """Its name comes from the set. So after a crash the runner touches the folder of a set that the daemon names, and
    no other: one that looks like it can come with a workspace from somewhere else."""
    return ASIDE + hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()[:16]


def lay_out(root, here, name, side, moved):
    """Put the new content of a path into the waiting folder. `moved` has the files that go, with their permissions. Any
    other path may have a new content by now, so there what the set carries goes first."""
    source = side.get("from")
    if source in moved or not {"text", "base64"} & side.keys():
        with folder_of(root, source) as (there, its_name):
            if moved.pop(source, None) == side["mode"]:  # the file itself moves: it keeps its dates and labels
                with contextlib.suppress(OSError):  # not every disk can do that
                    return os.link(its_name, name, src_dir_fd=there, dst_dir_fd=here, follow_symlinks=False)
            with open_file(there, its_name) as file:
                copy_file(file, os.open(name, NEW, 0o600, dir_fd=here))
    else:
        with open(os.open(name, NEW, 0o600, dir_fd=here), "wb") as file:
            file.write(side["text"].encode() if "text" in side else base64.b64decode(side["base64"]))
    file = os.open(name, os.O_RDONLY, dir_fd=here)
    os.fchmod(file, side["mode"])  # some disks have no permissions, and then this does nothing
    os.fsync(file)
    os.close(file)
    if describe(here, name)["sha256"] != side["sha256"]:
        raise Refused(CHANGED + quote(source or name))


def move(root, path, here, name, back):
    """Move a file from its path to the waiting folder, or back. Never onto another file."""
    with folder_of(root, path) as (there, its_name):
        at, old, to, new = (here, name, there, its_name) if back else (there, its_name, here, name)
        with contextlib.suppress(FileNotFoundError):
            os.lstat(new, dir_fd=to)
            # In Linux on a Mac's disk, lstat can still see an old spelling for a second after that file moved away.
            if new in (entries := os.listdir(to)) or any(plain(entry) == plain(new) for entry in entries):
                raise Refused(CHANGED + quote(path))
        os.rename(old, new, src_dir_fd=at, dst_dir_fd=to)
        sync(there)


def bring_in(root, here, files, folders):
    """First all that goes, from the inside out, then all that comes, from the outside in."""
    for number, change in enumerate(files):
        if is_file(change["old"]):
            move(root, change["path"], here, f"old{number}", False)
            if describe(here, f"old{number}") != change["old"]:
                raise Refused(CHANGED + quote(change["path"]))  # it was saved a moment ago
    for change in reversed(files):
        if change["old"] and not is_file(change["old"]):
            folder = root / change["path"]
            with contextlib.suppress(OSError):  # one that still holds something, like a link, stays
                if os.access(folder, os.R_OK) and os.listdir(folder) == [VIEW]:
                    os.unlink(folder / VIEW)
                os.rmdir(folder)
    modes = {change["path"]: change["new"]["mode"] for change in files if change["new"]}
    for folder in folders:
        os.mkdir(root / folder)
        os.chmod(root / folder, modes.get(folder, A_FOLDER["mode"]))
    for number, change in enumerate(files):
        if is_file(change["new"]):
            move(root, change["path"], here, f"new{number}", True)
    os.rename(STEPS, DONE, src_dir_fd=here, dst_dir_fd=here)
    sync(here)  # before the old files are deleted


def lost_copy(root, changes):
    """A path that no longer holds what a file here is said to be "still in", or to get from there. The set does not
    carry that content, so without the other file nobody could bring it back."""
    comes, content = {change["path"] for change in changes if is_file(change["new"])}, {"text", "base64"}
    for change in changes:
        old, new = change["old"] or {}, change["new"] or {}
        for side, known in (old, old.get("from") in comes or new and content & old.keys()), (new, content & new.keys()):
            if "from" in side and not known and (seen(root, side["from"]) or {}).get("sha256") != side["sha256"]:
                return side["from"]
    return ""


def put_back(root, here, files, folders):
    """Take back what was not finished. This goes by what is there, because a crash leaves no other word, and never
    writes over a file: what cannot go back stays in the waiting folder."""
    waiting = os.listdir(here)
    for number, change in enumerate(files):
        path, new, name = change["path"], change["new"], f"new{number}"
        with contextlib.suppress(OSError, Refused):
            if is_file(new) and name not in waiting and (current(root, path) or {}).get("sha256") == new["sha256"]:
                move(root, path, here, name, False)
                if describe(here, name)["sha256"] != new["sha256"]:  # the owner saved it a moment ago
                    move(root, path, here, name, True)
    for folder in reversed(folders):
        with contextlib.suppress(OSError):
            os.rmdir(root / folder)
    for number, change in enumerate(files):  # in this order, because a file needs its folder
        with contextlib.suppress(OSError, Refused):
            if f"old{number}" in waiting:
                move(root, change["path"], here, f"old{number}", True)
            elif change["old"] and not is_file(change["old"]) and not (root / change["path"]).is_dir():
                os.mkdir(root / change["path"], change["old"]["mode"])  # if it ends here, it is not open to more people
                os.chmod(root / change["path"], change["old"]["mode"])
    if not any(name.startswith("old") for name in os.listdir(here)):
        os.unlink(STEPS, dir_fd=here)  # else the next check tries again


def sweep(root, folder):
    """Delete a waiting folder, but not one with a file that has no other place."""
    with folder_of(root, f"{folder}/-") as (here, _):
        names = os.listdir(here)
        if DONE not in names and any(name == STEPS or name.startswith("old") for name in names):
            raise Stuck(f"Not finished, and not every file could go back to its place. Those are in {folder}/ in the "
                        f"workspace, on the computer: old0 is the first path in the list {STEPS} there, and so on. "
                        "Doudou tries again with your next message. If you do not want them back, take out what "
                        "you need and delete that folder.")
        with contextlib.suppress(OSError):  # the change is in place or taken back; what is left here does no harm
            for name in sorted(names, key=lambda name: name == DONE):  # that one last: a crash can come here too
                os.unlink(name, dir_fd=here)
            os.rmdir(root / folder)


def change_all(root, changes, private):
    """Bring in all changes or none."""
    files = [{**change, "old": bare(change["old"]), "new": bare(change["new"])} for change in changes]
    check_open = checker(root, private)
    for change, file in zip(changes, files):
        path = change["path"]
        for name in path, (change["new"] or {}).get("from", path):
            check_open(name)
        if os.path.realpath(root / path) != str(root / path):
            raise Refused(f"Refused: {quote(path)} leads through a link.")
        # That a new path is in use shows when the file moves there. Before that it can be a name in other capitals.
        if file["old"] and (now := current(root, path)) != file["old"]:
            if is_file(now) or is_file(file["old"]):
                raise Refused(CHANGED + quote(path))
            file["old"] = now  # a folder can be gone by now or have other permissions, and check allows that too
    needed = {str(parent) for change in files if change["new"] for parent in Path(change["path"]).parents}
    needed |= {change["path"] for change in files if change["new"] and not is_file(change["new"])}
    folders = [path for path in sorted(needed) if as_listed(root, path) != path or not (root / path).is_dir()]
    folder = waiting_folder(changes)
    os.mkdir(root / folder, 0o700)
    try:
        with folder_of(root, f"{folder}/-") as (here, _):
            moved = {change["path"]: change["old"]["mode"] for change in files if change["old"]}
            for number, change in enumerate(changes):
                if is_file(change["new"]):
                    lay_out(root, here, f"new{number}", change["new"], moved)
            if path := lost_copy(root, changes):
                raise Refused(CHANGED + quote(path))
            with open(os.open("draft", NEW, 0o600, dir_fd=here), "w") as file:
                json.dump([files, folders], file)
                file.flush()
                os.fsync(file.fileno())
            try:
                os.rename("draft", STEPS, src_dir_fd=here, dst_dir_fd=here)
                sync(here)
                bring_in(root, here, files, folders)
            except BaseException:  # also when the runner is told to stop
                if STEPS in os.listdir(here):
                    put_back(root, here, files, folders)
                raise
    finally:
        sweep(root, folder)


def check(root, changes):
    """Whether the workspace is as before or as after these changes, and a path that stands in their way. The daemon
    asks this ahead of an /undo, if an answer got lost, and after a start. If a crash cut them off, take them back
    first."""
    folder = waiting_folder(changes)
    if folder in os.listdir(root):
        with contextlib.suppress(FileNotFoundError):  # no steps: nothing had begun, or all was in place
            with folder_of(root, f"{folder}/{STEPS}") as (here, _), open_file(here, STEPS) as file:
                put_back(root, here, *json.load(file))
        sweep(root, folder)

    names = collections.Counter(plain(change["path"]) for change in changes)

    def differs(path, side):
        other = names[plain(path)] > 1 and as_listed(root, path) != path  # from IMG.JPG to img.jpg on a Mac
        now = None if other else seen(root, path)
        return now != bare(side) if is_file(now) or is_file(side) else bool(now) != bool(side)

    # A folder that still holds something stays, so go by the files, if there are any.
    files = [change for change in changes if is_file(change["old"]) or is_file(change["new"])] or changes
    see = {side: [change["path"] for change in files if differs(change["path"], change[side])]
           for side in ("old", "new")}
    return next((side for side in see if not see[side]), "neither"), "".join(see["old"][:1]) or lost_copy(root, changes)


# Requests.


def reason(error):
    return str(error) if isinstance(error, Refused) else f"Failed: {getattr(error, 'strerror', None) or error}"


def execute(root, request, gone, copy=None, shell=None):
    tool, args, more = request["tool"], request["args"], {}
    try:
        if tool == "read":
            text = read(root, resolve(root, args))
        elif tool == "where":  # for the card of a read. What cannot be read gets no card
            text = more["real"] = resolve(root, args)  # /sent asks for this name, also of a photo
            read(root, text)
        elif tool == "look":  # what a write would replace, for its card
            text = resolve(root, args)
            old = current(root, text)
            if old and len(old["sha256"]) != 64:
                raise Refused("Refused: not a regular file.")
            if old and old["size"] > FILE_BYTES:
                raise Refused(f"Refused: a file over {FILE_BYTES} bytes is not changed by its text.")
            more = {"old": with_content(root, text, old, {}, [FILE_BYTES])}
        elif tool == "change":
            text = "Done."
            change_all(root, args["changes"], args.get("private", False))
        elif tool == "check":
            text, more["see"] = check(root, args["changes"])
        elif tool == "start":
            text = ", ".join(quote(name) for name in sorted(os.listdir(root)) if name.startswith(ASIDE) and (
                os.lstat(root / name).st_mode & ~0o7000 == stat.S_IFDIR | 0o700))  # as change_all makes them
        elif tool == "fits" and copy:
            text, more = resolve(root, args), {"left": []}
            make_copy(root, copy, text, more["left"])
        elif tool == "try" and copy:
            folder = resolve(root, {"path": args["target"], "target": args["target"]})  # it can lead elsewhere by now
            return try_command(root, copy, shell, folder, args["command"], gone)
        else:
            raise Refused(f"Refused: unknown tool {tool}.")
        return {"ok": True, "text": text, **more}
    except Stuck as error:
        return {"ok": None, "text": str(error)}
    except (Refused, OSError, ValueError) as error:  # missing file, directory, NUL byte in a path
        note = ". Nothing was changed." if tool == "change" and not isinstance(error, Refused) else ""
        return {"ok": False, "text": reason(error) + note, **more}


def listen(server, path):
    before = os.umask(0o177)  # the socket is for this user alone
    server.bind(str(path))
    os.umask(before)
    server.listen()


def serve(workspace, socket_path, copy=None, shell=None):
    leaked = [name for name in os.environ if name.endswith(("_API_KEY", "_TOKEN"))]
    if leaked:
        sys.exit(f"The runner must not hold secrets. Unset {' and '.join(leaked)} and start it again.")
    root, copy, shell = Path(os.path.realpath(workspace)), copy and Path(copy), shell and Path(shell)
    if not root.is_dir():
        sys.exit(f"{workspace} is not a folder.")
    if copy:
        empty(copy, all_of_it=False)
    Path(socket_path).parent.mkdir(exist_ok=True)
    Path(socket_path).unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as server:
        listen(server, socket_path)
        print(f"runner: ready, workspace {root}", flush=True)
        while True:
            daemon, _ = server.accept()
            with daemon:
                try:
                    with daemon.makefile("rb") as lines:
                        line = lines.readline()

                    def gone():  # /stop, or the daemon died
                        return bool(select.select([daemon], [], [], 0)[0])

                    if line.endswith(b"\n") and not gone():
                        reply = execute(root, json.loads(line), gone, copy, shell)
                        daemon.sendall(json.dumps(reply).encode() + b"\n")
                except OSError:  # the daemon hung up; there is nobody to answer
                    pass


if __name__ == "__main__":
    if len(sys.argv) not in (3, 5):
        sys.exit(__doc__)
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):  # leave in order, and take back what is half done
        signal.signal(number, lambda *_: sys.exit(1))
    serve(*sys.argv[1:])
