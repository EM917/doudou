"""What is kept on this computer: /sent matches what the model servers got, /export reads back, /delete leaves nothing."""
import json
import os
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from contextlib import closing
from pathlib import Path

import pytest
from conftest import wait_until
from fakes import STRANGER, FakeModel, stream, text, thinking, timeless, tool
from test_model_errors import cut_connection

from doudou import config, models
from doudou.store import Store


def talk(rig):
    """A conversation with a tool call in it. Three requests, and the last two hold a file."""
    (rig.workspace / "notes.txt").write_text("CANARY-file 你好 \u202e\n#9")
    rig.model.will(thinking("signed"), text("Looking."), tool("read_file", path="notes.txt"))
    rig.telegram.message("CANARY-question")
    rig.said("ok")
    rig.idle()
    rig.telegram.message("more")
    rig.model.wait_for_requests(3)
    rig.idle()
    rig.daemon.phone.line.submit(int).result()  # all messages are out


def test_sent_is_what_the_model_server_got(make_rig):
    rig = make_rig(models=("claude-test", "ollama/qwen:4b"))
    rig.start_daemon()
    talk(rig)
    rig.telegram.message("/model 2")
    rig.telegram.message("hello")
    rig.ollama.wait_for_requests(1)
    rig.idle()
    got = rig.model.requests + rig.ollama.requests
    assert len(got) == len(rig.rows("sent")) == 4
    assert [rig.daemon.store.request(number) for number in (1, 2, 3, 4)] == got
    assert [(row["model"], row["host"]) for row in rig.rows("sent")] == (
        [("claude-test", "127.0.0.1")] * 3 + [("ollama/qwen:4b", "127.0.0.1")])


def test_the_sent_command_lists_requests_and_shows_one_in_full(rig):
    talk(rig)
    rig.telegram.message("/sent")
    listing = rig.said("Last requests to a model.")["text"]
    assert "to claude-test at 127.0.0.1: 1 messages\n  CANARY-question" in listing
    assert ": 3 messages\n  CANARY-file 你好 &lt;U+202E&gt; #9" in listing and ": 5 messages\n  more" in listing
    rig.telegram.message("/sent 3")
    shown = rig.telegram.wait(lambda item: item["document"])["document"]  # too long for one message
    assert "\nTo claude-test at 127.0.0.1\n" in shown
    assert "<U+202E>" in shown
    assert json.loads(shown[shown.index("{"):].replace("<U+202E>", "\u202e")) == rig.model.requests[2]
    rig.telegram.message("/sent 9")
    rig.said("There is no request 9.")


def test_a_request_that_is_sent_again_is_recorded_again(make_rig, monkeypatch):
    monkeypatch.setattr(models, "RETRIES", 1)
    rig = make_rig()
    rig.start_daemon()
    rig.model.will_fail(529, "overloaded_error")
    rig.telegram.message("hello")
    rig.said("ok")
    assert len(rig.model.requests) == len(rig.rows("sent")) == 2
    assert rig.daemon.store.request(2) == rig.model.requests[1]
    rig.telegram.message("/sent")
    rig.said("(sent again)")


@pytest.mark.parametrize("error", [OSError("disk full"), sqlite3.OperationalError("database is locked")])
def test_what_cannot_be_recorded_is_not_sent(make_rig, monkeypatch, error):
    """And the phone does not send the owner to look at Ollama."""
    rig = make_rig(models=("ollama/qwen:4b",))
    rig.start_daemon()

    def fail(*args):
        raise error
    monkeypatch.setattr(rig.daemon.store, "sent", fail)
    rig.telegram.message("hello")
    said = rig.said("A request could not be written to your records, so it was not sent")["text"]
    assert type(error).__name__ in said and "Ollama" not in said and not rig.ollama.requests


def test_a_request_after_a_restart_is_recorded_whole(rig):
    talk(rig)
    rig.restart()
    rig.telegram.message("CANARY-question")
    rig.model.wait_for_requests(4)
    assert rig.daemon.store.request(4) == rig.model.requests[3]


def test_export_reads_back_and_does_not_go_through_telegram(rig):
    talk(rig)
    before = len(rig.telegram.sent)
    rig.telegram.message("/export")
    rig.said("Written on the computer")
    folder, = (rig.home / "data" / "exports").iterdir()
    assert json.loads((folder / "calls.json").read_text()) == rig.rows()
    assert json.loads((folder / "sent.json").read_text()) == rig.rows("sent")
    assert json.loads((folder / "replies.json").read_text()) == rig.rows("replies")
    assert json.loads((folder / "carried.json").read_text()) == rig.rows("carried")
    assert json.loads((folder / "changes.json").read_text()) == rig.rows("changes") == []  # see test_undo.py
    assert json.loads((folder / "replaced.json").read_text()) == rig.rows("replaced") == []
    assert len(rig.rows()) == 1 and len(rig.rows("sent")) == len(rig.rows("replies")) == 3
    assert [(row["request"], row["call"], row["path"]) for row in rig.rows("carried")] == [
        (2, 1, "notes.txt"), (3, 1, "notes.txt")]
    assert "CANARY-file" in (folder / "sent.json").read_text()
    assert [stat.S_IMODE(path.stat().st_mode) for path in (folder, *sorted(folder.iterdir()))] == [0o700] + [0o600] * 6
    message, = rig.telegram.sent[before:]
    assert message["method"] == "sendMessage" and str(folder) in message["text"] and "CANARY" not in str(message)


def test_in_docker_the_export_is_named_as_it_is_on_the_computer(rig, monkeypatch):
    monkeypatch.setattr(config, "IN_DOCKER", True)
    monkeypatch.setattr(rig.daemon.store, "export", lambda name: Path("/doudou/data/exports", name))
    rig.telegram.message("/export")
    assert "\n./data/exports/2" in rig.said("(./ is Doudou's folder on the computer".replace("'", "&#x27;"))["text"]


def test_a_reply_is_kept_whole_with_the_number_of_its_request(rig):
    """Also the last one, which no later request repeats."""
    rig.model.will(thinking("signed"), text("Looking."), tool("read_file", path="a"),
                   usage={"input_tokens": 12, "cache_read_input_tokens": 5000, "output_tokens": 345})
    rig.model.will(text("早上好 CANARY-last"))
    rig.telegram.message("hello")
    rig.said("CANARY-last")
    rig.idle()
    first, last = rig.rows("replies")
    assert (first["id"], last["id"]) == (1, 2) and rig.rows("sent")[1]["at"] <= last["at"] <= time.time()
    assert json.loads(first["content"]) == rig.model.requests[1]["messages"][1]["content"]  # as it goes back to the API
    assert json.loads(first["usage"]) == {"input_tokens": 12, "cache_read_input_tokens": 5000, "output_tokens": 345}
    assert (first["stop_reason"], last["stop_reason"]) == ("tool_use", "end_turn")
    assert first["model"] == "test" and rig.rows("sent")[0]["model"] == "claude-test"  # who answered, and who was asked
    assert json.loads(last["content"]) == [text("早上好 CANARY-last")]
    rig.telegram.message("/start")
    rig.telegram.message("/export")
    rig.said("Written on the computer")
    folder, = (rig.home / "data" / "exports").iterdir()
    assert "早上好 CANARY-last" in (folder / "replies.json").read_text(encoding="utf-8")


def test_what_the_api_leaves_out_of_a_reply_is_empty_in_the_record(tmp_path):
    store = Store(tmp_path / "data")
    store.received(7, {"content": [], "stop_reason": "end_turn"})
    row, = store.recent("replies")
    assert (row["id"], row["model"], row["stop_details"], row["usage"], row["content"]) == (7, None, None, None, "[]")


def ask(server, tmp_path, monkeypatch):
    """One request to this stand-in for the Claude API, without a daemon. Return the record of its reply."""
    monkeypatch.setattr(models, "CLAUDE_API", server.url)
    here = config.Config(tmp_path, 7, ["claude-test"], 5, "t", "k")
    store = Store(here.data)
    models.Model("claude-test", here, store, None).ask(threading.Event(), messages=[{"role": "user", "content": "hi"}])
    server.close()
    row, = store.recent("replies")
    return row


def test_the_reason_for_a_refusal_is_recorded(tmp_path, monkeypatch):
    server, why = FakeModel(), {"type": "refusal", "category": "cyber", "explanation": "为什么"}
    body = stream((), "refusal").replace(b'"stop_reason": "refusal"',
                                         b'"stop_reason": "refusal", "stop_details": ' + json.dumps(why).encode())
    server.replies.append(lambda handler: handler.reply(200, body, "text/event-stream"))
    row = ask(server, tmp_path, monkeypatch)
    assert row["stop_reason"] == "refusal" and json.loads(row["stop_details"]) == why


def test_a_kind_of_block_that_the_sdk_does_not_know_is_recorded_and_not_printed(tmp_path, monkeypatch, recwarn):
    """Python prints a warning, Docker keeps what is printed, and /delete cannot erase that."""
    server, block = FakeModel(), {"type": "new_tool_result", "tool_use_id": "1", "content": "the code is CANARY"}
    server.will(block)
    assert json.loads(ask(server, tmp_path, monkeypatch)["content"]) == [block]
    assert not [warning for warning in recwarn if "CANARY" in str(warning.message)]


def test_a_reply_goes_with_the_attempt_that_it_answers(make_rig, monkeypatch):
    monkeypatch.setattr(models, "RETRIES", 1)
    rig, release = make_rig(), threading.Event()
    rig.start_daemon()
    rig.model.will_fail(529, "overloaded_error")
    rig.telegram.message("hello")
    rig.said("ok")
    rig.idle()
    assert [row["id"] for row in rig.rows("sent")] == [1, 2] and [row["id"] for row in rig.rows("replies")] == [2]
    late = stream((text("late"),), "end_turn")
    rig.model.replies.append(lambda handler: release.wait(30) and handler.reply(200, late, "text/event-stream"))
    rig.telegram.message("slow")
    rig.model.wait_for_requests(3)
    rig.telegram.message("/stop")
    rig.idle()
    rig.model.will(text("in time"))
    rig.telegram.message("again")
    rig.said("in time")
    release.set()
    time.sleep(0.5)
    assert [(row["id"], json.loads(row["content"])[0]["text"]) for row in rig.rows("replies")] == [
        (2, "ok"), (4, "in time")]


@pytest.mark.parametrize("how", ["stop", "error", "restart"])
def test_a_reply_that_was_cut_off_is_not_kept(make_rig, how):
    rig, sent, release = make_rig(), threading.Event(), threading.Event()
    daemon = rig.spawn_daemon() if how == "restart" else rig.start_daemon()

    def half(handler):
        """Send all of a reply but its end, and wait."""
        body = stream((text("CANARY-half"),), "end_turn")
        handler.send_response(200)
        handler.send_header("Content-Type", "text/event-stream")
        handler.end_headers()
        handler.wfile.write(body[:body.index(b"event: message_delta")])
        sent.set()
        release.wait(30)

    rig.model.replies.append(cut_connection if how == "error" else half)
    rig.telegram.message("hello")
    rig.model.wait_for_requests(1)
    if how == "error":
        rig.said("No answer came from")
    else:
        assert sent.wait(15)
        time.sleep(0.5)  # for that half to arrive
    if how == "stop":
        rig.telegram.message("/stop")
        rig.said("Stopping.")
        rig.idle()
    elif how == "restart":
        daemon.kill()
        daemon.wait()
        rig.start_daemon()
    release.set()
    rig.idle()
    rig.telegram.message("again")
    rig.said("claude-test:\nok")
    rig.idle()
    assert [row["id"] for row in rig.rows("sent")] == [1, 2] and [row["id"] for row in rig.rows("replies")] == [2]
    assert "CANARY-half" not in str(rig.telegram.sent) and not files_with(rig, b"CANARY-half")


def test_a_reply_that_cannot_be_recorded_still_reaches_the_owner(rig):
    """Something else has locked the file, and here a call that will not run has to be logged too."""
    with closing(sqlite3.connect(rig.home / "data" / "log.db", check_same_thread=False)) as other:
        def locked(handler):
            other.execute("BEGIN IMMEDIATE")
            handler.reply(200, stream((text("The answer."), tool("read_file", path="a")), "max_tokens"),
                          "text/event-stream")
        rig.model.replies.append(locked)
        rig.telegram.message("hello")
        rig.said("The reply to request 1 could not be written to your records (OperationalError). "
                 "/export will not have it.")
        rig.said("claude-test:\nThe answer.")
        rig.said("Internal error (OperationalError). The task ended.")
        other.rollback()
    assert not rig.rows("replies")
    rig.idle()
    rig.telegram.message("again")
    rig.said("claude-test:\nok")
    assert [row["id"] for row in rig.rows("replies")] == [2]


def test_records_from_before_there_were_replies_receipts_and_changes_still_work(rig):
    talk(rig)
    old = rig.rows("sent")
    with closing(sqlite3.connect(rig.home / "data" / "log.db")) as db:
        for table in ("replies", "carried", "changes"):
            db.execute(f"DROP TABLE {table}")
    rig.restart()
    rig.model.will(tool("read_file", path="notes.txt"), tool("write_file", path="new", content="x"))
    rig.telegram.message("hello")
    rig.telegram.tap(rig.card()["approve"])
    rig.model.wait_for_requests(5)
    rig.idle()
    assert rig.rows("sent")[:3] == old and rig.daemon.store.request(3) == rig.model.requests[2]
    assert [row["id"] for row in rig.rows("replies")] == [4, 5]
    assert [(row["request"], row["call"]) for row in rig.rows("carried")] == [(5, 2)]
    assert [row["id"] for row in rig.rows("changes")] == [3]


def test_an_export_during_a_task_has_the_request_of_each_reply_and_the_call_of_each_change(tmp_path, monkeypatch):
    store = Store(tmp_path / "data")
    run = store._run

    def busy(sql, values=()):
        rows = run(sql, values)
        if sql.startswith("SELECT"):  # after each look at a table, the task gets on
            call = store.record("claude-test", "", "write_file", {})
            store.keep(call, b"{}")
            number = store.sent("claude-test", "", {"messages": []}, [(call, "a")])
            store.received(number, {"content": [], "stop_reason": "end_turn"})
        return rows
    monkeypatch.setattr(store, "_run", busy)
    for name in ("a", "b"):
        folder = store.export(name)
        rows = {file.stem: json.loads(file.read_text()) for file in folder.iterdir()}
        calls, requests, replies, changes = ({row["id"] for row in rows[table]}
                                             for table in ("calls", "sent", "replies", "changes"))
        assert replies <= requests and changes <= calls
        assert {row["request"] for row in rows["carried"]} <= requests
        assert {row["call"] for row in rows["carried"]} <= calls
    assert replies and changes and rows["carried"]


def test_an_export_that_breaks_off_leaves_nothing(tmp_path, monkeypatch):
    """The phone does not name its folder, and /delete does not touch exports."""
    store = Store(tmp_path / "data")
    number = store.sent("claude-test", "", {"messages": []}, [(1, "a")])
    store.received(number, {"content": [], "stop_reason": "end_turn"})
    dump = json.dump

    def full_disk(rows, file, **options):
        dump(rows, file, **options)
        if "body" in rows[0]:  # the third table
            raise OSError("disk full")
    monkeypatch.setattr(json, "dump", full_disk)
    with pytest.raises(OSError, match="disk full"):
        store.export("a")
    assert not list((store.folder / "exports").iterdir())


def files_with(rig, part):
    return [path for path in rig.home.rglob("*") if path.is_file() and not path.is_relative_to(rig.workspace)
            and part in path.read_bytes()]


def test_delete_leaves_nothing_on_this_computer(rig):
    talk(rig)
    assert files_with(rig, b"CANARY")
    rig.telegram.message("/delete")
    card = rig.card()
    assert "cannot be undone" in card["text"] and "the copies that Telegram and a cloud model's provider hold" in card["shown"]
    assert files_with(rig, b"CANARY")  # not before the confirmation
    rig.telegram.tap(card["approve"])
    rig.said("Erased. This is a new conversation. Calls and requests count from 1 again")
    assert not files_with(rig, b"CANARY")
    assert not any(rig.rows(table) for table in ("calls", "sent", "replies", "carried", "changes", "replaced"))
    assert (rig.workspace / "notes.txt").exists()  # the owner's own files are not records
    rig.telegram.message("fresh")
    rig.model.wait_for_requests(4)
    assert timeless(rig.model.requests[3]["messages"]) == [{"role": "user", "content": "fresh"}]
    assert rig.daemon.store.request(1) == rig.model.requests[3]
    rig.telegram.message("/log")
    rig.said("(none)")


def test_the_first_request_after_a_delete_is_recorded_whole(rig):
    for count in (1, 2):
        rig.telegram.message("hello")
        rig.model.wait_for_requests(count)
        rig.idle()
        assert rig.daemon.store.request(1) == rig.model.requests[-1]
        start = len(rig.telegram.sent)
        rig.telegram.message("/delete")
        rig.telegram.tap(rig.card(after=start)["approve"])
        rig.said("Erased.", start)


def test_delete_keeps_an_export(rig):
    talk(rig)
    rig.telegram.message("/export")
    rig.telegram.message("/delete")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("Erased.")
    assert {path.name for path in files_with(rig, b"CANARY")} == {"calls.json", "sent.json"}


def test_delete_erases_the_journal_that_a_crash_left(rig):
    """It holds the pages as they were before the change that did not end."""
    rig.model.will(text("CANARY-reply " * 1000))
    rig.telegram.message("hello")
    rig.telegram.wait(lambda item: "CANARY-reply" in (item["document"] or ""))
    rig.idle()
    crash = """import os, sqlite3, sys
db = sqlite3.connect(sys.argv[1])
db.execute("PRAGMA cache_size = 1")
db.execute("UPDATE replies SET content = replace(content, 'CANARY', 'changed')")
os._exit(0)"""
    subprocess.run([sys.executable, "-c", crash, str(rig.home / "data" / "log.db")], check=True)
    assert "log.db-journal" in {path.name for path in files_with(rig, b"CANARY-reply")}
    rig.telegram.message("/delete")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("Erased.")
    assert not files_with(rig, b"CANARY-reply")


def test_delete_does_nothing_without_the_owners_yes(rig, monkeypatch):
    talk(rig)
    rig.telegram.message("/delete")
    first = rig.card()
    rig.telegram.tap(first["approve"], sender=STRANGER)
    rig.telegram.tap(first["deny"])
    rig.said("Nothing was deleted.")
    rig.telegram.tap(first["approve"])
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery" and "already used" in item["text"])
    rig.telegram.message("/delete")
    second = rig.card(after=first["next"])
    rig.daemon.wipe.pending.expires = time.time() - 1
    rig.telegram.tap(second["approve"])
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery" and "expired" in item["text"], second["next"])
    assert len(rig.rows("sent")) == 3


def test_stop_takes_the_delete_card_back(rig):
    rig.telegram.message("hello")
    rig.said("ok")
    rig.idle()
    rig.telegram.message("/delete")
    card = rig.card()
    rig.telegram.message("/stop")
    rig.telegram.tap(card["approve"])
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery" and "already used" in item["text"])
    assert len(rig.rows("sent")) == 1


def test_nothing_is_recorded_after_a_delete_by_a_request_that_was_stopped(make_rig, monkeypatch):
    """The server hangs, and drops the connection later. The SDK would then try again."""
    monkeypatch.setattr(models, "RETRIES", 2)
    rig, release = make_rig(), threading.Event()
    rig.start_daemon()
    rig.model.replies.append(lambda handler: release.wait(30))
    rig.telegram.message("private")
    rig.model.wait_for_requests(1)
    rig.telegram.message("/stop")
    rig.idle()
    rig.telegram.message("/delete")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("Erased.")
    release.set()
    time.sleep(3)  # the SDK waits up to two seconds before it tries again
    assert len(rig.model.requests) == 1 and not rig.rows("sent")


def test_a_thread_that_was_stopped_records_no_reply_after_a_delete(rig, monkeypatch):
    """It has the whole reply and does not know of the /stop yet."""
    ask, release, done = rig.daemon.agent.model._ask, threading.Event(), threading.Event()

    def slow(cancel, request):
        message = ask(threading.Event(), request)
        release.wait(30)
        done.set()
        return message
    monkeypatch.setattr(rig.daemon.agent.model, "_ask", slow)
    rig.model.will(text("CANARY-reply"))
    rig.telegram.message("hello")
    rig.model.wait_for_requests(1)
    rig.telegram.message("/stop")
    rig.idle()
    rig.telegram.message("/delete")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("Erased.")
    release.set()
    assert done.wait(5)
    time.sleep(0.5)
    assert not rig.rows("replies") and not files_with(rig, b"CANARY-reply")


def test_delete_also_erases_a_request_that_was_just_being_recorded(rig, monkeypatch):
    """Each request holds the replies before it. A task that was stopped ends only when its last record is written."""
    sent, writing, release = rig.daemon.store.sent, threading.Event(), threading.Event()

    def slow(*args):
        writing.set()
        release.wait(30)
        return sent(*args)
    monkeypatch.setattr(rig.daemon.store, "sent", slow)
    rig.telegram.message("CANARY-question")
    assert writing.wait(15)
    rig.telegram.message("/stop")
    time.sleep(0.5)
    assert rig.daemon.busy()  # it waits for the record, so that nothing can be written after "Erased."
    release.set()
    rig.idle()
    rig.telegram.message("/delete")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("Erased.")
    time.sleep(0.5)
    assert not rig.rows("sent") and not files_with(rig, b"CANARY")
    assert not rig.model.requests  # else it would have left without a record, after the phone said "Erased"


def test_a_request_that_still_connects_does_not_leave_after_a_stop(tmp_path, monkeypatch):
    server, cancel, connect = FakeModel(), threading.Event(), socket.create_connection
    monkeypatch.setattr(models, "CLAUDE_API", server.url)
    here = config.Config(tmp_path, 7, ["claude-test"], 5, "t", "k")
    model, before = models.Model("claude-test", here, Store(here.data), None), threading.enumerate()

    def stopped_meanwhile(*args, **options):
        cancel.set()
        return connect(*args, **options)
    monkeypatch.setattr(socket, "create_connection", stopped_meanwhile)
    assert model.ask(cancel, messages=[{"role": "user", "content": "private"}]) is None
    wait_until(lambda: set(threading.enumerate()) <= set(before))  # the one that sends goes on without the task
    server.close()
    assert cancel.is_set() and not server.requests


def test_delete_waits_for_the_task_to_end(rig):
    (rig.workspace / "a").write_text("old")
    rig.model.will(tool("write_file", path="a", content="new"))
    rig.telegram.message("go")
    card = rig.card()
    rig.telegram.tap(card["approve"])
    rig.said("claude-test:\nok")
    rig.idle()
    rig.telegram.message("/delete")
    card = rig.card(after=card["next"])
    rig.telegram.message("/undo")  # this begins a task without a word that could answer the card
    rig.card(after=card["next"])
    rig.telegram.tap(card["approve"])
    rig.said("Still working. Nothing was deleted.")
    rig.telegram.message("/delete")
    rig.said("A card is waiting for your tap, so this was not read.")
    assert len(rig.rows()) == 2


def test_a_message_in_place_of_a_tap_takes_the_delete_card_back(rig):
    rig.telegram.message("/delete")
    card = rig.card()
    rig.telegram.message("no, do not erase")
    rig.said("claude-test:\nok")
    rig.idle()
    rig.telegram.tap(card["approve"])
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery" and "already used" in item["text"])
    assert len(rig.rows("sent")) == 1


@pytest.mark.parametrize("change", ["approve", "deny"])
def test_a_delete_button_approves_no_tool_call(rig, change):
    rig.telegram.message("/delete")
    card = rig.card()
    rig.model.will(tool("run_command", command="touch canary"))
    rig.telegram.message("go")
    rig.card(after=card["next"])
    rig.telegram.tap(card[change])
    wait_until(lambda: any(item["method"] == "answerCallbackQuery" for item in rig.telegram.sent))
    assert rig.rows()[0]["decision"] is None and not rig.commands


def test_a_start_waits_until_the_folder_shows_its_owner(tmp_path, monkeypatch):
    users = [-1, -1, os.getuid()]  # two looks at which the folder seems to belong to someone else
    monkeypatch.setattr(os, "getuid", lambda: users.pop(0))
    Store(tmp_path / "data")
    assert not users
