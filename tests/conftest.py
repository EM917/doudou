"""The rig: the real daemon and a real runner process, between a fake Telegram and two fake model servers. A thread
stands in for the container of the shell."""
import html
import json
import os
import re
import shutil
import signal
import socket
import sqlite3
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing, suppress
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fakes import OWNER, FakeModel, FakeTelegram  # noqa: E402

with mock.patch.object(Path, "exists", return_value=False):  # as outside Docker, also if the tests run in a container
    from doudou import config  # noqa: E402
from doudou import agent, models, phone, shell, tools  # noqa: E402
from doudou.daemon import Daemon  # noqa: E402
from doudou.phone import Phone  # noqa: E402

REPO = Path(__file__).parent.parent
RUNNER = REPO / "doudou" / "runner.py"
RUNNER_STARTS = 'if __name__ == "__main__":'
os.environ["NO_PROXY"] = "127.0.0.1"
models.RETRIES, phone.PAUSES = 0, ()
for name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY"):
    os.environ.pop(name, None)

# The daemon as its own process, so that a test can kill it. The two addresses can be changed in the code alone.
SPAWN = """
import sys, time
from doudou import agent, config, models, tools
from doudou.daemon import Daemon
from doudou.gate import Gate
from doudou.phone import Phone
def tap(gate, button, real=Gate.tap):  # a test cannot see when this daemon has heard that its card is out, so wait here
    while gate.pending and gate.pending.ready == float("inf"):
        time.sleep(0.01)
    return real(gate, button)
Gate.tap, models.CLAUDE_API = tap, sys.argv[3]
config.IN_DOCKER, agent.LOOK_SECONDS, agent.SLOW_SECONDS, tools.RUNNER_SECONDS = True, 0, 99, 1
c = config.load(sys.argv[1])
Daemon(c, Phone(c.telegram_token, c.allowed_user_id, sys.argv[2])).run()
"""


def wait_until(test, seconds=15):
    end = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < end, "condition not reached in time"
        time.sleep(0.02)


def tree(folder):
    """All that is in a folder, to compare it with later: each file with its mode and content."""
    return {str(path.relative_to(folder)): os.readlink(path) if path.is_symlink() else "a folder" if path.is_dir() else
            (oct(stat.S_IMODE(path.stat().st_mode)), path.read_bytes()) for path in folder.rglob("*")}


class Remembered(subprocess.Popen):
    """What shell.py starts in these tests. Each thread can find its latest process here."""
    latest = threading.local()

    def __init__(self, *args, **options):
        super().__init__(*args, **options)
        self.latest.process = self


shell.subprocess = SimpleNamespace(**{**vars(subprocess), "Popen": Remembered})  # for that one file alone


def run_and_end(folder, command, seconds, runner):
    """shell.run, and then the end of what the command left behind. In the container shell.end_all does that, and here
    it would end every program of whoever runs the tests. So would "kill -9 -1" as a command: test that in Docker."""
    assert "kill" not in command
    reply = shell.run(folder, command, seconds, runner)
    process = Remembered.latest.process
    with suppress(ProcessLookupError, PermissionError):  # macOS reports an ended group as EPERM
        os.killpg(process.pid, signal.SIGKILL)
    process.wait()
    process.stdout.close()
    return reply


class Rig:
    def __init__(self, timeout=30, models=("claude-test",), settings="", limits="", with_shell=True):
        """`limits` is code that runs in the runner before it starts, like "SHELL_SECONDS = 1"."""
        self.home = Path(tempfile.mkdtemp(prefix="dd-")).resolve()  # short: a socket path has a length limit
        self.workspace, self.copy = self.home / "workspace", self.home / "copy"
        for folder in (self.workspace, self.copy, self.home / "run"):
            folder.mkdir()
        self.config_file = self.home / "config.toml"
        self.telegram, self.model, self.ollama = FakeTelegram(), FakeModel(), FakeModel()
        self.config_file.write_text(f"allowed_user_id = {OWNER}\nmodels = {json.dumps(models)}\n"
                                    f"approval_timeout_seconds = {timeout}\n"
                                    f'ollama_url = "{self.ollama.url}"\n{settings}\n')
        (self.home / "secrets.env").write_text("TELEGRAM_BOT_TOKEN=test-token\nANTHROPIC_API_KEY=test-key\n")
        for file in (self.config_file, self.home / "secrets.env"):
            file.chmod(0o600)
        self.processes, self.polling, self.daemon, self.closing = [], None, None, False
        self.commands = []  # every command that reached the shell. If it is empty, none ran
        self.shell = threading.Thread(target=self.take_commands, daemon=True)
        if with_shell:
            self.shell.start()
        self.start_runner(limits)

    def start(self, command, **env):
        process = subprocess.Popen(command, cwd=REPO, stdout=subprocess.DEVNULL,
                                   env={"PATH": os.environ["PATH"], "NO_PROXY": "127.0.0.1", **env})
        self.processes.append(process)
        return process

    def start_runner(self, limits=""):
        """Start the runner, or start it again after rig.runner.kill() and rig.runner.wait()."""
        program = RUNNER.read_text().replace(RUNNER_STARTS, f"{limits}\n{RUNNER_STARTS}")
        path = str(self.home / "run/runner.sock")
        self.runner = self.start([sys.executable, "-c", program, str(self.workspace), path, str(self.copy),
                                  str(self.home / "run/shell.sock")])

        def answers():
            with socket.socket(socket.AF_UNIX) as daemon:
                return daemon.connect_ex(path) == 0
        wait_until(answers)

    def take_commands(self):
        """In place of the container: like shell.main, but for one command after the other, and each is noted."""
        while not self.closing:
            with socket.socket(socket.AF_UNIX) as runner:
                if runner.connect_ex(str(self.home / "run/shell.sock")):  # no command waits
                    time.sleep(0.02)
                    continue
                with runner.makefile("rb") as lines, suppress(OSError):  # the runner can end at any time
                    if line := lines.readline():
                        order = json.loads(line)
                        self.commands.append(order["command"])
                        with shell.locked(self.home / "run"):
                            reply = run_and_end(self.copy, order["command"], order["seconds"], runner)
                        runner.sendall(json.dumps(reply).encode() + b"\n")

    def make_daemon(self):
        c = config.load(self.config_file)
        with mock.patch.object(models, "CLAUDE_API", self.model.url):
            self.daemon = Daemon(c, Phone(c.telegram_token, c.allowed_user_id, self.telegram.url))

    def start_daemon(self):
        self.make_daemon()
        start = len(self.telegram.sent)
        self.poll_in_background(self.daemon.run)
        self.said("Doudou started", start)

    def poll_in_background(self, run):
        def poll():
            try:
                run()
            except SystemExit:  # how the fake Telegram ends it, see close()
                pass
        self.polling = threading.Thread(target=poll, daemon=True)
        self.polling.start()

    def spawn_daemon(self, before="", **env):
        """Start the daemon as a process. `before` is code that runs in it ahead of the daemon."""
        return self.start([sys.executable, "-c", before + SPAWN, str(self.config_file), self.telegram.url,
                           self.model.url], **env)

    def restart(self):
        """Stop the daemon and start it again on the same folder. Return where the new one's messages start."""
        with self.telegram.changed:
            self.telegram.closed = True
            self.telegram.changed.notify_all()
        self.polling.join()
        self.telegram.closed = False
        start = len(self.telegram.sent)
        self.start_daemon()
        return start

    def idle(self):
        wait_until(lambda: not self.daemon.busy())

    def heard(self):
        """Whether the daemon knows by now that its card is on the phone. No tap counts before that."""
        return all(getattr(gate.pending, "ready", 0) < float("inf") for gate in (self.daemon.gate, self.daemon.wipe))

    def card(self, after=0):
        """Wait for a card with buttons. Return it with what the owner sees ("shown"), the words on its buttons from
        left to right, what each of the two sends ("approve" also for Keep, "deny" also for Discard), the whole text if
        that went ahead of it as a file, and where to look for the next one."""
        card = self.telegram.wait(lambda item: item.get("reply_markup"), after)
        if self.daemon:  # no tap counts before the daemon has heard that Telegram has the card
            wait_until(self.heard)
        place, buttons = self.telegram.sent.index(card), card["reply_markup"]["inline_keyboard"][0]
        send = {button["callback_data"][:2]: button["callback_data"] for button in buttons}
        shown = html.unescape(card["text"].replace("<pre>", "").replace("</pre>", ""))
        return {**card, "shown": shown, "buttons": [button["text"] for button in buttons],
                "approve": send["a:"], "deny": send["d:"], "next": place + 1,
                "file": self.telegram.sent[place - 1]["document"] if "in the file above" in shown else None}

    def keep_card(self, card):
        """Approve the card of a command that changes files. Return the second card, with what it changed."""
        self.telegram.tap(card["approve"])
        second = self.card(card["next"])
        assert re.match(r"#\d+ Keep what #\d+ changed\?\n", second["shown"]), second["shown"]
        return second

    def said(self, part, after=0):
        return self.telegram.wait(lambda item: part in item.get("text", ""), after)

    def rows(self, table="calls"):
        with closing(sqlite3.connect(self.home / "data" / "log.db")) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")]

    def close(self):
        with self.telegram.changed:
            self.telegram.closed = True
            self.telegram.changed.notify_all()
        if self.polling:
            self.polling.join()
        if self.daemon and self.daemon.busy():  # a card can wait for an hour, and the records are gone in a moment
            self.daemon.cancel.set()
            self.daemon.gate.settle("denied: the test is over")
            self.daemon.task.join(10)
        self.closing = True
        for process in self.processes:  # without its runner, the shell gives up the command that it has
            process.kill()
            process.wait()
        if self.shell.ident:
            self.shell.join()
        for server in (self.telegram, self.model, self.ollama):
            server.close()
        shutil.rmtree(self.home)


@pytest.fixture
def make_rig(monkeypatch):
    monkeypatch.setattr(config, "IN_DOCKER", True)  # else the model gets no run_command
    monkeypatch.setattr(agent, "LOOK_SECONDS", 0)  # or the Keep of a test would come too fast
    monkeypatch.setattr(agent, "SLOW_SECONDS", 99)  # a busy computer must not add a message
    monkeypatch.setattr(tools, "RUNNER_SECONDS", 1)  # for the tests that end the runner
    rigs = []

    def make(**options):
        rigs.append(Rig(**options))
        return rigs[-1]

    yield make
    for rig in rigs:
        rig.close()


@pytest.fixture
def rig(make_rig):
    rig = make_rig()
    rig.start_daemon()
    return rig
