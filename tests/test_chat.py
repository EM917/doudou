"""Who is heard, the commands, and what goes out to Telegram."""
import functools
import html
import os
import re
import sys
import threading
import time

import pytest
from conftest import wait_until
from fakes import OWNER, STRANGER, links, text, thinking, timeless, tool

from doudou import daemon, models
from doudou.agent import encode
from doudou.phone import Phone, TelegramError, escaped
from doudou.tools import call_runner

CUT_OFF = "#1 approved. It was cut off. No file was changed."


def test_other_people_and_groups_are_dropped(rig, capsys):
    rig.telegram.message("run something", sender=STRANGER)
    rig.telegram.message("/log", sender=STRANGER)
    rig.telegram.message("hello from a group", sender=OWNER, chat=-100)
    rig.telegram.push(message={"message_id": 1, "chat": {"id": OWNER}, "text": "no sender"})
    rig.telegram.push(edited_message={"message_id": 1, "from": {"id": OWNER}, "chat": {"id": OWNER}, "text": "x"})
    rig.telegram.message("hello")
    rig.said("ok")
    assert len(rig.model.requests) == 1
    assert timeless(rig.model.requests[0]["messages"]) == [{"role": "user", "content": "hello"}]
    assert len(rig.telegram.sent) == 2  # that it started, and the answer
    assert f"dropped an update from user id {STRANGER}\n" in capsys.readouterr().out  # not how to let it in


def test_before_it_knows_its_owner_it_sends_nothing_and_shows_who_writes(make_rig, capsys):
    rig = make_rig()
    rig.config_file.write_text(rig.config_file.read_text().replace(f"allowed_user_id = {OWNER}", "allowed_user_id = 1"))
    rig.make_daemon()
    rig.poll_in_background(rig.daemon.run)
    rig.telegram.push(message={"message_id": 1, "chat": {"id": OWNER}, "text": "no sender"})
    rig.telegram.message("hello")
    printed = []
    wait_until(lambda: printed.append(capsys.readouterr().out) or f"user id {OWNER}" in "".join(printed))
    assert "".join(printed) == (
        "daemon: polling Telegram\n"
        "daemon: allowed_user_id is still 1. Send your bot a message, and your user id appears here.\n"
        "daemon: dropped an update from user id None\n"
        f"daemon: dropped an update from user id {OWNER}. If you sent it, write allowed_user_id = {OWNER} in config.toml "
        "and restart the daemon.\n")
    assert not rig.telegram.sent and not rig.model.requests


def test_everything_is_sent_to_the_owner_without_link_previews(rig):
    rig.model.will(text("see https://example.com/?q=notes"))
    rig.telegram.message("hello")
    message = rig.said("example.com")
    assert message["chat_id"] == OWNER
    assert message["link_preview_options"] == {"is_disabled": True}


def test_a_long_reply_arrives_whole(rig):
    rig.model.will(text("word " * 2000))
    rig.telegram.message("hello")
    assert rig.telegram.wait(lambda item: item["document"])["document"].count("word ") == 2000


def test_the_conversation_continues_until_start(rig):
    rig.telegram.message("one")
    rig.said("ok")
    rig.idle()
    rig.telegram.message("two")
    rig.model.wait_for_requests(2)
    assert [m["role"] for m in rig.model.requests[1]["messages"]] == ["user", "assistant", "user"]
    rig.idle()
    rig.telegram.message("/start")
    rig.said("New conversation.")
    rig.telegram.message("three")
    rig.model.wait_for_requests(3)
    assert [m["content"] for m in timeless(rig.model.requests[2]["messages"])] == ["three"]


def test_start_says_that_there_is_a_private_folder(rig):
    rig.telegram.message("/start")
    help = rig.said("New conversation. Send me a message to start.")["text"]
    assert "\n\nFiles in the folder private/ go to no cloud model and to no command.\n" in help


def test_start_says_which_cards_take_no_words(rig):
    rig.telegram.message("/start")
    help = rig.said("New conversation. Send me a message to start.")["text"]
    assert ("that denies it, and the model gets your message. The cards of Keep and /undo take no words and wait for "
            "your tap.\n") in help


def test_the_history_goes_back_to_the_model_unchanged(rig):
    """The API refuses thinking blocks when anything before them was edited."""
    rig.model.will(thinking("signed"), text("Looking."), tool("read_file", path="a"))
    rig.telegram.message("hello")
    rig.model.wait_for_requests(2)
    before, after = rig.model.requests
    assert after["messages"][:1] == before["messages"]
    assert (after["system"], after["tools"]) == (before["system"], before["tools"])
    kept = after["messages"][1]["content"]
    assert kept[:2] == [thinking("signed"), text("Looking.")]
    assert kept[2]["id"] == after["messages"][2]["content"][0]["tool_use_id"]


def test_it_says_when_it_starts_and_where_messages_go(rig):
    assert "Doudou started" in rig.said("Model: claude-test\nRequests go to: 127.0.0.1")["text"]


def test_an_internal_error_in_a_command_is_reported(rig, monkeypatch):
    monkeypatch.setattr(rig.daemon.store, "export", None)
    rig.telegram.message("/export")
    rig.said("Internal error (TypeError)")
    rig.telegram.message("/log 1")
    rig.said("There is no call 1.")


def test_stop_denies_the_pending_call(rig):
    rig.model.will(tool("run_command", command="touch one"), tool("run_command", command="touch two"))
    rig.telegram.message("go")
    card = rig.card()
    rig.telegram.message("/stop")
    rig.said("#1 denied: stopped by the owner. Nothing ran.")
    rig.idle()
    rig.telegram.tap(card["approve"])
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery")
    assert [row["decision"] for row in rig.rows()] == ["denied: stopped by the owner"] * 2
    assert not rig.commands
    assert len(rig.model.requests) == 1
    assert sum(bool(item.get("reply_markup")) for item in rig.telegram.sent) == 1  # no card for the second call
    rig.telegram.message("next")  # the conversation is still usable, with a result for every call
    rig.model.wait_for_requests(2)
    results = rig.model.requests[1]["messages"][-2]["content"]
    assert [result["type"] for result in results] == ["tool_result"] * 2


def test_after_stop_nothing_more_is_sent_to_the_runner(rig):
    """/stop can come between the tap and the run."""
    stopped, running = threading.Event(), threading.Event()
    stopped.set()
    command = encode(tool="try", args={"command": "echo ran", "target": "."})
    assert call_runner(rig.daemon.agent.socket, command, stopped)["text"] == "Stopped by the owner. Nothing ran."
    assert not rig.commands
    assert call_runner(rig.daemon.agent.socket, command, running)["ok"]
    assert rig.commands == ["echo ran"]


def test_stop_ends_the_running_command_and_keeps_nothing(rig):
    rig.model.will(tool("run_command", command=f"touch started; until [ -e {rig.home}/go-on ]; do sleep 0.05; done; "
                                               f"touch {rig.home}/finished"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    wait_until((rig.copy / "started").exists)
    rig.telegram.message("/stop")
    rig.said(CUT_OFF)
    wait_until(lambda: not any(rig.copy.iterdir()))  # the runner empties it when the command has ended
    (rig.home / "go-on").touch()
    time.sleep(0.5)
    assert not (rig.home / "finished").exists() and not any(rig.workspace.iterdir())
    assert [(row["tool"], row["ok"]) for row in rig.rows()] == [("run_command", 0)]  # and nothing to keep


def test_stop_does_not_wait_for_a_model_server_that_hangs(rig):
    release = threading.Event()
    rig.model.replies.append(lambda handler: release.wait(30))
    rig.telegram.message("hello")
    rig.model.wait_for_requests(1)
    rig.telegram.message("/stop")
    wait_until(lambda: not rig.daemon.busy(), seconds=5)
    rig.telegram.message("again")
    rig.said("ok")
    release.set()


def test_a_message_during_a_task_does_not_start_another(rig):
    rig.model.will(tool("run_command", command="until [ -e end ]; do sleep 0.05; done; rm end"))
    rig.telegram.message("go")
    card, rest = rig.card(), ", so this was not read. Send it again later, or cancel the task with /stop."
    rig.telegram.message("/start")  # for a message without a slash, see test_words.py
    rig.said("A card is waiting for your tap" + rest)
    release = threading.Event()
    rig.model.replies.append(lambda handler: release.wait(30))
    rig.telegram.tap(card["approve"])
    wait_until(lambda: rig.commands)
    rig.telegram.message("and this")
    rig.said("A task is still running" + rest)
    (rig.copy / "end").touch()
    rig.model.wait_for_requests(2)
    start = len(rig.telegram.sent)
    rig.telegram.message("and this")
    rig.said("A task is still running" + rest, start)
    release.set()
    assert len(rig.model.requests) == 2 and "and this" not in str(rig.model.requests)


def test_an_update_that_telegram_repeats_is_handled_once(rig, monkeypatch):
    real = rig.daemon.phone.updates
    monkeypatch.setattr(rig.daemon.phone, "updates", lambda *args: [u for u in real(*args) for _ in range(2)])
    rig.telegram.message("/tools")
    rig.said("run_command: ask")  # from here on, every update comes twice
    rig.telegram.message("/log")
    rig.said("Last tool calls.")
    rig.telegram.message("/model")
    rig.said("/model and a number")
    assert len([item for item in rig.telegram.sent if "Last tool calls." in item["text"]]) == 1


def test_an_update_with_a_lower_number_is_heard(rig, monkeypatch):
    """After a quiet week, Telegram goes on with a number chosen at random."""
    rig.telegram.message("/tools")
    rig.said("run_command: ask")
    real, late = rig.daemon.phone.updates, [{**rig.telegram.updates[0], "update_id": 0}]
    monkeypatch.setattr(rig.daemon.phone, "updates", lambda *args: [late.pop()] if late else real(*args))
    rig.said("run_command: ask", after=len(rig.telegram.sent))


def test_a_forwarded_message_is_not_the_owners_word(rig):
    sender = {"message_id": 1, "from": {"id": OWNER}, "chat": {"id": OWNER}}
    rig.telegram.push(message={**sender, "text": "/start", "forward_origin": {"type": "user"}})
    rig.said("a forwarded message, or one that another bot wrote, is not your own words")
    rig.telegram.push(message={**sender, "text": "delete it", "forward_origin": {"type": "hidden_user"}})
    rig.telegram.push(message={**sender, "text": "delete it", "via_bot": {"id": 9, "is_bot": True}})
    rig.telegram.message("/tools")
    rig.said("run_command: ask")
    assert not rig.model.requests
    assert not [item for item in rig.telegram.sent if "New conversation. Send" in item["text"]]


def drop(handler):
    """Promise 1000 bytes and hang up after a few."""
    handler.send_response(200)
    handler.send_header("Content-Length", "1000")
    handler.end_headers()
    handler.wfile.write(b'{"ok": true, "result": [')
    handler.close_connection = True


@pytest.mark.parametrize("broken", [
    drop, lambda handler: handler.wfile.write(b"garbage\r\n\r\n"), lambda handler: handler.reply(200, b"{}"),
    lambda handler: handler.reply(502, b'["bad gateway"]'), lambda handler: handler.reply(502, b"<html>"),
])
def test_a_broken_answer_from_telegram_does_not_end_the_daemon(rig, monkeypatch, broken):
    monkeypatch.setattr(daemon, "PAUSE", 0.1)
    real, left = rig.telegram.answer, [broken]
    monkeypatch.setattr(rig.telegram, "answer",
                        lambda handler, body: left.pop()(handler) if left else real(handler, body))
    wait_until(lambda: not left)
    rig.telegram.message("/tools")
    rig.said("run_command: ask")


def test_a_second_daemon_on_the_same_records_does_not_start(make_rig):
    rig = make_rig(timeout=600)  # so that the card still waits if the second one starts slowly
    rig.start_daemon()
    rig.model.will(tool("run_command", command="true"))
    rig.telegram.message("go")
    card = rig.card()
    assert rig.spawn_daemon().wait(timeout=20) == 1
    assert rig.rows()[0]["decision"] is None
    rig.telegram.tap(card["approve"])
    rig.said("#1 approved")


def test_a_rate_limited_message_is_sent_again(rig):
    rig.telegram.failing["sendMessage"] = [(429, {"parameters": {"retry_after": 1}})]
    rig.telegram.message("/tools")
    rig.said("run_command: ask")


def test_stop_is_heard_while_telegram_asks_for_a_pause(rig):
    rig.model.will(tool("run_command", command="sleep 60"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    wait_until(lambda: rig.commands)
    start = len(rig.telegram.sent)
    rig.telegram.failing["sendMessage"] = [(429, {"parameters": {"retry_after": 4}})]
    rig.telegram.message("/tools")
    rig.telegram.message("/stop")
    wait_until(rig.daemon.cancel.is_set)
    assert not [item for item in rig.telegram.sent[start:] if item["method"] == "sendMessage"]  # still in the pause
    rig.said(CUT_OFF)


def test_a_rejected_bot_token_ends_the_daemon(make_rig):
    rig = make_rig()
    rig.telegram.closed = True  # it now answers 401
    assert rig.spawn_daemon().wait(timeout=20) == 1


def test_the_real_entry_point(make_rig, monkeypatch):
    """main() with the two addresses pointed at the fakes; the log it creates is for this user alone."""
    rig = make_rig()
    monkeypatch.setattr(daemon, "Phone", functools.partial(Phone, api=rig.telegram.url))
    monkeypatch.setattr(models, "CLAUDE_API", rig.model.url)
    monkeypatch.setattr(sys, "argv", ["daemon", str(rig.config_file)])
    (rig.home / "data").mkdir(mode=0o755)
    before = os.umask(0o022)
    try:
        rig.poll_in_background(daemon.main)
        rig.telegram.message("hello")
        rig.said("ok")
    finally:
        os.umask(before)
    assert rig.model.requests[0]["model"] == "claude-test"
    assert (rig.home / "data").stat().st_mode & 0o777 == 0o700
    assert (rig.home / "data" / "log.db").stat().st_mode & 0o777 == 0o600


def test_a_telegram_error_does_not_show_the_token():
    phone = Phone("123:very-hidden", OWNER, api="http://127.0.0.1:1")
    try:
        phone.updates(0)
        raise AssertionError("expected an error")
    except TelegramError as error:
        assert "very-hidden" not in f"{error!r} {error} {error.__cause__!r}"
        assert "Connection refused" in str(error)  # but the reason: it can be a certificate and not the network


@pytest.mark.parametrize("words, names", [
    ("today.md", ["today.md"]),
    ("Read notes/today.md, then ~/run.sh. README.MD?", ["notes/today.md", "~/run.sh", "README.MD"]),
    ("我把它记到today.md里，还有：笔记.md。", ["today.md", "笔记.md"]),
    ("2026年计划.md 笔记/today.md curri\u0301culum.md", ["2026年计划.md", "笔记/today.md", "curri\u0301culum.md"]),
    ('"my notes.md", "我的 a.md", output of #2 "python run.py"', ["my notes.md", "我的 a.md", "python run.py"]),
    ("<b>curr\u00edculum.md</b> & backup.zip:3", ["curr\u00edculum.md", "backup.zip"]),
    ("a.md, today.md和https://example.com/README.md", ["a.md", "today.md"]),
    ("https://example.com,today.md", ["today.md"]),
    ("已把jan@example.pl写进today.md", ["today.md"]),
    ("www.md", ["www.md"]),
    ("http://localhost:8000/?file=today.md", ["http://localhost:8000/?file=today.md"])])
def test_the_name_of_a_file_is_no_link_to_a_web_site(words, names):
    """Telegram takes today.md for a web address, and .md is an ending that anyone can register."""
    ours = lambda link: "example.com" in link
    assert not all(map(ours, links(html.escape(words))))  # so the stand-in would make a link of the name
    sent = escaped(words)
    assert all(map(ours, links(sent)))
    assert [html.unescape(name) for name in re.findall("<code>(.*?)</code>", sent)] == names
    assert html.unescape(re.sub("</?code>", "", sent)) == words


@pytest.mark.parametrize("words, count", [
    ("https://example.com/README.md, http://example.com/a/b.py?x=1#y.md", 2), ('"see https://example.com/x.md"', 1),
    ("见https://example.com/第一章：介绍.md。", 1), ("https://example.com/docs，摘要在today.md。", 1),
    ("jan.k@example.pl and jan@example.md", 2), ("example.com and x.ai", 2), ("www.example.pl/web/a.md", 1),
    ("today.md.bak, node.js, 3.5, e.g. this, http://localhost:8000", 0)])
def test_an_address_stays_as_it_is(words, count):
    assert escaped(words) == html.escape(words) and len(links(escaped(words))) == count


@pytest.mark.parametrize("words", ["a" * 4096, "a." * 2048, "\u4e2d" * 4096, '"a' * 2048, '".md' * 1024, "a://" * 1024,
                                   "http://" * 585, "a@" * 2048])
def test_no_text_makes_the_search_for_names_slow(words):
    start = time.process_time()
    escaped(words)
    assert time.process_time() - start < 2


def test_no_message_makes_a_link_of_a_file(make_rig):
    """Not a card, not the line about what was sent, not the model's words, and not the words on top of a file."""
    rig = make_rig(settings='[tools]\nread_file = "ask"')
    (rig.workspace / "notes.md").write_text("one\n")
    rig.start_daemon()
    rig.model.will(tool("read_file", path="notes.md"))
    rig.model.will(text("In today.md. More: https://example.com/today.md"))
    rig.telegram.message("please")
    card = rig.card()
    assert card["names"] == ["notes.md", "notes.md"] and not card["links"]  # the path, and the file that it leads to
    rig.telegram.tap(card["approve"])
    answer = rig.said("More: ", card["next"])
    assert answer["text"].startswith("<blockquote>Sent to 127.0.0.1: &quot;notes.md&quot;. /sent_")
    assert answer["names"] == ["notes.md", "today.md"] and answer["links"] == ["https://example.com/today.md"]
    rig.daemon.phone.send("In today.md.", "long " * 1000)
    file = rig.telegram.sent[-1]
    assert file["method"] == "sendDocument" and file["names"] == ["today.md"] and not file["links"]
