"""/undo puts an old version back, and does it like any other change: with a new number, a card and an Approve."""
import json
import os
import sqlite3
import stat
from contextlib import closing

import pytest
from fakes import timeless, tool

from doudou import agent
from doudou.store import SCHEMA


def write(rig, path, content, answer="approve"):
    """Let the model write a file, and tap. Return what the phone says then."""
    start = len(rig.telegram.sent)
    rig.model.will(tool("write_file", path=path, content=content))
    rig.telegram.message("please")
    card = rig.card(after=start)
    rig.telegram.tap(card[answer])
    rig.said("claude-test:\nok", start)
    rig.idle()
    return rig.said(f"#{len(rig.rows())} ", card["next"])["text"]


def undo(rig, words="/undo", answer="approve"):
    """Send /undo and tap. Return the card and what the phone says then."""
    start = len(rig.telegram.sent)
    rig.telegram.message(words)
    card = rig.card(after=start)
    rig.telegram.tap(card[answer])
    said = rig.said(f"#{len(rig.rows())} ", card["next"])["text"]
    rig.idle()
    return card, said


def test_undo_puts_the_old_version_back_and_can_be_undone(rig):
    notes = rig.workspace / "notes.txt"
    notes.write_text("one\ntwo\n")
    assert write(rig, "notes.txt", "one\n2\n") == (
        "#1 approved. Wrote 6 bytes to notes.txt.\n/undo_1 puts the old version back.\n/log 1 shows the details.")
    notes.write_text("one\n2\nadded by the owner\n")
    asked = len(rig.model.requests)
    rig.telegram.message("/undo 1")
    card = rig.card(after=len(rig.telegram.sent) - 1)
    assert card["shown"].startswith('#2 Approve this call?\nTool: write_file\nPath: "notes.txt"\n'
                                    'Writes to: "notes.txt" (file exists)\nFrom you: /undo 1\nDigest: ')
    assert "| -2\n| -added by the owner\n| +two\n" in card["shown"]  # against the file as it is now
    assert notes.read_text() == "one\n2\nadded by the owner\n" and rig.rows()[1]["started"] is None
    rig.telegram.tap(card["approve"])
    rig.said("#2 approved. Wrote 8 bytes to notes.txt.\n/undo_2 puts the old version back.")
    assert notes.read_text() == "one\ntwo\n"
    rig.idle()
    undo(rig, "/undo_2")  # Telegram makes a link of this, and a tap sends it. Of "/undo 2" it would send "/undo"
    assert notes.read_text() == "one\n2\nadded by the owner\n"
    assert len(rig.model.requests) == asked  # no model has a part in this
    rig.telegram.message("/log 2")
    rig.said("#2 approved, ok, ")
    rig.said("\nTool: write_file\nFrom you: /undo 1\nAsked: ")


def test_undo_alone_takes_the_latest_change_that_can_be_undone(rig):
    (rig.workspace / "a").write_text("old a")
    (rig.workspace / "b").write_text("old b")
    (rig.workspace / "picture").write_bytes(b"\xff\x00")
    write(rig, "a", "new a")
    write(rig, "b", "new b")
    write(rig, "a", "newer a", "deny")
    write(rig, "c", "new file")
    write(rig, "picture", "text")
    assert "From you: /undo 2\n" in undo(rig, answer="deny")[0]["shown"]
    assert "From you: /undo 2\n" in undo(rig)[0]["shown"]  # one that was denied does not count
    assert "From you: /undo 7\n" in undo(rig)[0]["shown"]  # and one that ran does
    assert (rig.workspace / "a").read_text() == "new a" and (rig.workspace / "b").read_text() == "new b"


def test_an_undo_that_is_denied_changes_nothing(rig):
    (rig.workspace / "a").write_text("old")
    write(rig, "a", "new")
    assert undo(rig, answer="deny")[1] == "#2 denied by the owner. Nothing ran."
    rig.telegram.message("/undo")
    rig.card(after=len(rig.telegram.sent) - 1)
    rig.telegram.message("/stop")
    rig.said("#3 denied: stopped by the owner. Nothing ran.")
    assert (rig.workspace / "a").read_text() == "new"
    rig.idle()
    rig.telegram.message("next")
    rig.model.wait_for_requests(3)
    assert timeless(rig.model.requests[-1]["messages"])[-1]["content"] == "next"


def test_undo_does_not_overwrite_what_changed_after_its_card(rig):
    (rig.workspace / "a").write_text("old")
    write(rig, "a", "new")
    rig.telegram.message("/undo")
    card = rig.card(after=len(rig.telegram.sent) - 1)
    (rig.workspace / "a").write_text("meanwhile")
    rig.telegram.tap(card["approve"])
    said = rig.said("#2 approved. Refused: the file changed after the card was shown.")["text"]
    assert "/undo" not in said and (rig.workspace / "a").read_text() == "meanwhile"
    rig.idle()
    rig.telegram.message("/undo 2")
    rig.said("#2 changed no file, so there is nothing to undo. /log 2 says why.")


@pytest.mark.parametrize("old", [b"", b"no line end", b"a\r\nb\rc\n\n", "\ufeff你好 \u202e\n".encode(), b"a\0b\n"])
def test_the_old_version_comes_back_byte_for_byte(rig, old):
    (rig.workspace / "a").write_bytes(old)
    write(rig, "a", "new")
    undo(rig)
    assert (rig.workspace / "a").read_bytes() == old


def test_undo_brings_back_a_file_that_is_gone_and_follows_no_link_to_another_one(rig):
    (rig.workspace / "a").write_text("old a")
    (rig.workspace / "b").write_text("b")
    (rig.workspace / "link").symlink_to("a")
    write(rig, "link", "new a")
    (rig.workspace / "a").unlink()
    (rig.workspace / "link").unlink()
    (rig.workspace / "link").symlink_to("b")
    assert 'Writes to: "a" (new file, ' in undo(rig)[0]["shown"]
    assert (rig.workspace / "a").read_text() == "old a" and (rig.workspace / "b").read_text() == "b"


def test_a_file_that_undo_brings_back_is_for_the_owners_user_alone(rig):
    """The old permissions are not kept, and it may have been private."""
    note = "readable for your own user alone: the old permissions are not kept"
    (rig.workspace / "a").write_text("old")
    (rig.workspace / "a").chmod(0o640)
    write(rig, "a", "new")
    assert note not in undo(rig)[0]["shown"]  # the file is there, and keeps what it has
    assert stat.S_IMODE((rig.workspace / "a").stat().st_mode) == 0o640
    (rig.workspace / "a").unlink()
    assert f'\nWrites to: "a" (new file, {note})\n' in undo(rig)[0]["shown"]
    assert (rig.workspace / "a").read_text() == "new" and stat.S_IMODE((rig.workspace / "a").stat().st_mode) == 0o600
    start = len(rig.telegram.sent)
    write(rig, "b", "from the model")
    assert 'Writes to: "b" (new file)\n' in rig.card(after=start)["shown"]
    os.close(os.open(rig.workspace / "c", os.O_CREAT, 0o644))  # as any new file: less than 644 if the umask says so
    assert (rig.workspace / "b").stat().st_mode == (rig.workspace / "c").stat().st_mode


def test_it_says_why_a_call_cannot_be_undone(rig):
    (rig.workspace / "a").write_text("old")
    (rig.workspace / "picture").write_bytes(b"\xff\x00")
    rig.telegram.message("/undo")
    rig.said("No old version is kept, so there is nothing to put back. A new file has none, and /delete erases them.")
    rig.model.will(tool("run_command", command="true"))
    rig.telegram.message("go")
    card = rig.card()
    assert "\nTool: run_command\nA command cannot be undone.\nModel: " in card["shown"]
    rig.telegram.message("/undo")
    rig.said("A card is waiting for your Approve or Deny, so this was not read.")
    rig.telegram.tap(card["approve"])
    assert "/undo" not in rig.said("#1 approved")["text"]
    rig.idle()
    assert "/undo" not in write(rig, "a", "new", "deny") + write(rig, "b", "new") + write(rig, "picture", "new")
    write(rig, "a", "new")
    with closing(sqlite3.connect(rig.home / "data" / "log.db")) as db, db:
        db.execute("DELETE FROM replaced WHERE id = 5")  # as if it had run before there was this table
    for number, why in ((1, "was not a call of write_file. Nothing else can be undone."),
                        (2, "changed no file, so there is nothing to undo."),
                        (3, "made a new file, so there is no old version."),
                        (4, "replaced a file that was not text. Its old version was not kept."),
                        (5, "ran before Doudou kept old versions.")):
        rig.telegram.message(f"/undo {number}")
        rig.said(f"#{number} {why}")
    for words in ("/undo 9", f"/undo {9 ** 30}", f"/log {9 ** 30}"):
        start = len(rig.telegram.sent)
        rig.telegram.message(words)
        rig.said(f"There is no call {words.split()[1]}.", start)
    rig.telegram.message(f"/sent {9 ** 30}")
    rig.said(f"There is no request {9 ** 30}.")
    rig.telegram.message("/undo it")
    rig.said("Write it like this: /undo 12")
    assert len(rig.rows()) == 5


def test_undo_does_not_get_around_a_tool_that_is_off(rig):
    (rig.workspace / "a").write_text("old")
    write(rig, "a", "new")
    rig.telegram.message("/tools write_file off")
    rig.telegram.message("/undo")
    rig.said("write_file is off, so nothing can be put back.")
    assert len(rig.rows()) == 1 and (rig.workspace / "a").read_text() == "new"


def test_undo_says_why_there_is_no_card(rig):
    (rig.workspace / "a").write_text("old")
    write(rig, "a", "new")
    rig.runner.kill()
    rig.runner.wait()
    rig.telegram.message("/undo")
    rig.said("#2 The runner is not reachable. Nothing ran.")


def test_without_a_copy_of_the_old_version_nothing_is_written(rig, monkeypatch):
    def full_disk(*args):
        raise OSError("disk full")
    monkeypatch.setattr(rig.daemon.store, "keep", full_disk)
    (rig.workspace / "a").write_text("old")
    rig.model.will(tool("write_file", path="a", content="new"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("Internal error (OSError)")
    assert (rig.workspace / "a").read_text() == "old" and rig.rows()[0]["started"] is None


def test_a_write_that_the_daemon_did_not_live_to_see_can_be_undone(make_rig):
    rig = make_rig()
    (rig.workspace / "a").write_text("old")
    daemon = rig.spawn_daemon("import os; from doudou.store import Store; Store.finish = lambda *_: os._exit(9)\n")
    rig.model.will(tool("write_file", path="a", content="new"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    assert daemon.wait(timeout=15) == 9 and (rig.workspace / "a").read_text() == "new"
    rig.start_daemon()
    undo(rig)
    assert (rig.workspace / "a").read_text() == "old"


def test_a_write_with_an_unknown_end_can_be_undone(rig, monkeypatch):
    real = agent.call_runner

    def goes_away(path, payload, cancel):
        reply = real(path, payload, cancel)
        lost = {"ok": None, "text": "The runner went away. Part of the call may have happened."}
        return lost if json.loads(payload)["tool"] == "write_file" else reply
    monkeypatch.setattr(agent, "call_runner", goes_away)
    (rig.workspace / "a").write_text("old")
    assert "\n/undo_1 puts the old version back.\n" in write(rig, "a", "new")
    assert rig.model.results()[0]["is_error"]
    undo(rig)
    assert (rig.workspace / "a").read_text() == "old"


def test_the_model_is_told_that_its_memory_of_the_files_is_old(rig):
    (rig.workspace / "a").write_text("old")
    write(rig, "a", "new")
    undo(rig)
    undo(rig)
    for words in ("next", "and then"):
        count = len(rig.model.requests)
        rig.telegram.message(words)
        rig.model.wait_for_requests(count + 1)
        rig.idle()
    said = [message["content"] for message in timeless(rig.model.requests[-1]["messages"]) if message["role"] == "user"]
    assert said[-2:] == [f"{agent.AFTER_UNDO}next", "and then"]
    rig.telegram.message("/sent")
    assert "messages\n  next\n" in rig.said("Last requests to a model.")["text"]
    undo(rig)
    rig.telegram.message("/start")
    rig.telegram.message("hello")
    rig.model.wait_for_requests(count + 2)
    assert timeless(rig.model.requests[-1]["messages"]) == [{"role": "user", "content": "hello"}]


def test_old_versions_outlive_a_restart_and_are_exported_and_erased(rig):
    (rig.workspace / "a").write_text("CANARY")
    write(rig, "a", "new")
    rig.restart()
    rig.telegram.message("/export")
    rig.said("Written on the computer")
    folder, = (rig.home / "data" / "exports").iterdir()
    kept, = json.loads((folder / "replaced.json").read_text())
    assert kept == rig.rows("replaced")[0] and (kept["id"], kept["path"], kept["content"]) == (1, "a", "CANARY")
    undo(rig, "/undo 1")
    assert (rig.workspace / "a").read_text() == "CANARY"
    start = len(rig.telegram.sent)
    rig.telegram.message("/delete")
    card = rig.card(after=start)
    assert "the old versions for /undo" in card["shown"]
    rig.telegram.tap(card["approve"])
    rig.said("Erased.")
    assert not rig.rows("replaced") and b"CANARY" not in (rig.home / "data" / "log.db").read_bytes()
    rig.telegram.message("/undo 1")
    rig.said("There is no call 1. /delete erases the calls and the old versions.")


def test_records_from_before_undo_go_on_working(make_rig):
    rig = make_rig()
    (rig.home / "data").mkdir()
    old_schema = SCHEMA[:SCHEMA.index("CREATE TABLE IF NOT EXISTS replaced")]
    with closing(sqlite3.connect(rig.home / "data" / "log.db")) as db, db:
        db.executescript(old_schema)
        db.execute("INSERT INTO calls (asked, model, host, tool, args, decision, started, finished, ok, result) "
                   "VALUES (1, 'claude-test', 'x', 'write_file', '{}', 'approved', 1, 2, 1, 'Wrote 1 bytes to a.')")
    rig.start_daemon()
    rig.telegram.message("/undo 1")
    rig.said("#1 ran before Doudou kept old versions.")
    (rig.workspace / "a").write_text("old")
    write(rig, "a", "new")
    undo(rig)
    assert (rig.workspace / "a").read_text() == "old" and len(rig.rows()) == 3
