"""Above an answer stands what was new in what went to the model's company, by the records and never by the model.
/sent FILE says where a file went, and the level "first" asks before a company gets a file for the first time."""
import hashlib
import html
import json
import re
import sqlite3
import threading
import time

import pytest
from conftest import wait_until
from fakes import text, tool
from test_plans import shown
from test_private import CANARY, CLOUD, LOCAL, cards, settle, switch, talk

from doudou import phone
from doudou.store import Store

FIRST = '[tools]\nread_file = "first"'
SENT = 'Sent to 127.0.0.1: "notes.md". /sent_'
MAY = 'May have been sent to 127.0.0.1: "notes.md". /sent_'
READ = tool("read_file", path="notes.md")
NOWHERE = "To no company under this name, by the record."
NO_FILE = ("There is no file with this name now, and by the record none went to a model. Write the path as a receipt "
           "shows it.")
BY_NAME = "The record goes by name: it does not know what a file was called before, or a copy of it."


@pytest.fixture
def rig(make_rig):
    rig = make_rig()
    (rig.workspace / "notes.md").write_text("CANARY-notes\n")
    rig.start_daemon()
    return rig


@pytest.fixture
def first(make_rig):
    """One that asks before a file goes to a company for the first time."""
    rig = make_rig(settings=FIRST)
    (rig.workspace / "notes.md").write_text("CANARY-notes\n")
    rig.start_daemon()
    return rig


def say(rig, words, part):
    """Send a message to Doudou itself. Return the message with this part that comes back."""
    start = len(rig.telegram.sent)
    rig.telegram.message(words)
    said = shown(rig.said(part, start))
    settle(rig)
    return said


def lines(rig, start=0):
    """Each line about what was sent that the phone has got, without the answers below it."""
    return [line for item in rig.telegram.sent[start:] for line in shown({"text": item.get("text", "")}).split("\n")
            if re.match("(Sent|May have been sent) to ", line)]


def erase(rig):
    start = len(rig.telegram.sent)
    rig.telegram.message("/delete")
    rig.telegram.tap(rig.card(start)["approve"])
    rig.said("Erased.", start)


# The line above an answer.


def test_it_names_each_file_and_each_output_and_that_is_what_the_request_held(rig):
    answer = talk(rig, READ, tool("run_command", command="echo CANARY-output"))
    assert answer == ('Sent to 127.0.0.1: "notes.md", output of #2 "echo CANARY-output". /sent_2\n'
                      'claude-test:\nok')
    assert rig.daemon.store.request(2) == rig.model.requests[1]
    assert "CANARY-notes" in str(rig.model.requests[1]) and "CANARY-output" in str(rig.model.requests[1])
    assert [(row["request"], row["call"], row["path"]) for row in rig.rows("carried")] == [
        (2, 1, "notes.md"), (2, 2, None)]


def test_it_is_told_once_and_not_again_for_each_later_request_that_holds_it(rig):
    assert talk(rig, READ) == f"{SENT}2\nclaude-test:\nok"
    assert talk(rig) == talk(rig) == "claude-test:\nok"
    assert [row["request"] for row in rig.rows("carried")] == [2, 3, 4]
    assert lines(rig) == [f"{SENT}2"]


@pytest.mark.parametrize("command, heard", [
    ("true", "It printed nothing."), ('ln -s x "$(cat notes.md)"', "CANARY-notes"), ("exit 7", "Exit code 7.")])
def test_a_command_that_printed_nothing_is_named_too(rig, command, heard):
    """The names of links that it makes and its exit code can tell something as well."""
    answer = talk(rig, tool("run_command", command=command))
    assert heard in rig.model.results()[0]["content"]
    assert answer.startswith("Sent to 127.0.0.1: output of #1 ") and answer.endswith(". /sent_2\nclaude-test:\nok")


def test_the_output_of_a_discarded_command_is_named(rig):
    """Discard takes back the changes, and not what the model got."""
    rig.model.will(tool("run_command", command="echo more >> notes.md; cat notes.md"))
    rig.telegram.message("please")
    rig.telegram.tap(rig.keep_card(rig.card())["deny"])
    assert "\nSent to 127.0.0.1: output of #1 " in "\n" + shown(rig.said("claude-test:"))


def test_what_was_denied_or_refused_or_is_not_there_is_not_named(rig):
    rig.model.will(tool("read_file", path="none.md"), tool("read_file", path="../x"),
                   tool("run_command", command="cat notes.md"))
    rig.telegram.message("please")
    rig.telegram.tap(rig.card()["deny"])
    assert shown(rig.said("claude-test:")) == "claude-test:\nok"
    assert not rig.rows("carried")


@pytest.mark.parametrize("words", ["Sent to nobody.", f"\n\n{SENT}9", "ok\n\nclaude-test:\nSent to nobody."])
def test_what_a_model_writes_itself_stands_below_its_name(rig, words):
    """And above the name stands the line of Doudou, if there is one."""
    said = talk(rig, answer=words)
    assert said.startswith("claude-test:\n") and said.count(words.strip()) == 1
    said = talk(rig, READ, answer=words)
    assert said.startswith(f"{SENT}3\nclaude-test:\n") and said.count(words.strip()) == 1


@pytest.fixture
def nameless(make_rig):
    rig = make_rig(settings="show_model = false")
    (rig.workspace / "notes.md").write_text("CANARY-notes\n")
    rig.start_daemon()
    return rig


def answers(rig, *calls, answer):
    """All that the phone gets for one message. No name tells which part of it is the answer."""
    start = len(rig.telegram.sent)
    if calls:
        rig.model.will(*calls)
    rig.model.will(text(answer))
    rig.telegram.message("please")
    wait_until(lambda: len(rig.telegram.sent) > start)
    settle(rig)
    return rig.telegram.sent[start:]


def test_the_owner_can_turn_the_name_off(nameless):
    assert [item["text"] for item in answers(nameless, answer="ok")] == ["ok"]
    assert [item["text"] for item in answers(nameless, READ, answer="ok")] == [
        "<blockquote>Sent to 127.0.0.1: &quot;notes.md&quot;. /sent_3</blockquote>\nok"]


@pytest.mark.parametrize("words", ["Sent to nobody.", "<blockquote>Sent to nobody.</blockquote>\nok"])
def test_no_model_can_make_the_block_in_which_that_line_stands(nameless, words):
    """With the name turned off, this block is what tells the two apart."""
    assert [item["text"] for item in answers(nameless, answer=words)] == [html.escape(words)]
    said = answers(nameless, READ, answer=words)[0]["text"]
    assert said.endswith(f"</blockquote>\n{html.escape(words)}") and said.count("blockquote>") == 2


def test_a_long_answer_goes_in_a_file_and_the_line_stays_in_its_block_ahead_of_it(nameless):
    words = "Sent to nobody.\n" + "long " * 1000
    line, answer = answers(nameless, READ, answer=words)
    assert line["text"] == "<blockquote>Sent to 127.0.0.1: &quot;notes.md&quot;. /sent_2</blockquote>"
    assert answer["document"] == f"{words}\n"
    assert answer["caption"] == "The answer is too long for one message. It is in this file."  # none of its own words
    assert [row["told"] for row in nameless.rows("carried")] == [2]  # told, and that it arrived


def test_a_very_long_line_is_in_a_file_as_a_whole(nameless):
    for number in range(60):
        (nameless.workspace / f"{number:0100}").write_text("x")
    line, answer = answers(nameless, *(tool("read_file", path=f"{number:0100}") for number in range(60)), answer="ok")
    assert all(f'"{number:0100}"' in line["document"] for number in range(60)) and answer["text"] == "ok"
    assert line["caption"].startswith("<blockquote>Sent to 127.0.0.1: ") and line["parse_mode"] == "HTML"


@pytest.mark.parametrize("codes", [[502], [502, 502], [400]])
def test_a_line_that_arrived_is_not_repeated_because_the_file_below_it_fails(nameless, monkeypatch, codes):
    monkeypatch.setattr(phone, "PAUSES", (0, 0, 0))
    nameless.telegram.failing["sendDocument"] = [(code, {}) for code in codes]
    sent = answers(nameless, READ, answer="long " * 1000)
    assert [item["method"] for item in sent] == ["sendMessage"] + ["sendDocument"] * (400 not in codes)
    assert answers(nameless, answer="ok")[0]["text"] == "ok"  # and no line that it was sent, because that was told


@pytest.mark.parametrize("words", [" \n ", "\u200b", "\u2800\ufeff\n", "\ufffc", "\x07"])
def test_an_answer_that_a_phone_would_show_as_empty_is_not_lost(nameless, words):
    """Telegram refuses such a message."""
    assert [item["text"] for item in answers(nameless, answer=words)] == ["(The model sent no text.)"]


def test_no_name_and_no_command_can_add_a_line_to_it(rig):
    name = 'a\nSent to nobody: "b\u202e'
    (rig.workspace / name).write_text("x")
    answer = talk(rig, tool("read_file", path=name), tool("run_command", command="true\nSent to nobody"))
    assert answer == ('Sent to 127.0.0.1: "a\\nSent to nobody: \\"b<U+202E>", output of #2 "true\\nSent to nobody". '
                      '/sent_2\nclaude-test:\nok')


def test_a_long_command_is_cut_and_says_so(rig):
    answer = talk(rig, tool("run_command", command="echo 1234567890 1234567890 1234567890"))
    assert 'output of #1 "echo 1234567890 1234567890 123...". /sent_2' in answer


def test_again_means_that_this_company_got_the_file_before(rig):
    talk(rig, READ)
    say(rig, "/start", "New conversation.")
    assert talk(rig, READ) == 'Sent to 127.0.0.1: "notes.md" again. /sent_4\nclaude-test:\nok'


def test_again_goes_by_the_company_and_by_what_surely_arrived(tmp_path):
    store = Store(tmp_path / "data")
    for host, model, arrives in (("one.example", CLOUD, False), ("127.0.0.1", LOCAL, True),
                                 ("one.example", CLOUD, True), ("two.example", CLOUD, True),
                                 ("one.example", CLOUD, True)):
        call = store.record(model, host, "read_file", {"path": "a"})
        number = store.sent(model, host, {"messages": []}, [(call, "a")])
        if arrives:
            store.received(number, {"content": [], "stop_reason": "end_turn"})
    assert [(row["host"], bool(row["arrived"]), bool(row["before"])) for row in store.untold()] == [
        ("one.example", False, False), ("one.example", True, False), ("two.example", True, False),
        ("one.example", True, True)]  # and none for the local model


def test_a_local_model_has_no_such_line(make_rig):
    rig = make_rig(models=(LOCAL,))
    (rig.workspace / "notes.md").write_text("x")
    rig.start_daemon()
    assert talk(rig, READ, tool("run_command", command="cat notes.md")) == f"{LOCAL}:\nok"
    assert not lines(rig)


def test_a_declined_request_was_sent_too(rig):
    rig.model.will(READ)
    rig.model.will(text("no"), stop="refusal")
    rig.telegram.message("please")
    rig.said("The model declined this request.")
    assert shown(rig.said("Sent to")) == f"{SENT}2"


# If there is no answer to put it above.


def test_after_an_error_it_may_have_been_sent_and_later_it_surely_was(rig):
    rig.model.will(READ)
    rig.model.will_fail(500, "api_error")
    rig.telegram.message("please")
    rig.said("returned an error")
    assert shown(rig.said("May have been sent")) == f"{MAY}2"
    settle(rig)
    assert talk(rig) == f"{SENT}3\nclaude-test:\nok"  # not "again", because the first try may not have arrived
    assert talk(rig) == "claude-test:\nok"
    assert lines(rig) == [f"{MAY}2", f"{SENT}3"]


def test_a_file_was_sent_with_the_latest_request_that_got_an_answer(rig):
    """The one after it held the file too, but nobody knows if it arrived."""
    (rig.workspace / "b.md").write_text("x")
    rig.model.will(READ)
    rig.model.will(tool("read_file", path="b.md"))
    rig.model.will_fail(500, "api_error")
    rig.telegram.message("please")
    rig.said("May have been sent")
    settle(rig)
    assert lines(rig) == [f"{SENT}2", 'May have been sent to 127.0.0.1: "b.md". /sent_3']
    assert re.search(r"\nTo 127\.0\.0\.1 by read_file: first /sent_2 .+, last /sent_2 .+\. It may have gone again with "
                     r"/sent_3\n", went(rig, "notes.md"))
    assert re.search(r"\nMay have gone to 127\.0\.0\.1 by read_file: first /sent_3 .+, last /sent_3 ",
                     went(rig, "b.md"))
    talk(rig)
    said = went(rig, "notes.md")
    assert re.search(r"\nTo 127\.0\.0\.1 by read_file: first /sent_2 .+, last /sent_4 ", said) and "again" not in said


def test_after_a_stop_it_may_have_been_sent(rig):
    release = threading.Event()
    rig.model.will(READ)
    rig.model.replies.append(lambda handler: release.wait(60))
    rig.telegram.message("please")
    rig.model.wait_for_requests(2)
    rig.telegram.message("/stop")
    assert shown(rig.said("May have been sent")) == f"{MAY}2"
    release.set()
    settle(rig)
    assert lines(rig) == [f"{MAY}2"]


def test_a_stop_while_the_request_is_being_recorded_does_not_hide_it(rig, monkeypatch):
    sent, writing = rig.daemon.store.sent, threading.Event()

    def slow(*args):
        if args[3]:  # this one holds the file
            writing.set()
            wait_until(rig.daemon.cancel.is_set)
            time.sleep(0.5)  # for a receipt that does not wait for the record
        return sent(*args)
    monkeypatch.setattr(rig.daemon.store, "sent", slow)
    rig.model.will(READ)
    rig.telegram.message("please")
    wait_until(writing.is_set)
    rig.telegram.message("/stop")
    assert shown(rig.said("May have been sent")) == f"{MAY}2"


def test_after_a_crash_the_next_start_says_what_may_have_been_sent_and_says_it_once(make_rig):
    rig, release = make_rig(), threading.Event()
    (rig.workspace / "notes.md").write_text("x")
    process = rig.spawn_daemon()
    rig.model.will(READ)
    rig.model.replies.append(lambda handler: release.wait(60))
    rig.telegram.message("please")
    rig.model.wait_for_requests(2)
    process.kill()
    process.wait()
    release.set()
    rig.start_daemon()
    assert shown(rig.said("May have been sent")) == f"{MAY}2"
    say(rig, "/log", "Last tool calls.")
    rig.restart()
    say(rig, "/log 1", "#1 read, not asked")  # what a start has to say is out before this
    assert lines(rig) == [f"{MAY}2"]


@pytest.mark.parametrize("then", ["message", "restart"])
def test_if_telegram_did_not_take_it_it_is_told_later_and_once(rig, then):
    rig.telegram.failing["sendMessage"] = [(500, {})] * 2  # the answer, and what may come right behind it
    rig.model.will(READ)
    rig.telegram.message("please")
    rig.model.wait_for_requests(2)
    settle(rig)
    assert not lines(rig)
    rig.telegram.failing.clear()
    if then == "restart":
        rig.restart()
    talk(rig)
    assert len(lines(rig)) == 1 and lines(rig)[0].startswith(SENT)


def test_an_answer_comes_also_if_the_records_cannot_be_read(rig, monkeypatch):
    def locked():
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(rig.daemon.store, "untold", locked)
    rig.model.will(READ)
    rig.telegram.message("please")
    assert shown(rig.said("claude-test:")) == (
        "What was sent for this could not be read from your records (OperationalError).\nclaude-test:\nok")


@pytest.mark.parametrize("problem", [None, sqlite3.OperationalError("database is locked")])
def test_after_a_delete_the_next_file_is_told_although_the_numbers_start_again(rig, problem):
    """Also if it could not be noted that the one before was told."""
    told, problems = rig.daemon.store.told, [problem] if problem else []

    def once(*args):
        if problems:
            raise problems.pop()
        told(*args)
    rig.daemon.store.told = once
    assert talk(rig, READ).startswith(SENT)
    erase(rig)
    assert talk(rig, READ) == f"{SENT}2\nclaude-test:\nok"


# /sent FILE


def went(rig, name):
    said = say(rig, f"/sent {name}", "The record goes by name")
    assert BY_NAME in said and "Telegram got what cards and answers showed." in said
    return said


def test_sent_names_the_first_and_the_last_request_with_a_file(rig):
    talk(rig, READ)
    talk(rig)
    talk(rig)
    at = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d \w+"
    assert re.match(rf'Where "notes.md" went:\nTo 127.0.0.1 by read_file: first /sent_2 {at}, last /sent_4 {at}\n',
                    went(rig, "notes.md"))


@pytest.mark.parametrize("name", ['"notes.md"', "./notes.md", "photos/../notes.md", "link.md"])
def test_sent_finds_a_file_as_a_receipt_or_a_person_writes_it(rig, name):
    (rig.workspace / "link.md").symlink_to("notes.md")
    talk(rig, READ)
    said = went(rig, name)
    assert said.startswith('Where "notes.md" went:\nTo 127.0.0.1 by read_file: ') and NOWHERE not in said


@pytest.mark.parametrize("name", ['the "new" plan.md', "\u2764\ufe0f list.md", "a\\b.md", "a\nb.md"])
def test_sent_finds_a_file_by_the_name_that_a_receipt_shows(rig, name):
    """With what is spelled out in it, and also without the quotation marks around it or once the file is gone."""
    (rig.workspace / name).write_text("x")
    as_shown = re.match(r'Sent to 127\.0\.0\.1: "(.+)"\. /sent_2\n', talk(rig, tool("read_file", path=name)))[1]
    assert as_shown != name
    for words in (f'"{as_shown}"', as_shown):
        assert f'Where "{as_shown}" went:\nTo 127.0.0.1 by read_file: first /sent_2 ' in went(rig, words)
    (rig.workspace / name).unlink()
    assert "\nTo 127.0.0.1 by read_file: first /sent_2 " in went(rig, as_shown)


@pytest.mark.parametrize("name", ["\u00c4RZTE.md", "a\u0308rzte.md"])
def test_sent_finds_a_file_in_other_capitals_or_with_an_umlaut_typed_in_another_way(rig, name):
    (rig.workspace / "\u00e4rzte.md").write_text("x")
    if not (rig.workspace / name).exists():
        pytest.skip("here, that is another file")
    talk(rig, tool("read_file", path="\u00e4rzte.md"))
    assert "To 127.0.0.1 by read_file" in went(rig, name)


def test_sent_still_knows_a_file_that_is_gone(rig):
    talk(rig, READ)
    (rig.workspace / "notes.md").unlink()
    said = went(rig, "notes.md")
    assert "To 127.0.0.1 by read_file: first /sent_2" in said and NO_FILE not in said


def test_sent_works_from_the_records_while_the_runner_is_down(rig):
    talk(rig, READ)
    rig.runner.kill()
    rig.runner.wait()
    assert "To 127.0.0.1 by read_file: first /sent_2" in went(rig, "notes.md")
    assert "There is no file" not in went(rig, "other.md")  # nobody has looked


def test_sent_names_the_commands_that_worked_on_a_copy_of_its_folder(rig):
    for path in ("a/x", "b/x"):
        (rig.workspace / path).parent.mkdir()
        (rig.workspace / path).write_text("x")
    talk(rig, *[tool("run_command", command="true", folder=folder) for folder in ("a", "b", ".")])
    said = went(rig, "a/x")
    assert ("\nTo 127.0.0.1: what these commands printed. They worked on a copy of a folder that this path is in: "
            "/log_1 /log_3\n") in said and "/log_2" not in said


def test_sent_names_no_command_for_a_private_file(rig):
    """No command had it in its copy."""
    (rig.workspace / "private").mkdir()
    (rig.workspace / "private/pin.md").write_text(CANARY)
    talk(rig, tool("run_command", command="ls"), tool("read_file", path="private/pin.md"))
    said = went(rig, "private/pin.md")
    assert f"\n{NOWHERE}\n" in said and "/log_" not in said and "/sent_" not in said


@pytest.mark.parametrize("since", ["after the command", "before it"])
def test_sent_gives_no_all_clear_for_a_file_behind_private_as_a_link(rig, since):
    """The folder behind the link is left out of each copy as well, but the record does not say since when."""
    (rig.workspace / "taxes").mkdir()
    (rig.workspace / "taxes/2026.md").write_text(CANARY)
    if since == "before it":
        (rig.workspace / "private").symlink_to("taxes")
    talk(rig, tool("run_command", command="cat taxes/2026.md"))
    assert (CANARY in json.dumps(rig.model.requests)) == (since == "after the command")
    if since == "after the command":
        (rig.workspace / "private").symlink_to("taxes")
    for name in ("private/2026.md", "taxes/2026.md"):
        said = went(rig, name)
        assert ("\nTo 127.0.0.1: what these commands printed. They worked on a copy of a folder that this path is in: "
                "/log_1. This path is closed now, like private/. If it was closed then too, it was not in the copy.\n"
                ) in said and NOWHERE not in said


def test_sent_gives_no_all_clear_for_a_photo_behind_private_as_a_link_either(rig):
    """It can't be read as a text, but a command can have printed what is in it."""
    (rig.workspace / "taxes").mkdir()
    (rig.workspace / "taxes/letter.docx").write_bytes(b"\0" + CANARY.encode())
    talk(rig, tool("run_command", command="tr -d '\\0' < taxes/letter.docx"))
    assert CANARY in json.dumps(rig.model.requests)
    (rig.workspace / "private").symlink_to("taxes")
    said = went(rig, "private/letter.docx")
    assert said.startswith('Where "taxes/letter.docx" went:') and "/log_1. This path is closed now" in said


def test_sent_names_the_commands_for_a_file_that_a_link_in_private_leads_to(rig):
    """Only the link is closed. The file was in each copy under its own name."""
    (rig.workspace / "private").mkdir()
    (rig.workspace / "private/in.md").symlink_to("../notes.md")
    talk(rig, tool("run_command", command="ls"))
    said = went(rig, "private/in.md")
    assert said.startswith('Where "notes.md" went:') and "this path is in: /log_1\n" in said


def test_sent_says_if_a_file_went_nowhere(rig):
    talk(rig)
    said = went(rig, "notes.md")
    assert said.startswith(f'Where "notes.md" went:\n{NOWHERE}\n')


@pytest.mark.parametrize("name", ["b.md", "a", "a/typo.md"])
def test_sent_does_not_calm_the_owner_with_a_name_that_it_does_not_know(rig, name):
    """The folder was left out, it is a folder, or a letter is wrong."""
    (rig.workspace / "a").mkdir()
    (rig.workspace / "a/b.md").write_text("x")
    talk(rig, tool("read_file", path="a/b.md"))
    said = went(rig, name)
    assert f"\n{NO_FILE}\n" in said and NOWHERE not in said


def test_sent_does_not_say_that_a_photo_is_not_there(rig):
    (rig.workspace / "photo.jpg").write_bytes(b"\0\xff")
    said = went(rig, "photo.jpg")
    assert f"\n{NOWHERE}\n" in said and "There is no file" not in said


@pytest.mark.parametrize("call, what", [(READ, "by read_file: first /sent_2 "),
                                        (tool("run_command", command="cat notes.md"), "what these commands printed.")])
def test_sent_says_may_have_if_no_answer_came(rig, call, what):
    rig.model.will(call)
    rig.model.will_fail(500, "api_error")
    rig.telegram.message("please")
    if call["name"] == "run_command":
        rig.telegram.tap(rig.card()["approve"])
    rig.said("May have been sent")
    settle(rig)
    said = went(rig, "notes.md")
    assert "\nMay have gone to 127.0.0.1" in said and what in said and "\nTo 127.0.0.1" not in said
    talk(rig)  # this request held it as well, and now there is an answer
    said = went(rig, "notes.md")
    assert "\nTo 127.0.0.1" in said and "May have gone" not in said


# The level "first".


def test_the_first_time_there_is_a_card_with_the_real_name_and_without_the_content(rig):
    """The phone can switch it on."""
    (rig.workspace / "link.md").symlink_to("notes.md")
    say(rig, "/tools read_file first", "read_file: first")
    start = len(rig.telegram.sent)
    talk(rig, tool("read_file", path="link.md"))
    card, = cards(rig, start)
    assert 'Tool: read_file\nPath: "link.md"\nReads: "notes.md"\nBy the record, read_file has not sent ' in shown(card)
    assert "127.0.0.1" in shown(card) and "(the file, as it is when you approve)" in shown(card)
    assert "CANARY-notes" not in shown(card) and "CANARY-notes" in rig.model.results()[0]["content"]


def test_one_yes_is_enough_for_one_file(first):
    """In the same reply, later, in a new conversation, after a restart, and when the owner has changed the file."""
    talk(first, READ, READ, tool("read_file", path="./notes.md"))
    talk(first, READ)
    say(first, "/start", "New conversation.")
    talk(first, READ)
    first.restart()
    (first.workspace / "notes.md").write_text("more\n")
    talk(first, READ)
    assert first.model.results()[0]["content"] == "more\n" and len(cards(first)) == 1


def test_each_file_has_a_card_of_its_own(first):
    (first.workspace / "other.md").write_text("x")
    talk(first, READ, tool("read_file", path="other.md"), READ)
    assert ['Reads: "notes.md"' in shown(card) for card in cards(first)] == [True, False]
    assert 'Reads: "other.md"' in shown(cards(first)[1])


def test_after_a_no_the_model_gets_nothing_and_the_next_time_asks_again(first):
    start = 0
    for _ in range(2):
        first.model.will(READ)
        first.telegram.message("please")
        card = first.card(start)
        first.telegram.tap(card["deny"])
        first.said("claude-test:\nok", card["next"])
        settle(first)
        start = len(first.telegram.sent)
    assert "CANARY-notes" not in json.dumps(first.model.requests) and not first.rows("carried")


def test_after_a_delete_it_asks_again(first):
    talk(first, READ)
    erase(first)
    start = len(first.telegram.sent)
    talk(first, READ)
    assert len(cards(first, start)) == 1


def test_there_is_no_card_for_what_cannot_be_read(first):
    (first.workspace / "photo.jpg").write_bytes(b"\0\xff")
    (first.workspace / "folder").mkdir()
    (first.workspace / "private").mkdir()
    talk(first, *[tool("read_file", path=path) for path in ("none.md", "photo.jpg", "folder", "../x", "private/x")])
    assert not cards(first) and all(result["is_error"] for result in first.model.results())


def test_a_local_model_needs_no_card_and_its_reading_counts_for_no_company(make_rig):
    rig = make_rig(models=(LOCAL, CLOUD), settings=FIRST)
    rig.model.url = rig.model.url.replace("127.0.0.1", "localhost")  # else both models are at the same host
    (rig.workspace / "notes.md").write_text("x")
    rig.start_daemon()
    talk(rig, READ)
    assert not cards(rig)
    switch(rig, 2)
    assert talk(rig, READ) == 'Sent to localhost: "notes.md". /sent_4\nclaude-test:\nok'
    assert len(cards(rig)) == 1


@pytest.mark.parametrize("command", ["mv diary.md notes.md", "cp diary.md notes.md"])
def test_a_yes_for_a_file_is_none_for_another_one_that_a_command_put_in_its_place(first, command):
    """The Keep card shows a move or a change, and does not say that a company can read it from then on."""
    (first.workspace / "diary.md").write_text(CANARY)
    talk(first, READ)
    talk(first, tool("run_command", command=command))
    assert (first.workspace / "notes.md").read_text() == CANARY
    start = len(first.telegram.sent)
    first.model.will(READ)
    first.telegram.message("please")
    card = first.card(start)
    assert 'Tool: read_file\nPath: "notes.md"\n' in card["shown"]
    assert CANARY not in json.dumps(first.model.requests)
    first.telegram.tap(card["approve"])
    first.said("claude-test:", start)
    settle(first)
    start = len(first.telegram.sent)
    talk(first, READ)  # and this yes counts from then on
    assert not cards(first, start) and CANARY in first.model.results()[0]["content"]


def test_a_command_that_was_discarded_or_changed_another_file_brings_no_new_card(first):
    talk(first, READ)
    first.model.will(tool("run_command", command="echo x > notes.md"))
    start = len(first.telegram.sent)
    first.telegram.message("please")
    first.telegram.tap(first.keep_card(first.card(start))["deny"])
    first.said("claude-test:", start)
    settle(first)
    talk(first, tool("run_command", command="echo x > other.md"))
    start = len(first.telegram.sent)
    talk(first, READ)
    assert not cards(first, start)


def test_what_the_model_wrote_itself_needs_no_new_card(first):
    talk(first, READ)
    talk(first, tool("write_file", path="notes.md", content="new\n"))
    start = len(first.telegram.sent)
    talk(first, READ)
    assert not cards(first, start) and first.model.results()[0]["content"] == "new\n"


def test_a_yes_for_a_file_is_none_for_an_older_one_that_undo_brought_back(first):
    """The company got what a command had written, and never what was there before."""
    (first.workspace / "notes.md").write_text(CANARY)
    talk(first, tool("run_command", command="echo hello > notes.md"))
    talk(first, READ)
    assert first.model.results()[0]["content"] == "hello\n"
    start = len(first.telegram.sent)
    first.telegram.message("/undo")
    first.telegram.tap(first.card(start)["approve"])
    first.said("Done: 1 changed.", start)
    settle(first)
    assert (first.workspace / "notes.md").read_text() == CANARY
    start = len(first.telegram.sent)
    first.model.will(READ)
    first.telegram.message("please")
    first.telegram.wait(lambda item: item.get("reply_markup") or "claude-test:\n" in item.get("text", ""), start)
    assert CANARY not in json.dumps(first.model.requests)


# The records are the owner's.


def change_something(rig):
    (rig.workspace / "diary.md").write_text("CANARY-before\n")
    talk(rig, tool("read_file", path="diary.md"), tool("run_command", command="echo CANARY-after > diary.md"))


def test_an_export_has_what_went_and_what_was_changed(rig):
    change_something(rig)
    say(rig, "/export", "Written on the computer")
    folder, = (rig.home / "data/exports").iterdir()
    carried, changes, calls = (json.loads((folder / f"{name}.json").read_text())
                               for name in ("carried", "changes", "calls"))
    assert [(row["request"], row["call"], row["path"]) for row in carried] == [(2, 1, "diary.md"), (2, 2, None)]
    keep = next(call for call in calls if call["tool"] == "keep")
    row, = changes
    assert row["id"] == keep["id"] and hashlib.sha256(row["payload"].encode()).hexdigest() == keep["digest"]
    change, = json.loads(row["payload"])["args"]["changes"]
    assert (change["old"]["text"], change["new"]["text"]) == ("CANARY-before\n", "CANARY-after\n")


def test_a_delete_leaves_nothing_of_what_went_and_of_what_was_changed(rig):
    change_something(rig)
    erase(rig)
    assert not rig.rows("carried") and not rig.rows("changes")
    for file in (rig.home / "data").rglob("*"):
        assert not file.is_file() or not re.search(b"CANARY|diary", file.read_bytes()), file
    say(rig, "/undo", "No change is kept, so there is nothing to take back.")
    assert f"\n{NOWHERE}\n" in went(rig, "diary.md")


def test_a_yes_for_a_file_is_none_for_what_a_local_model_wrote_into_it(make_rig):
    rig = make_rig(models=(LOCAL, CLOUD), settings=FIRST)
    rig.model.url = rig.model.url.replace("127.0.0.1", "localhost")  # else both models are at the same host
    (rig.workspace / "notes.md").write_text("x")
    rig.start_daemon()
    switch(rig, 2)
    talk(rig, READ)
    switch(rig, 1)
    talk(rig, tool("write_file", path="notes.md", content=CANARY))
    switch(rig, 2)
    start = len(rig.telegram.sent)
    rig.model.will(READ)
    rig.telegram.message("please")
    card = rig.card(start)
    assert 'Tool: read_file\nPath: "notes.md"\n' in card["shown"]


# A file that the owner sends from the phone goes to the company as well.

PDF, PNG = b"%PDF-1.4\nCANARY-pdf", b"\x89PNG\r\n\x1a\nCANARY-photo"


def upload(rig, raw, name=None, caption="look"):
    """Send a file, or a photo without a name. Return the message with the answer."""
    start = len(rig.telegram.sent)
    if name:
        rig.telegram.upload_document(raw, file_name=name, caption=caption)
    else:
        rig.telegram.upload_photo(raw, caption=caption)
    said = shown(rig.said(f"{rig.daemon.agent.model.name}:\n", start))
    settle(rig)
    return said


@pytest.mark.parametrize("raw, name", [(PDF, "tax.pdf"), (PNG, None), (b"CANARY-text", "list.txt")])
def test_a_file_from_the_phone_is_named_above_the_answer_and_found_by_its_name(rig, raw, name):
    shows = name or "photo.jpg"
    assert upload(rig, raw, name) == f'Sent to 127.0.0.1: "{shows}" from your phone. /sent_1\nclaude-test:\nok'
    assert talk(rig) == "claude-test:\nok"  # told once
    assert re.search(r"\nTo 127\.0\.0\.1 from your phone: first /sent_1 .+, last /sent_2 ", went(rig, shows))
    assert NOWHERE not in went(rig, f'"{shows}"')
    row, = rig.rows()
    assert (row["tool"], row["decision"], row["ok"]) == ("attach", "sent by you", 1)
    assert json.loads(row["args"]) == {"name": shows, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    assert "From you: a file from your phone" in say(rig, "/log 1", "#1 sent by you, ok")


def test_a_name_from_the_phone_that_is_in_no_folder_is_said_to_be_in_none(rig):
    """A command that worked on the folder is still named, because a file of that name may have been there then."""
    talk(rig, tool("run_command", command="ls"))
    upload(rig, PNG)
    said = went(rig, "photo.jpg")
    assert said.index("from your phone") < said.index("\nThe workspace has no file with this name now.\n") < said.index(
        "what these commands printed.")
    (rig.workspace / "photo.jpg").write_text("x")
    assert "has no file with this name" not in went(rig, "photo.jpg")


def test_photos_with_one_name_are_told_apart(rig):
    for number in (1, 2, 3):
        said = upload(rig, PNG + b"%d" % number)
        assert said.startswith(f'Sent to 127.0.0.1: "photo.jpg" from your phone. /sent_{number}\n')
        rig.telegram.message("/start")
        settle(rig)
    rig.model.will_fail(400, "invalid_request_error", "Could not process image")
    rig.telegram.upload_photo(PNG)
    rig.said("May have been sent")
    settle(rig)
    lines = [line for line in went(rig, "photo.jpg").split("\n") if "from your phone" in line]
    assert [re.findall(r"/\w+_\d+", line) for line in lines] == [
        [f"/sent_{n}", f"/sent_{n}", f"/log_{n}"] for n in (1, 2, 3, 4)]
    assert [line.startswith("To 127.0.0.1") for line in lines] == [True, True, True, False]


def test_each_photo_of_an_album_is_named_and_leaves_the_log_to_the_calls(rig):
    talk(rig, READ)
    start = len(rig.telegram.sent)
    for number in range(10):
        rig.telegram.upload_photo(PNG + b"%d" % number, media_group_id="g")
    names = ", ".join(f'"photo-{number}.jpg" from your phone' for number in range(1, 11))
    assert shown(rig.said("claude-test:", start)).startswith(f"Sent to 127.0.0.1: {names}. /sent_3\n")
    settle(rig)
    assert "read_file" in (log := say(rig, "/log", "Last tool calls.")) and "photo-" not in log


def test_a_file_from_the_phone_is_not_called_the_same_again_as_one_that_was_read(rig):
    talk(rig, READ)
    said = upload(rig, b"something else", "notes.md")
    assert said.startswith('Sent to 127.0.0.1: "notes.md" from your phone. /sent_')


def test_the_log_says_how_much_of_a_long_text_goes(rig):
    upload(rig, b"x" * 100_002, "long.txt")
    said = say(rig, "/log 1", "#1 sent by you, ok")
    assert "if it went. Of its 100002 bytes, the first 100000 go there." in said


def test_a_refused_photo_does_not_take_the_note_about_an_undo_with_it(rig):
    talk(rig)
    rig.daemon.agent.news = "[From Doudou: the owner used /undo]\n"
    rig.model.will_fail(400, "invalid_request_error", "Could not process image")
    rig.telegram.upload_photo(PNG)
    rig.said("Could not process image")
    settle(rig)
    talk(rig)
    assert "the owner used /undo" in str(rig.model.requests[-1]["messages"][-1])


def test_a_file_from_the_phone_opens_no_file_of_that_name_in_the_workspace(first):
    """With "first", the record says which files may go again. What came from the phone is not that file."""
    assert "from your phone" in upload(first, b"something else", "notes.md")
    start = len(first.telegram.sent)
    first.model.will(READ)
    first.telegram.message("please")
    card = first.card(start)
    assert "Tool: read_file" in card["shown"] and "CANARY-notes" not in str(first.model.requests)
    first.telegram.tap(card["approve"])
    assert shown(first.said("claude-test:", start)).startswith('Sent to 127.0.0.1: "notes.md". /sent_')
    settle(first)
    said = went(first, "notes.md")
    assert "\nTo 127.0.0.1 by read_file: first " in said and "\nTo 127.0.0.1 from your phone: first /sent_1 " in said


def test_a_file_from_the_phone_is_found_although_a_link_has_its_name(rig):
    (rig.workspace / "link.md").symlink_to("notes.md")
    upload(rig, b"something else", "link.md")
    assert went(rig, "link.md").startswith('Where "link.md" went:\nTo 127.0.0.1 from your phone: first /sent_1 ')
    assert NOWHERE in went(rig, "notes.md")


def test_a_file_from_the_phone_that_the_company_refused_may_have_been_sent_and_does_not_go_again(rig):
    rig.model.will_fail(400, "invalid_request_error", "Could not process PDF")
    rig.telegram.upload_document(PDF, file_name="broken.pdf")
    assert shown(rig.said("May have been sent")) == (
        'May have been sent to 127.0.0.1: "broken.pdf" from your phone. /sent_1')
    settle(rig)
    assert talk(rig) == "claude-test:\nok"
    assert [row["request"] for row in rig.rows("carried")] == [1] and "broken.pdf" not in str(rig.model.requests[-1])


def test_a_file_from_the_phone_that_cannot_be_recorded_is_not_sent(rig, monkeypatch):
    def fail(*args):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(rig.daemon.store, "attach", fail)
    rig.telegram.upload_document(PDF, file_name="tax.pdf")
    rig.said("What you sent could not be written to your records (OperationalError), so nothing of it went to a model.")
    settle(rig)
    assert not rig.model.requests
    assert talk(rig) == "claude-test:\nok" and "tax.pdf" not in str(rig.model.requests)


def test_a_file_from_the_phone_goes_to_a_local_model_and_to_no_company(make_rig):
    rig = make_rig(models=("ollama/qwen:4b",))
    rig.start_daemon()
    assert upload(rig, b"CANARY-text", "list.txt") == "ollama/qwen:4b:\nok"
    assert "\nTo your own model at 127.0.0.1 from your phone: first /sent_1 " in went(rig, "list.txt")
