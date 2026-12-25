# Doudou

Run an agent on your own machine from your phone. No file is changed and no command runs until you approve the exact call.

You write to it in Telegram. It can read and change files in one folder, run commands, search the web and send you reminders. You choose the model (Claude, or a local one through Ollama), what each tool may do, and where it runs: your own computer, a machine at home or a rented server. Every tool call, every request to a model and every finished reply is written down on that machine, where you can read it, export it or erase it.

Go to: [what you see on the phone](#what-you-see-on-the-phone), [Quick start](#quick-start), [Limits](#limits).

**Status:** Doudou is in development. The old version ran on a small VPS and has been shut down. This one runs in Docker on my Mac, with a real Telegram bot and Claude (`claude-opus-5-6`). There I have used it from my phone for a web search, a file change that I denied, one that I approved, `/undo` and a reminder. I also planned a morning report, which has not come yet. With a local model (`qwen3.5:4b` in Ollama) it has been run with a stand-in for Telegram, not with the real one. It has not yet been run on a rented server.

## Why

An AI agent can help while you are away from your computer: find a date in your notes, update a list, run a script. For that it needs your files. So it matters who keeps your data and who controls the agent.

Large companies now offer such agents. Many of them run in the cloud, on computers that the company manages, as [Meta's Muse does](https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/). Your data is kept there. In the setup that Muse launched with, Meta [says](https://muse.ai/blog/security-and-safety-for-ai-agents-our-approach-with-muse) it can still access that data when needed to support, secure or operate the service. Meta also describes [a Confidential VM](https://www.meta.com/help/superintelligence/947796291517569/), where it says it cannot see your conversations and files, with a few exceptions.

Doudou runs on a machine you control. It has fewer features than the big products, but you get:

- **Data ownership:** your files and the agent's records are on the machine you choose. You can export or erase the records.
- **Privacy:** you choose which model gets your data. With a local model, no AI company sees it. Messages pass through Telegram.
- **Transparency:** every tool call is logged before it runs. You can read the log on your phone.
- **User control:** you choose the model, the machine and what each tool may do. Every file change and command waits for your tap.

Every AI app I tried also forgot me. So Doudou is told to read `ABOUT.md`, a file you write about yourself and put in the workspace folder, when a conversation starts.

The old version ran with `--dangerously-skip-permissions`, so it never asked. Its `CLAUDE.md` rules were a reminder, not a boundary. It could read its own bot token. This one asks, and runs approved commands and file changes in a separate process that is not given the keys.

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

You can also write what you want instead, in place of a tap. That denies the call too, and the model gets your message.

The `|` marks what is quoted from the call, and a message with the model's own words starts with the model's name. So neither can pass for a message from Doudou. Both texts come from a run against the stand-in servers in `tests/`.

| Command | What it does |
|---|---|
| `/start` | begins a new conversation |
| `/stop` | cancels the current task and denies anything pending |
| `/undo`, `/undo 12` | puts back the latest old version of a file, or what call 12 replaced, after you approve |
| `/log`, `/log 12` | shows the last tool calls, or one in full |
| `/sent`, `/sent 12` | shows the last requests to a model, or one in full |
| `/plans`, `/plans off 3` | shows your reminders and planned requests, or removes one |
| `/model`, `/model 2` | shows the models you trust, or switches |
| `/tools`, `/tools read_file ask` | shows what each tool may do, or makes one stricter |
| `/export` | writes your records to a folder on the computer |
| `/delete` | erases your records, after you confirm |

## Four promises

Each one has tests, and a way to check it by hand.

### Data ownership

**Promise.** The log, the record of requests and replies, and the old versions of files that Doudou replaced are kept in `data/` on your machine. `/export` writes them as JSON to a folder on the computer, not through Telegram. `/delete` erases them after you tap Erase.

**Check it.** Run `/export` and open the files in `data/exports/`: the model's latest answer is at the end of `replies.json`. Run `/delete`, then search the rest of `data/` for something you said: it is in your plans at most. Tests: `tests/test_records.py`, `tests/test_undo.py`.

**Limit.** Copies held by Telegram and by a cloud model's provider are out of reach. `/delete` keeps your workspace files, your earlier exports, your settings and your plans.

### Privacy

**Promise.** You decide who sees your data. List local models alone, set `local_only = true`, and no AI company gets your conversation: with a cloud model in the list, Doudou refuses to start. Switching the model starts a new conversation, so a cloud model does not get the one you had with a local model. In Docker, [the daemon](#how-it-is-built) can connect only to Telegram, the Claude API and Ollama on this computer.

**Check it.** Set `local_only = true` with a `claude-...` model in the list and start Doudou. It stops and names the model. For Docker, see [below](#how-it-is-built). Tests: `tests/test_choices.py`, `tests/test_gateway.py`, `tests/check_containers.sh`.

**Limit.** Telegram keeps your messages on its servers, and [bot chats are not end-to-end encrypted](https://telegram.org/privacy). All models share the workspace, so after a switch the new one can read what the old one wrote.

### Transparency

**Promise.** Every tool call is logged before it runs, then your decision, the result and the times. Every request that carries your conversation or a web search to a model is recorded before it leaves, with the model's name and the address it went to. The reply is recorded when all of it has arrived, with the number of its request and what the API reported: the model that answered, the reason why it ended and the token counts.

**Check it.** `/log` and `/sent` on the phone, or open `data/log.db` with `sqlite3`. The replies are in that file and in an `/export`; `/sent` shows the requests alone. The tests compare the record with what the stand-in model server received and sent: `tests/test_log.py`, `tests/test_records.py`, `tests/test_search.py`.

**Limit.** You cannot see what a model provider does with a request after it arrives. If a reply ends in the middle of a tool call, the argument that was not finished is not in the record.

### User control

**Promise.** Writing a file and running a command always wait for your tap. No setting skips it. What runs is, byte for byte, what the card showed (for an existing file, as a diff), and one tap approves one call. Deny, a message in place of a tap, no answer, a restart, or a tap by someone else all mean that nothing runs. A call too long for one message comes as a file with the full text.

Before an approved change replaces a text file, Doudou keeps the old version. `/undo` puts it back, with a card like any other change. You can undo an undo too.

You set each tool in `config.toml`. With `log` it runs without asking, and is logged.

| Tool | Settings | In `config.example.toml` |
|---|---|---|
| read a file | `log`, `ask`, `off` | `log` |
| write a file, run a command | `ask`, `off` | `ask` |
| search the web | `log`, `ask`, `off` | `log`, but asks if it sees a web address |
| plan a reminder or a request | `log`, `ask`, `off` | `log`, but a request asks |

The phone can make a tool stricter, never looser. To loosen one, log in to Doudou's machine, edit `config.toml`, delete `data/phone.json` and restart. That drops all limits set on the phone. The model you chose stays.

**Check it.** Ask for `touch hello.txt`, tap Deny, and look in the workspace folder: no file. `/log` says "denied by the owner, not run". Let it change a file, send `/undo`, and tap Approve: the old text is back. Tests: `tests/test_approval.py`, `tests/test_words.py`, `tests/test_choices.py`, `tests/test_runner.py`, `tests/test_undo.py`.

**Limit.** An approved command can do anything that [the runner's user](#how-it-is-built) can do, also to Doudou. `/undo` does not take back what it did, and its card says so. Read the card before you tap.

## Web search

With a Claude model, the agent can look something up. Its question goes to Anthropic in a separate request, with the date, but with no file and nothing else of your conversation. If Doudou sees a web address in the question, it always asks, because an address can carry your data to whoever runs that server. Doudou can miss one, but without your tap no page is opened.

Costs and limits: [docs/web-search.md](docs/web-search.md).

## Reminders and a morning report

Say "Remind me tomorrow at three to call the bank", and the bot will. You can also plan a request: "Every weekday at 8:00, read today.md and tell me what is open." Planning one always asks, and so does each file change and command in it, every time. The computer has to be on and awake.

Details and limits: [docs/reminders.md](docs/reminders.md).

## Who sees what

| | Telegram | A cloud model's provider | Your machine |
|---|---|---|---|
| Your messages and the replies | yes | yes | yes |
| Commands, file changes, reminders and planned requests | yes | yes, the model wrote them | yes |
| File contents, command output and web searches | when a card, a reply, `/log` or `/sent` shows them | when the agent gets them; a search question always | yes |
| The log, the record of requests and replies, and the old versions of files | what `/log`, `/sent` and an `/undo` card show | no | yes |
| Bot token and API key | the token | the key | yes |

With an `ollama/...` model, the middle column is empty: requests go to Ollama on your machine. A web search [reaches others too](docs/web-search.md#who-else-sees-it). For the Claude API, see [how long Anthropic keeps data](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention).

## Quick start

You need macOS or Linux, a Telegram account, and either a [Claude API key](https://platform.claude.com/) or [Ollama](https://ollama.com/). You also need [Docker with Compose](https://docs.docker.com/engine/install/) (Docker 28 or newer), or Python 3.11 or newer to run without it.

1. In Telegram, send `/newbot` to [@BotFather](https://t.me/BotFather) and keep the token. If you want to use a bot that you ran with the old version, send `/revoke` instead and take the new token. Do not reuse the old token: the old agent could read it.
2. Get the code and make your settings:

   ```bash
   git clone https://github.com/EM917/doudou && cd doudou
   cp config.example.toml config.toml
   cp secrets.env.example secrets.env
   chmod 600 config.toml secrets.env
   mkdir -p workspace run data
   ```

3. Put the token, and the API key if you use Claude, in `secrets.env`. In `config.toml`, list your models and set `timezone`. `allowed_user_id` can stay `1` for now. Doudou plans and shows all times in that zone, and in UTC without that line.
4. Start it, in one of the ways below.
5. Send your bot a message. It does not answer yet, but the daemon prints `dropped an update from user id ...`. Set `allowed_user_id` to that number and restart.

**With Docker** (recommended). The runner gets no network, no secrets and no view of the log.

```bash
echo "DOUDOU_UID=$(id -u)" > .env
docker compose up --build
```

Doudou stops when this command ends. Add `--detach` to keep it running in the background.

**On a rented server.** There Doudou can answer all the time, also while your own computer is off. But the hosting company could read the disk, with your files, your records and your keys on it. If you do not want that, use a machine of your own that stays on.

Use Docker, on Linux. Log in as a normal user who [may use Docker](https://docs.docker.com/engine/install/linux-postinstall/), not as root. Do steps 1 to 3 there, and start Doudou in the background:

```bash
echo "DOUDOU_UID=$(id -u)" > .env
docker compose up --build --detach
docker compose logs --follow daemon
```

- The last command shows what the daemon prints, such as the user id for step 5. After a change in `config.toml`, run `docker compose restart daemon`.
- Doudou comes back after a crash or a reboot, and tells you so on the phone. What was waiting for your approval is then denied.
- No port has to be open for it: Doudou asks Telegram for new messages, and nothing calls in.
- Copy the files it may work on into `workspace/`. It does not see the ones on your computer, and an approved command does not see the rest of the server.
- A small server has too little memory for most local models.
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

If the daemon prints `CERTIFICATE_VERIFY_FAILED` on a Mac, your Python has no list of certificates yet. For Python from python.org, run its `Install Certificates.command` once.

Run like this, an approved command runs as you, with your network. It can read and change any file you can, including `secrets.env`, `config.toml`, the log, the tool settings and your plans. The card is then the one thing in between. The daemon can connect to any host.

**With Ollama.** Pull a model that can use tools and list it as `"ollama/<name>"`. If Ollama listens on another port than 11434, set `ollama_url`, in Docker for example to `"http://host.docker.internal:11435"`, and there also change both numbers at the end of the gateway's `command` in `compose.yaml`. With Docker on Linux, Ollama has to listen on Docker's own address, usually `OLLAMA_HOST=172.17.0.1` ([where to set it](https://docs.ollama.com/faq)). Do not use `0.0.0.0` on a rented server: that can open Ollama to the internet. Ollama's default context is short on most home machines, and [its docs advise 64000 tokens for agents](https://docs.ollama.com/context-length): `OLLAMA_CONTEXT_LENGTH=64000 ollama serve`. Ollama can also pass requests on to its own cloud models. Doudou refuses those by name and asks Ollama before each request; to switch them off in Ollama itself, set `OLLAMA_NO_CLOUD=1`.

## Upgrade

```bash
git pull
docker compose up --build --detach
```

`docker compose restart` is not enough: it keeps the old image. Without Docker, take the `pip install` line above in place of the second line here, and restart both programs.

If your copy is from before web search and reminders:

- Docker has to be version 28 or newer. There is a third container now, the [gateway](#how-it-is-built).
- Your `config.toml` still works. Without the new settings, web search and plans ask every time, and times are in UTC.
- To add them, copy the lines from `config.example.toml`. `web_search` and `plan` go below `[tools]`. `timezone` goes above it, like every setting that is not a tool.
- If Doudou runs in Docker and Ollama listens on another port than 11434, change `compose.yaml` too, as "With Ollama" above says.
- Your records still work. `/undo` can put back what was changed after the upgrade, and replies are recorded from then on.

## How it is built

```
phone, Telegram
      |
      v
+-- your machine ---------------------------------------------+
|  daemon: secrets, records, approvals, plans                 | ---> the model you chose
|      |  passes on reads, approved changes and commands      |      (Claude, or Ollama here)
|      v                                                      |
|  runner: the workspace folder; no secrets, and no network   |
|          when it runs in its container                      |
+-------------------------------------------------------------+
```

In Docker there is a third container, the gateway. The daemon has no other way out, and the gateway connects it only to the addresses listed in `compose.yaml`. It has no secrets. It cannot read what goes to Telegram and Claude, because the daemon encrypts that for them. What goes to Ollama it could read.

To check it, run this while Doudou runs. It ends with `403 Forbidden`, and `docker compose logs gateway` names the host:

```bash
docker compose exec daemon python -c 'from urllib.request import urlopen; urlopen("https://example.com")'
```

A bad package in the daemon could still send data out through Telegram, the Claude API or Ollama, which can connect to other hosts to fetch a model.

The program is in `doudou/`, small enough for one person to read in one go. Start with `gate.py` (the approval), `agent.py` (the loop), `runner.py` (what touches your files) and `search.py` (what a web search sends).

## Tests

```bash
~/.venvs/doudou/bin/pip install pytest
~/.venvs/doudou/bin/python -m pytest tests
```

They run the real daemon and a real runner between a fake Telegram and fake model servers on localhost. `tests/check_containers.sh` checks the container setup and needs Docker.

The Python packages and the Python image are pinned to exact versions, with hashes. So updates, security fixes too, come only when someone updates the lists and runs the tests. To do that, run the command at the top of `requirements.txt` with `--upgrade` added (it needs [uv](https://docs.astral.sh/uv/)), and copy the digest that `docker buildx imagetools inspect python:3.13-slim --format '{{.Manifest.Digest}}'` prints into the `Dockerfile`.

## Limits

- One owner, one task at a time, text messages. No voice.
- The conversation is kept in memory. A restart begins a new one, and so do `/start` and a planned request.
- A reply that was cut off, by `/stop`, an error or a restart, is not in your records. The phone does not show it either, or says that it broke off. If a finished reply cannot be written down, you still get it on the phone, with a note. One with a broken tool call is neither kept nor shown, and the phone says so.
- If `/undo` brings back a file that was deleted, your user alone can read it. The old permissions are not kept.
- Text in a file, in command output or from the web can try to talk the model into something. The gate stops what follows from becoming a change or a command that you did not approve. It does not stop the model from reading more files, from a plain search or from setting a reminder, unless you set `read_file`, `web_search` and `plan` to `ask`.
- Whoever controls your Telegram account can approve calls, read the chat and erase the records. Turn on two-step verification there.
- Small local models make mistakes. Asked to change one line, `qwen3.5:4b` sometimes wanted to replace the whole file with that line. It is now told to keep the rest, and did so in the tries since then. The card shows what a change would remove, so read it.
- A command is stopped after two minutes. But it can leave a program running that outlives this limit and `/stop`, or that answers in place of the runner. Then later cards and results are wrong.
- Forwarded messages, and those that another bot wrote for you (Telegram's inline mode), are not read, because they are not your own words.

## Similar projects

Asking for approval on a phone is not new. These do more than Doudou, and may suit you better:

- [OpenClaw](https://github.com/openclaw/openclaw) is a large assistant with many channels and local models. It has [approvals for commands](https://docs.openclaw.ai/tools/exec-approvals), also through Telegram; asking is off by default.
- [Wirken](https://github.com/gebruder/wirken) logs each tool call in a hash-chained log before it runs, runs shell commands in a container without network, and works with Ollama and many chat apps.
- [AgentVault](https://github.com/aashish254/agentvault) wraps an agent you already use, such as Claude Code. It has phone approvals, a signed log you can verify and a network proxy.
- Anthropic's [Telegram plugin for Claude Code](https://code.claude.com/docs/en/channels) sends permission prompts to your phone, and gives you all of Claude Code.

Doudou has fewer features than any of them, and its log is not hash-chained or signed. What it offers instead is size: one person can read all of it, and each promise above names its tests.

## The old version

Its scripts are in [`v1/`](v1/), with the issues found in them. The fixes came after the shutdown and never ran on a server.

MIT License. See [LICENSE](LICENSE).
