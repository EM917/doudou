"""/undo takes a change back, and does it like any other change: with a new number, a card and an Approve. It needs the
files as that change left them, so it never throws away what came later."""
import hashlib
import html
import json
import sqlite3
import stat
from contextlib import closing

import pytest
from conftest import tree
from fakes import timeless, tool

from doudou import agent
from doudou.store import SCHEMA

NO_CHANGE = "changed no file, or an older Doudou ran it. What that one replaced is in /export."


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


def command(rig, words):
    """Let the model run a command that changes files, and keep that."""
    start = len(rig.telegram.sent)
    rig.model.will(tool("run_command", command=words))
    rig.telegram.message("please")
    keep = rig.keep_card(rig.card(after=start))
    rig.telegram.tap(keep["approve"])
    rig.said("claude-test:\nok", start)
    rig.idle()
    return rig.said(f"#{len(rig.rows())} ", keep["next"])["text"]


def undo(rig, words="/undo", answer="approve"):
    """Send /undo and tap. Return the card and what the phone says then."""
    start = len(rig.telegram.sent)
    rig.telegram.message(words)
    card = rig.card(after=start)
    rig.telegram.tap(card[answer])
    said = rig.said(f"#{len(rig.rows())} ", card["next"])["text"]
    rig.idle()
    return card, html.unescape(said)


def refused(rig, words="/undo"):
    """Send an /undo that has to end without a card and without a change. Return what the phone says."""
    start, before = len(rig.telegram.sent), tree(rig.workspace)
    rig.telegram.message(words)
    said = html.unescape(rig.telegram.wait(lambda item: item.get("text", "").startswith("#"), start)["text"])
    rig.idle()
    assert not [item for item in rig.telegram.sent[start:] if item.get("reply_markup")]
    assert tree(rig.workspace) == before
    return said


def not_as_left(call, path, change):
    """What the phone says to /undo CHANGE, which is call number CALL, if this file is not as that change left it."""
    return (f'#{call} "{path}" is not as #{change} left it, so nothing is taken back. If a later call did that, undo '
            f"it first. /log_{change} shows what was there before.")


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def test_undo_puts_the_old_version_back_and_can_be_undone(rig):
    notes = rig.workspace / "notes.txt"
    notes.write_text("one\ntwo\n")
    assert write(rig, "notes.txt", "one\n2\n") == (
        "#1 approved. Done: 1 changed.\n/undo_1 takes it back.\n/log_1 shows the details.")
    asked = len(rig.model.requests)
    rig.telegram.message("/undo 1")
    card = rig.card(after=len(rig.telegram.sent) - 1)
    assert card["shown"].startswith("#2 Approve this call?\nTool: undo\nFiles: 1 changed\nFrom you: /undo 1\n"
                                    'No answer in 30 seconds means no.\n| changed: "notes.txt" (8 bytes)\n')
    assert "|   -2\n|   +two\n" in card["shown"] and card["buttons"] == ["Approve", "Deny"]
    assert notes.read_text() == "one\n2\n" and rig.rows()[1]["started"] is None
    rig.telegram.tap(card["approve"])
    rig.said("#2 approved. Done: 1 changed.\n/undo_2 takes it back.")
    assert notes.read_text() == "one\ntwo\n"
    rig.idle()
    undo(rig, "/undo_2")  # Telegram makes a link of this, and a tap sends it. Of "/undo 2" it would send "/undo"
    assert notes.read_text() == "one\n2\n"
    assert len(rig.model.requests) == asked  # no model has a part in this
    rig.telegram.message("/log 2")
    rig.said("#2 approved, ok, ")
    rig.said("\nTool: undo\nFrom you: /undo 1\nAsked: ")


@pytest.mark.parametrize("old", ["old", None])  # None: the call made the file
def test_undo_does_not_throw_away_what_the_owner_did_since(rig, old):
    file = rig.workspace / "a"
    if old:
        file.write_text(old)
    write(rig, "a", "new")
    file.write_text("new, and my own words")
    assert refused(rig) == not_as_left(2, "a", 1)
    file.unlink()
    assert refused(rig, "/undo 1") == not_as_left(3, "a", 1)
    assert [(row["decision"], row["started"]) for row in rig.rows()[1:]] == [("rejected", None)] * 2
    file.write_text("new")  # as that call left it
    undo(rig, "/undo 1")
    assert file.read_text() == "old" if old else not file.exists()


def test_undo_goes_back_one_step_at_a_time(rig):
    (rig.workspace / "a").write_text("one")
    write(rig, "a", "two")
    write(rig, "a", "three")
    assert refused(rig, "/undo 1") == not_as_left(3, "a", 1)
    undo(rig, "/undo 2")
    assert (rig.workspace / "a").read_text() == "two"
    undo(rig, "/undo 1")
    assert (rig.workspace / "a").read_text() == "one"


def test_undo_alone_takes_the_latest_change_that_was_made(rig):
    (rig.workspace / "a").write_text("old a")
    (rig.workspace / "b").write_text("old b")
    write(rig, "a", "new a")
    write(rig, "b", "new b")
    write(rig, "a", "newer a", "deny")
    assert "From you: /undo 2\n" in undo(rig, answer="deny")[0]["shown"]
    assert "From you: /undo 2\n" in undo(rig)[0]["shown"]  # one that was denied does not count
    assert "From you: /undo 5\n" in undo(rig)[0]["shown"]  # and one that ran does
    assert (rig.workspace / "a").read_text() == "new a" and (rig.workspace / "b").read_text() == "new b"


def test_undo_takes_back_a_new_file(rig):
    write(rig, "new/c", "new file")
    card, said = undo(rig)
    assert card["shown"].endswith('\n| deleted: "new/c" (8 bytes)\n(end)')
    assert card["buttons"] == ["Approve, delete 1", "Deny"] and "Done: 1 deleted." in said
    assert tree(rig.workspace) == {"new": "a folder"}  # that one stays, because no card named it
    undo(rig)
    assert (rig.workspace / "new" / "c").read_text() == "new file"


def test_undo_takes_back_all_that_a_command_changed(rig):
    (rig.workspace / "notes.txt").write_text("one\n")
    (rig.workspace / "run.sh").write_text("#!/bin/sh\n")
    for name in ("photo.jpg", "photo (1).jpg"):
        (rig.workspace / name).write_bytes(b"\xff\x00photo")
    before = tree(rig.workspace)
    assert command(rig, "mkdir new && mv photo.jpg new/1.jpg && rm 'photo (1).jpg' && echo two >> notes.txt && "
                        "chmod 750 run.sh && echo x > new/x") == (
        "#2 approved. Done: 1 deleted, 2 changed, 1 new, 1 moved, 1 folder.\n/undo_2 takes it back.\n"
        "/log_2 shows the details.")
    after = tree(rig.workspace)
    card, said = undo(rig, "/undo_2")
    assert card["shown"].startswith("#3 Approve this call?\nTool: undo\nFiles: 1 deleted, ")
    assert card["buttons"] == ["Approve, delete 1", "Deny"] and said.startswith("#3 approved. Done: ")
    assert tree(rig.workspace) == before
    assert "From you: /undo 3\n" in undo(rig)[0]["shown"] and tree(rig.workspace) == after


def test_undo_takes_the_number_of_a_command_too(rig):
    """/log shows that number. What the command changed was kept under the next one."""
    (rig.workspace / "a").write_text("old")
    command(rig, "echo new > a")
    undo(rig, "/undo 1")
    assert (rig.workspace / "a").read_text() == "old"


@pytest.mark.parametrize("words", ["mv notes t && mkdir notes && mv t notes/old",
                                   "rm box/a && rmdir box && echo text > box", "rm inbox/a && rmdir inbox"])
def test_undo_brings_folders_back_and_takes_them_away(rig, words):
    """Also where a file became a folder, or a folder a file. One that was closed to others is closed again."""
    (rig.workspace / "notes").write_text("notes")
    for name, rights in (("box", 0o755), ("inbox", 0o700)):
        (rig.workspace / name).mkdir()
        (rig.workspace / name / "a").write_text(name)
        (rig.workspace / name).chmod(rights)
    before = tree(rig.workspace)
    command(rig, words)
    after = tree(rig.workspace)
    undo(rig)
    assert tree(rig.workspace) == before != after and mode(rig.workspace / "inbox") == 0o700
    undo(rig)
    assert tree(rig.workspace) == after


@pytest.mark.parametrize("closed", [0o000, 0o300])
def test_undo_takes_a_new_folder_away_although_the_owner_has_closed_it(rig, closed):
    command(rig, "mkdir d")
    (rig.workspace / "d").chmod(closed)
    undo(rig)
    assert not (rig.workspace / "d").exists()


def test_undo_of_many_files_needs_all_of_them_as_they_were_left(rig):
    command(rig, "echo 1 > a; echo 2 > b")
    (rig.workspace / "b").write_text("the owner's")
    assert refused(rig) == not_as_left(3, "b", 2)


def test_undo_does_not_delete_a_copy_that_is_the_last_one_by_now(rig):
    """For a copy the record names the other file, and not the text. Once the owner has edited that one, only the copy
    still has the old text."""
    (rig.workspace / "notes").write_text("old")
    command(rig, "cp notes copy")
    (rig.workspace / "notes").write_text("edited")
    assert refused(rig) == not_as_left(3, "notes", 2)


@pytest.mark.parametrize("change", [lambda file: file.write_text("edited"), lambda file: file.unlink()])
def test_undo_of_a_deleted_duplicate_needs_the_other_file_as_it_was(rig, change):
    """The record holds no text for the deleted one, only where the same content still was."""
    for name in ("a", "b"):
        (rig.workspace / name).write_text("the same")
    command(rig, "rm b")
    change(rig.workspace / "a")
    assert refused(rig) == not_as_left(3, "a", 2)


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
    said = rig.said("#2 approved. Refused: the workspace is not as the card showed it.")["text"]
    assert "/undo" not in said and (rig.workspace / "a").read_text() == "meanwhile"
    rig.idle()
    rig.telegram.message("/undo 2")
    rig.said(f"#2 {NO_CHANGE}")


@pytest.mark.parametrize("old", [b"", b"no line end", b"a\r\nb\rc\n\n", "\ufeff你好 \u202e\n".encode(), b"a\0b\n",
                                 b"not UTF-8: \xff\n"])
def test_the_old_version_comes_back_byte_for_byte(rig, old):
    (rig.workspace / "a").write_bytes(old)
    write(rig, "a", "new")
    undo(rig)
    assert (rig.workspace / "a").read_bytes() == old


def test_undo_follows_no_link_to_another_file(rig):
    (rig.workspace / "a").write_text("old a")
    (rig.workspace / "b").write_text("b")
    (rig.workspace / "link").symlink_to("a")
    write(rig, "link", "new a")
    (rig.workspace / "link").unlink()
    (rig.workspace / "link").symlink_to("b")
    assert '\n| changed: "a" (5 bytes)\n' in undo(rig)[0]["shown"]
    assert (rig.workspace / "a").read_text() == "old a" and (rig.workspace / "b").read_text() == "b"
    (rig.workspace / "a").unlink()
    (rig.workspace / "b").write_text("old a")
    (rig.workspace / "a").symlink_to("b")  # the text behind it is right, but this is another file
    assert refused(rig) == not_as_left(3, "a", 2)


def test_undo_brings_back_the_old_permissions(rig):
    """The file may have been private."""
    for name, rights in (("a", 0o600), ("b", 0o640)):
        (rig.workspace / name).write_text(f"old {name}")
        (rig.workspace / name).chmod(rights)
    write(rig, "b", "new")
    undo(rig)
    assert (rig.workspace / "b").read_text() == "old b" and mode(rig.workspace / "b") == 0o640
    command(rig, "rm a")
    assert '\n| new: "a" (5 bytes), permissions 600 in place of 644\n|   old a\n' in undo(rig)[0]["shown"]
    assert (rig.workspace / "a").read_text() == "old a" and mode(rig.workspace / "a") == 0o600


def test_it_says_why_a_call_cannot_be_undone(rig):
    (rig.workspace / "a").write_text("old")
    rig.telegram.message("/undo")
    rig.said("No change is kept, so there is nothing to take back. /delete erases them.")
    rig.model.will(tool("run_command", command="true"))
    rig.telegram.message("go")
    card = rig.card()
    rig.telegram.message("/undo")
    rig.said("A card is waiting for your tap, so this was not read.")
    rig.telegram.tap(card["approve"])
    assert "/undo" not in rig.said("#1 approved")["text"]
    rig.said("claude-test:\nok")
    rig.idle()
    assert "/undo" not in write(rig, "a", "new", "deny")
    write(rig, "a", "new")
    with closing(sqlite3.connect(rig.home / "data" / "log.db")) as db, db:
        db.execute("DELETE FROM changes WHERE id = 3")  # as if it had run before there was this table
    for number in (1, 2, 3):
        rig.telegram.message(f"/undo {number}")
        rig.said(f"#{number} {NO_CHANGE}")
    for words, why in (("/undo 9", "There is no call 9. /delete erases the calls and their changes."),
                       (f"/undo {9 ** 30}", f"There is no call {9 ** 30}. /delete"),
                       (f"/log {9 ** 30}", f"There is no call {9 ** 30}."),
                       (f"/sent {9 ** 30}", f"There is no request {9 ** 30}."),
                       ("/undo it", "Write it like this: /undo 12")):
        start = len(rig.telegram.sent)
        rig.telegram.message(words)
        rig.said(why, start)
    assert len(rig.rows()) == 3


def test_undo_works_while_the_model_may_not_write(rig):
    """It is the owner's own request, and it has a card."""
    (rig.workspace / "a").write_text("old")
    write(rig, "a", "new")
    rig.telegram.message("/tools write_file off")
    rig.said("write_file: off")
    undo(rig)
    assert (rig.workspace / "a").read_text() == "old"


def test_undo_says_why_there_is_no_card(rig):
    (rig.workspace / "a").write_text("old")
    write(rig, "a", "new")
    rig.runner.kill()
    rig.runner.wait()
    assert refused(rig) == "#2 The runner is not reachable. Nothing ran."
    rig.said("Doudou cannot reach its runner")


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
    rig.said("#1 had begun when Doudou stopped. All of it is in place.")
    rig.idle()
    undo(rig)
    assert (rig.workspace / "a").read_text() == "old"


@pytest.mark.parametrize("changed, asked, said", [
    (True, True, "Done: 1 changed.\n/undo_1 takes it back.\n"),
    (False, True, "Nothing of it is in place.\n/log_1"),
    (True, False, "The runner went away. Part of the call may have happened.\n/undo_1 takes it back, if it is in place.\n"),
])
def test_if_the_answer_to_a_write_is_lost_the_files_tell(rig, monkeypatch, changed, asked, said):
    """`changed`: whether the runner had done it. `asked`: whether it can still be asked how the files are."""
    real, lost = agent.call_runner, {"ok": None, "text": "The runner went away. Part of the call may have happened."}

    def goes_away(path, payload, cancel):
        kind = json.loads(payload)["tool"]
        reply = real(path, payload, cancel) if changed or kind != "change" else None
        return lost if kind == "change" or kind == "check" and not asked else reply
    monkeypatch.setattr(agent, "call_runner", goes_away)
    (rig.workspace / "a").write_text("old")
    assert write(rig, "a", "new").startswith(f"#1 approved. {said}")
    assert (rig.workspace / "a").read_text() == ("new" if changed else "old")
    assert rig.model.results()[0]["is_error"] == (not (changed and asked))
    monkeypatch.setattr(agent, "call_runner", real)
    if changed:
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
    kept, = json.loads((folder / "changes.json").read_text())
    assert kept == rig.rows("changes")[0] and kept["id"] == 1
    assert hashlib.sha256(kept["payload"].encode()).hexdigest() == rig.rows()[0]["digest"]  # just what was approved
    change, = json.loads(kept["payload"])["args"]["changes"]
    assert (change["path"], change["old"]["text"], change["new"]["text"]) == ("a", "CANARY", "new")
    undo(rig, "/undo 1")
    assert (rig.workspace / "a").read_text() == "CANARY"
    start = len(rig.telegram.sent)
    rig.telegram.message("/delete")
    card = rig.card(after=start)
    assert "the changes for /undo" in card["shown"]
    rig.telegram.tap(card["approve"])
    rig.said("Erased.")
    assert not rig.rows("changes") and b"CANARY" not in (rig.home / "data" / "log.db").read_bytes()
    rig.telegram.message("/undo 1")
    rig.said("There is no call 1. /delete erases the calls and their changes.")


def old_records(rig, first_new_table):
    """One call from a version that did not have this table yet, nor those after it."""
    (rig.home / "data").mkdir()
    with closing(sqlite3.connect(rig.home / "data" / "log.db")) as db, db:
        db.executescript(SCHEMA[:SCHEMA.index(f"CREATE TABLE IF NOT EXISTS {first_new_table}")])
        db.execute("INSERT INTO calls (asked, model, host, tool, args, decision, started, finished, ok, result) "
                   "VALUES (1, 'claude-test', 'x', 'write_file', '{}', 'approved', 1, 2, 1, 'Wrote 1 bytes to a.')")


def test_records_from_before_undo_go_on_working(make_rig):
    rig = make_rig()
    old_records(rig, "replaced")
    rig.start_daemon()
    rig.telegram.message("/undo 1")
    rig.said(f"#1 {NO_CHANGE}")
    (rig.workspace / "a").write_text("old")
    write(rig, "a", "new")
    undo(rig)
    assert (rig.workspace / "a").read_text() == "old" and len(rig.rows()) == 3


def test_old_versions_from_before_there_were_changes_are_in_the_export(make_rig):
    """The table `replaced` had the text of one file for each write. /undo does not read it any more."""
    rig = make_rig()
    old_records(rig, "changes")
    with closing(sqlite3.connect(rig.home / "data" / "log.db")) as db, db:
        db.execute("INSERT INTO replaced VALUES (1, 'a', 'its hash', 'CANARY')")
    rig.start_daemon()
    rig.telegram.message("/undo")
    assert html.unescape(rig.said("No change is kept")["text"]) == (
        "No change is kept, so there is nothing to take back. What an older Doudou replaced is in /export.")
    rig.telegram.message("/undo 1")
    rig.said(f"#1 {NO_CHANGE}")
    rig.telegram.message("/export")
    rig.said("Written on the computer")
    folder, = (rig.home / "data" / "exports").iterdir()
    assert json.loads((folder / "replaced.json").read_text()) == [
        {"id": 1, "path": "a", "sha256": "its hash", "content": "CANARY"}]
