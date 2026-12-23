"""The three tools: what the model is told, the input check, and the call to the runner."""
import json
import socket

READS = {"read_file"}  # every tool that is not listed here asks the owner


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
]


def problem_with(name, args):
    """Why this call cannot be used, or None. The model's input is not trusted to match the schema."""
    schema = next((tool["input_schema"] for tool in TOOLS if tool["name"] == name), None)
    if schema is None:
        return f"There is no tool named {name}."
    if not isinstance(args, dict) or args.keys() != set(schema["required"]):
        return f"{name} takes exactly these arguments: {', '.join(schema['required'])}."
    if not all(isinstance(value, str) for value in args.values()):
        return f"Every argument of {name} must be a string."
    return None


def call_runner(path, payload, cancel):
    """Send one request to the runner and wait. Setting `cancel` hangs up, and the runner then kills the command."""
    if cancel.is_set():
        return {"ok": False, "text": "Stopped by the owner. Nothing ran."}
    with socket.socket(socket.AF_UNIX) as runner:
        try:
            runner.connect(str(path))
        except OSError:
            return {"ok": False, "text": "The runner is not reachable. Nothing ran."}
        try:
            runner.sendall(payload + b"\n")
            runner.settimeout(0.2)
            reply = bytearray()
            while not reply.endswith(b"\n"):
                if cancel.is_set():
                    return {"ok": False, "text": "Stopped by the owner while it ran. Part of it may have happened."}
                try:
                    chunk = runner.recv(65536)
                except TimeoutError:
                    continue
                if not chunk:
                    raise ConnectionError
                reply += chunk
        except OSError:
            return {"ok": False, "text": "The runner went away. Part of the call may have happened."}
    return json.loads(reply)
