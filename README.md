# Doudou

Run an agent on your own machine from your phone. No file is changed and no command runs until you approve the exact call.

You stay in control of your agent and your data. You choose the model (Claude, or a local one through Ollama), what each tool may do, and where it runs: your own computer, a machine at home or a rented server. Every tool call and every request to a model is written down on that machine, where you can read it, export it or erase it.

**Status:** v2 is in development. v1 ran on a small VPS and has been shut down. v2 has been tested against stand-ins for Telegram and the model servers. It has also been run in Docker on a Mac with a real local model (`qwen3.5:4b` in Ollama) and the stand-in for Telegram. It has not yet been run with a real bot, with Claude or on a rented server.

## Why

An AI agent can help while you are away from your computer: find a date in your notes, update a list, run a script. For that it needs your files. So it matters who keeps your data and who controls the agent.

Large companies now offer such agents. Many of them run in the cloud, on computers that the company manages, as [Meta's Muse does](https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/). Your data is kept there. In the setup that Muse launched with, Meta [says](https://muse.ai/blog/security-and-safety-for-ai-agents-our-approach-with-muse) it can still access that data when needed to support, secure or operate the service. Meta also describes [a Confidential VM](https://www.meta.com/help/superintelligence/947796291517569/), where it says it cannot see your conversations and files, with a few exceptions.

Doudou runs on a machine you control. It has fewer features than the big products, but you get:

- **Data ownership:** your files and the agent's records are on the machine you choose. You can export or erase the records.
- **Privacy:** you choose which model gets your data. With a local model, no AI company sees it. Messages pass through Telegram.
- **Transparency:** every tool call is logged before it runs. You can read the log on your phone.
- **User control:** you choose the model, the machine and what each tool may do. Every file change and command waits for your tap.

Every AI app I tried also forgot me. So Doudou is told to read `ABOUT.md`, a file you write about yourself and put in the workspace folder, when a conversation starts.

v1 ran with `--dangerously-skip-permissions`, so it never asked. Its `CLAUDE.md` rules were a reminder, not a boundary. It could read its own bot token. v2 asks, and runs approved calls in a separate process that is not given the keys.

## What you see on the phone

You send "I called the bank. Tick it off and count the lines." Reading `today.md` does not ask, by default. Changing it does:

```
#2 Approve this call?
Tool: write_file
Path: "today.md"
Writes to: "today.md" (file exists)
Model: ollama/qwen3.5:9b at 127.0.0.1
Digest: e23f5b44ce17
No answer in 300 seconds means no.
| --- now
| +++ after
| @@ -1,4 +1,4 @@
|  # Today
| -- [ ] call the bank
| +- [x] call the bank
|  - [ ] buy milk
|  
(end)

        [ Approve ]   [ Deny ]
```

You tap Approve, and the file is written. Then a card asks for `wc -l today.md`. You tap Deny:

```
#3 denied by the owner. Nothing ran.
```

The `|` marks what is quoted from the call, and a message with the model's own words starts with the model's name. So neither can pass for a message from Doudou. Both texts above come from a run against the stand-in servers in `tests/`.

| Command | What it does |
|---|---|
| `/start` | begins a new conversation |
| `/stop` | cancels the current task and denies anything pending |
| `/log`, `/log 12` | shows the last tool calls, or one in full |
| `/sent`, `/sent 12` | shows the last requests to a model, or one in full |
| `/model`, `/model 2` | shows the models you trust, or switches |
| `/tools`, `/tools read_file ask` | shows what each tool may do, or makes one stricter |
| `/export` | writes your records to a folder on the computer |
| `/delete` | erases your records, after you confirm |

## Four promises

Each one has tests behind it, and a way to check it by hand.

### Data ownership

**Promise.** The log and the record of requests are kept in `data/` on your machine. `/export` writes them out as JSON. It goes to a folder on the computer, not through Telegram. `/delete` removes them after you tap Erase.

**Check it.** Run `/export` and open the files in `data/exports/` (with Docker, the phone shows that folder as `/doudou/data/exports/`). Run `/delete`, then search the rest of `data/` for something you said. Tests: `tests/test_records.py`.

**Limit.** Copies held by Telegram and by a cloud model's provider are out of reach. `/delete` keeps your workspace files, your earlier exports and your tool settings. A reply is in the records once a later request contains it. The last one in a conversation, or one that was cut off, is not there; you have it in Telegram.

### Privacy

**Promise.** You decide who sees your data. List local models alone, set `local_only = true`, and no AI company gets your conversation: with a cloud model in the list, Doudou refuses to start. Switching the model starts a new conversation, so a cloud model does not get the one you had with a local model. In Docker, the daemon can connect only to Telegram, the Claude API and Ollama on this computer.

**Check it.** Set `local_only = true` with a `claude-...` model in the list and start the daemon. It stops and names the model. In Docker, run `docker compose exec daemon python -c 'from urllib.request import urlopen; urlopen("https://example.com")'`: it ends with `403 Forbidden`, and `docker compose logs gateway` names the host. Tests: `tests/test_choices.py`, `tests/test_gateway.py`, `tests/check_containers.sh`.

**Limit.** Your messages still go through Telegram, and [bot chats are not end-to-end encrypted](https://telegram.org/privacy). With a cloud model, the provider sees the conversation and the files the agent reads. The workspace is shared by all models: after a switch, the new one can read the same files, also those that the old one wrote. Without Docker, the daemon can connect to any host. With Docker, a bad package in the daemon could still send data out through Telegram, the Claude API or Ollama, which can connect to other hosts to fetch a model.

### Transparency

**Promise.** Every tool call is logged before it runs, then your decision, the result and the times. Every request that carries your conversation to a model is recorded before it leaves, with the model's name and the address it went to.

**Check it.** `/log` and `/sent` on the phone, or open `data/log.db` with `sqlite3`. The tests compare the record with what the stand-in model server received, request by request. Tests: `tests/test_log.py`, `tests/test_records.py`.

**Limit.** You cannot see what a model provider does with a request after it arrives.

### User control

**Promise.** Writing a file and running a command always wait for your tap. There is no setting that skips it. What runs is, byte for byte, what the card showed (for an existing file, as a diff), and one tap approves one call. Deny, no answer, a restart, or a tap by someone else all mean that nothing runs. If a call is too long for one message, you get the full text as a file.

You also set each tool in `config.toml`:

| Tool | Settings | Default |
|---|---|---|
| read a file | `log`, `ask`, `off` | `log`: runs without asking, and is logged |
| write a file | `ask`, `off` | `ask` |
| run a command | `ask`, `off` | `ask` |

The phone can make a tool stricter, never looser. To loosen one you have to be logged in to the machine that Doudou runs on: edit `config.toml`, delete `data/phone.json` and restart.

**Check it.** Ask for `touch hello.txt`, tap Deny, and look in the workspace folder: no file. `/log` says "denied by the owner, not run". Tests: `tests/test_approval.py`, `tests/test_choices.py`, `tests/test_runner.py`.

**Limit.** Reads do not ask by default, and what is read goes to the model you chose. An approved command can do anything that the runner's user can do, also to Doudou. It can leave a program running that outlives the time limit and `/stop`, or that answers in place of the runner, so that later cards and results are wrong. Without Docker it can also change the settings above. Read the card before you tap.

## Who sees what

| | Telegram | A cloud model's provider | Your machine |
|---|---|---|---|
| Your messages and the replies | yes | yes | yes |
| File contents | when a card, a reply, `/log` or `/sent` shows them | when the agent reads the file | yes |
| Commands and file changes | yes, on the card | yes, the model wrote them | yes |
| Command output | when a reply, `/log` or `/sent` shows it | yes | yes |
| The log and the record of requests | what `/log` and `/sent` show | no | yes |
| Bot token | yes, it is their token | no | the daemon; without Docker, also an approved command |
| API key | no | yes, it is their key | the daemon; without Docker, also an approved command |

On a rented server, the hosting company can also reach what the last column lists.

With an `ollama/...` model, the middle column is empty: requests go to Ollama on your machine. Telegram keeps cloud chats on its servers. For the Claude API, see [how long Anthropic keeps data](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention).

## How it is built

```
phone, Telegram
      |
      v
+-- your machine ---------------------------------------------+
|  daemon: secrets, records, approvals                        | ---> the model you chose
|      |  passes on reads, and the bytes you approved         |      (Claude, or Ollama here)
|      v                                                      |
|  runner: the workspace folder; no secrets, and no network   |
|          when it runs in its container                      |
+-------------------------------------------------------------+
```

In Docker there is a third container, the gateway. The daemon has no other way out, and the gateway connects it only to the addresses listed in `compose.yaml`. It has no secrets. It cannot read what goes to Telegram and Claude, because the daemon encrypts that for them. What goes to Ollama it could read.

The program is in `doudou/`, small enough for one person to read in one go. Start with `gate.py` (the approval), `agent.py` (the loop) and `runner.py` (what touches your files).

## Where to run it

| | It answers | Who holds your files and records |
|---|---|---|
| Your own computer | while it is on and awake | you |
| A machine at home that stays on | all the time | you |
| A rented server | all the time | you, on a disk of the hosting company |

v1 ran on a rented server, and v2 can too. You still choose the model, approve each change and hold the records. But the agent works on the files that you copy to the server, not on the ones on your computer, and the hosting company could read the disk, with your keys on it. A small server also has too little memory for most local models. If you do not want a hosting company to hold your files, use a machine of your own.

## Quick start

You need macOS or Linux, a Telegram account, and either a [Claude API key](https://platform.claude.com/) or [Ollama](https://ollama.com/). You also need [Docker with Compose](https://docs.docker.com/engine/install/) (Docker 28 or newer), or Python 3.11 or newer to run without it.

1. In Telegram, send `/newbot` to [@BotFather](https://t.me/BotFather) and keep the token. If you want to use a bot that you ran with v1, send `/revoke` instead and take the new token. Do not reuse the old one: the v1 agent could read it.
2. Get the code and make your settings:

   ```bash
   git clone https://github.com/EM917/doudou && cd doudou
   cp config.example.toml config.toml
   cp secrets.env.example secrets.env
   chmod 600 config.toml secrets.env
   mkdir -p workspace run data
   ```

3. Put the token, and the API key if you use Claude, in `secrets.env`. List your models in `config.toml`, and set `allowed_user_id = 1` for now.
4. Start it, in one of the ways below.
5. Send your bot a message. The daemon prints `dropped an update from user id ...`. Set `allowed_user_id` to that number and restart.

**With Docker** (recommended). The runner gets no network, no secrets and no view of the log. The daemon reaches Telegram, the Claude API and Ollama on this computer, and nothing else.

```bash
echo "DOUDOU_UID=$(id -u)" > .env
docker compose up --build
```

Doudou stops when this command ends. Add `--detach` to keep it running in the background.

**On a rented server.** Use Docker, on Linux. Log in as a normal user who [may use Docker](https://docs.docker.com/engine/install/linux-postinstall/), not as root. Do steps 1 to 3 there, and start Doudou in the background:

```bash
echo "DOUDOU_UID=$(id -u)" > .env
docker compose up --build --detach
docker compose logs --follow daemon
```

- The last command shows what the daemon prints, such as the user id for step 5. After a change in `config.toml`, run `docker compose restart daemon`.
- Doudou comes back after a crash or a reboot, and tells you so on the phone. What was waiting for your approval is then denied.
- No port has to be open for it: Doudou asks Telegram for new messages, and nothing calls in.
- Copy the files it may work on into `workspace/`. An approved command sees that folder and not the rest of the server.
- `docker compose down` stops it. Your files, records and settings stay in the folder.
- Guard the login to the server. Whoever has it can read everything there and loosen the settings, and a user who may use Docker can do what root can.

**Without Docker.** Use two terminals, both in the repo folder:

```bash
python3 -m venv ~/.venvs/doudou && ~/.venvs/doudou/bin/pip install -r requirements.txt
~/.venvs/doudou/bin/python doudou/runner.py workspace run/runner.sock
```

```bash
~/.venvs/doudou/bin/python -m doudou.daemon
```

Run like this, an approved command runs as you, with your network. It can read and change any file you can, including `secrets.env`, `config.toml`, the log and the tool settings. The card is then the one thing in between.

**With Ollama.** Pull a model that can use tools and list it as `"ollama/<name>"`. In Docker, also set `ollama_url = "http://host.docker.internal:11434"`. For another port, also change both numbers at the end of the gateway's `command` in `compose.yaml`. On Linux, Ollama then has to listen on Docker's own address, usually `OLLAMA_HOST=172.17.0.1` ([where to set it](https://docs.ollama.com/faq)). Do not use `0.0.0.0` on a rented server: that can open Ollama to the internet. Ollama's default context is short on most home machines, and [its docs advise 64000 tokens for agents](https://docs.ollama.com/context-length): `OLLAMA_CONTEXT_LENGTH=64000 ollama serve`. Ollama can also pass requests on to its own cloud models. Doudou refuses those by name and asks Ollama before each request; to switch them off in Ollama itself, set `OLLAMA_NO_CLOUD=1`.

## Tests

```bash
~/.venvs/doudou/bin/pip install pytest
~/.venvs/doudou/bin/python -m pytest tests
```

They run the real daemon and a real runner between a fake Telegram and fake model servers on localhost. `tests/check_containers.sh` checks the container setup and needs Docker.

The Python packages and the Python image are pinned to exact versions, with hashes. So updates, security fixes too, come only when someone updates the lists and runs the tests. To do that, run the command at the top of `requirements.txt` with `--upgrade` added (it needs [uv](https://docs.astral.sh/uv/)), and copy the digest that `docker buildx imagetools inspect python:3.13-slim --format '{{.Manifest.Digest}}'` prints into the `Dockerfile`.

## Limits

- One owner, one task at a time, text messages. No web search, voice or schedules.
- The conversation is kept in memory. A restart begins a new one, and so does `/start`.
- Text in a file or in command output can try to talk the model into something. The gate stops what follows from becoming a change or a command. It does not stop the model from reading more files, unless you set `read_file` to `ask`.
- Whoever controls your Telegram account can approve calls, read the chat and erase the records. Turn on two-step verification there.
- Small local models make mistakes. Asked to change one line, `qwen3.5:4b` sometimes wanted to replace the whole file with that line. It is now told to keep the rest, and did so in the tries since then. The card shows what a change would remove, so read it.
- A command is stopped after two minutes.
- Forwarded messages are not read, because someone else wrote them.

## Similar projects

Asking for approval on a phone is not new. These do more than Doudou, and may suit you better:

- [OpenClaw](https://github.com/openclaw/openclaw) is a large assistant with many channels and local models. It has [approvals for commands](https://docs.openclaw.ai/tools/exec-approvals), also through Telegram; asking is off by default.
- [Wirken](https://github.com/gebruder/wirken) logs each tool call in a hash-chained log before it runs, runs shell commands in a container without network, and works with Ollama and many chat apps.
- [AgentVault](https://github.com/aashish254/agentvault) wraps an agent you already use, such as Claude Code. It has phone approvals, a signed log you can verify and a network proxy.
- Anthropic's [Telegram plugin for Claude Code](https://code.claude.com/docs/en/channels) sends permission prompts to your phone, and gives you all of Claude Code.

Doudou has fewer features than any of them, and its log is not hash-chained or signed. What it offers instead is size: one person can read all of it, and each promise above names its tests.

## v1

The scripts for v1 are in [`v1/`](v1/), with the issues found in them. The fixes came after the shutdown and never ran on a server.

MIT License. See [LICENSE](LICENSE).
