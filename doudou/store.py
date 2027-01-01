"""The records on this computer: one row per tool call and one per model request, written before anything happens.
Before an approved change there is one more, with all of it, old and new. A reply gets its row when it is complete."""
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
CREATE TABLE IF NOT EXISTS changes (id INTEGER PRIMARY KEY, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS carried (request INTEGER NOT NULL, call INTEGER NOT NULL, path TEXT,
    told INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (request, call));
"""  # replies: the id is that of the request in sent. The API says which model answered (it can differ from the one
# asked for), why it declined, and the token counts. What it leaves out is empty.
# changes: the id is that of the call, and the digest of the call is that of the payload. /undo swaps its two sides
# replaced: old versions from before there was the table changes. They are in /export, and nothing else reads them
# carried: which files (path) and which outputs of commands (no path) each request held, by the number of the call, and
# what the owner was told: 0 nothing, 1 that it may have been sent, 2 that it was. A file that the owner sent from the
# phone has a call too, named attach. Its path is just the name it came with, so it says nothing about the workspace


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
        self.last = None, None, []  # the model, host and messages of the latest request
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

    def attach(self, name, size, sha256, note=""):
        """A file that the owner sent from the phone. It gets the number of a call, so that all that is said about what
        went to a company holds for it too. Its text is written before the request, which can still fail."""
        now, args = time.time(), json.dumps({"name": name, "bytes": size, "sha256": sha256}, ensure_ascii=False)
        return self._run("INSERT INTO calls (asked, model, host, tool, args, decision, decided, started, finished, ok, "
                         "result) VALUES (?, 'a file from your phone', '', 'attach', ?, 'sent by you', ?, ?, ?, 1, ?)",
                         (now, args, now, now, now, "You sent it for the model. /sent and its name say if it went."
                          + note))[0]

    def decide(self, call, decision, digest=None, result=None):
        self._run("UPDATE calls SET decision = ?, decided = ?, digest = ?, result = ? WHERE id = ?",
                  (decision, time.time(), digest, result, call))

    def start(self, call):
        self._run("UPDATE calls SET started = ? WHERE id = ?", (time.time(), call))

    def finish(self, call, ok, result):
        self._run("UPDATE calls SET finished = ifnull(finished, ?), ok = ?, result = ? WHERE id = ?",
                  (time.time(), ok, result, call))  # a command's result gets longer after the card

    def keep(self, call, payload):
        self._run("INSERT INTO changes (id, payload) VALUES (?, ?)", (call, payload.decode()))

    def rewritten(self, path, host, call):
        """Whether a later call put something at this path that the company at this host does not know from its own
        model: a command, an /undo, or a write_file by a model at another host."""
        return bool(self._run("""SELECT 1 FROM changes JOIN calls USING (id), json_each(payload, '$.args.changes')
            WHERE calls.id > ? AND (tool != 'write_file' OR host != ?) AND ok IS NOT 0 AND
            json_extract(value, '$.path') = ? AND json_extract(value, '$.new') IS NOT NULL""", (call, host, path))[1])

    def undoable(self, call=None):
        """The changes of this call, or those that were kept of this command, or of the latest call that changed
        something. None if there are none. One with an unknown end (`ok` is NULL) counts, it may have happened."""
        rows = self._run("SELECT id, payload FROM changes JOIN calls USING (id) WHERE started IS NOT NULL AND ok IS "
                         "NOT 0 AND (id = ifnull(?, id) OR tool = 'keep' AND args = ?) ORDER BY id DESC LIMIT 1",
                         (call, json.dumps({"of": call})))[1]
        return rows[0] if rows else None

    def still_open(self):
        """The changes that had begun and have no known end. If one was cut off, half of it can be in the workspace."""
        return self._run("SELECT id, payload FROM changes JOIN calls USING (id) WHERE started IS NOT NULL AND finished "
                         "IS NULL ORDER BY id")[1]

    def cut_off(self):
        """After a restart: the calls that waited for the owner, which are denied now, and those that had begun."""
        rows = self._run("SELECT * FROM calls WHERE decision IS NULL OR started IS NOT NULL AND finished IS NULL "
                         "ORDER BY id")[1]
        for row in rows:
            if row["decision"] is None:
                self.decide(row["id"], "denied: the daemon restarted")
        return [row for row in rows if row["decision"] is None], [row for row in rows if row["decision"]]

    def sent(self, model, host, body, carries=()):
        """Each request repeats the conversation so far. If it starts with all messages of the row before,
        store only the new ones, and in `earlier` how many were left out. Return the number of the request."""
        messages, (*to, last) = body["messages"], self.last
        earlier = len(last) if to == [model, host] and messages[:len(last)] == last else 0
        with closing(sqlite3.connect(self.path)) as db, db:  # both tables, or nothing is sent
            number = db.execute("INSERT INTO sent (at, model, host, earlier, body) VALUES (?, ?, ?, ?, ?)", (
                time.time(), model, host, earlier, json.dumps({**body, "messages": messages[earlier:]}))).lastrowid
            db.executemany("INSERT INTO carried (request, call, path) VALUES (?, ?, ?)",
                           [(number, *result) for result in carries])
        self.last = model, host, messages
        return number

    def untold(self):
        """What went to a company and the owner was not told: one row for each call, in the order of the calls, with
        the latest request that held it and got a whole reply. Without `arrived` none did, and it is just the latest.
        What may have been sent is told once more when it surely was. `before` counts earlier reads of the same file
        that surely were. Two files from the phone can have one name and be different, so there it counts nothing."""
        with self.lock:  # after /stop a request can still be on its way into the record
            return self._run("""SELECT call, path, tool, args, sent.host, max(replies.id) AS arrived,
                ifnull(max(replies.id), max(request)) AS request,
                (SELECT count(*) FROM carried AS older JOIN sent AS its ON its.id = older.request
                 JOIN replies AS answer ON answer.id = older.request JOIN calls AS early ON early.id = older.call
                 WHERE older.call < c.call AND older.path = c.path AND its.host = sent.host AND
                 calls.tool = 'read_file' AND early.tool = 'read_file') AS before
                FROM carried AS c JOIN calls ON calls.id = call JOIN sent ON sent.id = request
                LEFT JOIN replies ON replies.id = request WHERE sent.model NOT LIKE 'ollama/%'
                GROUP BY call HAVING max(told) < 1 + (max(replies.id) IS NOT NULL) ORDER BY call""")[1]

    def told(self, rows):
        for row in rows:
            self._run("UPDATE carried SET told = ? WHERE call = ?", (2 if row["arrived"] else 1, row["call"]))

    def went(self):
        """For each file and each host that got it, from read_file or from the owner's phone (`tool` says which): the
        latest call, and the first and the last request that held it. The last one and `arrived` are as in untold.
        `latest` can be a later one without an answer. Each file from the phone is one of its own, whatever its name."""
        return self._run("SELECT path, tool, sent.host, sent.model LIKE 'ollama/%' AS local, max(call) AS call, "
                         "min(request) AS first, ifnull(max(replies.id), max(request)) AS last, max(request) AS "
                         "latest, max(replies.id) AS arrived FROM carried JOIN calls ON calls.id = call JOIN sent ON "
                         "sent.id = request LEFT JOIN replies ON replies.id = request WHERE path IS NOT NULL "
                         "GROUP BY path, tool, sent.host, CASE tool WHEN 'attach' THEN call END ORDER BY call")[1]

    def outputs(self):
        """The commands whose output went to a company."""
        return self._run("SELECT call, calls.args, sent.host, 0 AS local, max(replies.id) AS arrived FROM carried "
                         "JOIN calls ON calls.id = call JOIN sent ON sent.id = request LEFT JOIN replies ON "
                         "replies.id = request WHERE path IS NULL AND sent.model NOT LIKE 'ollama/%' "
                         "GROUP BY call, sent.host")[1]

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
        """The last rows. Without files from the phone, because one album would leave no room for the calls."""
        only = "WHERE NOT (tool = 'attach' AND host = '')" if table == "calls" else ""
        return self._run(f"SELECT * FROM {table} {only} ORDER BY id DESC LIMIT ?", (count,))[1]

    def get(self, table, number):
        rows = self._run(f"SELECT * FROM {table} WHERE id = ?", (number,))[1]
        return rows[0] if rows else None

    def export(self, name):
        """Write all tables to a new folder with this name as JSON. Return the folder."""
        folder = self.folder / "exports" / name
        folder.mkdir(mode=0o700, parents=True)
        try:  # a task can go on meanwhile: a reply needs its request, and a change its call
            for table in ("replies", "carried", "sent", "changes", "replaced", "calls"):
                rows = [dict(row) for row in self._run(f"SELECT * FROM {table} ORDER BY rowid")[1]]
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
