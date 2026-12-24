"""The runner: executes tools inside one workspace folder.

It is told the workspace and a socket path, and nothing else. This file uses the
standard library alone and imports nothing from the daemon, so the container
image needs no other file. It does not decide what may run: that is the
daemon's job. A command is held back by the container alone: without it, the
command can reach whatever this user can.

Usage: python runner.py WORKSPACE SOCKET
"""
import contextlib
import hashlib
import json
import os
import secrets
import select
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

COMMAND_SECONDS = 120
OUTPUT_BYTES = 100_000  # most a read or a command returns; a cut is always marked
FILE_BYTES = 1_000_000  # largest existing file that write_file will replace
SECRETS = ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY")
CHANGED = "Refused: the file changed after the card was shown. Nothing was read or written."


class Refused(Exception):
    pass


def resolve(root, path, expect=None):
    """Follow '..' and symlinks, and refuse anything that left the workspace or is not what the card named."""
    target = Path(os.path.realpath(root / path))
    if not target.is_relative_to(root):
        raise Refused("Refused: the path is outside the workspace.")
    if target == root:
        raise Refused("Refused: not a regular file.")
    if expect and str(target.relative_to(root)) != expect["target"]:
        raise Refused(CHANGED)
    return target


@contextlib.contextmanager
def folder_of(root, target, make_folders=False):
    """Open the folder of a resolved path, one level at a time and following no symlink, so that a folder swapped
    for a link after the check cannot lead outside. Gives the open folder and the name in it."""
    *folders, name = target.relative_to(root).parts
    here = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for folder in folders:
            if make_folders:
                with contextlib.suppress(FileExistsError):
                    os.mkdir(folder, dir_fd=here)
            deeper = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=here)
            os.close(here)
            here = deeper
        yield here, name
    finally:
        os.close(here)


def open_file(here, name, flags=os.O_RDONLY, mode=0o644):
    """Non-blocking, so that a named pipe cannot hang the runner."""
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, mode, dir_fd=here)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise Refused("Refused: not a regular file.")
    return open(fd, "rb" if flags == os.O_RDONLY else "r+b")


def cut_note(shown, total):
    return f"\n[cut: the first {shown} of {total} bytes]" if total > shown else ""


def read_file(root, path, expect=None):
    with folder_of(root, resolve(root, path, expect)) as (here, name), open_file(here, name) as file:
        data, size = file.read(OUTPUT_BYTES), os.fstat(file.fileno()).st_size
    if b"\0" in data:
        raise Refused("Refused: not a text file.")
    return data.decode("utf-8", "replace") + cut_note(len(data), size)


def current(root, path):
    """What a write would replace. The daemon shows it, and write_file checks it again."""
    target = resolve(root, path)
    expect = {"target": str(target.relative_to(root)), "sha256": None}
    try:
        with folder_of(root, target) as (here, name), open_file(here, name) as file:
            data = file.read(FILE_BYTES + 1)
    except FileNotFoundError:
        return expect, ""
    if len(data) > FILE_BYTES:
        raise Refused(f"Refused: write_file does not replace files over {FILE_BYTES} bytes.")
    expect["sha256"] = hashlib.sha256(data).hexdigest()
    try:
        return expect, data.decode("utf-8")
    except UnicodeDecodeError:
        return expect, None


def write_file(root, path, content, expect, private):
    """To replace a file, write a draft beside it and swap the two in one step: if anything fails, the old file is
    still whole. If the old file has a second name (a hard link), that one keeps the old content.
    With `private`, a new file is for this user alone."""
    target, new, data = resolve(root, path, expect), expect["sha256"] is None, content.encode("utf-8")
    try:
        with folder_of(root, target, make_folders=new) as (here, name):
            draft = name if new else f".doudou-{secrets.token_hex(8)}"
            mode = 0o600 if private or not new else 0o644  # a draft gets the mode of the old file below
            with open_file(here, draft, os.O_RDWR | os.O_CREAT | os.O_EXCL, mode) as file:
                try:
                    file.write(data)
                    file.flush()
                    if not new:
                        with open_file(here, name, os.O_RDWR) as old:  # for writing: a read-only file stays as it is
                            if hashlib.sha256(old.read()).hexdigest() != expect["sha256"]:
                                raise Refused(CHANGED)
                            os.fchmod(file.fileno(), stat.S_IMODE(os.fstat(old.fileno()).st_mode))
                        os.replace(draft, name, src_dir_fd=here, dst_dir_fd=here)
                except BaseException:
                    os.unlink(draft, dir_fd=here)
                    raise
    except (FileExistsError, FileNotFoundError):
        raise Refused(CHANGED) from None
    return f"Wrote {len(data)} bytes to {expect['target']}."


def run_command(root, command, daemon):
    """Run one shell command. Stop it on timeout, or when the daemon hangs up (/stop)."""
    process = subprocess.Popen(
        ["/bin/sh", "-c", command], cwd=root, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
        env={"PATH": os.environ.get("PATH", os.defpath), "HOME": str(root), "LANG": "C.UTF-8"})
    deadline = time.monotonic() + COMMAND_SECONDS
    kept, total, reading, stopped = bytearray(), 0, [process.stdout], None
    try:
        while True:
            ended = process.poll() is not None  # asked before the select, so that the last output is not missed
            ready = select.select([daemon, *reading], [], [], 0 if ended else 0.1)[0]
            if daemon in ready:
                stopped = "stopped by the daemon"
            elif time.monotonic() > deadline:
                stopped = f"killed after {COMMAND_SECONDS} seconds"
            if stopped or ended and not ready:
                break
            if ready:
                chunk = os.read(process.stdout.fileno(), 65536)
                if not chunk:
                    reading = []
                total += len(chunk)
                kept += chunk[:OUTPUT_BYTES - len(kept)]
    finally:  # also ends what the command left behind in its process group, and all of it if the runner is stopped
        with contextlib.suppress(ProcessLookupError, PermissionError):  # macOS reports an ended group as EPERM
            os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        process.stdout.close()
    status = stopped or f"exit code {process.returncode}"
    text = f"{status}\n{kept.decode('utf-8', 'replace')}{cut_note(len(kept), total)}"
    return not stopped and process.returncode == 0, text


def execute(root, request, daemon):
    tool, args = request["tool"], request["args"]
    try:
        if tool == "read_file":
            return {"ok": True, "text": read_file(root, args["path"], request.get("expect"))}
        if tool == "find":  # where a read would go, for its card
            target = str(resolve(root, args["path"]).relative_to(root))
            return {"ok": True, "text": "", "expect": {"target": target}, "old": None}
        if tool == "current":
            expect, old = current(root, args["path"])
            return {"ok": True, "text": "", "expect": expect, "old": old}
        if tool == "write_file":
            private = request.get("private", False)
            return {"ok": True, "text": write_file(root, args["path"], args["content"], request["expect"], private)}
        if tool == "run_command":
            ok, text = run_command(root, args["command"], daemon)
            return {"ok": ok, "text": text}
        return {"ok": False, "text": f"Refused: unknown tool {tool}."}
    except Refused as error:
        return {"ok": False, "text": str(error)}
    except (OSError, ValueError) as error:  # missing file, directory, NUL byte in a path
        return {"ok": False, "text": f"Failed: {getattr(error, 'strerror', None) or error}"}


def serve(workspace, socket_path):
    leaked = [name for name in SECRETS if name in os.environ]
    if leaked:
        sys.exit(f"The runner must not hold secrets. Unset {' and '.join(leaked)} and start it again.")
    root = Path(os.path.realpath(workspace))
    if not root.is_dir():
        sys.exit(f"{workspace} is not a folder.")
    Path(socket_path).parent.mkdir(exist_ok=True)
    Path(socket_path).unlink(missing_ok=True)
    with socket.socket(socket.AF_UNIX) as server:
        before = os.umask(0o177)  # the socket is for this user alone
        server.bind(socket_path)
        os.umask(before)
        server.listen()
        print(f"runner: ready, workspace {root}", flush=True)
        while True:
            daemon, _ = server.accept()
            with daemon:
                try:
                    with daemon.makefile("rb") as lines:
                        line = lines.readline()
                    hung_up = select.select([daemon], [], [], 0)[0]  # /stop, or the daemon died: then run nothing
                    if line.endswith(b"\n") and not hung_up:
                        reply = execute(root, json.loads(line), daemon)
                        daemon.sendall(json.dumps(reply).encode() + b"\n")
                except OSError:  # the daemon hung up; there is nobody to answer
                    pass


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    for number in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):  # leave in order, and end the running command
        signal.signal(number, lambda *_: sys.exit(1))
    serve(sys.argv[1], sys.argv[2])
