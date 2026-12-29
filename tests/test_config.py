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
        "read_file": "log", "write_file": "ask", "run_command": "ask", "web_search": "ask", "plan": "ask",
        "read_feed": "ask", "send_post": "ask"}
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
    ({"settings": GOOD + 'time_zone = "UTC"\n'},
     "unknown setting time_zone. There are: allowed_user_id, models, search_model, approval_timeout_seconds, local_only, "
     "show_model, ollama_url, bridge_url, timezone, tools."),
    ({"settings": GOOD.replace("= 5", "= 10000000000")}, "approval_timeout_seconds"),  # more than a timer can hold
    ({"settings": GOOD.replace("claude-m", "qwen3.5:9b")},
     'models = ["qwen3.5:9b"] is not valid. Write a list like ["claude-opus-5-6"] or ["claude-opus-5-6", '
     '"ollama/qwen3.5:9b"]. A name with ollama/ in front is a model in Ollama on this computer.'),
    ({"settings": GOOD.replace("claude-m", "ollama/glm:cloud")}, "One that Ollama runs in its cloud is refused."),
    *(({"settings": GOOD + f"search_model = {name}\n"}, 'Write the name of a Claude model, like "claude-haiku-5-5".')
      for name in ('""', '"haiku"', '"ollama/qwen3.5:9b"', '["claude-m"]', "true")),
    ({"settings": GOOD.replace("claude-m", "ollama/a") + 'local_only = true\nsearch_model = "claude-m"\n'},
     "local_only is on, but these models are not on this computer: claude-m."),
    ({"settings": GOOD.replace("claude-m", "ollama/a") + 'search_model = "claude-m"\n',
      "secrets": "TELEGRAM_BOT_TOKEN=t\n"}, "Set ANTHROPIC_API_KEY in"),
    ({"settings": GOOD + "show_model = 0\n"}, "show_model = 0 is not valid. Write true or false."),
    ({"settings": GOOD + 'timezone = "PST"\n'},
     'timezone = "PST" is not valid. Write a name like "America/Los_Angeles".'),
    *(({"settings": GOOD + f"timezone = {name}\n"}, "timezone = ")
      for name in ('"Los Angeles"', '"america/los_angeles"', '"../zoneinfo/UTC"', '""', "-8", '["UTC"]')),
    ({"settings": GOOD + '[tools]\ntimezone = "UTC"\n'}, "timezone stands under [tools]. Move that line above"),
    ({"settings": GOOD.replace("approval", "[tools]\napproval")}, "approval_timeout_seconds stands under [tools]."),
    ({"settings": GOOD + '[tools]\nread_files = "log"\n'}, "there is no tool read_files. There are: read_file, "),
    ({"settings": GOOD + '[tools]\nrun_command = "log"\n'}, 'run_command has to be one of these: "ask", "off".'),
    ({"settings": GOOD + '[tools]\nwrite_file = "first"\n'}, 'write_file has to be one of these: "ask", "off".'),
    ({"settings": GOOD + "[tools]\nread_file = true\n"},
     'read_file has to be one of these: "log", "first", "ask", "off".'),
    ({"settings": GOOD + 'tools = "ask"\n'}, 'tools = "ask" is not valid. Write the line [tools], and below it'),
    ({"settings": "allowed_user_id ="}, "config.toml"),
    ({"secrets": "TELEGRAM_BOT_TOKEN=t\n"}, "ANTHROPIC_API_KEY"),
    ({"secrets": "TELEGRAM_BOT_TOKEN=t # my bot\nANTHROPIC_API_KEY=k\n"}, "Set TELEGRAM_BOT_TOKEN in"),
    ({"secrets": "TELEGRAM_BOT_TOKEN=t\nANTHROPIC_API_KEY=k…\n"}, "Set ANTHROPIC_API_KEY in"),  # no header can hold it
])
def test_a_bad_setup_stops_the_start(setup, bad, said):
    done = subprocess.run([sys.executable, "-m", "doudou.daemon", str(setup(**bad))], cwd=REPO, env={},
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 1 and said in done.stderr and "Traceback" not in done.stderr


@pytest.mark.parametrize("secrets", ["TELEGRAM_BOT_TOKEN=\"1:t\"\nANTHROPIC_API_KEY = ' k ' \n",
                                     "TELEGRAM_BOT_TOKEN=“1:t”\nexport ANTHROPIC_API_KEY=‘k’\n"])
def test_quotes_and_export_around_a_secret_are_taken_off(setup, secrets):
    loaded = config.load(setup(secrets=secrets))
    assert (loaded.telegram_token, loaded.api_key) == ("1:t", "k")


def test_an_empty_secret_stops_the_start(setup):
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


@pytest.mark.parametrize("name", ["config.toml", "secrets.env"])
def test_a_folder_in_place_of_a_file_is_named(setup, name):
    """Docker makes one if the file is missing. The example copied "to it" would end up inside."""
    file = setup().with_name(name)
    file.unlink()
    file.mkdir()
    with pytest.raises(config.ConfigError, match=f"{name} is a folder. Docker makes one if the file is missing."):
        config.load(file.with_name("config.toml"))


def test_in_docker_ollama_is_on_the_computer_and_not_in_the_container(setup):
    def load(settings):
        code = ("import pathlib, sys; real = pathlib.Path.exists\n"
                "pathlib.Path.exists = lambda path, **more: str(path) == '/.dockerenv' or real(path, **more)\n"
                "from doudou import config; print(config.load(sys.argv[1]).ollama_url)")
        return subprocess.run([sys.executable, "-c", code, str(setup(settings))], cwd=REPO, env={},
                              capture_output=True, text=True, timeout=60)
    assert load(GOOD).stdout == "http://host.docker.internal:11434\n"
    assert load(GOOD + 'ollama_url = "http://host.docker.internal:9"\n').stdout == "http://host.docker.internal:9\n"
    assert ('Write the address of Ollama on this computer, like "http://host.docker.internal:11434".'
            in load(GOOD + 'ollama_url = "http://127.0.0.1:11434"\n').stderr)


def test_a_time_zone_does_not_depend_on_the_system(setup):
    """The system in the Docker image lacks older names like this one. Here Python sees none of the system's names."""
    subprocess.run([sys.executable, "-c", "import sys; from doudou import config; config.load(sys.argv[1])",
                    str(setup(GOOD + 'timezone = "US/Pacific"\n'))],
                   cwd=REPO, env={"PYTHONTZPATH": ""}, check=True, timeout=60)


def test_the_example_config_is_valid_and_names_nobody_as_the_owner(setup):
    loaded = config.load(setup(settings=(REPO / "config.example.toml").read_text()))
    assert loaded.allowed_user_id == config.NOBODY
    assert loaded.tools == {
        "read_file": "first", "write_file": "ask", "run_command": "ask", "web_search": "log", "plan": "log",
        "read_feed": "log", "send_post": "ask"}
