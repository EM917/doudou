"""/sent matches what the model servers got."""
import html
import json

from fakes import text, thinking, tool

from doudou import models


def talk(rig):
    """A conversation with a tool call in it. Three requests."""
    (rig.workspace / "notes.txt").write_text("CANARY-file 你好 \u202e")
    rig.model.will(thinking("signed"), text("Looking."), tool("read_file", path="notes.txt"))
    rig.telegram.message("CANARY-question")
    rig.said("ok")
    rig.idle()
    rig.telegram.message("more")
    rig.model.wait_for_requests(3)
    rig.idle()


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
    assert "to claude-test at 127.0.0.1: 1 new of 1 messages\n  CANARY-question" in listing
    assert "2 new of 3 messages\n  CANARY-file 你好 &lt;U+202E&gt;" in listing and "2 new of 5 messages" in listing
    rig.telegram.message("/sent 3")
    shown = html.unescape(rig.said("To claude-test at 127.0.0.1")["text"]).replace("</pre>", "")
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


def test_what_cannot_be_recorded_is_not_sent(rig, monkeypatch):
    def full_disk(*args):
        raise OSError("disk full")
    monkeypatch.setattr(rig.daemon.store, "sent", full_disk)
    rig.telegram.message("hello")
    rig.said("could not be reached (OSError)")
    assert not rig.model.requests


def test_a_request_after_a_restart_is_recorded_whole(rig):
    talk(rig)
    rig.restart()
    rig.telegram.message("CANARY-question")
    rig.model.wait_for_requests(4)
    assert rig.daemon.store.request(4) == rig.model.requests[3]
