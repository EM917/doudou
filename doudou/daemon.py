"""The daemon: polls Telegram, answers commands, and runs one agent task at a time.

It holds the bot token, the API key, the log and the approval gate. It never
executes a tool itself; that is the runner's job.

Usage: python -m doudou.daemon [config.toml]
"""
import os
import sys
import threading
import time
import traceback

import anthropic

from doudou import config as configuration
from doudou.agent import Agent
from doudou.gate import Gate
from doudou.phone import Phone, TelegramError, visible
from doudou.store import Store

HELP = """New conversation. Send me a message to start.

File changes and commands wait for your Approve. Reads inside the workspace run without asking. All of them are logged.

/log shows the last tool calls, /log 12 shows one in full
/model shows the model and where requests go
/stop cancels the current task and denies anything pending
/start begins a new conversation"""


class Daemon:
    def __init__(self, config, phone, client):
        self.owner, self.phone = config.allowed_user_id, phone
        self.store = Store(config.log)
        self.gate = Gate(config.approval_timeout_seconds)
        self.agent = Agent(config, client, phone, self.store, self.gate)
        self.task = None
        self.cancel = threading.Event()

    def run(self):
        if waiting := self.store.deny_unanswered():
            calls = ", ".join(f"#{call}" for call in waiting)
            self.phone.tell(f"The daemon restarted. Now denied, and never run: {calls}")
        print("daemon: polling Telegram", flush=True)
        offset = 0
        while True:
            try:
                updates = self.phone.updates(offset)
            except TelegramError as error:
                if error.code in (401, 404):
                    sys.exit("Telegram does not accept the bot token.")
                print(f"daemon: {error}", file=sys.stderr, flush=True)
                time.sleep(5)
                continue
            for update in updates:
                if update["update_id"] < offset:  # a repeat
                    continue
                offset = update["update_id"] + 1
                try:
                    self.handle(update)
                except Exception:  # one odd update must not end the daemon
                    traceback.print_exc()

    def handle(self, update):
        tap, message = update.get("callback_query"), update.get("message")
        sender = (tap or message or {}).get("from", {}).get("id")
        if sender != self.owner:
            print(f"daemon: dropped an update from user id {sender}", flush=True)
        elif tap:
            decision = self.gate.tap(tap.get("data", ""))
            self.phone.answer_tap(tap["id"], decision or "This card was already used or has expired.")
        elif message["chat"]["id"] == self.owner:  # a chat with the bot has the user's own id; a group does not
            self.command(message.get("text", ""))

    def command(self, text):
        name, _, rest = text.strip().partition(" ")
        busy = self.task is not None and self.task.is_alive()
        if name == "/stop":
            self.cancel.set()
            self.gate.settle("denied: stopped by the owner")
            self.phone.tell("Stopping. Anything pending is denied." if busy else "Nothing is running.")
        elif name == "/log":
            self.show_log(rest.strip().lstrip("#"))
        elif name == "/model":
            self.phone.tell(f"Model: {self.agent.config.model}\nRequests go to: {self.agent.host}\n"
                            "To change the model, edit config.toml and restart the daemon.")
        elif busy:
            self.phone.tell("Still working on your last message. /stop cancels it.")
        elif name == "/start":
            self.agent.messages.clear()
            self.phone.tell(HELP)
        elif not name or name.startswith("/"):
            self.phone.tell("I can read text messages and these commands: /start /log /model /stop")
        else:
            self.cancel = threading.Event()
            self.task = threading.Thread(target=self.work, args=(text, self.cancel), daemon=True)
            self.task.start()

    def work(self, text, cancel):
        try:
            self.agent.run(text, cancel)
        except Exception as error:  # report it and stay up; the gate has already denied what was pending
            traceback.print_exc()
            self.phone.tell(f"Internal error ({type(error).__name__}). The task ended. /log shows what ran.")

    def show_log(self, number):
        if not number:
            lines = [f"#{row['id']} {clock(row['asked'])} {row['tool']}: {outcome(row)}\n  {brief(row['args'])}"
                     for row in reversed(self.store.recent())]
            self.phone.tell("Last tool calls. /log and a number shows one in full.", visible("\n".join(lines) or "(none)"))
        elif row := self.store.get(int(number) if number.isdecimal() else 0):
            self.phone.tell(f"#{row['id']} {outcome(row)}\nTool: {visible(row['tool'])}\n"
                            f"Model: {row['model']} at {row['host']}\nAsked: {clock(row['asked'])}\n"
                            f"Decided: {clock(row['decided'])}\nStarted: {clock(row['started'])}\n"
                            f"Finished: {clock(row['finished'])}\nDigest: {row['digest'] or '-'}",
                            visible(f"arguments:\n{row['args']}\n\nresult:\n{row['result'] or '-'}"))
        else:
            self.phone.tell(f"There is no call {number}.")


def clock(seconds):
    return time.strftime("%Y-%m-%d %H:%M:%S %Z", time.localtime(seconds)) if seconds else "-"


def outcome(row):
    if row["decision"] is None:
        return "waiting for you"
    if row["started"] is None:
        return f"{row['decision']}, not run"
    if row["finished"] is None:
        return f"{row['decision']}, started, no result recorded"
    return f"{row['decision']}, {'ok' if row['ok'] else 'failed'}, {row['finished'] - row['started']:.1f} s"


def brief(args):
    return args if len(args) <= 60 else args[:60] + "..."


def main():
    if len(sys.argv) > 2:
        sys.exit(__doc__)
    os.umask(0o077)  # the log is for this user alone
    try:
        config = configuration.load(sys.argv[1] if len(sys.argv) == 2 else "config.toml")
    except configuration.ConfigError as error:
        sys.exit(str(error))
    phone = Phone(config.telegram_token, config.allowed_user_id)
    Daemon(config, phone, anthropic.Anthropic(api_key=config.api_key)).run()


if __name__ == "__main__":
    main()
