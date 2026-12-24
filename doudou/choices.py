"""What the owner chose on the phone: a model from the list, and stricter tool settings.

Both outlive a restart and /delete, so neither can loosen a tool. Someone at
the computer can, by deleting phone.json. So can an approved command, unless
the runner is in its container. The model is in model.json, so that deleting
phone.json does not send the next planned request to another one.
"""
import json
import os
from contextlib import suppress

from doudou.config import LEVELS, OLLAMA, ConfigError


class Choices:
    def __init__(self, config):
        self.config, self.model, self.tools = config, config.models[0], {}
        self.model_file, self.tools_file = config.data / "model.json", config.data / "phone.json"
        self.move_model()
        if self.model_file.exists():
            try:
                model = json.loads(self.model_file.read_text())["model"]
                if type(model) is not str:
                    raise ValueError
            except (ValueError, KeyError, TypeError):
                raise ConfigError(f"{self.model_file} is damaged. If you delete it, the model is the first in "
                                  f"config.toml again: {self.model}.") from None
            if model in config.models:
                self.model = model
            elif model.startswith(OLLAMA) and not self.model.startswith(OLLAMA):  # planned requests would go there
                raise ConfigError(f"You used {model}, and it is not in config.toml any more. Put the model that you "
                                  f"want at the top of the list there, and delete {self.model_file}.")
        if self.tools_file.exists():
            try:
                saved = json.loads(self.tools_file.read_text())["tools"]
                self.tools = {name: LEVELS[name][LEVELS[name].index(level)] for name, level in saved.items()}
            except (ValueError, KeyError, TypeError, AttributeError):
                raise ConfigError(f"{self.tools_file} is damaged. If you delete it, all limits set on the phone are "
                                  f"gone, and the model is {self.model}.") from None

    def move_model(self):
        """phone.json held the model too once. Take it out at the start, because the owner may delete that file next."""
        with suppress(FileNotFoundError, ValueError):  # __init__ says so if it is damaged
            saved = json.loads(self.tools_file.read_text())
            if isinstance(saved, dict) and "model" in saved:  # in this order, so that a crash does not lose it
                replace_file(self.model_file, {"model": saved.pop("model")})
                replace_file(self.tools_file, saved)

    def level(self, tool):
        """The stricter of the two settings, in config.toml and on the phone."""
        return max(self.config.tools[tool], self.tools.get(tool, LEVELS[tool][0]), key=LEVELS[tool].index)

    def tighten(self, tool, level):
        """Return False, and change nothing, if this would loosen the tool."""
        if LEVELS[tool].index(level) < LEVELS[tool].index(self.level(tool)):
            return False
        tools = {**self.tools, tool: level}
        replace_file(self.tools_file, {"tools": tools})  # then the setting: a restart brings back what the phone shows
        self.tools = tools
        return True

    def pick(self, model):
        replace_file(self.model_file, {"model": model})
        self.model = model


def replace_file(path, value):
    """Write a file for this user alone, and swap it in with one step: a crash leaves the old one or the new one.
    Then wait until the disk has it, so that a power cut does not bring the old one back."""
    draft = path.with_suffix(".new")
    with open(draft, "w") as file:
        file.write(json.dumps(value))
        file.flush()
        os.fsync(file.fileno())
    draft.chmod(0o600)
    os.replace(draft, path)
    folder = os.open(path.parent, os.O_RDONLY)
    with suppress(OSError):  # some file systems cannot do this for a folder
        os.fsync(folder)
    os.close(folder)
