"""The runner: executes tools inside one workspace folder.

It knows the workspace and a socket path, and nothing else. This file uses the
standard library alone and imports nothing from the daemon, so the container
image needs no other file. It does not decide what may run: that is the
daemon's job.

Usage: python runner.py WORKSPACE SOCKET
"""
import hashlib
import json
import os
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


class Refused(Exception):
    pass


def inside(root, path):
    """Resolve '..' and symlinks, then refuse anything that left the workspace."""
    target = Path(os.path.realpath(root / path))
    if not target.is_relative_to(root):
        raise Refused("Refused: the path is outside the workspace.")
    return target


def read_bytes(target, limit):
    """Return (first bytes, full size). Non-blocking, so a named pipe cannot hang the runner."""
    fd = os.open(target, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with open(fd, "rb") as file:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise Refused("Refused: not a regular file.")
        return file.read(limit), info.st_size


def cut_note(shown, total):
    return f"\n[cut: the first {shown} of {total} bytes]" if total > shown else ""


def read_file(root, path):
    data, size = read_bytes(inside(root, path), OUTPUT_BYTES)
    if b"\0" in data:
        raise Refused("Refused: not a text file.")
    return data.decode("utf-8", "replace") + cut_note(len(data), size)


def current(root, path):
    """What a write would replace. The daemon shows it, and write_file checks it again."""
    target = inside(root, path)
    try:
        data, size = read_bytes(target, FILE_BYTES)
    except FileNotFoundError:
        return {"target": str(target.relative_to(root)), "sha256": None}, ""
    if size > FILE_BYTES:
        raise Refused(f"Refused: write_file does not replace files over {FILE_BYTES} bytes.")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = None
    return {"target": str(target.relative_to(root)), "sha256": hashlib.sha256(data).hexdigest()}, text


def write_file(root, path, content, expect):
    if current(root, path)[0] != expect:
        raise Refused("Refused: the file changed after the card was shown. Nothing was written.")
    target = inside(root, path)
    target.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with open(fd, "wb") as file:
        file.write(data)
    return f"Wrote {len(data)} bytes to {expect['target']}."


def run_command(root, command, daemon):
    """Run one shell command. Stop it on timeout, or when the daemon hangs up (/stop)."""
    process = subprocess.Popen(
        ["/bin/sh", "-c", command], cwd=root, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
        env={"PATH": os.environ.get("PATH", os.defpath), "HOME": str(root), "LANG": "C.UTF-8"})
    deadline = time.monotonic() + COMMAND_SECONDS
    kept, total, reading, stopped = bytearray(), 0, True, None
    while True:
        ready = select.select([daemon] + [process.stdout] * reading, [], [], 0.1)[0]
        if daemon in ready:
            stopped = "stopped by the daemon"
        elif time.monotonic() > deadline:
            stopped = f"killed after {COMMAND_SECONDS} seconds"
        if stopped:
            break
        if process.stdout in ready:
            chunk = os.read(process.stdout.fileno(), 65536)
            reading = bool(chunk)
            total += len(chunk)
            kept += chunk[:OUTPUT_BYTES - len(kept)]
        elif process.poll() is not None:
            break
    try:  # also ends whatever the command left behind in its process group
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):  # macOS reports an ended group as EPERM
        pass
    process.wait()
    process.stdout.close()
    status = stopped or f"exit code {process.returncode}"
    text = f"{status}\n{kept.decode('utf-8', 'replace')}{cut_note(len(kept), total)}"
    return not stopped and process.returncode == 0, text


def execute(root, request, daemon):
    tool, args = request["tool"], request["args"]
    try:
        if tool == "read_file":
            return {"ok": True, "text": read_file(root, args["path"])}
        if tool == "current":
            expect, old = current(root, args["path"])
            return {"ok": True, "text": "", "expect": expect, "old": old}
        if tool == "write_file":
            return {"ok": True, "text": write_file(root, args["path"], args["content"], request["expect"])}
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
                    if line.endswith(b"\n"):
                        reply = execute(root, json.loads(line), daemon)
                        daemon.sendall(json.dumps(reply).encode() + b"\n")
                except OSError:  # the daemon hung up; there is nobody to answer
                    pass


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    serve(sys.argv[1], sys.argv[2])
