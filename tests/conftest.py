"""The rig: the real daemon and a real runner process, between a fake Telegram and two fake model servers."""
import html
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fakes import OWNER, FakeModel, FakeTelegram  # noqa: E402

with mock.patch.object(Path, "exists", return_value=False):  # as outside Docker, also if the tests run in a container
    from doudou import config  # noqa: E402
from doudou import models, phone  # noqa: E402
from doudou.daemon import Daemon  # noqa: E402
from doudou.phone import Phone  # noqa: E402

REPO = Path(__file__).parent.parent
RUNNER = REPO / "doudou" / "runner.py"
os.environ["NO_PROXY"] = "127.0.0.1"
models.RETRIES, phone.PAUSES = 0, ()
for name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY"):
    os.environ.pop(name, None)

# The daemon as its own process, so that a test can kill it. The two addresses can be changed in the code alone.
SPAWN = """
import sys
from doudou import config, models
from doudou.daemon import Daemon
from doudou.phone import Phone
models.CLAUDE_API = sys.argv[3]
c = config.load(sys.argv[1])
Daemon(c, Phone(c.telegram_token, c.allowed_user_id, sys.argv[2])).run()
"""


def wait_until(test, seconds=15):
    end = time.monotonic() + seconds
    while not test():
        assert time.monotonic() < end, "condition not reached in time"
        time.sleep(0.02)


class Rig:
    def __init__(self, timeout=30, models=("claude-test",), settings=""):
        self.home = Path(tempfile.mkdtemp(prefix="dd-")).resolve()  # short: a socket path has a length limit
        self.workspace = self.home / "workspace"
        self.workspace.mkdir()
        (self.home / "run").mkdir()
        self.config_file = self.home / "config.toml"
        self.telegram, self.model, self.ollama = FakeTelegram(), FakeModel(), FakeModel()
        self.config_file.write_text(f"allowed_user_id = {OWNER}\nmodels = {json.dumps(models)}\n"
                                    f"approval_timeout_seconds = {timeout}\n"
                                    f'ollama_url = "{self.ollama.url}"\n{settings}\n')
        (self.home / "secrets.env").write_text("TELEGRAM_BOT_TOKEN=test-token\nANTHROPIC_API_KEY=test-key\n")
        for file in (self.config_file, self.home / "secrets.env"):
            file.chmod(0o600)
        self.processes, self.polling = [], None
        self.runner = self.start([sys.executable, str(RUNNER), str(self.workspace), str(self.home / "run/runner.sock")])
        wait_until((self.home / "run/runner.sock").exists)

    def start(self, command, **env):
        process = subprocess.Popen(command, cwd=REPO, stdout=subprocess.DEVNULL,
                                   env={"PATH": os.environ["PATH"], "NO_PROXY": "127.0.0.1", **env})
        self.processes.append(process)
        return process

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

    def card(self, after=0):
        """Wait for an approval card. Return it with what the owner sees, its button data and where the next one starts."""
        card = self.telegram.wait(lambda item: item.get("reply_markup"), after)
        approve, deny = card["reply_markup"]["inline_keyboard"][0]
        shown = html.unescape(card.get("text", "").replace("<pre>", "").replace("</pre>", ""))
        return {**card, "shown": shown, "approve": approve["callback_data"], "deny": deny["callback_data"],
                "next": self.telegram.sent.index(card) + 1}

    def said(self, part, after=0):
        return self.telegram.wait(lambda item: part in item.get("text", ""), after)

    def rows(self, table="calls"):
        with closing(sqlite3.connect(self.home / "data" / "log.db")) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY id")]

    def close(self):
        with self.telegram.changed:
            self.telegram.closed = True
            self.telegram.changed.notify_all()
        if self.polling:
            self.polling.join()
        for process in self.processes:
            process.kill()
            process.wait()
        for server in (self.telegram, self.model, self.ollama):
            server.close()
        shutil.rmtree(self.home)


@pytest.fixture
def make_rig():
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
