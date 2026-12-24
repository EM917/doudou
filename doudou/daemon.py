"""The daemon: polls Telegram, answers commands, does what is planned, and runs one agent task at a time.

It holds the bot token, the API key, the records and the approval gate. It never
touches the workspace itself; that is the runner's job. A web search is one more
request to the Claude API, so it goes out from here.

Usage: python -m doudou.daemon [config.toml]
"""
import collections
import fcntl
import json
import math
import os
import re
import sys
import threading
import time
import traceback
from datetime import datetime

from doudou.agent import Agent, source
from doudou.choices import Choices
from doudou.config import LEVELS, NOBODY, ConfigError, load, outside
from doudou.gate import Gate
from doudou.phone import Phone, TelegramError, marked, visible
from doudou.plans import Plans
from doudou.store import Store

HELP = """New conversation. Send me a message to start.

File changes and commands wait for your Approve, and so do a web search that seems to hold a web address and a request \
for a set time. /tools shows if reads, other searches and reminders do too. Every tool call is logged.

If you write a message while a call of the model waits for your tap, that denies it, and the model gets your message.

You can say: remind me tomorrow at three to call the bank.

/undo puts back the latest old version that is kept, /undo 12 what call 12 replaced
/log shows the last tool calls, /log 12 shows one in full
/sent shows the last requests to a model, /sent 12 shows one in full
/plans shows your reminders and the requests for a set time, /plans off 3 removes one
/model shows the models you trust, /model 2 switches
/tools shows what each tool may do, and makes it stricter
/stop cancels the current task and denies anything pending
/start begins a new conversation
/export writes your records to a folder on the computer
/delete erases them, after you confirm"""

PAUSE = 5  # seconds, after Telegram could not be reached
WAIT, SHORT_WAIT = 50, 5  # seconds that Telegram may hold a request for updates; the short one while a task runs
LOOSEN = ("On the computer: edit config.toml, delete data/phone.json and restart the daemon. That drops all limits set "
          "on the phone. The model stays.")


class Daemon:
    def __init__(self, config, phone):
        self.owner, self.phone = config.allowed_user_id, phone
        self.store = Store(config.data)
        self.gate = Gate(config.approval_timeout_seconds)
        self.wipe = Gate(60)  # for the card that /delete sends
        self.choices = Choices(config)
        self.plans = Plans(config)
        self.agent = Agent(config, phone, self.store, self.gate, self.choices, self.plans)
        self.task = None
        self.cancel = threading.Event()

    def run(self):
        with open(self.store.folder / "lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:  # two daemons would answer the same taps and deny each other's cards
                sys.exit(f"Another daemon already uses {self.store.folder}.")
            self.poll()

    def poll(self):
        calls = ", ".join(f"#{call}" for call in self.store.deny_unanswered())
        print("daemon: polling Telegram", flush=True)
        if self.owner == NOBODY:  # there is no such chat, so a message to it would only print an error
            print("daemon: allowed_user_id is still 1. Send your bot a message, and your user id appears here.",
                  flush=True)
        else:
            self.phone.tell(f"Doudou started, with a new conversation.\n{self.where()}"
                            + (f"\nThe daemon restarted. Now denied, and never run: {calls}" if calls else ""))
        offset, seen = 0, collections.deque(maxlen=100)
        while True:
            try:
                updates = self.phone.updates(offset, self.patience())
            except TelegramError as error:
                if error.code in (401, 404):
                    sys.exit("Telegram does not accept the bot token.")
                print(f"daemon: {error}", file=sys.stderr, flush=True)
                time.sleep(PAUSE)
                continue
            for update in updates:
                if update["update_id"] in seen:  # a repeat; a lower number is not, they can start again anywhere
                    continue
                seen.append(update["update_id"])
                offset = update["update_id"] + 1
                try:
                    self.handle(update)
                except Exception as error:  # one odd update must not end the daemon
                    report(error)
                    self.phone.tell(f"Internal error ({type(error).__name__}). Your last message was not handled.")
            try:  # only now that Telegram has answered: after a sleep the network can take a while to come back
                self.run_plans()
            except Exception as error:
                report(error)
                self.phone.tell(f"Internal error ({type(error).__name__}). A plan that was due did not run.")

    def next_plan(self):
        """The plan that is due next, or None. A request has to wait for the task that runs, a message does not."""
        busy = self.busy()
        plans = [plan for plan in self.plans.all if plan.kind == "message" or not busy]
        return min(plans, key=lambda plan: self.plans.left(plan.when), default=None) if self.may_run_plans() else None

    def may_run_plans(self):
        return self.choices.level("plan") != "off"

    def patience(self):
        """How long to wait for updates: until the next plan is due, and never long while a task runs, because it can
        set a plan for the next minute and it can hold up a request."""
        most = SHORT_WAIT if self.busy() else WAIT
        plan = self.next_plan()
        return max(0, min(most, math.ceil(self.plans.left(plan.when)))) if plan else most

    def run_plans(self):
        """Send or start what is due. The next time is saved before that. So if the daemon dies in between, this one
        time is lost. The other way round it would come twice, and a request that runs twice can do harm."""
        while (plan := self.next_plan()) and self.plans.left(plan.when) <= 0:
            self.plans.move_on(plan)
            overdue, text = self.plans.overdue(plan), marked(visible(plan.text))
            if plan.kind == "message":
                self.phone.tell(f"Reminder {plan.number}, set by {plan.model} on {plan.made}{overdue}:", text)
            else:
                self.agent.start_over()
                self.phone.tell(f"Plan {plan.number}, {plan.rhythm}{overdue}: this request starts now, in a new "
                                f"conversation.\n{self.where()}", text)
                self.agent.news = self.plans.note(plan, self.agent.model)
                self.agent.searched = any(each.web for each in (plan, *self.plans.today(plan)))
                self.begin(self.agent.run, plan.text)

    def handle(self, update):
        tap, message = update.get("callback_query"), update.get("message")
        sender = (tap or message or {}).get("from", {}).get("id")
        if sender != self.owner:
            print(f"daemon: dropped an update from user id {sender}"
                  + (f". If you sent it, write allowed_user_id = {sender} in config.toml and restart the daemon."
                     if sender and self.owner == NOBODY else ""), flush=True)
        elif tap:
            data = tap.get("data", "")
            decision = self.gate.tap(data)
            if decision is None and (wipe := self.wipe.tap(data)):
                decision = self.delete() if wipe == "approved" else "Nothing was deleted."
                self.phone.tell(decision)
            self.phone.answer_tap(tap["id"], decision or "This card was already used or has expired.")
        elif message["chat"]["id"] == self.owner:  # a chat with the bot has the user's own id; a group does not
            if "forward_origin" in message or "via_bot" in message:  # via_bot: picked from what another bot offered
                self.phone.tell("Not read: a forwarded message, or one that another bot wrote, is not your own words. "
                                "You can paste its text.")
            else:
                self.command(message.get("text", ""), message.get("date", 0), message["message_id"])

    def busy(self):
        return self.task is not None and self.task.is_alive()

    def where(self):
        return f"Model: {self.agent.model.name}\nRequests go to: {self.agent.model.host}"

    def command(self, text, sent, number):
        name, _, rest = re.sub(r"\A/undo_", "/undo ", text.strip()).partition(" ")  # a tap on /undo_12 sends that
        rest = rest.strip()
        if name == "/stop":
            self.cancel.set()
            self.gate.settle("denied: stopped by the owner")
            self.wipe.settle("denied: stopped by the owner")
            self.phone.tell("Stopping. Anything pending is denied." if self.busy() else "Nothing is running.")
        elif name == "/log":
            self.show_log(rest.lstrip("#"))
        elif name == "/sent":
            self.show_sent(rest.lstrip("#"))
        elif name == "/tools":
            self.set_tool(rest.split())
        elif name == "/plans":
            self.remove_plan(rest) if rest else self.show_plans()
        elif name == "/model" and not rest:
            models = "\n".join(f"{number} {model.name} at {model.host}"
                               for number, model in enumerate(self.agent.models.values(), 1))
            self.phone.tell(f"{self.where()}\n\n{models}\n\n/model and a number switches, and starts a new "
                            "conversation. To add a model, edit config.toml on the computer.")
        elif name == "/export":
            folder = self.store.export(f"{self.plans.now():%Y-%m-%d-%H%M%S}")
            self.phone.tell(f"Written on the computer, and not sent here:\n{outside(str(folder))}")
        elif self.busy():
            words = name and not name.startswith("/")
            taken = self.gate.answer(self.plans.late(sent) + text, number) if words else None
            if taken is False:
                self.phone.tell("You wrote this before the card that is waiting now, so it was not read. If you send "
                                "it again, that denies the call, and the model gets your message.")
            elif not taken:
                state = ("A card is waiting for your Approve or Deny" if self.gate.pending
                         else "A task is still running")
                self.phone.tell(f"{state}, so this was not read. Send it again later, or cancel the task with /stop.")
        elif name == "/model":
            self.switch_model(rest)
        elif name == "/delete":
            approval = self.wipe.open(b"delete")
            self.phone.tell("Erase the log, the record of requests and replies, the old versions for /undo and "
                            "this conversation from the computer?\n"
                            "This cannot be undone. It does not touch your workspace, your exports, your plans or "
                            "your tool settings, nor the copies that Telegram and a cloud model's provider hold.",
                            buttons=[("Erase", approval.button("a")), ("Keep", approval.button("d"))])
        elif name == "/undo":
            self.undo(rest.lstrip("#"))
        elif name == "/start":
            self.agent.start_over()
            self.phone.tell(HELP)
        elif not name or name.startswith("/"):
            self.phone.tell("I can read text messages and these commands: "
                            "/start /undo /log /sent /plans /model /tools /stop /export /delete")
        else:
            self.wipe.settle("denied by the owner")  # the card of /delete: a message in place of a tap is no Erase
            self.begin(self.agent.run, self.plans.late(sent) + text)

    def begin(self, job, what):
        self.cancel = threading.Event()
        self.task = threading.Thread(target=self.work, args=(job, what, self.cancel), daemon=True)
        self.task.start()

    def undo(self, number):
        if number and not number.isdecimal():
            return self.phone.tell("Write it like this: /undo 12")
        old = self.store.old_version(int(number) if number else None)
        if not old:
            self.phone.tell(self.why_no_undo(number))
        elif self.choices.level("write_file") == "off":
            self.phone.tell(f"write_file is off, so nothing can be put back. {LOOSEN}")
        else:
            self.begin(self.agent.undo, old)

    def why_no_undo(self, number):
        if not number:
            return ("No old version is kept, so there is nothing to put back. A new file has none, and /delete erases "
                    "them.")
        row = self.store.get("calls", int(number))
        if not row:
            return f"There is no call {number}. /delete erases the calls and the old versions."
        if row["tool"] != "write_file":
            return f"#{row['id']} was not a call of write_file. Nothing else can be undone."
        if row["started"] is None or row["ok"] == 0:
            return f"#{row['id']} changed no file, so there is nothing to undo. /log {row['id']} says why."
        kept = self.store.get("replaced", row["id"])
        if not kept:
            return f"#{row['id']} ran before Doudou kept old versions."
        if kept["sha256"] is None:
            return f"#{row['id']} made a new file, so there is no old version."
        return f"#{row['id']} replaced a file that was not text. Its old version was not kept."

    def remove_plan(self, words):
        verb, _, number = words.partition(" ")
        number = number.strip().lstrip("#")
        plan = next((plan for plan in self.plans.all if str(plan.number) == number), None)
        if verb != "off" or not number.isdecimal():
            self.phone.tell("Write it like this: /plans off 3")
        elif not plan:
            self.phone.tell(f"There is no plan {number}. /plans lists them.")
        else:
            self.plans.remove(plan)
            self.phone.tell(f"Plan {number} is removed: {plan.rhythm}.")

    def show_plans(self):
        plans = [f"Plan {plan.number}: {plan.day}, {plan.repeat}\n{plan.kind}, set by {plan.model} on {plan.made}\n"
                 f"{marked(visible(plan.text))}" for plan in sorted(self.plans.all, key=lambda plan: plan.at)]
        off = "" if self.may_run_plans() else f"\nThe tool plan is off, so none of these runs. {LOOSEN}"
        self.phone.tell(f"Your plans, {self.plans.zone.key} time. /plans off and a number removes one.{off}",
                        "\n\n".join(plans) or "(none)")

    def switch_model(self, number):
        names = list(self.agent.models)
        if not (number.isdecimal() and 1 <= int(number) <= len(names)):
            return self.phone.tell(f"There is no model {number}. /model lists them.")
        self.choices.pick(names[int(number) - 1])
        self.agent.start_over()
        self.phone.tell(f"New conversation. This model gets nothing that was said before, but it can read "
                        f"the same workspace.\n{self.where()}")

    def set_tool(self, words):
        if words:
            tool, level = words if len(words) == 2 else ("", "")
            if level not in LEVELS.get(tool, ()):
                return self.phone.tell("Write it like this: /tools read_file ask")
            if not self.choices.tighten(tool, level):
                return self.phone.tell(f"Nothing changed. The phone can only make a tool stricter. {LOOSEN}")
            if level == "off":
                self.gate.settle("denied: a tool was turned off")
        known = [tool["name"] for tool in self.agent.known]
        lines = [f"{tool}: {self.choices.level(tool)} (of {', '.join(levels)})"
                 + ("" if tool in known else ", but not with a local model") for tool, levels in LEVELS.items()]
        if not self.may_run_plans():
            lines.append("While plan is off, nothing that is planned runs either. /plans shows what there is.")
        self.phone.tell("\n".join([*lines, "\n/tools read_file ask makes that tool stricter. To loosen one:", LOOSEN]))

    def delete(self):
        if self.busy():
            return "Still working. Nothing was deleted. Send /stop, then /delete again."
        self.store.clear()
        self.agent.start_over()
        return ("Erased. This is a new conversation. Calls and requests count from 1 again, so a number in an older "
                "message does not fit any more.")

    def work(self, job, what, cancel):
        try:
            job(what, cancel)
        except Exception as error:  # report it and stay up; the gate has already denied what was pending
            report(error)
            lost = "\nThe model did not get your last message. Send it again." if self.agent.words else ""
            self.phone.tell(f"Internal error ({type(error).__name__}). The task ended. /log shows what ran.{lost}")

    def clock(self, seconds):
        return f"{datetime.fromtimestamp(seconds, self.plans.zone):%Y-%m-%d %H:%M:%S %Z}" if seconds else "-"

    def show_log(self, number):
        if not number:
            lines = [f"#{row['id']} {self.clock(row['asked'])} {brief(row['tool'])}: {outcome(row)}\n"
                     f"  {brief(row['args'])}" for row in reversed(self.store.recent("calls"))]
            self.phone.tell("Last tool calls. /log and a number shows one in full.",
                            visible("\n".join(lines) or "(none)"))
        elif row := number.isdecimal() and self.store.get("calls", int(number)):
            self.phone.tell(f"#{row['id']} {outcome(row)}\nTool: {visible(brief(row['tool']))}\n"
                            f"{source(row)}\nAsked: {self.clock(row['asked'])}\n"
                            f"Decided: {self.clock(row['decided'])}\nStarted: {self.clock(row['started'])}\n"
                            f"Finished: {self.clock(row['finished'])}\nDigest: {row['digest'] or '-'}",
                            visible(f"arguments:\n{row['args']}\n\nresult:\n{row['result'] or '-'}"))
        else:
            self.phone.tell(f"There is no call {number}.")

    def show_sent(self, number):
        if not number:
            lines = []
            for row in reversed(self.store.recent("sent")):
                new = json.loads(row["body"])["messages"]
                lines.append(f"#{row['id']} {self.clock(row['at'])} to {row['model']} at {row['host']}: "
                             f"{row['earlier'] + len(new)} messages\n  {brief(gist(new))}")
            self.phone.tell("Last requests to a model. /sent and a number shows one in full.",
                            visible("\n".join(lines) or "(none)"))
        elif row := number.isdecimal() and self.store.get("sent", int(number)):
            body = json.dumps(self.store.request(int(number)), ensure_ascii=False, indent=1)
            self.phone.tell(f"#{row['id']} {self.clock(row['at'])}\nTo {row['model']} at {row['host']}", visible(body))
        else:
            self.phone.tell(f"There is no request {number}.")


def report(error):
    """Print where it broke, without the error's own text: that can quote the conversation, and /delete is not able
    to erase what was printed."""
    traceback.print_tb(error.__traceback__)
    print(f"daemon: {type(error).__name__}", file=sys.stderr, flush=True)


# What Doudou puts on top of the owner's words: the time, and sometimes a note. A question to look up has neither.
ON_TOP = re.compile(r"\A\[\w+, \d{4}-\d\d-\d\d \d\d:\d\d, [^]\n]+\]\n(\[From Doudou: .*?\]\n\n)*", re.DOTALL)


def gist(new):
    """What a request added: the owner's words or a question to look up, or the last of some tool results. If the owner
    answered a card in words, those come behind the results."""
    if not new:
        return "(sent again)"
    if new[-1]["role"] == "assistant":  # a paused search, sent back to be finished
        return "(the search goes on)"
    last = new[-1]["content"]
    if isinstance(last, list):
        if last[-1]["type"] == "tool_result":
            return last[-1]["content"]
        last = last[-1]["text"]
    return ON_TOP.sub("", last)


def outcome(row):
    if row["decision"] is None:
        return "waiting for you"
    if row["started"] is None:
        return f"{row['decision']}, not run"
    if row["finished"] is None:
        return f"{row['decision']}, started, no result recorded"
    return f"{row['decision']}, {'ok' if row['ok'] else 'failed'}, {row['finished'] - row['started']:.1f} s"


def brief(text):
    text = text.replace("\n", " ")
    return text if len(text) <= 60 else text[:60] + "..."


def main():
    if len(sys.argv) > 2:
        sys.exit(__doc__)
    os.umask(0o077)  # the log is for this user alone
    try:
        config = load(sys.argv[1] if len(sys.argv) == 2 else "config.toml")
        daemon = Daemon(config, Phone(config.telegram_token, config.allowed_user_id))
    except (ConfigError, OSError) as error:  # OSError: a file that this user cannot open
        sys.exit(outside(str(error)))
    daemon.run()


if __name__ == "__main__":
    main()
