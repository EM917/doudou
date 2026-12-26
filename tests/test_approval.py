"""Nothing changes and no command runs without a valid Approve, and what runs is what was shown."""
import hashlib
import json
import re
import time

import pytest
from conftest import tree, wait_until
from fakes import STRANGER, text, tool

from doudou import agent
from doudou.gate import Gate
from doudou.phone import visible

COPY = "Works on a copy of: the whole workspace, never of private/\n"  # on the card of a command in the folder "."


def ask(rig, *calls):
    rig.model.will(*calls)
    rig.telegram.message("please")
    return rig.card()


def open_card(gate, payload):
    """As if the card had been on the phone for a while."""
    approval = gate.open(payload)
    approval.ready = 0
    return approval


def test_approve_runs_the_command_and_keep_brings_in_what_it_changed(rig):
    (rig.workspace / "old").write_text("gone soon\n")
    before = tree(rig.workspace)
    card = ask(rig, tool("run_command", command="echo new > canary; rm old; echo done"))
    assert card["buttons"] == ["Approve", "Deny"] and COPY in card["shown"]
    assert not rig.commands
    keep = rig.keep_card(card)
    assert rig.commands == ["echo new > canary; rm old; echo done"]
    assert keep["shown"].startswith("#2 Keep what #1 changed?\nYour files are still as they were.\nExit code 0.\n"
                                    "Files: 1 deleted, 1 new\n")
    assert '\n| deleted: "old" (10 bytes)\n| new: "canary" (4 bytes)\n|   new\n|   \n(end)' in keep["shown"]
    assert keep["buttons"] == ["Discard", "Keep, delete 1"]
    assert tree(rig.workspace) == before
    rig.telegram.tap(keep["approve"])
    rig.said("#2 approved. Done: 1 deleted, 1 new.\n/undo_2 takes it back.")
    rig.said("ok")
    assert tree(rig.workspace) == {"canary": ("0o644", b"new\n")}
    result = rig.model.results()[0]
    assert result["content"] == ("Exit code 0. The owner kept what it changed. Done: 1 deleted, 1 new.\n"
                                 "It printed:\n| done\n| ")
    assert not result["is_error"] and rig.rows()[0]["result"] == result["content"]


def test_deny_means_it_never_ran(rig):
    card = ask(rig, tool("run_command", command="touch canary"))
    rig.telegram.tap(card["deny"])
    rig.said("#1 denied by the owner. Nothing ran.")
    rig.said("ok")
    assert not rig.commands and not tree(rig.workspace)
    row = rig.rows()[0]
    assert row["decision"] == "denied by the owner"
    assert row["started"] is None and row["finished"] is None
    assert rig.model.results()[0]["is_error"]


def test_no_answer_means_no(make_rig):
    rig = make_rig(timeout=1)
    rig.start_daemon()
    card = ask(rig, tool("run_command", command="touch canary"))
    rig.said("#1 denied: no answer in time. Nothing ran.")
    rig.telegram.tap(card["approve"])
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery" and "expired" in item["text"])
    rig.said("ok")
    assert not rig.commands and rig.rows()[0]["started"] is None


def test_a_tap_after_the_deadline_is_refused_even_if_the_timer_was_asleep():
    gate = Gate(1000)
    approval = open_card(gate, b"call")
    approval.expires = time.time() - 1
    assert gate.tap(approval.button("a")) is None
    assert gate.wait(approval) == "denied: no answer in time"


def test_a_restart_denies_what_was_pending(make_rig):
    rig = make_rig()
    daemon = rig.spawn_daemon()
    card = ask(rig, tool("run_command", command="touch canary"))
    daemon.kill()
    daemon.wait()
    assert rig.rows()[0]["decision"] is None
    rig.spawn_daemon()
    rig.said("Now denied, and never run: #1")
    rig.telegram.tap(card["approve"])
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery" and "expired" in item["text"])
    row = rig.rows()[0]
    assert row["decision"] == "denied: the daemon restarted" and row["started"] is None
    assert not rig.commands


def test_a_restart_between_the_approval_and_the_run_does_not_run_it(make_rig):
    rig = make_rig()
    daemon = rig.spawn_daemon("import os; from doudou.store import Store; Store.start = lambda *_: os._exit(9)\n")
    card = ask(rig, tool("run_command", command="touch canary"))
    rig.telegram.tap(card["approve"])
    assert daemon.wait(timeout=15) == 9
    assert rig.rows()[0]["decision"] == "approved" and rig.rows()[0]["started"] is None
    start = len(rig.telegram.sent)
    rig.spawn_daemon()
    rig.telegram.tap(card["approve"])
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery" and "expired" in item["text"], start)
    rig.telegram.message("/log 1")
    rig.said("#1 approved, not run")
    assert not rig.commands


def test_a_newer_card_denies_the_older_one():
    gate = Gate(2)
    old, new = open_card(gate, b"old"), open_card(gate, b"new")
    assert gate.wait(old) == "denied: another card replaced it"
    assert gate.tap(old.button("a")) is None and not old.redeem(b"old")
    assert gate.tap(new.button("a")) == "approved" and new.redeem(b"new")


@pytest.mark.parametrize("change", [
    lambda data: data.replace("a:", "A:"), lambda data: data + " ", lambda data: data[:-1], lambda data: "",
    lambda data: "a:" + "0" * 16 + data[18:], lambda data: data[:19] + "0" * 32,
])
def test_a_forged_button_does_nothing(rig, change):
    card = ask(rig, tool("run_command", command="touch canary"))
    rig.telegram.tap(change(card["approve"]))
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery" and "expired" in item["text"])
    assert rig.rows()[0]["decision"] is None and not rig.commands


def test_a_tap_by_another_user_does_nothing(rig):
    card = ask(rig, tool("run_command", command="touch canary"))
    rig.telegram.tap(card["approve"], sender=STRANGER)
    rig.telegram.message("/tools")  # handled after the tap
    rig.said("run_command: ask")
    assert rig.rows()[0]["decision"] is None and not rig.commands
    assert not [item for item in rig.telegram.sent if item["method"] == "answerCallbackQuery"]


def test_a_second_tap_does_not_run_or_keep_it_again(rig):
    def tap_twice(button, refused):
        rig.telegram.tap(button)
        rig.telegram.tap(button)
        wait_until(lambda: sum("already used" in item.get("text", "") for item in rig.telegram.sent) == refused)

    card = ask(rig, tool("run_command", command="echo ran >> count"))
    tap_twice(card["approve"], refused=1)
    tap_twice(rig.card(card["next"])["approve"], refused=2)
    rig.said("ok")
    assert rig.commands == ["echo ran >> count"] and (rig.workspace / "count").read_text() == "ran\n"
    assert [row["tool"] for row in rig.rows()] == ["run_command", "keep"]


def too_fast(item):
    return item["method"] == "answerCallbackQuery" and item["text"] == "Too fast. Read the card, then tap again."


@pytest.mark.parametrize("button", ["approve", "deny"])
def test_no_tap_counts_before_there_was_time_to_read_the_card(rig, monkeypatch, button):
    """A double tap on one card can hit the next one, and that one can be about something else."""
    monkeypatch.setattr(agent, "LOOK_SECONDS", 1000)
    card = ask(rig, tool("run_command", command="echo ran"))
    rig.telegram.tap(card[button])
    rig.telegram.wait(too_fast)
    assert rig.rows()[0]["decision"] is None and not rig.commands
    rig.daemon.gate.pending.ready = 0  # that time is over
    rig.telegram.tap(card[button])
    rig.said("claude-test:\nok")
    assert rig.commands == ["echo ran"] * (button == "approve")


def test_no_tap_counts_before_telegram_has_answered(rig, monkeypatch):
    """The card can be on the phone while the daemon still waits to hear so."""
    real = rig.daemon.phone.send

    def slow(*args, **options):
        number = real(*args, **options)
        rig.telegram.tap(options["buttons"][0][1])
        rig.telegram.wait(too_fast)
        return number
    monkeypatch.setattr(rig.daemon.phone, "send", slow)
    rig.model.will(tool("run_command", command="touch canary"))
    rig.telegram.message("please")
    rig.telegram.wait(too_fast)
    assert rig.rows()[0]["decision"] is None and not rig.commands


def test_the_card_of_delete_counts_no_early_tap_either(rig, monkeypatch):
    rig.telegram.message("hello")
    rig.said("ok")
    rig.idle()
    monkeypatch.setattr(agent, "LOOK_SECONDS", 1000)
    rig.telegram.message("/delete")
    rig.telegram.tap(rig.card()["approve"])
    rig.telegram.wait(too_fast)
    assert rig.rows("sent")


def test_an_old_approve_does_not_approve_the_next_card(rig):
    command = tool("run_command", command="echo ran >> count")
    first = ask(rig, command)
    rig.model.will(command)
    rig.telegram.tap(first["deny"])
    second = rig.card(after=first["next"])
    rig.telegram.tap(first["approve"])
    rig.telegram.wait(lambda item: item["method"] == "answerCallbackQuery" and "already used" in item["text"])
    assert rig.rows()[1]["decision"] is None and not rig.commands
    assert second["approve"] != first["approve"]


def test_redeem_works_once_and_for_the_shown_bytes_alone():
    gate = Gate(1000)
    for payload, times in ((b"shown", [True, False]), (b"other", [False, False])):
        approval = open_card(gate, b"shown")
        gate.tap(approval.button("a"))
        assert [approval.redeem(payload) for _ in times] == times
    denied = open_card(gate, b"shown")
    gate.tap(denied.button("d"))
    assert not denied.redeem(b"shown")


def test_what_runs_is_what_the_card_showed(rig, monkeypatch):
    """Change the call object while the card waits: the bytes sent to the runner stay those that were shown."""
    sent, blocks = [], []
    real_call, real_run = agent.call_runner, rig.daemon.agent.run_tool
    monkeypatch.setattr(agent, "call_runner", lambda path, payload, cancel: sent.append(payload) or
                        real_call(path, payload, cancel))
    monkeypatch.setattr(rig.daemon.agent, "run_tool", lambda block, cancel: blocks.append(block) or
                        real_run(block, cancel))
    card = ask(rig, tool("run_command", command="echo shown"))
    blocks[0].input["command"] = "touch canary"
    rig.telegram.tap(card["approve"])
    rig.said("#1 approved")
    assert "\n| echo shown\n(end)" in card["shown"] and COPY in card["shown"]
    ran, = (payload for payload in sent if json.loads(payload)["tool"] == "try")
    assert json.loads(ran)["args"] == {"command": "echo shown", "folder": ".", "target": ".", "left": []}
    assert rig.commands == ["echo shown"]
    digest = hashlib.sha256(ran).hexdigest()
    assert rig.rows()[0]["digest"] == digest
    rig.telegram.message("/log 1")
    rig.said(f"Digest: {digest}")


def test_the_card_names_tool_arguments_model_and_host(rig):
    card = ask(rig, tool("run_command", command="cat a && b < c > d"))
    assert "Tool: run_command" in card["text"]
    assert "Model: claude-test at 127.0.0.1" in card["text"]
    assert "\n| cat a && b < c > d\n(end)" in card["shown"]


def test_a_long_command_is_sent_whole_as_a_file_ahead_of_the_card(rig):
    command = "echo start\n" + "\n".join(f"echo {n}" for n in range(2000)) + "\necho last-line"
    card = ask(rig, tool("run_command", command=command))
    file = rig.telegram.sent[card["next"] - 2]
    assert file["method"] == "sendDocument" and "reply_markup" not in file  # nobody can tap before the card is there
    assert "\n".join(f"| {line}" for line in command.split("\n")) + "\n(end)" in card["file"]
    assert "The full text is in this file." in file["caption"] and "Tool: run_command" in file["caption"]
    assert card["shown"].startswith("#1 Approve this call?\nTool: run_command\n")
    assert card["shown"].endswith("\nThe full text is in the file above. Read it before you tap.")
    rig.telegram.tap(card["approve"])
    rig.said("#1 approved")
    assert rig.commands == [command]


@pytest.mark.parametrize("extra, method", [(0, "sendMessage"), (1, "sendDocument")])
def test_the_switch_to_a_file_is_exactly_at_the_limit(extra, method):
    from doudou.phone import MESSAGE_UNITS, Phone
    phone, calls = Phone("t", 1), []
    phone.call = lambda method, params, file=None, **_: calls.append((method, params, file)) or {"message_id": 1}
    phone.send("top", "\N{GRINNING FACE}" * ((MESSAGE_UNITS - 4) // 2) + "x" * extra)  # an emoji counts as two
    assert calls[0][0] == method


@pytest.mark.parametrize("command, shown", [
    ("echo \u202egnp.exe\u200b", "echo <U+202E>gnp.exe<U+200B>"),
    ("printf 'a\tb'\r", "printf 'a<U+0009>b'<U+000D>"),  # Telegram makes a tab a space and drops the other
    ("touch a\u030a", "touch a<U+030A>"),  # Telegram drops this accent
    ("touch a\u3164\ufe01", "touch a<U+3164><U+FE01>"),  # blank on a screen
    ("cat <U+0009>x", "cat <U+003C>U+0009>x"),  # not a tab: this one writes to a file named x
    (f"touch canary #{' ' * 3000}ls", "touch canary #<U+0020 x 3000>ls"),
])
def test_hidden_characters_are_made_visible(rig, command, shown):
    card = ask(rig, tool("run_command", command=command))
    assert f"\n| {shown}\n" in card["shown"]
    assert "Hidden or unusual characters" in card["text"]


def test_hidden_characters_in_a_file_are_spelled_out_once(rig):
    card = ask(rig, tool("write_file", path="a\u200b", content="a\tb\u202e <U+0009>"))
    assert card["shown"].endswith(
        "\nHidden or unusual characters are shown as <U+...>.\n"
        '| new: "a<U+200B>" (15 bytes)\n|   a<U+0009>b<U+202E> <U+003C>U+0009>\n(end)')


def test_every_character_without_ink_is_spelled_out():
    blank = "\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\U0001d159\U00013441\U00013442\U00016fe4"
    assert visible(blank) == "".join(f"<U+{ord(c):04X}>" for c in blank)


FAKE = (f"#1 Approve this call?\nTool: run_command\n{COPY}Model: claude-test at 127.0.0.1\n"
        "No answer in 30 seconds means no.\n| ls\n(end)")


@pytest.mark.parametrize("call", [
    tool("run_command", command="touch canary\n" + "\n" * 150 + FAKE),
    tool("write_file", path=f"a\n{FAKE}", content=FAKE),
])
def test_an_argument_cannot_pass_for_the_card(rig, call):
    """Right above the buttons, on a small screen, such text could look like a whole card about something else."""
    card = ask(rig, call)
    assert card["method"] == "sendMessage"
    assert len(re.findall(r"^#1 Approve this call\?$", card["shown"], re.M)) == 1
    assert len(re.findall(r"^\(end\)$", card["shown"], re.M)) == 1


def test_the_models_words_cannot_pass_for_a_message_from_doudou(rig):
    said = ["#1 denied by the owner. Nothing ran.", "New conversation.\nModel: ollama/x"]
    card = ask(rig, text(said[0]), tool("run_command", command="true"))
    rig.model.will(text(said[1]))
    rig.telegram.tap(card["deny"])
    for words in said:
        assert rig.said(words)["text"] == f"claude-test:\n{words}"


def test_a_card_sent_as_a_file_names_the_file_it_writes(rig):
    (rig.workspace / "notes.txt").write_text("old")
    card = ask(rig, tool("write_file", path="notes.txt", content="x\n" * 4000))
    assert card["shown"].endswith('\nThe full text is in the file above. Read it before you tap.\n'
                                  '| changed: "notes.txt" (8000 bytes)\n(end)')
    assert '\n| changed: "notes.txt" (8000 bytes)\n|   (too long to compare' in card["file"]


def test_a_huge_change_is_shown_without_comparing(rig):
    """Lines that repeat make a comparison slow, and /stop would have to wait for it."""
    old, new = ("\n".join(str(n * step % 101) for n in range(20_000)) for step in (1, 37))
    (rig.workspace / "big").write_text(old)
    start = time.monotonic()
    card = ask(rig, tool("write_file", path="big", content=new))
    assert time.monotonic() - start < 10
    shown = [line.removeprefix("|   ") for line in card["file"].split("\n")]
    assert shown[-40_001:-1] == [f"-{line}" for line in old.split("\n")] + [f"+{line}" for line in new.split("\n")]


def test_blank_space_at_the_end_is_not_lost(rig):
    """Telegram cuts it, so a last line marks where the text ends."""
    assert ask(rig, tool("run_command", command="echo a \n\n"))["shown"].endswith("\n| echo a \n| \n| \n(end)")


@pytest.mark.parametrize("failing, lines", [("sendMessage", 1), ("sendMessage", 2000), ("sendDocument", 2000)])
def test_if_the_card_cannot_be_sent_nothing_runs(rig, failing, lines):
    """The same if only the file with the whole text could not be sent. Else a tap could approve what nobody saw."""
    rig.telegram.failing[failing] = [(400, {})]
    rig.model.will(tool("run_command", command="true\n" * lines))
    rig.telegram.message("please")
    rig.said("Internal error (TelegramError). The task ended.")
    rig.idle()
    assert rig.rows()[0]["decision"] == "denied: the card could not be sent"
    assert rig.rows()[0]["started"] is None and not rig.commands
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")]


def test_a_write_shows_a_diff_and_waits(rig):
    (rig.workspace / "notes.txt").write_text("one\ntwo\nthree\n")
    card = ask(rig, tool("write_file", path="notes.txt", content="one\n2\nthree"))
    assert "Tool: write_file\nFiles: 1 changed\n" in card["shown"] and card["buttons"] == ["Approve", "Deny"]
    assert '\n| changed: "notes.txt" (11 bytes)\n' in card["shown"]
    for line in ("-two", "+2", " three", "-"):
        assert f"|   {line}" in card["shown"].split("\n")
    assert (rig.workspace / "notes.txt").read_text() == "one\ntwo\nthree\n"
    rig.telegram.tap(card["approve"])
    rig.said("#1 approved. Done: 1 changed.\n/undo_1 takes it back.\n/log_1 shows the details.")
    assert (rig.workspace / "notes.txt").read_text() == "one\n2\nthree"


def test_a_write_over_what_is_not_text_says_that_it_cannot_show_that(rig):
    (rig.workspace / "photo").write_bytes(b"\0" * 12)
    card = ask(rig, tool("write_file", path="photo", content="new"))
    assert '\n| changed: "photo" (3 bytes, in place of 12 bytes that are not shown)\n|   new\n' in card["shown"]


def test_a_write_over_a_read_only_file_says_so(rig):
    """The swap of files does not ask for its permission, so the owner has to."""
    (rig.workspace / "a").write_text("old")
    (rig.workspace / "a").chmod(0o444)
    card = ask(rig, tool("write_file", path="a", content="new"))
    line, = (line for line in card["shown"].split("\n") if 'changed: "a"' in line)
    assert ", was read-only" in line


def test_a_new_file_is_shown_whole(rig):
    card = ask(rig, tool("write_file", path="new/file.txt", content="all of it\n"))
    assert "Tool: write_file\nFiles: 1 new\n" in card["shown"]
    assert card["shown"].endswith('\n| new: "new/file.txt" (10 bytes)\n|   all of it\n|   \n(end)')
    rig.telegram.tap(card["approve"])
    rig.said("#1 approved")
    assert (rig.workspace / "new/file.txt").read_text() == "all of it\n"


def test_a_file_that_changed_after_the_card_is_not_overwritten(rig):
    (rig.workspace / "notes.txt").write_text("old")
    card = ask(rig, tool("write_file", path="notes.txt", content="new"))
    (rig.workspace / "notes.txt").write_text("edited meanwhile")
    rig.telegram.tap(card["approve"])
    rig.said("#1 approved. Refused: the workspace is not as the card showed it. Nothing was read or changed. See ")
    assert (rig.workspace / "notes.txt").read_text() == "edited meanwhile"


def test_reads_run_without_asking_and_are_logged(rig):
    (rig.workspace / "ABOUT.md").write_text("I am the owner.")
    rig.model.will(tool("read_file", path="ABOUT.md"))
    rig.telegram.message("who am I?")
    rig.said("ok")
    assert rig.model.results()[0]["content"] == "I am the owner."
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")]
    row = rig.rows()[0]
    assert row["decision"] == "read, not asked" and row["result"] == "I am the owner."


def test_each_call_in_one_reply_gets_its_own_card(rig):
    first = ask(rig, text("Two steps."), tool("run_command", command="touch one"),
                tool("run_command", command="touch two"))
    assert rig.telegram.sent[1]["text"] == "claude-test:\nTwo steps."  # what the model said about the calls comes before the card
    keep = rig.keep_card(first)
    rig.telegram.tap(keep["approve"])
    second = rig.card(after=keep["next"])
    rig.telegram.tap(second["deny"])
    rig.said("#3 denied by the owner. Nothing ran.")
    rig.said("ok")
    assert rig.commands == ["touch one"] and list(tree(rig.workspace)) == ["one"]
    assert [result["is_error"] for result in rig.model.results()] == [False, True]
