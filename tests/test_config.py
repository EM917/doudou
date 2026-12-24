"""The daemon does not start on a setup that other users could read or that is wrong, and it says how to fix it."""
import os
import subprocess
import sys

import pytest
from conftest import REPO

from doudou import config, daemon

GOOD = 'allowed_user_id = 7\nmodels = ["claude-m"]\napproval_timeout_seconds = 5\n'


@pytest.fixture
def setup(tmp_path):
    def write(settings=GOOD, secrets="TELEGRAM_BOT_TOKEN=t\nANTHROPIC_API_KEY=k\n", mode=0o600, secrets_mode=0o600):
        for name, text, bits in (("config.toml", settings, mode), ("secrets.env", secrets, secrets_mode)):
            (tmp_path / name).write_text(text)
            (tmp_path / name).chmod(bits)
        return tmp_path / "config.toml"
    return write


def test_a_good_setup_loads_and_does_not_print_secrets(setup):
    loaded = config.load(setup())
    assert (loaded.allowed_user_id, loaded.telegram_token, loaded.api_key) == (7, "t", "k")
    assert "telegram_token" not in repr(loaded) and "api_key" not in repr(loaded)


def test_a_tool_that_the_file_does_not_name_asks_unless_it_reads(setup):
    """A file from before a tool was there must not let that tool run without asking."""
    assert config.load(setup()).tools == {
        "read_file": "log", "write_file": "ask", "run_command": "ask", "web_search": "ask", "plan": "ask"}
    assert config.load(setup(GOOD + '[tools]\nweb_search = "log"\n')).tools["web_search"] == "log"


def test_secrets_can_come_from_the_environment(setup, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "from-env")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "key-from-env")
    loaded = config.load(setup(secrets=""))
    assert (loaded.telegram_token, loaded.api_key) == ("from-env", "key-from-env")


def test_a_key_in_the_shell_does_not_replace_the_one_in_the_file(setup, monkeypatch):
    """It can be the key of an employer, whose account would then get the conversation."""
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "another-bot")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "another-account")
    loaded = config.load(setup())
    assert (loaded.telegram_token, loaded.api_key) == ("t", "k")


@pytest.mark.parametrize("bad, said", [
    ({"mode": 0o604}, "chmod 600"),
    ({"mode": 0o640}, "chmod 600"),
    ({"secrets_mode": 0o644}, "chmod 600"),
    ({"settings": GOOD.replace("allowed_user_id = 7\n", "")}, "allowed_user_id is missing. Write your numeric"),
    ({"settings": GOOD.replace("7", "0")},
     "allowed_user_id = 0 is not valid. Write your numeric Telegram user id, or 1 until Doudou prints yours."),
    ({"settings": GOOD.replace("7", "-100")}, "allowed_user_id"),
    ({"settings": GOOD.replace("7", '"7"')}, "allowed_user_id"),
    ({"settings": GOOD.replace("7", "true")}, "allowed_user_id"),
    ({"settings": GOOD + "allow_all = true\n"}, "unknown setting allow_all"),
    ({"settings": GOOD.replace("= 5", "= 10000000000")}, "approval_timeout_seconds"),  # more than a timer can hold
    ({"settings": GOOD.replace("claude-m", "qwen3.5:9b")},
     'models = ["qwen3.5:9b"] is not valid. Write a list of names like "claude-opus-5-6". For a model in Ollama on this '
     'computer, put ollama/ in front'),
    ({"settings": GOOD.replace("claude-m", "ollama/glm:cloud")}, "One that Ollama runs in its cloud is refused."),
    ({"settings": GOOD + 'timezone = "PST"\n'},
     'timezone = "PST" is not valid. Write a name like "America/Los_Angeles".'),
    *(({"settings": GOOD + f"timezone = {name}\n"}, "timezone = ")
      for name in ('"Los Angeles"', '"america/los_angeles"', '"../zoneinfo/UTC"', '""', "-8", '["UTC"]')),
    ({"settings": GOOD + '[tools]\ntimezone = "UTC"\n'}, "timezone stands under [tools]. Move that line above"),
    ({"settings": GOOD.replace("approval", "[tools]\napproval")}, "approval_timeout_seconds stands under [tools]."),
    ({"settings": GOOD + '[tools]\nread_files = "log"\n'}, "there is no tool read_files. There are: read_file, "),
    ({"settings": GOOD + '[tools]\nrun_command = "log"\n'}, 'run_command has to be one of these: "ask", "off".'),
    ({"settings": GOOD + "[tools]\nread_file = true\n"}, 'read_file has to be one of these: "log", "ask", "off".'),
    ({"settings": GOOD + 'tools = "ask"\n'}, 'tools = "ask" is not valid. Write the line [tools], and below it'),
    ({"settings": "allowed_user_id ="}, "config.toml"),
    ({"secrets": "TELEGRAM_BOT_TOKEN=t\n"}, "ANTHROPIC_API_KEY"),
    ({"secrets": "TELEGRAM_BOT_TOKEN=t # my bot\nANTHROPIC_API_KEY=k\n"}, "Set TELEGRAM_BOT_TOKEN in"),
])
def test_a_bad_setup_stops_the_start(setup, bad, said):
    done = subprocess.run([sys.executable, "-m", "doudou.daemon", str(setup(**bad))], cwd=REPO, env={},
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and said in done.stderr and "Traceback" not in done.stderr


def test_quotes_around_a_secret_are_taken_off(setup):
    loaded = config.load(setup(secrets="TELEGRAM_BOT_TOKEN=\"1:t\"\nANTHROPIC_API_KEY = ' k ' \n"))
    assert (loaded.telegram_token, loaded.api_key) == ("1:t", "k")
    with pytest.raises(config.ConfigError, match="Set TELEGRAM_BOT_TOKEN in"):
        config.load(setup(secrets="TELEGRAM_BOT_TOKEN=\"\"\nANTHROPIC_API_KEY=k\n"))


def test_in_docker_a_message_names_a_file_as_it_is_on_the_computer(monkeypatch):
    """compose.yaml starts the daemon with this path, and there is no such file here, as there is none on a computer."""
    monkeypatch.setattr(sys, "argv", ["daemon", "/doudou/config.toml"])
    before = os.umask(0o077)
    try:
        for in_docker, said in ((False, "/doudou/config.toml does not exist. Copy config.example.toml to it."),
                                (True, "./config.toml does not exist. Copy config.example.toml to it.\n"
                                       "(./ is Doudou's folder on the computer, the one with compose.yaml.)")):
            monkeypatch.setattr(config, "IN_DOCKER", in_docker)
            with pytest.raises(SystemExit) as stopped:
                daemon.main()
            assert stopped.value.code == said
    finally:
        os.umask(before)


def test_a_time_zone_does_not_depend_on_the_system(setup):
    """The system in the Docker image lacks older names like this one. Here Python sees none of the system's names."""
    subprocess.run([sys.executable, "-c", "import sys; from doudou import config; config.load(sys.argv[1])",
                    str(setup(GOOD + 'timezone = "US/Pacific"\n'))],
                   cwd=REPO, env={"PYTHONTZPATH": ""}, check=True, timeout=60)


def test_the_example_config_is_valid_and_names_nobody_as_the_owner(setup):
    loaded = config.load(setup(settings=(REPO / "config.example.toml").read_text()))
    assert loaded.allowed_user_id == config.NOBODY
    assert loaded.tools == {
        "read_file": "log", "write_file": "ask", "run_command": "ask", "web_search": "log", "plan": "log"}
