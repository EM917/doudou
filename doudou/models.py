"""The models the owner trusts. Every request that carries a conversation is recorded before it leaves."""
import json

import anthropic

from doudou.config import OLLAMA

MAX_TOKENS = 64_000
RETRIES = 2


class Model:
    def __init__(self, name, config, store):
        self.name, self.local = name, name.startswith(OLLAMA)

        def record(request):  # called for each attempt; if it fails, the request is not sent
            body = json.loads(request.content)
            if "messages" in body:
                store.sent(name, request.url.host, body)

        # No redirects, and for a local model no proxy: either could take a conversation somewhere else.
        http = anthropic.DefaultHttpxClient(event_hooks={"request": [record]}, follow_redirects=False,
                                            trust_env=not self.local)
        server = {"api_key": "ollama", "base_url": config.ollama_url} if self.local else {"api_key": config.api_key}
        self.client = anthropic.Anthropic(http_client=http, max_retries=RETRIES, **server)
        self.host = self.client.base_url.host

    def runs_elsewhere(self):
        """Ollama can hand a model on to its cloud under any name, so ask it. The question holds only the name."""
        if not self.local:
            return False
        details = self.client.post("/api/show", body={"model": self.name.removeprefix(OLLAMA)}, cast_to=object)
        return bool(details.get("remote_host") or details.get("remote_model"))

    def stream(self, **request):
        # The Claude API can fall back to another model when one declines. That stays off: the owner picked this one.
        extra = {} if self.local else {"cache_control": {"type": "ephemeral"}}
        return self.client.messages.stream(model=self.name.removeprefix(OLLAMA), max_tokens=MAX_TOKENS,
                                           **extra, **request)
