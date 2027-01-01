"""The tools: what the model is told about them, the input check, and the call to the runner."""
import json
import socket
import sys
import time

from doudou import config

COMMAND_BYTES = 131_071  # most that Linux takes for one argument
RUNNER_SECONDS = 15  # how long to try to reach the runner. Docker starts it again in less, if it ended


def _tool(name, description, **arguments):
    properties = {key: {"type": "string", "description": text} for key, text in arguments.items()}
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": properties,
                             "required": list(arguments), "additionalProperties": False}}


PATH = "Path relative to the workspace."
TOOLS = [
    _tool("read_file", "Read a text file in the workspace. Long files are cut, with a note.", path=PATH),
    _tool("write_file", "Write a whole text file in the workspace, replacing what is there and creating missing "
          "folders. The owner sees a diff and must approve it.", path=PATH, content="The complete new content."),
    _tool("run_command", "Run one shell command with /bin/sh on a copy of a folder. The owner sees the command and "
          "must approve it. If it changed files in the copy, the owner sees all changes and keeps all or none of "
          "them; until then the workspace is as before, and the next command starts from the workspace again. So put "
          "all steps of one job into one command, and test the result in it. It has Python 3.13 and the usual small "
          "tools of Debian, but no git, no network and no input, and it is ended after two minutes. The copy has no "
          "links, no .git and no private/, and links are not kept.",
          command="The shell command. It starts at the top of the workspace, so paths are as for read_file.",
          folder="The folder that it needs, like notes, or . for the whole workspace. It sees nothing outside of it."),
    _tool("web_search", "Look something up on the web, or read a public page whose address is in the question. What "
          "does the search sees only this question: no file, and nothing of this conversation. Leave private details "
          "out. The owner must approve a question with a web address in it, so put one in only to have that page read.",
          question="A question that stands on its own."),
    _tool("plan", "Set a reminder or a request for later, when the owner asks for one. A message is sent to the owner "
          "at that time as it is, and no model runs. A request goes to the model at that time as if the owner had sent "
          "it, in a new conversation, so write one that stands on its own. First read each file that the request will "
          "need, so that no card waits for the owner at that time. The owner must approve a request.",
          at="The time on the owner's clock, like 2026-12-24 15:00. If it repeats, the time to begin.",
          repeat="once, daily, weekdays (Monday to Friday) or weekly.", kind="message or request.",
          text="The text of the message or the request."),
    _tool("read_feed", "Read posts or items from an outside source through the host bridge on this computer, such as "
          "reddit or x. Use source=\"list\" and query=\"\" to see what sources and presets the bridge offers. Leave "
          "private details out of query. One that is longer than 120 characters waits until the "
          "owner has tapped Approve. Addresses of up to 4 posts do not count, but a title at their end does. "
          "In a planned request a longer one does not run.",
          source="Which source to read, like reddit, x or list.",
          query="What to look for there, like a subreddit, search words, one or more space-separated post URLs, or "
          "empty for the default digest."),
    _tool("send_post", "Prepare and send a post through the host bridge on this computer, such as xiaohongshu. When "
          "the bridge renders card images, the owner sees those preview images on the phone ahead of the Approve card, "
          "and nothing is posted until the owner taps Approve. /undo cannot take back a post that was sent.",
          target="Where to post, like xiaohongshu, xiaohongshu:dark or xiaohongshu:public.",
          title="The title of the post, or empty if the target takes none. Keep Xiaohongshu titles to 20 characters.",
          content="The body of the post. For slide cards, separate slides with a line holding --- alone, followed by "
          "a line holding ===caption=== and the caption and #tags below it (or plain text if one slide is enough)."),
]


def tools_for(model, bridge=False):
    """A search goes to Anthropic, so a conversation with a local model has none. Without Docker there is no place
    where a command could do no harm, so then there are none. Feed and post tools appear only with a host bridge."""
    return [tool for tool in TOOLS if not (model.local and tool["name"] == "web_search"
                                           or tool["name"] == "run_command" and not config.IN_DOCKER
                                           or tool["name"] in ("read_feed", "send_post") and not bridge)]


def problem_with(name, args, tools):
    """Why this call cannot be used, or None. The model's input is not trusted to match the schema."""
    schema = next((tool["input_schema"] for tool in tools if tool["name"] == name), None)
    if schema is None:
        return f"There is no tool named {name}."
    if not isinstance(args, dict) or args.keys() != set(schema["required"]):
        return f"{name} takes exactly these arguments: {', '.join(schema['required'])}."
    if not all(isinstance(value, str) for value in args.values()):
        return f"Every argument of {name} must be a string."
    if name == "run_command" and "\0" in args["command"]:
        return "The command holds a NUL character, and the shell takes none."
    if name == "run_command" and len(args["command"].encode()) > COMMAND_BYTES:
        return f"The command is too long. It can have {COMMAND_BYTES} bytes at most. Use write_file for a large text."
    return None


NO_RUNNER = {"ok": False, "text": "The runner is not reachable. Nothing ran."}


def call_runner(path, payload, cancel):
    """Send one request to the runner and wait. Setting `cancel` hangs up, and the runner then kills the command.
    `ok` is None if the call may have happened, in part or in full."""
    if cancel.is_set():
        return {"ok": False, "text": "Stopped by the owner. Nothing ran."}
    with socket.socket(socket.AF_UNIX) as runner:
        end = time.monotonic() + RUNNER_SECONDS
        while True:
            try:
                runner.connect(str(path))
                break
            except OSError as error:  # it can run and still be out of reach, because the path of a socket has a limit
                if time.monotonic() > end or cancel.wait(0.2):
                    print(f"daemon: cannot reach the runner at {path}: {error}", file=sys.stderr, flush=True)
                    return NO_RUNNER
        try:
            runner.sendall(payload + b"\n")
            runner.settimeout(0.2)
            reply = bytearray()
            while not reply.endswith(b"\n"):
                if cancel.is_set():
                    return {"ok": None, "text": "Stopped by the owner while it ran. Part of it may have happened."}
                try:
                    chunk = runner.recv(65536)
                except TimeoutError:
                    continue
                if not chunk:
                    raise ConnectionError
                reply += chunk
        except OSError:
            return {"ok": None, "text": "The runner went away. Part of the call may have happened."}
    return json.loads(reply)
