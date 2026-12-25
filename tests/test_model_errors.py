"""Bad news from the model never ends the daemon and never gets around the gate."""
import html
import json
import re
import socket
import threading

import pytest
from conftest import tree
from fakes import stream, text, tool

from doudou import agent, models
from doudou.tools import NO_RUNNER, call_runner

CANARY = tool("run_command", command="touch canary")
MAY_HAVE_ARRIVED = r"No answer came from 127\.0\.0\.1 \(\w+\)\. What was sent may have arrived there\."


def nothing_ran_and_the_next_message_works(rig):
    assert not rig.commands
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")]
    assert all(row["started"] is None for row in rig.rows())
    rig.idle()
    rig.model.will(text("still here"))
    rig.telegram.message("hello again")
    rig.said("still here")
    blocks = [block for m in rig.model.requests[-1]["messages"] if m["role"] == "assistant" for block in m["content"]]
    assert not [block for block in blocks if block["type"] == "tool_use"]  # unanswered, so the API would refuse them


@pytest.mark.parametrize("code, kind", [
    (400, "invalid_request_error"), (401, "authentication_error"), (404, "not_found_error"), (429, "rate_limit_error"),
    (500, "api_error"), (529, "overloaded_error"),
])
def test_api_errors_are_reported(rig, code, kind):
    rig.model.will_fail(code, kind)
    rig.telegram.message("hello")
    said = rig.said("127.0.0.1 returned an error")["text"]
    assert str(code) in said and kind in said
    nothing_ran_and_the_next_message_works(rig)


def cut_connection(handler):
    """Promise a whole reply with a tool call, send half of it, and hang up."""
    body = stream((CANARY,), "tool_use")
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body[:len(body) * 3 // 4])
    handler.close_connection = True


def test_a_connection_that_drops_mid_reply(rig):
    rig.model.replies.append(cut_connection)
    rig.telegram.message("hello")
    assert re.fullmatch(rf"{MAY_HAVE_ARRIVED}\nNo tool call from this reply ran\.",
                        html.unescape(rig.said("No answer came from")["text"]))
    nothing_ran_and_the_next_message_works(rig)


@pytest.mark.parametrize("then", ["give up", "cannot connect"])
def test_a_server_that_read_the_message_and_hung_up_may_have_it(make_rig, monkeypatch, then):
    """Also if that was the first attempt, and the last one found nobody."""
    monkeypatch.setattr(models, "RETRIES", 0 if then == "give up" else 1)
    rig = make_rig()
    rig.start_daemon()

    def hang_up(handler):
        if then == "cannot connect":
            rig.model.http.socket.close()
        handler.connection.shutdown(socket.SHUT_RDWR)
        handler.close_connection = True
    rig.model.replies.append(hang_up)
    rig.telegram.message("My pin is 4711.")
    said = rig.said("No tool call from this reply ran.")["text"]
    assert re.match(MAY_HAVE_ARRIVED, said) and ("(ConnectError)" in said) == (then == "cannot connect")
    assert "My pin is 4711." in json.dumps(rig.model.requests)


def test_it_asks_if_ollama_is_running(make_rig):
    rig = make_rig(models=("ollama/qwen:4b",))
    rig.start_daemon()
    rig.ollama.close()
    rig.telegram.message("hello")
    said = html.unescape(rig.said("127.0.0.1 could not be reached")["text"])
    assert said.endswith("\nIs Ollama running on Doudou's computer?\nNo tool call from this reply ran.")


def test_an_error_in_the_middle_of_a_reply(rig):
    error = {"type": "error", "error": {"type": "overloaded_error", "message": "test"}}
    body = stream((CANARY,), "tool_use").replace(b"event: message_delta", f"event: error\ndata: {json.dumps(error)}\n\nevent: x".encode())
    rig.model.replies.append(lambda handler: handler.reply(200, body, "text/event-stream"))
    rig.telegram.message("hello")
    rig.said("returned an error")
    nothing_ran_and_the_next_message_works(rig)


def test_an_answer_that_is_not_from_the_messages_api(rig):
    rig.model.replies.append(lambda handler: handler.reply(200, b"<html>Sign in to this network</html>", "text/html"))
    rig.telegram.message("hello")
    rig.said("Internal error")
    nothing_ran_and_the_next_message_works(rig)


@pytest.mark.parametrize("stop, said", [
    ("max_tokens", "ended early: max_tokens"),
    ("refusal", "The model declined this request"),
    ("schema_enforcement_failed", "ended early: schema_enforcement_failed"),
    ("something_new", "ended early: something_new"),
    ("end_turn", "Let me"),
    (None, "The reply broke off, so it is not in your records. No tool call from it ran."),
])
def test_a_call_in_a_reply_that_ended_early_is_logged_and_not_run(rig, stop, said):
    rig.model.replies.append(((text("Let me"), CANARY), stop))
    rig.telegram.message("hello")
    rig.said(said)
    rig.idle()
    assert [row["decision"] for row in rig.rows()] == ["rejected"]
    assert [row["stop_reason"] for row in rig.rows("replies")] == ([stop] if stop else [])  # None: it broke off
    assert stop is None or "your records" not in str(rig.telegram.sent)
    nothing_ran_and_the_next_message_works(rig)


@pytest.mark.parametrize("call", [
    tool("run_command"),
    tool("run_command", command=["touch", "canary"]),
    tool("run_command", command="touch canary", note="extra"),
    {"type": "tool_use", "name": "run_command", "input": {"command": "touch canary"}},  # in which folder?
    tool("write_file", path="canary"),
    tool("write_file", path="canary", content="x", more="x"),
    tool("shell", command="touch canary"),
    tool("read_file", path="a\0b"),
])
def test_malformed_calls_go_back_to_the_model_as_errors(rig, call):
    rig.model.will(call)
    rig.telegram.message("hello")
    rig.said("ok")
    assert rig.model.results()[0]["is_error"]
    assert len(rig.rows()) == 1
    assert not rig.commands and not tree(rig.workspace)
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")]


@pytest.mark.parametrize("command, why", [
    ("touch canary\0", "The command holds a NUL character, and the shell takes none."),
    ("touch canary #" + "\u00e9" * 65_529, "The command is too long. It can have 131071 bytes at most. Use write_file "
                                           "for a large text."),
])
def test_a_command_that_no_shell_can_start_is_refused_before_there_is_a_card(rig, command, why):
    rig.model.will(tool("run_command", command=command))
    rig.telegram.message("hello")
    rig.telegram.wait(lambda item: item.get("reply_markup") or "claude-test:\nok" in item.get("text", ""))
    assert rig.model.results()[0]["content"] == why and rig.model.results()[0]["is_error"]
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")]
    assert rig.rows()[0]["decision"] == "rejected" and not rig.commands


def test_the_longest_command_gets_a_card(rig):
    rig.model.will(tool("run_command", command="true #" + "x" * 131_065))
    rig.telegram.message("hello")
    assert rig.card()


@pytest.mark.parametrize("raw", ['{"command": touch canary', '{"command": "touch canary\\ud800"}', '"touch canary"'])
def test_a_call_that_is_not_json(rig, raw):
    rig.model.replies.append((({**CANARY, "raw": raw},), "tool_use"))
    rig.telegram.message("hello")
    rig.said("The model sent a reply that is not valid JSON. It is not in your records.")
    assert not rig.rows("replies")
    nothing_ran_and_the_next_message_works(rig)


def test_half_a_character_in_a_reply_does_not_break_the_conversation(rig):
    rig.model.will(text("hello \ud83d"))
    rig.telegram.message("hello")
    rig.said("not valid JSON")
    nothing_ran_and_the_next_message_works(rig)


def test_what_the_model_sent_is_not_printed(rig, capfd, monkeypatch):
    """/delete cannot erase what is on a terminal or in `docker logs`."""
    def fail(block, cancel):
        raise ValueError(block.input["command"])
    monkeypatch.setattr(rig.daemon.agent, "run_tool", fail)
    rig.model.will({**CANARY, "raw": '"touch canary"'})
    rig.telegram.message("hello")
    rig.said("not valid JSON")
    rig.idle()
    rig.model.will(CANARY)
    rig.telegram.message("hello")
    rig.said("Internal error (ValueError)")
    rig.idle()
    printed = "".join(capfd.readouterr())
    assert "ValueError" in printed and "touch canary" not in printed


def test_an_endless_loop_of_reads_is_paused(rig, monkeypatch):
    monkeypatch.setattr(agent, "MAX_MODEL_CALLS", 3)
    for _ in range(5):
        rig.model.will(tool("read_file", path="a"))
    rig.telegram.message("hello")
    rig.said("Paused after 3 model calls")
    assert len(rig.model.requests) == 3


def test_the_runner_being_down_is_reported_and_asks_for_no_tap(rig):
    rig.runner.kill()
    rig.runner.wait()
    rig.model.will(CANARY)
    rig.telegram.message("hello")
    rig.said("Doudou cannot reach its runner, so no file can be read or changed and no command can run.")
    rig.said("claude-test:\nok")
    assert rig.model.results()[0]["content"] == NO_RUNNER["text"] and rig.model.results()[0]["is_error"]
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")]


def test_a_runner_that_ends_while_the_card_waits_is_reported(rig):
    rig.model.will(CANARY)
    rig.telegram.message("hello")
    card = rig.card()
    rig.runner.kill()
    rig.runner.wait()
    rig.telegram.tap(card["approve"])
    rig.said("#1 approved. The runner is not reachable. Nothing ran. No file was changed.")
    rig.said("Doudou cannot reach its runner, so no file can be read or changed and no command can run.")
    assert not rig.commands


def test_doudou_itself_says_once_for_each_message_that_the_runner_is_down(rig):
    """The model gets it as a result, but what it makes of that is up to the model."""
    (rig.workspace / "a").write_text(NO_RUNNER["text"])  # a file cannot bring this about
    heard = lambda: sum("cannot reach its runner" in item.get("text", "") for item in rig.telegram.sent)
    rig.model.will(tool("read_file", path="a"))
    rig.telegram.message("hello")
    rig.said("ok")
    rig.idle()
    assert rig.model.results()[0]["content"] == NO_RUNNER["text"] and not heard()
    rig.runner.kill()
    rig.runner.wait()
    for times in (1, 2):
        rig.model.will(tool("read_file", path="a"), tool("write_file", path="a", content="new"))
        rig.model.will(text(f"done {times}"))
        rig.telegram.message("hello")
        rig.said(f"done {times}")
        rig.idle()
        assert [result["is_error"] for result in rig.model.results()] == [True, True] and heard() == times
    assert html.unescape(rig.said("cannot reach its runner")["text"]) == (
        "Doudou cannot reach its runner, so no file can be read or changed and no command can run. Is it running on "
        "the computer? The daemon's output there names the error. When that is fixed, send your message again.")


def test_the_daemons_output_says_why_the_runner_is_out_of_reach(tmp_path, capsys):
    """It can run and still be out of reach: the path of a socket has a limit of about 100 characters."""
    path = tmp_path / ("long" * 30) / "runner.sock"
    assert call_runner(path, b"{}", threading.Event()) is NO_RUNNER
    assert f"cannot reach the runner at {path}: AF_UNIX path too long" in capsys.readouterr().err
