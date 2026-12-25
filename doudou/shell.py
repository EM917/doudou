"""The shell: runs one command in the copy of the files. It is process 1 of a container that has the copy and nothing
else: no real file, no network, no secret. It listens nowhere and connects to the runner instead. After one command it
ends every other process, answers and leaves, and Docker starts a clean container. So nothing that a command left
behind, in memory or in /tmp, is there for the next one.

Usage: python shell.py COPY SOCKET
"""
import contextlib
import ctypes
import fcntl
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time

OUTPUT_BYTES = 100_000  # most that a command returns; a cut is always marked
LIVES = 10  # seconds. Docker waits longer and longer with a container that leaves sooner


def end_all():
    """Only process 1 may do this: it ends every process that it can see. For the kernel that is one step, so none can
    get away by starting another. The last wait finds nobody."""
    try:
        os.kill(-1, signal.SIGKILL)
        while True:
            os.waitpid(-1, 0)  # also the children of children: they belong to process 1 now
    except (ProcessLookupError, ChildProcessError):
        pass


@contextlib.contextmanager
def locked(folder):
    """Hold a lock that the runner looks for: while anything of a command can run, it gives out no other one. No command
    can take the lock away, and it ends with the container."""
    lock = os.open(folder, os.O_RDONLY)
    fcntl.flock(lock, fcntl.LOCK_EX)
    yield
    os.close(lock)


def run(folder, command, seconds, runner):
    """Run one command until it ends, time is up or the runner hangs up. Return what the runner gets."""
    process = subprocess.Popen(
        ["/bin/sh", "-c", command], cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, start_new_session=True,
        env={"PATH": os.environ.get("PATH", os.defpath), "HOME": "/tmp", "LANG": "C.UTF-8",
             "PYTHONDONTWRITEBYTECODE": "1"})
    os.set_blocking(process.stdout.fileno(), False)  # the command can take its output back, and a read would wait
    deadline, kept, total, reading, stopped = time.monotonic() + seconds, bytearray(), 0, [process.stdout], ""
    while True:
        ended = process.poll() is not None  # asked before the select, so that the last output is not missed
        ready = select.select([runner, *reading], [], [], 0 if ended else 0.1)[0]
        if runner in ready:
            stopped = "stopped by the owner"
        elif time.monotonic() > deadline:
            stopped = f"ended after {seconds} seconds"
        if stopped or ended and not ready:
            break
        if ready:
            try:
                chunk = os.read(process.stdout.fileno(), 65536)
            except BlockingIOError:
                continue
            if not chunk:
                reading = []
            total += len(chunk)
            kept += chunk[:OUTPUT_BYTES - len(kept)]
    return {"code": process.returncode, "stopped": stopped, "said": kept.decode("utf-8", "replace"), "total": total}


def main(folder, path):
    if os.getpid() != 1:
        sys.exit("This program ends every process that it can see. It runs only as process 1 of its own container.")
    started = time.monotonic()
    ctypes.CDLL(None).prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE: a command cannot look into this process
    signal.signal(signal.SIGINT, signal.SIG_IGN)  # nor end it: process 1 gets only signals that it has a handler for
    while True:
        with socket.socket(socket.AF_UNIX) as runner:
            try:
                runner.connect(path)
                with runner.makefile("rb") as lines:
                    line = lines.readline()
            except OSError:  # no command waits, or another shell took it
                line = b""
            if not line.endswith(b"\n"):
                time.sleep(0.5)
                continue
            order = json.loads(line)
            with locked(os.path.dirname(path)):
                reply = run(folder, order["command"], order["seconds"], runner)
                end_all()
            runner.sendall(json.dumps(reply).encode() + b"\n")
        time.sleep(max(0, started + LIVES - time.monotonic()))
        return


if __name__ == "__main__":
    main(*sys.argv[1:])
