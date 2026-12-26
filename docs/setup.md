# Other ways to set Doudou up

The [Quick start](../README.md#quick-start) is for Docker on your own computer, with Claude. This page has what is different for a local model, for a rented server and without Docker.

## With Ollama

Ollama has to run on the same computer as Doudou. A small rented server has too little memory for most local models, so a cheap server means Claude.

```bash
ollama pull qwen3.5:4b
```

Then write this in `config.toml`:

```toml
models = ["ollama/qwen3.5:4b"]
local_only = true
```

That's the model I've tried, and it makes [mistakes](../README.md#limits). Another one has to be able to use tools.

- **Context.** Ollama's usual context is short on most home machines, and its docs [advise 64000 tokens for agents](https://docs.ollama.com/context-length): `OLLAMA_CONTEXT_LENGTH=64000 ollama serve`.
- **Another port than 11434.** Set `ollama_url`, in Docker for example to `"http://host.docker.internal:11435"`. There, change both numbers at the end of the gateway's `command` in `compose.yaml` too.
- **Docker on Linux.** Ollama has to listen on Docker's own address, usually `OLLAMA_HOST=172.17.0.1` ([where to set it](https://docs.ollama.com/faq)). Don't use `0.0.0.0` on a rented server: that can open Ollama to the internet.
- **Ollama's cloud.** Ollama can pass requests on to models in its own cloud. Doudou refuses those by name, and asks Ollama about the model before each request. To switch them off in Ollama itself, set `OLLAMA_NO_CLOUD=1`.

With a local model there's no web search, because the question would go to Anthropic.

## On a rented server

I haven't run Doudou on a server yet. These steps come from the setup on my Mac.

A server stays on, so Doudou can answer when your laptop is closed. The catch: the hosting company can read its disk, including your files, your records and your keys. If that bothers you, use a machine at home that stays on.

Take a server with Linux. Log in as a normal user who [may use Docker](https://docs.docker.com/engine/install/linux-postinstall/), not as root, and follow the Quick start there. In step 4, start Doudou in the background:

```bash
echo "DOUDOU_UID=$(id -u)" > .env
docker compose up --build --detach
docker compose logs --follow daemon
```

- The last command shows what the daemon prints, such as the user id for step 5.
- If Doudou crashes, Docker starts it again, and it says so on the phone. It should also come back after a reboot if Docker starts at boot, but I haven't tested that. What was waiting for your tap is denied then.
- No port has to be open for it. Doudou asks Telegram for new messages, and nothing calls in.
- Copy the files it may work on into `workspace/`. It doesn't see the ones on your computer.
- `docker compose down` stops it. Your files, records and settings stay in the folder.
- Guard the login to the server. Whoever has it can read everything there and loosen the settings, and a user who may use Docker can do what root can.

## Without Docker

The model has no commands then, because one could reach all your files and the network. Reading, writing with a card, `/undo`, `private/`, search and reminders work.

Check `python3 --version`: it has to say 3.11 or newer, and the one that comes with macOS can be older. Do steps 1 to 3 of the Quick start. Then use two terminals, both in Doudou's folder:

```bash
python3 -m venv ~/.venvs/doudou && ~/.venvs/doudou/bin/pip install -r requirements.txt
~/.venvs/doudou/bin/python doudou/runner.py workspace run/runner.sock
```

This one says `runner: ready`. The other says `daemon: polling Telegram`:

```bash
~/.venvs/doudou/bin/python -m doudou.daemon
```

If it prints `CERTIFICATE_VERIFY_FAILED` on a Mac, your Python has no list of certificates yet. For Python from python.org, run its `Install Certificates.command` once.

No containers keep the parts of Doudou apart here, and the daemon can connect to any host. The runner still opens nothing outside of the workspace, but here that's a check in its own program, with nothing behind it.

After an upgrade with `git pull`, run the `pip install` line again and restart both programs.

## Update the pinned versions

The Python packages and the Python image are pinned, with hashes. To update them:

1. Run the command at the top of `requirements.txt` with `--upgrade` added. It needs [uv](https://docs.astral.sh/uv/).
2. Run `docker buildx imagetools inspect python:3.13-slim --format '{{.Manifest.Digest}}'`, and copy the digest that it prints into the `Dockerfile`.
3. Run the tests.
