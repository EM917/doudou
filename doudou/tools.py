"""The five tools: what the model is told about them, the input check, and the call to the runner."""
import json
import socket
import sys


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
    _tool("run_command", "Run one shell command in the workspace with /bin/sh. There is no input and a time limit of "
          "two minutes. The owner sees the exact command and must approve it.", command="The shell command."),
    _tool("web_search", "Look something up on the web, or read a public page whose address is in the question. What "
          "does the search sees only this question: no file, and nothing of this conversation. Leave private details "
          "out. The owner must approve a question with a web address in it, so put one in only to have that page read.",
          question="A question that stands on its own."),
    _tool("plan", "Set a reminder or a request for later, when the owner asks for one. A message is sent to the owner "
          "at that time as it is, and no model runs. A request goes to the model at that time as if the owner had sent "
          "it, in a new conversation, so write one that stands on its own. The owner must approve a request.",
          at="The time on the owner's clock, like 2026-12-24 15:00. If it repeats, the time to begin.",
          repeat="once, daily, weekdays (Monday to Friday) or weekly.", kind="message or request.",
          text="The text of the message or the request."),
]


def tools_for(model):
    """A search goes to Anthropic, so a conversation with a local model has none."""
    return [tool for tool in TOOLS if not (model.local and tool["name"] == "web_search")]


def problem_with(name, args, tools):
    """Why this call cannot be used, or None. The model's input is not trusted to match the schema."""
    schema = next((tool["input_schema"] for tool in tools if tool["name"] == name), None)
    if schema is None:
        return f"There is no tool named {name}."
    if not isinstance(args, dict) or args.keys() != set(schema["required"]):
        return f"{name} takes exactly these arguments: {', '.join(schema['required'])}."
    if not all(isinstance(value, str) for value in args.values()):
        return f"Every argument of {name} must be a string."
    return None


NO_RUNNER = {"ok": False, "text": "The runner is not reachable. Nothing ran."}


def call_runner(path, payload, cancel):
    """Send one request to the runner and wait. Setting `cancel` hangs up, and the runner then kills the command.
    `ok` is None if the call may have happened, in part or in full."""
    if cancel.is_set():
        return {"ok": False, "text": "Stopped by the owner. Nothing ran."}
    with socket.socket(socket.AF_UNIX) as runner:
        try:
            runner.connect(str(path))
        except OSError as error:  # it can run and still be out of reach, because the path of a socket has a limit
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
