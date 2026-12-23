"""Settings from config.toml, secrets from the environment or secrets.env. Any problem stops the start."""
import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    home: Path  # the folder of config.toml; the log and the runner socket live below it
    allowed_user_id: int
    model: str
    approval_timeout_seconds: int
    telegram_token: str = field(repr=False)
    api_key: str = field(repr=False)

    @property
    def log(self):
        return self.home / "data" / "log.db"

    @property
    def socket(self):
        return self.home / "run" / "runner.sock"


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
    expected = {"allowed_user_id": int, "model": str, "approval_timeout_seconds": int}
    for name, kind in expected.items():
        if type(settings.get(name)) is not kind or not settings[name] or (kind is int and settings[name] < 0):
            raise ConfigError(f"{path}: {name} is missing or not valid.")
    if unknown := settings.keys() - expected.keys():
        raise ConfigError(f"{path}: unknown setting {', '.join(sorted(unknown))}.")

    secrets = {}
    secrets_file = path.parent / "secrets.env"
    if secrets_file.exists():
        for line in read_own_file(secrets_file).splitlines():
            name, _, value = line.partition("=")
            secrets[name.strip()] = value.strip()
    token, key = (os.environ.get(name) or secrets.get(name) for name in ("TELEGRAM_BOT_TOKEN", "ANTHROPIC_API_KEY"))
    if not token or not key:
        raise ConfigError(f"Set TELEGRAM_BOT_TOKEN and ANTHROPIC_API_KEY in the environment or in {secrets_file}.")
    return Config(path.parent, **settings, telegram_token=token, api_key=key)
