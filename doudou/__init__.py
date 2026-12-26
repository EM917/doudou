"""Doudou. This runs before any other part of it, because the Claude SDK reads the environment, some of it already when
it is imported. A line in some shell profile, meant for another program, could replace the owner's API key in every
request (ANTHROPIC_CUSTOM_HEADERS) or print whole conversations (ANTHROPIC_LOG). Only the key itself is left."""
import os

for name in [name for name in os.environ if name.startswith("ANTHROPIC_") and name != "ANTHROPIC_API_KEY"]:
    del os.environ[name]
