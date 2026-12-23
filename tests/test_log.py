"""Every tool call has a row before it runs, then a decision, a result and a time. /log reads it."""
import signal

from conftest import wait_until
from fakes import text, tool


def test_the_row_comes_before_the_decision_and_the_run(rig):
    rig.model.will(tool("run_command", command="sleep 1; echo done"))
    rig.telegram.message("go")
    card = rig.card()
    row = rig.rows()[0]
    assert row["tool"] == "run_command" and "sleep 1; echo done" in row["args"]
    assert (row["decision"], row["started"], row["finished"], row["result"]) == (None, None, None, None)
    rig.telegram.tap(card["approve"])
    wait_until(lambda: rig.rows()[0]["started"])
    row = rig.rows()[0]
    assert row["decision"] == "approved" and row["finished"] is None
    rig.said("#1 approved")
    row = rig.rows()[0]
    assert row["asked"] <= row["decided"] <= row["started"] <= row["finished"] - 1
    assert row["result"] == "exit code 0\ndone\n" and row["ok"] == 1


def test_a_daemon_killed_mid_run_leaves_the_row_and_the_command_is_stopped(make_rig):
    rig = make_rig()
    daemon = rig.spawn_daemon()
    rig.model.will(tool("run_command", command="touch started; sleep 3; touch finished"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    wait_until((rig.workspace / "started").exists)
    daemon.send_signal(signal.SIGKILL)
    daemon.wait()
    row = rig.rows()[0]
    assert row["decision"] == "approved" and row["started"] and row["finished"] is None
    rig.start_daemon()
    rig.telegram.message("/log 1")
    rig.said("#1 approved, started, no result recorded")
    rig.model.will(tool("run_command", command="sleep 3; ls"))  # long enough for the old command to end, had it lived
    rig.telegram.message("go")
    rig.telegram.tap(rig.card(after=len(rig.telegram.sent) - 1)["approve"])
    rig.said("#2 approved")
    assert "finished" not in rig.rows()[1]["result"]


def test_one_row_for_every_call(rig):
    rig.model.will(text("Working."), tool("read_file", path="missing"), tool("no_such_tool", a="b"),
                   tool("run_command", command="false"), tool("write_file", path="../out", content="x"))
    rig.telegram.message("go")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("ok")
    rows = rig.rows()
    assert [row["tool"] for row in rows] == ["read_file", "no_such_tool", "run_command", "write_file"]
    assert [row["decision"] for row in rows] == ["read, not asked", "rejected", "approved", "rejected"]
    assert all(row["result"] for row in rows)
    assert len(rig.model.results()) == 4


def test_log_command_lists_calls_and_shows_one_in_full(rig):
    long_line = "x" * 5000
    rig.model.will(tool("run_command", command=f"echo {long_line}"), tool("run_command", command="touch 你好"))
    rig.telegram.message("go")
    first = rig.card()
    rig.telegram.tap(first["approve"])
    rig.telegram.tap(rig.card(after=first["next"])["deny"])
    rig.said("ok")
    rig.telegram.message("/log")
    listing = rig.said("Last tool calls.")["text"]
    assert "#1" in listing and "run_command: approved, ok, " in listing
    assert "run_command: denied by the owner, not run" in listing and "touch 你好" in listing
    rig.telegram.message("/log 1")
    full = rig.telegram.wait(lambda item: item["document"] and "result:" in item["document"])
    assert full["document"].count(long_line) == 2  # in the arguments and in the output
    rig.telegram.message("/log 99")
    rig.said("There is no call 99.")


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
    assert not (rig.workspace / "canary").exists()
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")]
