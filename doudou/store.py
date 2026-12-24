"""The records on this computer: one row per tool call and one per model request, written before anything happens.
Before an approved write there is one more, with what it replaces. A reply gets its row when all of it has arrived."""
import json
import os
import shutil
import sqlite3
import threading
import time
from contextlib import closing

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (id INTEGER PRIMARY KEY, asked REAL NOT NULL, model TEXT NOT NULL, host TEXT NOT NULL,
    tool TEXT NOT NULL, args TEXT NOT NULL, digest TEXT, decision TEXT, decided REAL,
    started REAL, finished REAL, ok INTEGER, result TEXT);
CREATE TABLE IF NOT EXISTS sent (id INTEGER PRIMARY KEY, at REAL NOT NULL, model TEXT NOT NULL, host TEXT NOT NULL,
    earlier INTEGER NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS replaced (id INTEGER PRIMARY KEY, path TEXT NOT NULL, sha256 TEXT, content TEXT);
CREATE TABLE IF NOT EXISTS replies (id INTEGER PRIMARY KEY, at REAL NOT NULL, model TEXT, stop_reason TEXT NOT NULL,
    stop_details TEXT, usage TEXT, content TEXT NOT NULL);
"""  # replaced: the id is that of the call; without sha256 there was no file, and without content it was not text
# replies: the id is that of the request in sent. The API says which model answered (it can differ from the one asked
# for), why it declined, and the token counts. What it leaves out is empty.


class Store:
    def __init__(self, folder):
        self.folder, self.path = folder, folder / "log.db"
        self.lock = threading.Lock()  # to write from a thread that /stop does not wait for, and to erase
        folder.mkdir(exist_ok=True)
        for _ in range(30):  # Docker on a Mac can show the folder as owned by root for a second after each start
            if folder.stat().st_uid == os.getuid():
                break
            time.sleep(0.1)
        folder.chmod(0o700)  # for this user alone
        self._create()

    def _create(self):
        self.last = []  # the messages of the latest request
        with closing(sqlite3.connect(self.path)) as db:
            db.executescript(SCHEMA)

    def _run(self, sql, values=()):
        # A new connection each time: the agent thread writes while the poll thread reads.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            try:
                cursor = db.execute(sql, values)
            except OverflowError:  # the owner asked for a number that no row can have
                return None, []
            return cursor.lastrowid, cursor.fetchall()

    def record(self, model, host, tool, args):
        return self._run("INSERT INTO calls (asked, model, host, tool, args) VALUES (?, ?, ?, ?, ?)",
                         (time.time(), model, host, tool, json.dumps(args, ensure_ascii=False)))[0]

    def decide(self, call, decision, digest=None, result=None):
        self._run("UPDATE calls SET decision = ?, decided = ?, digest = ?, result = ? WHERE id = ?",
                  (decision, time.time(), digest, result, call))

    def start(self, call):
        self._run("UPDATE calls SET started = ? WHERE id = ?", (time.time(), call))

    def finish(self, call, ok, result):
        self._run("UPDATE calls SET finished = ?, ok = ?, result = ? WHERE id = ?", (time.time(), ok, result, call))

    def keep(self, call, expect, old):
        self._run("INSERT INTO replaced (id, path, sha256, content) VALUES (?, ?, ?, ?)",
                  (call, expect["target"], expect["sha256"], old))

    def old_version(self, call=None):
        """What this call replaced, or the latest one that replaced a text file. None if there is nothing to put back.
        A write with an unknown end (`ok` is NULL) counts, because it may have happened."""
        rows = self._run("SELECT replaced.* FROM replaced JOIN calls USING (id) WHERE sha256 IS NOT NULL AND content "
                         "IS NOT NULL AND started IS NOT NULL AND ok IS NOT 0 AND id = ifnull(?, id) "
                         "ORDER BY id DESC LIMIT 1", (call,))[1]
        return rows[0] if rows else None

    def deny_unanswered(self):
        """After a restart nothing is pending any more. Return the ids that were."""
        rows = self._run("SELECT id FROM calls WHERE decision IS NULL ORDER BY id")[1]
        for row in rows:
            self.decide(row["id"], "denied: the daemon restarted")
        return [row["id"] for row in rows]

    def sent(self, model, host, body):
        """Each request repeats the conversation so far. If it starts with all messages of the row before,
        store only the new ones, and in `earlier` how many were left out. Return the number of the request."""
        messages = body["messages"]
        earlier = len(self.last) if messages[:len(self.last)] == self.last else 0
        number = self._run("INSERT INTO sent (at, model, host, earlier, body) VALUES (?, ?, ?, ?, ?)",
                           (time.time(), model, host, earlier, json.dumps({**body, "messages": messages[earlier:]})))[0]
        self.last = messages
        return number

    def received(self, number, reply):
        """The whole reply to this request, as the API gave it. But if it ended in the middle of a tool call, the SDK
        has left out the argument that was not finished."""
        details, usage = (json.dumps(reply[key], ensure_ascii=False) if reply.get(key) else None
                          for key in ("stop_details", "usage"))
        self._run("INSERT INTO replies (id, at, model, stop_reason, stop_details, usage, content) "
                  "VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (number, time.time(), reply.get("model"), reply["stop_reason"], details, usage,
                   json.dumps(reply["content"], ensure_ascii=False)))

    def request(self, number):
        """The whole body of one request, as it was sent, or None."""
        rows = self._run("SELECT * FROM sent WHERE id <= ? AND id >= (SELECT max(id) FROM sent WHERE id <= ? AND "
                         "earlier = 0) ORDER BY id", (number, number))[1]
        if not rows or rows[-1]["id"] != number:
            return None
        bodies = [json.loads(row["body"]) for row in rows]
        return {**bodies[-1], "messages": [message for body in bodies for message in body["messages"]]}

    def recent(self, table, count=10):
        return self._run(f"SELECT * FROM {table} ORDER BY id DESC LIMIT ?", (count,))[1]

    def get(self, table, number):
        rows = self._run(f"SELECT * FROM {table} WHERE id = ?", (number,))[1]
        return rows[0] if rows else None

    def export(self, name):
        """Write all tables to a new folder with this name as JSON. Return the folder."""
        folder = self.folder / "exports" / name
        folder.mkdir(mode=0o700, parents=True)
        try:  # a task can go on meanwhile, and a reply needs its request, so the replies come first
            for table in ("replies", "sent", "replaced", "calls"):
                rows = [dict(row) for row in self._run(f"SELECT * FROM {table} ORDER BY id")[1]]
                private = os.open(folder / f"{table}.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with open(private, "w", encoding="utf-8") as file:
                    json.dump(rows, file, indent=1, ensure_ascii=False)  # readable for the owner in any language
        except Exception:  # /delete keeps exports, so half of one must not stay behind without a word
            shutil.rmtree(folder)
            raise
        return folder

    def clear(self):
        with self.lock:
            for file in self.folder.glob("log.db*"):  # the journal too, if a crash left one
                file.unlink()
            self._create()
