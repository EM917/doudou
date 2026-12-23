"""The action log: one SQLite row per tool call, written before anything runs."""
import json
import sqlite3
import time
from contextlib import closing

COLUMNS = """id INTEGER PRIMARY KEY, asked REAL NOT NULL, model TEXT NOT NULL, host TEXT NOT NULL,
tool TEXT NOT NULL, args TEXT NOT NULL, digest TEXT, decision TEXT, decided REAL,
started REAL, finished REAL, ok INTEGER, result TEXT"""


class Store:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(mode=0o700, exist_ok=True)
        self._run(f"CREATE TABLE IF NOT EXISTS calls ({COLUMNS})")

    def _run(self, sql, values=()):
        # A new connection each time: the agent thread writes while the poll thread reads.
        with closing(sqlite3.connect(self.path)) as db, db:
            db.row_factory = sqlite3.Row
            cursor = db.execute(sql, values)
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

    def deny_unanswered(self):
        """After a restart nothing is pending any more. Return the ids that were."""
        rows = self._run("SELECT id FROM calls WHERE decision IS NULL ORDER BY id")[1]
        for row in rows:
            self.decide(row["id"], "denied: the daemon restarted")
        return [row["id"] for row in rows]

    def recent(self, count=10):
        return self._run("SELECT * FROM calls ORDER BY id DESC LIMIT ?", (count,))[1]

    def get(self, call):
        rows = self._run("SELECT * FROM calls WHERE id = ?", (call,))[1]
        return rows[0] if rows else None
