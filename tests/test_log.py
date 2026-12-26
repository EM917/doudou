"""Every tool call has a row before it runs, then a decision, a result and a time. /log reads it."""
import hashlib
import os
import signal
import time

from conftest import tree, wait_until
from fakes import text, tool

from doudou import agent
from doudou.store import Store


def test_the_row_comes_before_the_decision_and_the_run(rig):
    rig.model.will(tool("run_command", command="until [ -e go ]; do sleep 0.1; done; rm go; echo done"))
    rig.telegram.message("go")
    card = rig.card()
    row = rig.rows()[0]
    assert row["tool"] == "run_command" and "rm go; echo done" in row["args"]
    assert (row["decision"], row["started"], row["finished"], row["result"]) == (None, None, None, None)
    assert not rig.commands
    rig.telegram.tap(card["approve"])
    wait_until(lambda: rig.commands)
    row = rig.rows()[0]
    assert row["decision"] == "approved" and row["started"] and row["finished"] is None
    rig.telegram.message("/log 1")
    rig.said("#1 approved, started, no result recorded")
    released = time.time()
    (rig.copy / "go").touch()
    rig.said("claude-test:\nok")
    row = rig.rows()[0]
    assert row["asked"] <= row["decided"] <= row["started"] <= released <= row["finished"]
    assert row["result"] == "Exit code 0. It changed no file.\nIt printed:\n| done\n| " and row["ok"] == 1


def has_ended(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True


def test_a_daemon_killed_mid_run_leaves_the_row_and_the_command_is_stopped(make_rig):
    rig = make_rig()
    daemon = rig.spawn_daemon()
    rig.model.will(tool("run_command", command="echo $$ > draft; mv draft pid; sleep 100; touch finished"))
    rig.telegram.message("go")
    card = rig.card()
    rig.telegram.tap(card["approve"])
    wait_until((rig.copy / "pid").exists)
    pid = int((rig.copy / "pid").read_text())
    daemon.send_signal(signal.SIGKILL)
    daemon.wait()
    row = rig.rows()[0]
    assert row["decision"] == "approved" and row["started"] and row["finished"] is None
    wait_until(lambda: has_ended(pid))
    rig.start_daemon()
    rig.said("#1 had begun when Doudou stopped. It may have run, on a copy. Nothing of it was kept.")
    rig.telegram.message("/log 1")
    rig.said("#1 approved, failed, ")
    rig.model.will(tool("run_command", command="ls"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card(after=card["next"])["approve"])
    rig.said("claude-test:\nok")
    assert rig.rows()[1]["result"] == "Exit code 0. It changed no file.\nIt printed nothing."
    assert not tree(rig.workspace)


def test_one_row_for_every_call(rig):
    (rig.workspace / "a").write_text("A")
    rig.model.will(text("Working."), tool("read_file", path="a"), tool("read_file", path="missing"),
                   tool("no_such_tool", a="b"), tool("run_command", command="false"),
                   tool("write_file", path="../out", content="x"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("claude-test:\nok")
    rows = rig.rows()
    assert [row["tool"] for row in rows] == ["read_file", "read_file", "no_such_tool", "run_command", "write_file"]
    assert [row["decision"] for row in rows] == ["read, not asked", "rejected", "rejected", "approved", "rejected"]
    assert [row["result"] for row in rows] == [result["content"] for result in rig.model.results()]
    assert all(row["result"] for row in rows)


def test_log_command_lists_calls_and_shows_one_in_full(rig):
    long_line = "x" * 5000
    rig.model.will(tool("run_command", command=f"echo {long_line}"), tool("run_command", command="touch 你好"))
    rig.telegram.message("go")
    first = rig.card()
    rig.telegram.tap(first["approve"])
    rig.telegram.tap(rig.card(after=first["next"])["deny"])
    rig.said("claude-test:\nok")
    rig.telegram.message("/log")
    listing = rig.said("Last tool calls.")["text"]
    assert "#1" in listing and "run_command: approved, ok, " in listing
    assert "run_command: denied by the owner, not run" in listing and "touch 你好" in listing
    rig.telegram.message("/log 1")
    full = rig.telegram.wait(lambda item: item["document"] and "result:" in item["document"])
    assert full["document"].count(long_line) == 2  # in the arguments and in the output
    rig.telegram.message("/log 99")
    rig.said("There is no call 99.")


def test_the_log_shows_what_was_kept_and_does_not_count_the_wait_for_it(rig):
    """The card for a kept change has a row of its own. The command had ended before that."""
    rig.model.will(tool("run_command", command="echo CANARY > a"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.keep_card(rig.card())["approve"])
    rig.said("claude-test:\nok")
    command, keep = rig.rows()
    assert command["finished"] <= keep["asked"] <= keep["decided"] <= keep["started"] <= keep["finished"]
    assert (keep["tool"], keep["args"], keep["result"]) == ("keep", '{"of": 1}', "Done: 1 new.")
    digest = hashlib.sha256(rig.rows("changes")[0]["payload"].encode()).hexdigest()  # no card has it, so it is here
    rig.telegram.message("/log_2")
    shown = rig.said("Tool: keep\n")["text"].replace("&quot;", '"')
    assert f"\nDigest: {digest}\n" in shown and 'changes:\nnew: "a" (7 bytes)\n  CANARY</pre>' in shown


def test_the_log_does_not_say_more_than_is_known_of_a_call_that_a_crash_cut_off(make_rig):
    """No word about a failure, and no hours that only count until the restart."""
    rig = make_rig()
    store = Store(rig.home / "data")
    call = store.record("claude-test", "127.0.0.1", "web_search", {"question": "Will it rain?"})
    store.decide(call, "searched, not asked")
    store.start(call)
    rig.start_daemon()
    rig.said("#1 had begun when Doudou stopped. It is not known how it ended.")
    rig.telegram.message("/log 1")
    rig.said("#1 searched, not asked, end not known\n")
    rig.telegram.message("/log")
    rig.said(" web_search: searched, not asked, end not known\n")


def test_a_change_with_an_unknown_end_stays_open_until_a_start_has_looked(rig, monkeypatch):
    real = agent.call_runner

    def goes_away(path, payload, cancel):
        real(path, payload, cancel)
        return {"ok": None, "text": "The runner went away. Part of the call may have happened."}
    rig.model.will(tool("write_file", path="a", content="x"))
    rig.telegram.message("go")
    card = rig.card()
    monkeypatch.setattr(agent, "call_runner", goes_away)
    rig.telegram.tap(card["approve"])
    rig.said("#1 approved. The runner went away. Part of the call may have happened.")
    rig.idle()
    assert rig.rows()[0]["started"] and rig.rows()[0]["finished"] is None
    monkeypatch.setattr(agent, "call_runner", real)
    rig.said("#1 had begun when Doudou stopped. All of it is in place.", rig.restart())
    assert rig.rows()[0]["ok"] == 1


def test_a_change_that_could_not_be_taken_back_is_tried_again_at_the_next_start(make_rig):
    """A crash cut it off, and at the first start after that its folder was not writable."""
    rig = make_rig(limits="real = move\ndef move(*args):\n    real(*args)\n    os._exit(9)\n")
    (rig.workspace / "p").mkdir()
    (rig.workspace / "p" / "a").write_text("old")
    rig.start_daemon()
    rig.model.will(tool("write_file", path="p/a", content="new"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    assert rig.runner.wait(timeout=15) == 9 and not (rig.workspace / "p" / "a").exists()
    rig.said("#1 approved. The runner went away.")
    rig.idle()
    (rig.workspace / "p").chmod(0o500)
    rig.start_runner()
    rig.said("#1 had begun when Doudou stopped. Not finished", rig.restart())
    rig.idle()
    (rig.workspace / "p").chmod(0o755)
    rig.said("#1 had begun when Doudou stopped. Nothing of it is in place.", rig.restart())
    assert (rig.workspace / "p" / "a").read_text() == "old"


def test_a_tool_name_cannot_add_a_line_to_the_log(rig):
    rig.model.will(tool("x: read, not asked\n  {}\n#7 2026-12-23 10:00:00 UTC run_command: denied, not run"))
    rig.telegram.message("go")
    rig.said("ok")
    rig.telegram.message("/log")
    assert "\n#7" not in rig.said("Last tool calls.")["text"]
    rig.telegram.message("/log 1")
    assert "\n#7" not in rig.said("Asked: ")["text"].split("arguments:")[0]


def test_if_the_log_cannot_be_written_nothing_runs(rig, monkeypatch):
    def full_disk(*args):
        raise OSError("disk full")
    monkeypatch.setattr(rig.daemon.store, "record", full_disk)
    rig.model.will(tool("read_file", path="a"), tool("run_command", command="touch canary"))
    rig.telegram.message("go")
    rig.said("Internal error (OSError)")
    assert not rig.commands
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")]
