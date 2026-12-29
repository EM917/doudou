"""Settings from config.toml, secrets from secrets.env or else the environment. Any problem stops the start."""
import json
import os
import re
import tomllib
import zoneinfo
from dataclasses import dataclass, field
from pathlib import Path

LEVELS = {  # what each tool may be set to, from loose to strict
    "read_file": ("log", "first", "ask", "off"),
    "write_file": ("ask", "off"),
    "run_command": ("ask", "off"),
    "web_search": ("log", "ask", "off"),
    "read_feed": ("log", "ask", "off"),
    "send_post": ("ask", "off"),
    "plan": ("log", "ask", "off"),
}
# For a tool that config.toml does not name. An old file must not let a new tool run without asking.
DEFAULTS = {name: "log" if name == "read_file" else "ask" for name in LEVELS}
NOBODY = 1  # the allowed_user_id of a new setup, whose owner does not know the number yet
OLLAMA = "ollama/"  # a model with this prefix runs on this computer; any other goes to the Claude API
MODEL = re.compile(rf"claude-[\w.-]+|{OLLAMA}[\w./:-]+")
OLLAMA_CLOUD = re.compile(rf"{OLLAMA}.*[:-]cloud", re.IGNORECASE)  # Ollama sends these on to its own servers
IN_DOCKER = Path("/.dockerenv").exists()
FOLDER = "/doudou/"  # where compose.yaml puts Doudou's folder in the container
# In a container, 127.0.0.1 is the container itself, and host.docker.internal is Docker's name for the computer that it
# runs on. Elsewhere that name can be any other computer.
OLLAMA_URL = f"http://{'host.docker.internal' if IN_DOCKER else '127.0.0.1'}:11434"
BRIDGE_URL = f"http://{'host.docker.internal' if IN_DOCKER else '127.0.0.1'}:11436"
THIS_COMPUTER = re.compile(r"http://(" + (r"host\.docker\.internal" if IN_DOCKER else r"localhost|127\.0\.0\.1|\[::1\]")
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
    search_model: str = ""  # empty: the model of the conversation looks things up too
    local_only: bool = False
    show_model: bool = True
    ollama_url: str = OLLAMA_URL
    bridge_url: str = ""
    timezone: str = "UTC"
    tools: dict = field(default_factory=DEFAULTS.copy)

    @property
    def data(self):
        return self.home / "data"

    @property
    def socket(self):
        return self.home / "run" / "runner.sock"


CHECKS = {  # for each setting, when a value is valid, and what to write in place of one that is not
    "allowed_user_id": (lambda value: type(value) is int and value > 0,
                        "your numeric Telegram user id, or 1 until Doudou prints yours"),
    "models": (lambda value: type(value) is list and value and all(
        type(name) is str and MODEL.fullmatch(name) and not OLLAMA_CLOUD.fullmatch(name) for name in value),
               'a list like ["claude-opus-5-6"] or ["claude-opus-5-6", "ollama/qwen3.5:9b"]. A name with ollama/ in '
               'front is a model in Ollama on this computer. One that Ollama runs in its cloud is refused'),
    "search_model": (lambda value: type(value) is str and MODEL.fullmatch(value) and not value.startswith(OLLAMA),
                     'the name of a Claude model, like "claude-haiku-5-5". Others cannot search'),
    "approval_timeout_seconds": (lambda value: type(value) is int and 0 < value <= 86_400,
                                 "a number of seconds from 1 to 86400"),
    "local_only": (lambda value: type(value) is bool, "true or false"),
    "show_model": (lambda value: type(value) is bool, "true or false"),
    "ollama_url": (lambda value: type(value) is str and THIS_COMPUTER.fullmatch(value),
                   f'the address of Ollama on this computer, like "{OLLAMA_URL}"'),
    "bridge_url": (lambda value: type(value) is str and bool(THIS_COMPUTER.fullmatch(value)),
                   f'the address of the host bridge on this computer, like "{BRIDGE_URL}"'),
    "timezone": (lambda value: type(value) is str and value in zoneinfo.available_timezones(),
                 'a name like "America/Los_Angeles". config.example.toml says where the list is'),
    "tools": (lambda value: type(value) is dict,  # for what is in it, see problem_in
              "the line [tools], and below it a line for each tool, as in config.example.toml"),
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


def outside(text):
    """A message with the paths as they are on the computer, where nobody can find the container's own."""
    if not IN_DOCKER or FOLDER not in text:
        return text
    return f"{text.replace(FOLDER, './')}\n(./ is Doudou's folder on the computer, the one with compose.yaml.)"


def read_own_file(path):
    if path.is_dir():  # copying the example to it would put the example inside
        raise ConfigError(f"{path} is a folder. Docker makes one if the file is missing. Delete it, and make the file "
                          "as in step 2 of the Quick start.")
    if path.stat().st_mode & 0o077:
        raise ConfigError(f"Other users can open {path}. Run: chmod 600 {path}")
    return path.read_text(encoding="utf-8")


def load(path):
    path = Path(path).resolve()
    if not path.exists():
        raise ConfigError(f"{path} does not exist. Copy config.example.toml to it.")
    try:
        settings = tomllib.loads(read_own_file(path))
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"{path}: {error}") from None
    if unknown := settings.keys() - CHECKS.keys():
        raise ConfigError(f"{path}: unknown setting {', '.join(sorted(unknown))}. There are: {', '.join(CHECKS)}.")
    tools = settings.get("tools", {})
    if type(tools) is dict and (problem := problem_in(tools)):  # now, because a setting that is in there seems missing
        raise ConfigError(f"{path}: {problem}")
    for name, (valid, right) in CHECKS.items():
        if name in REQUIRED and name not in settings:
            raise ConfigError(f"{path}: {name} is missing. Write {right}.")
        if name in settings and not valid(settings[name]):
            value = json.dumps(settings[name], ensure_ascii=False, default=str)
            raise ConfigError(f"{path}: {name} = {value} is not valid. Write {right}.")
    named = [*settings["models"], *([settings["search_model"]] if "search_model" in settings else [])]
    cloud = [name for name in named if not name.startswith(OLLAMA)]
    if cloud and settings.get("local_only"):
        raise ConfigError(f"{path}: local_only is on, but these models are not on this computer: {', '.join(cloud)}.")
    settings["tools"] = DEFAULTS | tools

    secrets = {}
    secrets_file = path.parent / "secrets.env"
    if secrets_file.exists():
        for line in read_own_file(secrets_file).splitlines():
            name, _, value = line.partition("=")
            name = name.strip().removeprefix("export ").strip()
            secrets[name] = value.strip().strip("\"'“”‘’").strip()  # no token or key has quotes in it
    # The file comes first: a key in the shell can be there for other work, and belong to somebody else.
    token, key = (secrets.get(name) or os.environ.get(name, "") for name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY"))
    needed = {"TELEGRAM_BOT_TOKEN": token} | ({"ANTHROPIC_API_KEY": key} if cloud else {})
    if wrong := [name for name, value in needed.items() if len(value.split()) != 1 or not value.isascii()]:
        raise ConfigError(f"Set {' and '.join(wrong)} in {secrets_file}, as you got it and with nothing behind it.")
    return Config(path.parent, telegram_token=token, api_key=key, **settings)
