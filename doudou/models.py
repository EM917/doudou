"""The models the owner trusts. Every request that carries a conversation or a search is recorded before it leaves,
and its reply when all of it has arrived."""
import json
import threading
from concurrent import futures

import anthropic

from doudou.config import OLLAMA

# Where every cloud model gets its requests. It is written here and given to the client each time, because the SDK would
# else take it from ANTHROPIC_BASE_URL, and a line in some shell profile could send a conversation somewhere else.
CLAUDE_API = "https://api.anthropic.com"
MAX_TOKENS = 64_000
RETRIES = 2


class RunsElsewhere(Exception):
    pass


class Model:
    def __init__(self, name, config, store, tell):
        self.name, self.local, self.store, self.tell = name, name.startswith(OLLAMA), store, tell
        self.thread = threading.local()

        def record(request):  # called for each attempt, in the thread that makes it; if it fails, nothing is sent
            with store.lock:
                if self.thread.cancel.is_set():  # no retry after /stop, and no new record after /delete
                    raise InterruptedError
                body = json.loads(request.content)
                if "messages" in body:
                    self.thread.number = store.sent(name, request.url.host, body, self.thread.carries)
            request.extensions["trace"] = leaving

        def leaving(step, info):  # look again before the first byte: the record and the connection can take seconds
            if step.endswith("send_request_headers.started"):
                if self.thread.cancel.is_set():
                    raise InterruptedError
                self.thread.left |= info["request"].method != b"CONNECT"  # that one just asks the gateway for a way

        # No redirects, no tracing, and for a local model no proxy: each could take a conversation somewhere else.
        http = anthropic.DefaultHttpxClient(event_hooks={"request": [record]}, follow_redirects=False,
                                            trust_env=not self.local)
        key, address = ("ollama", config.ollama_url) if self.local else (config.api_key, CLAUDE_API)
        self.client = anthropic.Anthropic(api_key=key, base_url=address, http_client=http, max_retries=RETRIES,
                                          open_telemetry=False)
        self.host = self.client.base_url.host

    def ask(self, cancel, carries=(), **request):
        """Return the reply, or None as soon as `cancel` is set. The request has a thread of its own, so that /stop
        does not wait for a server that hangs. What such a thread still gets is dropped. `carries` is for the record:
        the calls whose results are in the request. An error gets `left`: whether any attempt began to go out."""
        reply = futures.Future()

        def work():
            self.thread.cancel, self.thread.carries, self.thread.left = cancel, carries, False
            try:
                message = self._ask(cancel, request)
                reply.set_result((message, self.thread.number))  # the last attempt is the one that was answered
            except Exception as error:
                error.left = self.thread.left
                reply.set_exception(error)

        threading.Thread(target=work, daemon=True).start()
        while not cancel.is_set():
            if futures.wait([reply], timeout=0.1).done and not cancel.is_set():  # else its error may be just the /stop
                return self.arrived(*reply.result())
        return None

    def arrived(self, message, number):
        """Record a reply and return it. This runs in the thread of the task, and /delete waits for that one."""
        if message and message.stop_reason:  # without a reason the server broke off, and this is just a piece
            try:
                self.store.received(number, message.to_dict(mode="json", warnings=False))
            except Exception as error:  # a full disk, or a file that something else has locked
                self.tell(f"The reply to request {number} could not be written to your records "
                          f"({type(error).__name__}). /export will not have it.")
        return message

    def _ask(self, cancel, request):
        name, extra = self.name.removeprefix(OLLAMA), {}
        if self.local:  # Ollama can hand a model on to its cloud under any name, so ask it. This holds only the name.
            details = self.client.post("/api/show", body={"model": name}, cast_to=object)
            if details.get("remote_host") or details.get("remote_model"):
                raise RunsElsewhere
        else:
            extra = {"cache_control": {"type": "ephemeral"}}
        # The Claude API can fall back to another model when one declines. That stays off: the owner picked this one.
        with self.client.messages.stream(model=name, max_tokens=MAX_TOKENS, **extra, **request) as stream:
            for _ in stream:
                if cancel.is_set():
                    return None
            reply = stream.get_final_message()
        if not all(isinstance(block.input, dict) for block in reply.content
                   if block.type in ("tool_use", "server_tool_use")):
            raise ValueError
        # This fails on half a character, which could not be logged, shown or sent back. A warning would print a part of
        # what the model sent, and /delete cannot erase that.
        reply.to_json(warnings=False)
        return reply
