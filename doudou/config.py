"""Settings from config.toml, secrets from the environment or secrets.env. Any problem stops the start."""
import json
import os
import re
import tomllib
import zoneinfo
from dataclasses import dataclass, field
from pathlib import Path

LEVELS = {  # what each tool may be set to, from loose to strict
    "read_file": ("log", "ask", "off"),
    "write_file": ("ask", "off"),
    "run_command": ("ask", "off"),
    "web_search": ("log", "ask", "off"),
    "plan": ("log", "ask", "off"),
}
# For a tool that config.toml does not name. An old file must not let a new tool run without asking.
DEFAULTS = {name: "log" if name == "read_file" else "ask" for name in LEVELS}
OLLAMA = "ollama/"  # a model with this prefix runs on this computer; any other goes to the Claude API
MODEL = re.compile(rf"claude-[\w.-]+|{OLLAMA}[\w./:-]+")
OLLAMA_CLOUD = re.compile(rf"{OLLAMA}.*[:-]cloud", re.IGNORECASE)  # Ollama sends these on to its own servers
# host.docker.internal is Docker's name for the computer that a container runs on; elsewhere it can be any other.
IN_DOCKER = Path("/.dockerenv").exists()
THIS_COMPUTER = re.compile(r"http://(localhost|127\.0\.0\.1|\[::1\]" + r"|host\.docker\.internal" * IN_DOCKER
                           + r")(:\d+)?/?")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    home: Path  # the folder of config.toml; the data folder and the runner socket live below it
    allowed_user_id: int
    models: list
    approval_timeout_seconds: int
    telegram_token: str = field(repr=False)
    api_key: str = field(repr=False)  # empty when every model is local
    local_only: bool = False
    ollama_url: str = "http://127.0.0.1:11434"
    timezone: str = "UTC"
    tools: dict = field(default_factory=DEFAULTS.copy)

    @property
    def data(self):
        return self.home / "data"

    @property
    def socket(self):
        return self.home / "run" / "runner.sock"


CHECKS = {
    "allowed_user_id": lambda value: type(value) is int and value > 0,
    "models": lambda value: type(value) is list and value and all(
        type(name) is str and MODEL.fullmatch(name) and not OLLAMA_CLOUD.fullmatch(name) for name in value),
    "approval_timeout_seconds": lambda value: type(value) is int and 0 < value <= 86_400,
    "local_only": lambda value: type(value) is bool,
    "ollama_url": lambda value: type(value) is str and THIS_COMPUTER.fullmatch(value),
    "timezone": lambda value: type(value) is str and value in zoneinfo.available_timezones(),
    "tools": lambda value: type(value) is dict,  # for what is in it, see problem_in
}
REQUIRED = ("allowed_user_id", "models", "approval_timeout_seconds")


def problem_in(tools):
    """What is wrong under [tools], or None. Every line below [tools] belongs to it, so one that was added at the end of
    the file does too."""
    for name, level in tools.items():
        if name in CHECKS:
            return f"{name} stands under [tools]. Move that line above [tools]."
        if name not in LEVELS:
            return f"there is no tool {name}. There are: {', '.join(LEVELS)}."
        if level not in LEVELS[name]:
            return f"{name} has to be one of these: {json.dumps(LEVELS[name])[1:-1]}."
    return None


def read_own_file(path):
    if path.stat().st_mode & 0o077:
        raise ConfigError(f"Other users can open {path}. Run: chmod 600 {path}")
    return path.read_text(encoding="utf-8")


def load(path):
    path = Path(path).resolve()
    if not path.is_file():
        raise ConfigError(f"{path} does not exist. Copy config.example.toml to it.")
    try:
        settings = tomllib.loads(read_own_file(path))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from None
    if unknown := settings.keys() - CHECKS.keys():
        raise ConfigError(f"{path}: unknown setting {', '.join(sorted(unknown))}.")
    tools = settings.get("tools", {})
    if type(tools) is dict and (problem := problem_in(tools)):  # now, because a setting that is in there seems missing
        raise ConfigError(f"{path}: {problem}")
    for name, valid in CHECKS.items():
        if name in REQUIRED and name not in settings or name in settings and not valid(settings[name]):
            raise ConfigError(f"{path}: {name} is missing or not valid. See config.example.toml.")
    cloud = [name for name in settings["models"] if not name.startswith(OLLAMA)]
    if cloud and settings.get("local_only"):
        raise ConfigError(f"{path}: local_only is on, but these models are not on this computer: {', '.join(cloud)}.")
    settings["tools"] = DEFAULTS | tools

    secrets = {}
    secrets_file = path.parent / "secrets.env"
    if secrets_file.exists():
        for line in read_own_file(secrets_file).splitlines():
            name, _, value = line.partition("=")
            secrets[name.strip()] = value.strip()
    token, key = (os.environ.get(name) or secrets.get(name, "") for name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY"))
    needed = {"TELEGRAM_BOT_TOKEN": token} | ({"ANTHROPIC_API_KEY": key} if cloud else {})
    if wrong := [name for name, value in needed.items() if len(value.split()) != 1]:
        raise ConfigError(f"Set {' and '.join(wrong)} in the environment or in {secrets_file}, with nothing behind it.")
    return Config(path.parent, telegram_token=token, api_key=key, **settings)
