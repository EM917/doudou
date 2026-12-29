"""The owner picks the model and what each tool may do. The phone can make tools stricter, never looser."""
import functools
import json
import os
import stat
import subprocess
import sys
import threading

import pytest
from conftest import REPO, wait_until
from fakes import FakeModel, text, timeless, tool

from doudou import choices, config
from doudou.config import LEVELS
from doudou.models import Model
from doudou.store import Store

BOTH = {"models": ("claude-test", "ollama/qwen:4b")}
LOCAL = {"models": ("ollama/qwen:4b",), "settings": "local_only = true"}


def everything(server):
    return json.dumps(server.requests)


def test_model_lists_and_switches(make_rig):
    rig = make_rig(**BOTH)
    rig.start_daemon()
    rig.telegram.message("/model")
    listing = rig.said("/model and a number")["text"]
    assert "1 claude-test at 127.0.0.1\n2 ollama/qwen:4b at 127.0.0.1" in listing
    rig.telegram.message("/model 2")
    rig.said("New conversation. This model gets nothing that was said before, but it can read the same workspace.\n"
             "Model: ollama/qwen:4b")
    rig.telegram.message("hello")
    rig.said("ok")
    assert (len(rig.model.requests), len(rig.ollama.requests)) == (0, 1)
    assert rig.ollama.requests[0]["model"] == "qwen:4b"
    assert "test-key" not in rig.ollama.headers[0]  # the Claude API key goes to the Claude API alone


def test_a_switch_takes_nothing_from_the_old_conversation_along(make_rig):
    """What was said to the local model, and what it read, must not reach the cloud, now or later."""
    rig = make_rig(models=("ollama/qwen:4b", "claude-test"))
    (rig.workspace / "diary.txt").write_text("CANARY-file")
    rig.start_daemon()
    rig.ollama.will(tool("read_file", path="diary.txt"))
    rig.ollama.will(text("CANARY-reply"))
    rig.telegram.message("CANARY-question")
    rig.said("CANARY-reply")
    rig.idle()
    rig.telegram.message("/model 2")
    rig.said("Model: claude-test")
    rig.telegram.message("hello")
    rig.model.wait_for_requests(1)
    rig.idle()
    assert timeless(rig.model.requests[0]["messages"]) == [{"role": "user", "content": "hello"}]
    rig.telegram.message("/model 1")
    rig.telegram.message("/model 2")
    rig.telegram.message("again")
    rig.model.wait_for_requests(2)
    assert everything(rig.ollama).count("CANARY-file") and "CANARY" not in everything(rig.model)


@pytest.mark.parametrize("choice", ["0", "3", "-1", "claude-other", "ollama/qwen:4b", "1 2", "x"])
def test_the_phone_cannot_pick_a_model_that_is_not_listed(make_rig, choice):
    rig = make_rig(**BOTH)
    rig.start_daemon()
    rig.telegram.message(f"/model {choice}")
    rig.said(f"There is no model {choice}.")
    assert rig.daemon.agent.model.name == "claude-test"


def test_no_switch_while_a_task_runs(make_rig):
    rig = make_rig(**BOTH)
    rig.start_daemon()
    rig.model.will(tool("run_command", command="true"))
    rig.telegram.message("go")
    card = rig.card()
    rig.telegram.message("/model 2")
    rig.said("A card is waiting for your tap, so this was not read.")
    rig.telegram.tap(card["approve"])
    rig.said("ok")
    assert (len(rig.model.requests), len(rig.ollama.requests)) == (2, 0)


def test_the_chosen_model_is_kept_over_a_restart(make_rig):
    rig = make_rig(**BOTH)
    rig.start_daemon()
    rig.telegram.message("/model 2")
    rig.said("New conversation.")
    rig.said("Model: ollama/qwen:4b", rig.restart())
    rig.telegram.message("private")
    rig.said("ok")
    assert (len(rig.model.requests), len(rig.ollama.requests)) == (0, 1)


def test_a_chosen_model_that_left_the_config_is_not_used(make_rig):
    rig = make_rig(models=("claude-test", "claude-other"))
    rig.start_daemon()
    rig.telegram.message("/model 2")
    rig.said("New conversation.")
    rig.config_file.write_text(rig.config_file.read_text().replace(', "claude-other"', ""))
    rig.said("Model: claude-test", rig.restart())


def test_a_cloud_model_does_not_take_the_place_of_a_chosen_local_one(make_rig):
    """It would get the next planned request, and with that the files, before the owner could say no."""
    rig = make_rig(**BOTH)
    rig.start_daemon()
    rig.telegram.message("/model 2")
    rig.said("New conversation.")
    settings = rig.config_file.read_text()
    for models in ('"claude-test"', '"claude-test", "ollama/qwen:9b"'):
        rig.config_file.write_text(settings.replace('"claude-test", "ollama/qwen:4b"', models))
        with pytest.raises(config.ConfigError, match="You used ollama/qwen:4b, and it is not in config.toml any more."):
            rig.restart()
    rig.config_file.write_text(settings.replace('"claude-test", "ollama/qwen:4b"', '"ollama/qwen:9b", "claude-test"'))
    (rig.home / "data" / "model.json").unlink()
    rig.said("Model: ollama/qwen:9b", rig.restart())


# local_only

def start_with(rig, **changes):
    text = rig.config_file.read_text()
    for old, new in changes.items():
        text = text.replace(old, new)
    rig.config_file.write_text(text)
    return subprocess.run([sys.executable, "-m", "doudou.daemon", str(rig.config_file)], cwd=REPO, env={},
                          capture_output=True, text=True, timeout=60)


@pytest.mark.parametrize("models", [("claude-test",), ("ollama/qwen:4b", "claude-test")])
def test_local_only_refuses_to_start_with_a_cloud_model(make_rig, models):
    done = start_with(make_rig(models=models, settings="local_only = true"))
    assert done.returncode == 1
    assert "local_only is on, but these models are not on this computer: claude-test." in done.stderr


def test_local_only_needs_no_api_key_and_sends_the_conversation_to_ollama_alone(make_rig):
    rig = make_rig(**LOCAL)
    (rig.home / "secrets.env").write_text("TELEGRAM_BOT_TOKEN=test-token\n")
    rig.start_daemon()
    rig.telegram.message("private")
    rig.said("ok")
    assert (len(rig.model.requests), len(rig.ollama.requests)) == (0, 1)


@pytest.mark.parametrize("local_only", ["true", "false"])
@pytest.mark.parametrize("setting", [
    'models = ["ollama/gemma4:cloud"]', 'models = ["ollama/gpt-oss:120b-cloud"]', 'models = ["ollama/x:Cloud"]',
    'ollama_url = "http://192.168.1.5:11434"', 'ollama_url = "https://ollama.com"',
    'ollama_url = "http://localhost:11434@ollama.com"', 'ollama_url = "http://localhost.example.com"',
    'ollama_url = "http://127.0.0.1:11434/../@example.com"', 'ollama_url = "http://localhost\\\\@example.com"',
    'ollama_url = "http://host.docker.internal:11434"',  # outside a container, that can be any computer
])
def test_ollama_has_to_run_the_model_on_this_computer(tmp_path, setting, local_only):
    lines = {"allowed_user_id": "7", "models": '["ollama/qwen:4b"]', "approval_timeout_seconds": "5",
             "local_only": local_only} | dict([setting.split(" = ", 1)])
    for name, content in (("config.toml", "".join(f"{key} = {value}\n" for key, value in lines.items())),
                          ("secrets.env", "TELEGRAM_BOT_TOKEN=t\n")):
        (tmp_path / name).write_text(content)
        (tmp_path / name).chmod(0o600)
    with pytest.raises(config.ConfigError, match=setting.split(" = ")[0]):
        config.load(tmp_path / "config.toml")


@pytest.mark.parametrize("details", [{"remote_host": "https://ollama.com:443"}, {"remote_model": "gemma4:31b"}])
def test_a_cloud_model_under_a_local_name_gets_nothing(make_rig, details):
    rig = make_rig(**LOCAL)
    rig.start_daemon()
    rig.ollama.details = details
    rig.telegram.message("private")
    rig.said("Ollama would pass ollama/qwen:4b on to another server. Nothing was sent to it.")
    rig.idle()
    assert not rig.ollama.requests and not rig.rows("sent")


def test_the_environment_cannot_send_a_conversation_with_a_cloud_model_elsewhere(make_rig, monkeypatch):
    rig, elsewhere = make_rig(), FakeModel()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", elsewhere.url)
    real = Model("claude-test", config.load(rig.config_file), None, None)
    assert str(real.client.base_url).rstrip("/") == "https://api.anthropic.com" and real.host == "api.anthropic.com"
    rig.start_daemon()  # the rig changes that address in the code, and nothing else can
    rig.telegram.message("private")
    rig.said("ok")
    elsewhere.close()
    assert len(rig.model.requests) == 1 and not elsewhere.requests


@pytest.mark.parametrize("name, key", [("claude-test", "test-key"), ("ollama/qwen:4b", "ollama")])
def test_the_environment_changes_no_request_and_prints_no_conversation(make_rig, capfd, name, key):
    """The SDK reads these, whatever the client is given: headers for each request, and a log with all of its text."""
    rig = make_rig(models=(name,))
    rig.spawn_daemon(ANTHROPIC_CUSTOM_HEADERS="Authorization: Bearer another-account\nX-Api-Key: another-account",
                     ANTHROPIC_LOG="debug")
    rig.telegram.message("CANARY")
    rig.said(f"{name}:\nok")
    headers, = rig.model.headers + rig.ollama.headers
    assert key in headers and "another-account" not in headers and "CANARY" not in capfd.readouterr().err


def test_a_local_conversation_does_not_go_through_a_proxy(make_rig, monkeypatch):
    rig, proxy = make_rig(**LOCAL), FakeModel()
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, proxy.url)
    monkeypatch.setenv("NO_PROXY", "")
    monkeypatch.setenv("no_proxy", "")
    c = config.load(rig.config_file)
    assert Model("ollama/qwen:4b", c, Store(c.data), None).ask(threading.Event(), messages=[
        {"role": "user", "content": "private"}])
    proxy.close()
    assert len(rig.ollama.requests) == 1 and not proxy.requests


def test_the_sdk_offers_no_conversation_to_a_tracer(make_rig, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE", "content")
    rig = make_rig(**BOTH)
    rig.start_daemon()
    for model in rig.daemon.agent.models.values():
        assert model.client.open_telemetry["traces"]["enabled"] is False


def test_a_redirect_is_not_followed(make_rig):
    rig, elsewhere = make_rig(**LOCAL), FakeModel()
    rig.start_daemon()

    def redirect(handler):
        handler.send_response(307)
        handler.send_header("Location", f"{elsewhere.url}/v1/messages")
        handler.send_header("Content-Length", "0")
        handler.end_headers()
    rig.ollama.replies.append(redirect)
    rig.telegram.message("private")
    rig.said("127.0.0.1 returned an error")
    elsewhere.close()
    assert not elsewhere.requests


# tools

def test_reads_can_be_set_to_ask(make_rig):
    rig = make_rig(settings='[tools]\nread_file = "ask"')
    (rig.workspace / "a b.txt").write_text("content")
    (rig.workspace / "empty").write_text("")
    rig.start_daemon()
    rig.model.will(*(tool("read_file", path=path) for path in ("a b.txt", "a b.txt", "empty")))
    rig.telegram.message("go")
    first = rig.card()
    assert "Tool: read_file" in first["text"] and 'Path: "a b.txt"\nReads: "a b.txt"' in first["shown"]
    assert rig.rows()[0]["started"] is None
    rig.telegram.tap(first["deny"])
    second = rig.card(after=first["next"])
    rig.telegram.tap(second["approve"])
    rig.telegram.tap(rig.card(after=second["next"])["approve"])
    rig.said("ok")
    assert [result["is_error"] for result in rig.model.results()] == [True, False, False]
    assert "content" not in rig.model.results()[0]["content"] and rig.model.results()[1]["content"] == "content"


def test_a_read_card_names_the_real_file_and_a_link_swapped_in_later_is_not_followed(make_rig):
    rig = make_rig(settings='[tools]\nread_file = "ask"')
    (rig.workspace / "diary.txt").write_text("private")
    (rig.workspace / "readme").write_text("public")
    (rig.workspace / "link").symlink_to("diary.txt")
    rig.start_daemon()
    rig.model.will(tool("read_file", path="link"), tool("read_file", path="readme"))
    rig.telegram.message("go")
    first = rig.card()
    assert 'Path: "link"\nReads: "diary.txt"' in first["shown"]
    rig.telegram.tap(first["deny"])
    second = rig.card(after=first["next"])
    (rig.workspace / "readme").unlink()
    (rig.workspace / "readme").symlink_to("diary.txt")
    rig.telegram.tap(second["approve"])
    rig.said("ok")
    assert rig.model.results()[1]["content"] == (
        'Refused: the workspace is not as the card showed it. Nothing was read or changed. See "readme"')


@pytest.mark.parametrize("name, args", [("read_file", {"path": "a"}), ("write_file", {"path": "a", "content": "x"}),
                                        ("run_command", {"command": "touch a"}), ("web_search", {"question": "a?"}),
                                        ("plan", {"at": "2999-01-01 08:00", "repeat": "once", "kind": "message",
                                                  "text": "a"}),
                                        ("read_feed", {"source": "reddit", "query": ""}),
                                        ("send_post", {"target": "xhs", "title": "t", "content": "c"})])
def test_a_tool_that_is_off_is_not_offered_and_does_not_run(make_rig, name, args):
    rig = make_rig(settings=f'bridge_url = "http://127.0.0.1:11436"\n[tools]\n{name} = "off"')
    rig.start_daemon()
    rig.model.will(tool(name, **args))
    rig.telegram.message("go")
    rig.said("ok")
    assert {offered["name"] for offered in rig.model.requests[0]["tools"]} == set(LEVELS) - {name}
    assert len(rig.model.requests) == 2
    assert rig.rows()[0]["decision"] == "denied: the tool is off" and rig.rows()[0]["started"] is None
    assert rig.model.results()[0]["is_error"] and not any(rig.workspace.iterdir()) and not rig.commands
    assert not [item for item in rig.telegram.sent if item.get("reply_markup")]


def test_every_tool_can_be_off(make_rig):
    rig = make_rig(settings="[tools]\n" + "\n".join(f'{name} = "off"' for name in LEVELS))
    rig.start_daemon()
    rig.telegram.message("hello")
    rig.said("ok")
    assert not rig.model.requests[0].get("tools")


def test_turning_a_tool_off_works_at_once_and_denies_a_waiting_card(rig):
    command = tool("run_command", command="touch canary")
    rig.model.will(command)
    rig.telegram.message("go")
    card = rig.card()
    rig.model.will(command)
    rig.telegram.message("/tools run_command off")
    rig.said("#1 denied: a tool was turned off. Nothing ran.")
    rig.telegram.tap(card["approve"])
    rig.said("ok")
    assert [row["decision"] for row in rig.rows()] == ["denied: a tool was turned off", "denied: the tool is off"]
    assert not rig.commands
    rig.idle()
    rig.telegram.message("next")
    rig.model.wait_for_requests(4)
    rig.idle()
    # The API refuses a history whose tool list changed, so the list stays until the next conversation.
    assert rig.model.requests[0]["tools"] == rig.model.requests[-1]["tools"]
    rig.telegram.message("/start")
    rig.telegram.message("hello")
    rig.model.wait_for_requests(5)
    assert "run_command" not in [offered["name"] for offered in rig.model.requests[-1]["tools"]]


def test_turning_writes_off_denies_a_waiting_card_too(rig):
    (rig.workspace / "a").write_text("old")
    rig.model.will(tool("write_file", path="a", content="new"))
    rig.telegram.message("go")
    rig.card()
    rig.telegram.message("/tools write_file off")
    rig.said("#1 denied: a tool was turned off. Nothing ran.")
    rig.said("claude-test:\nok")
    assert (rig.workspace / "a").read_text() == "old" and rig.rows()[0]["started"] is None


def test_without_docker_there_are_no_commands(make_rig, monkeypatch):
    """There a command could reach the real files, so the model cannot even ask for one."""
    rig = make_rig()
    monkeypatch.setattr(config, "IN_DOCKER", False)
    rig.start_daemon()
    rig.model.will(tool("run_command", command="touch canary"))
    rig.telegram.message("go")
    rig.said("ok")
    assert "run_command" not in [offered["name"] for offered in rig.model.requests[0]["tools"]]
    assert rig.model.results()[0]["content"] == "There is no tool named run_command."
    assert rig.rows()[0]["decision"] == "rejected" and rig.rows()[0]["started"] is None and not rig.commands
    rig.telegram.message("/tools")
    rig.said("run_command: ask (of ask, off), but only in Docker\n")


def test_a_tool_turned_off_just_before_its_card_opens_is_denied(rig, monkeypatch):
    real = rig.daemon.gate.open

    def turned_off_first(payload, seconds=None):
        rig.daemon.choices.tighten("run_command", "off")
        return real(payload, seconds)
    monkeypatch.setattr(rig.daemon.gate, "open", turned_off_first)
    rig.model.will(tool("run_command", command="touch canary"))
    rig.telegram.message("go")
    rig.said("#1 denied: a tool was turned off. Nothing ran.")
    rig.said("ok")
    assert not rig.commands and rig.rows()[0]["started"] is None


@pytest.mark.parametrize("name", LEVELS)
def test_the_phone_can_only_make_a_tool_stricter(make_rig, name):
    rig, levels = make_rig(settings=f'[tools]\n{name} = "{LEVELS[name][0]}"'), LEVELS[name]
    rig.start_daemon()
    tools = rig.daemon.choices
    for now, level in enumerate(levels):
        start = len(rig.telegram.sent)
        rig.telegram.message(f"/tools {name} {level}")
        rig.said(f"{name}: {level} (of", start)
        for looser in levels[:now]:
            start = len(rig.telegram.sent)
            rig.telegram.message(f"/tools {name} {looser}")
            rig.said("Nothing changed. The phone can only make a tool stricter.", start)
            assert tools.level(name) == level


@pytest.mark.parametrize("words", ["write_file log", "run_command log", "send_post log", "run_command auto",
                                   "run_command", "x ask", "run_command ask now", "run_command allow", "READ_FILE off",
                                   "web_search on", "write_file first", "run_command first", "keep off", "undo off"])
def test_there_is_no_other_setting(rig, words):
    rig.telegram.message(f"/tools {words}")
    rig.said("Write it like this: /tools read_file ask")
    assert [rig.daemon.choices.level(name) for name in LEVELS] == ["log", "ask", "ask", "ask", "ask", "ask", "ask"]


def test_neither_a_restart_nor_delete_loosens_a_tool_but_the_computer_can(rig):
    rig.telegram.message("/tools read_file off")
    rig.said("read_file: off")
    rig.telegram.message("/delete")
    rig.telegram.tap(rig.card()["approve"])
    rig.said("Erased.")
    assert rig.daemon.choices.level("read_file") == "off"
    rig.restart()
    assert rig.daemon.choices.level("read_file") == "off"
    rig.telegram.message("/tools")
    rig.said("To loosen one:\nOn the computer: edit config.toml, delete data/phone.json and restart the daemon. "
             "That drops all limits set on the phone. The model stays.")
    (rig.home / "data" / "phone.json").unlink()
    rig.restart()
    assert rig.daemon.choices.level("read_file") == "log"


@pytest.mark.parametrize("command, kept", [("/tools run_command off", "run_command: ask"),
                                           ("/model 2", "Model: claude-test")])
def test_a_choice_that_cannot_be_saved_is_not_made(make_rig, command, kept):
    """Otherwise the phone would show one thing until a restart, and get another one after it."""
    rig = make_rig(**BOTH)
    rig.start_daemon()
    (rig.home / "data").chmod(0o500)  # stands in for a full disk
    rig.telegram.message(command)
    rig.said("Internal error (PermissionError). Your last message was not handled.")
    (rig.home / "data").chmod(0o700)
    start = len(rig.telegram.sent)
    rig.telegram.message("/start")  # a new conversation takes the chosen model, as a planned request does
    rig.telegram.message(command.split()[0])
    rig.said(kept, start)


def test_the_stricter_of_phone_and_config_counts(rig):
    rig.telegram.message("/tools read_file ask")
    rig.said("read_file: ask")
    with open(rig.config_file, "a") as file:
        file.write('[tools]\nread_file = "off"\n')
    rig.restart()
    assert rig.daemon.choices.level("read_file") == "off"


@pytest.mark.parametrize("damage", ["", "{}", "[]", "5", '["model"]', '"model"', '{"tools": {"run_command": "log"}}',
                                    '{"tools": {"x": "ask"}}'])
@pytest.mark.parametrize("chosen", ["claude-test", "ollama/qwen:4b"])
def test_damaged_limits_stop_the_start_and_the_error_names_the_model_to_come(make_rig, damage, chosen):
    """An old file can have held the model too. Then a start without it can mean another one."""
    rig = make_rig(**BOTH)
    (rig.home / "data").mkdir()
    (rig.home / "data" / "phone.json").write_text(damage)
    if chosen != "claude-test":
        (rig.home / "data" / "model.json").write_text(json.dumps({"model": chosen}))
    done = start_with(rig)
    assert done.returncode == 1 and "phone.json is damaged" in done.stderr and "Traceback" not in done.stderr
    assert f"all limits set on the phone are gone, and the model is {chosen}." in done.stderr
    (rig.home / "data" / "phone.json").unlink()
    rig.start_daemon()
    rig.said(f"Model: {chosen}\n")


def test_a_model_beside_damaged_limits_is_kept(make_rig):
    rig = make_rig(**BOTH)
    (rig.home / "data").mkdir()
    (rig.home / "data" / "phone.json").write_text('{"model": "ollama/qwen:4b", "tools": {"run_command": "log"}}')
    for _ in range(2):
        assert "and the model is ollama/qwen:4b." in start_with(rig).stderr
    (rig.home / "data" / "phone.json").unlink()
    rig.start_daemon()
    rig.said("Model: ollama/qwen:4b\n")


def test_a_crash_while_the_model_moves_to_its_own_file_loses_nothing(tmp_path, monkeypatch):
    here = config.Config(tmp_path, 7, list(BOTH["models"]), 5, "t", "k")
    here.data.mkdir()
    (here.data / "phone.json").write_text('{"model": "ollama/qwen:4b", "tools": {"web_search": "ask"}}')
    (here.data / "model.json").write_text('{"model": "claude-test"}')  # older, if an old version ran again in between
    real, written = choices.replace_file, []

    def crash_at_the_second(path, value):
        if written:
            raise RuntimeError
        written.append(path)
        real(path, value)
    with monkeypatch.context() as patch, pytest.raises(RuntimeError):
        patch.setattr(choices, "replace_file", crash_at_the_second)
        choices.Choices(here)
    for _ in range(2):
        again = choices.Choices(here)
        assert (again.model, again.tools) == ("ollama/qwen:4b", {"web_search": "ask"})


@pytest.mark.parametrize("damage", ["", "{}", "[]", '{"model": 2}', '{"model": null}'])
def test_a_damaged_model_file_stops_the_start(make_rig, damage):
    rig = make_rig(**BOTH)
    (rig.home / "data").mkdir()
    (rig.home / "data" / "model.json").write_text(damage)
    done = start_with(rig)
    assert done.returncode == 1 and "Traceback" not in done.stderr
    assert ("model.json is damaged. If you delete it, the model is the first in config.toml again: claude-test."
            in done.stderr)


def test_what_is_saved_is_on_the_disk_before_the_phone_says_so(tmp_path, monkeypatch):
    """A power cut could bring the old file back, and with it a looser tool or a plan that was sent already. That cannot
    be tried here, but the order of the steps can be seen."""
    steps = []
    monkeypatch.setattr(os, "fsync", lambda number: steps.append(
        "folder" if stat.S_ISDIR(os.fstat(number).st_mode) else "file"))
    monkeypatch.setattr(os, "replace", lambda *_: steps.append("swap"))
    choices.replace_file(tmp_path / "phone.json", {})
    assert steps == ["file", "swap", "folder"]
