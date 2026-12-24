"""What the owner chose on the phone: a model from the list, and stricter tool settings.

The file outlives a restart and /delete, so neither can loosen a tool. Someone
at the computer can, by deleting the file. So can an approved command, unless
the runner is in its container.
"""
import json
import os
from contextlib import suppress

from doudou.config import LEVELS, ConfigError


class Choices:
    def __init__(self, config):
        self.config, self.path = config, config.data / "phone.json"
        self.model, self.tools = config.models[0], {}
        if self.path.exists():
            try:
                saved = json.loads(self.path.read_text())
                self.tools = {name: LEVELS[name][LEVELS[name].index(level)] for name, level in saved["tools"].items()}
                if saved["model"] in config.models:
                    self.model = saved["model"]
            except (ValueError, KeyError, TypeError, AttributeError):
                raise ConfigError(f"{self.path} is damaged. Delete it to go back to config.toml.") from None

    def level(self, tool):
        """The stricter of the two settings, in config.toml and on the phone."""
        return max(self.config.tools[tool], self.tools.get(tool, LEVELS[tool][0]), key=LEVELS[tool].index)

    def tighten(self, tool, level):
        """Return False, and change nothing, if this would loosen the tool."""
        if LEVELS[tool].index(level) < LEVELS[tool].index(self.level(tool)):
            return False
        self.save(self.model, {**self.tools, tool: level})
        return True

    def pick(self, model):
        self.save(model, self.tools)

    def save(self, model, tools):
        """Change the file, then the setting: what the phone shows is what a restart brings back."""
        replace_file(self.path, {"model": model, "tools": tools})
        self.model, self.tools = model, tools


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
