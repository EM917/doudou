# Doudou

Run an agent on your own machine from your phone. No file is changed and no command runs until you approve the exact call.

Here the model was asked to remove duplicate photos, and its command took one too many. It ran on a copy, so nothing is gone yet:

```
#4 Keep what #3 changed?
Your files are still as they were.
Exit code 0.
Files: 3 deleted
Model: claude-opus-5-6 at api.anthropic.com
No answer in 60 minutes means no.
| deleted: "photos/beach (1).jpg" (2.31 MB, still in "photos/beach.jpg")
| deleted: "photos/dinner (1).jpg" (1.87 MB, still in "photos/dinner.jpg")
| deleted: "photos/lake (1).jpg" (2.14 MB)
(end)

        [ Discard ]   [ Keep, delete 3 ]
```

The last photo has no other copy in that folder. Tap Discard, and everything is as it was.

Your messages go through Telegram. If you use a model in the cloud, such as Claude, the company behind it gets what the agent reads. (The examples on this page are from a run against the stand-in servers in `tests/`, with scripted replies and the real address put in.)

## Why

You're out, and something on your computer needs doing: find a date in your notes, tick off a task, clear the duplicates out of a folder. An agent can do that. But it has to read your files, and it can break them. A [2026 study](https://arxiv.org/html/2604.13536v5) went through 290 public reports of AI agents, most of them coding agents, that misused files. For 180 of them the outcome is known, and in 40% of those the harm couldn't be fully repaired.

Large companies offer such agents now. Many run in the cloud, on computers that the company manages, as [Meta's Muse does](https://about.fb.com/news/2026/09/introducing-muse-personal-ai-agent/). Muse keeps your data there. In the setup it launched with, Meta [says](https://muse.ai/blog/security-and-safety-for-ai-agents-our-approach-with-muse) it can still access that data when needed to support, secure or operate the service. Meta also describes [a Confidential VM](https://www.meta.com/help/superintelligence/947796291517569/), where it says it can't see your conversations and files, with a few exceptions. Some agents can work on your own computer too, such as [Claude Duet for Mac](https://support.claude.com/en/articles/18942477-install-and-use-claude-duet-for-mac), but the files it uses are processed on Anthropic's servers.

Doudou runs on your own computer. If you use it with Claude, the files it reads go to Anthropic too. The difference is what you decide and what you can check. With the example settings, a card comes before the agent reads a file that the company hasn't had yet. One folder stays closed to it. And no setting lets a file change or a command through without your tap. With a local model, no AI company gets any of it.

My old Doudou was Claude Code with Anthropic's Telegram plugin, on a small rented server. It ran with `--dangerously-skip-permissions`, so it never asked. It had rules in `CLAUDE.md`, but nothing enforced them, and it could read its own bot token.

This one is built around four points. Each has something to try, once Doudou runs ([Quick start](#quick-start)):

- **[Privacy](#privacy):** files in the folder `private/` go to no cloud model and to no command.
- **[Data Ownership](#data-ownership):** the records, and what the agent knows about you, are files on your machine.
- **[Transparency](#transparency):** a line above an answer says which files went out for it, and to which company.
- **[User Control](#user-control):** a command works on a copy. You look at what it changed, then keep it or throw it away.

You write to it in Telegram, or send it a photo or a PDF. It reads and changes text files in one folder, runs commands, searches the web and sends you reminders. You pick the model, Claude through its API or a local one through Ollama. If you want all of Claude Code on your phone, take Anthropic's [Telegram plugin](https://code.claude.com/docs/en/channels).

**Status (25 December 2026):** Doudou is in development. I run it in Docker on my Mac, with a real Telegram bot and Claude (`claude-opus-5-6`). I've used it that way for a web search, a file change that I denied, one that I approved, `/undo`, a reminder, and a request planned for 8:00, which started by itself. Of the parts that were new then, I've used the line above an answer, `/sent today.md`, and a command whose result I discarded. The others have so far run only against stand-in servers: Keep, the card before a file goes out, and the program's refusal to open `private/`. When I asked Claude for a file in there, it didn't try. Not tried yet: a local model with the real Telegram (`qwen3.5:4b` has run with a stand-in for it), and a rented server. Two things came later: [feeds](#feeds-and-posts), which I've read for real, and files from the phone, which have only run against a stand-in for Telegram.

## Privacy

Put files that no AI company should get into `workspace/private/`. The program refuses to open that folder for a cloud model, whatever the model was told. Commands work on a copy of your files that leaves it out.

For your other files there's a card. With `read_file = "first"`, as in `config.example.toml`, it comes before a file goes to a company for the first time.

You can also do without a cloud model: with `local_only = true`, Doudou won't start if one is in the list. If you use both kinds, a switch begins a new conversation, so the new model doesn't get the old one.

**Try it.** Put a file into `private/` and send "Use read_file on private/pin.txt". Claude has been told that the folder is closed, so it may just say no. If it tries, the phone says, with the number of that call:

```
#1 refused: private/ is closed to claude-opus-5-6. Nothing was read or changed.
```

**Limits.**

- Telegram keeps your messages on its servers, and [bot chats aren't end-to-end encrypted](https://telegram.org/privacy). With a cloud model, its company gets what the agent reads and what commands print.
- Doudou doesn't know what you paste into the chat, what a hard link outside of `private/` shows, or what a local model wrote somewhere else after your yes.
- The card covers `read_file`. A command that you approve can print any file in its copy. And what you send from the phone goes to the model at once.
- If you turn on [feeds](#feeds-and-posts), the words the agent looks up there go to services such as Reddit, also with a local model.
- Your yes for a file holds until a command, `/undo` or a local model changes that file, or you send `/delete`. If you edit it yourself, no new card comes.
- A link in `private/` closes only that way to a file. If the file itself is somewhere else in the workspace, it's open there.
- If iCloud, Dropbox or a backup service copies Doudou's folder, that company has your files, `private/` and the records too.

## Data Ownership

The log, the requests, the replies and every change you approved are in `data/` on your machine. `/export` writes them as JSON to a folder there, not through Telegram. `/delete` erases them after you tap Erase.

Doudou doesn't remember past conversations. What it should know about you goes into `ABOUT.md` in the workspace, and it's told to read that when a conversation starts. Write the file yourself, or say "Remember that ..." and approve the line on the card.

**Try it.** Send "Remember that I write dates with the day first", and look at the card. Then send `/export` and open `data/exports/` on the computer.

**Limits.** Copies held by Telegram and by a cloud model's provider are out of reach. `/delete` keeps your workspace, your earlier exports, your settings and your plans. It doesn't reach what the program behind [feeds](#feeds-and-posts) has stored. The records aren't encrypted. They hold the old and new contents of what you change, so they grow until `/delete`.

## Transparency

Every tool call is logged before it runs. Every request that carries your conversation or a web search is recorded before it leaves, with the model and the address it goes to. A reply is recorded when all of it has arrived, so one that was cut off isn't.

From that record Doudou writes a line above an answer. It stands in one of Telegram's quote blocks, with a coloured bar at its edge, and a model's words can't make one:

```
Sent to api.anthropic.com: "today.md". /sent_4
claude-opus-5-6:
Two things are open: the bank and milk.
```

**Try it.** Ask "What is open in today.md?", and tap the `/sent_...` link above the answer to see the whole request. Then send `/sent today.md`: it says which company got that file, and when. That works for a file you sent from the phone too.

Two more lines can stand in that block. One names what was looked up in [feeds](#feeds-and-posts). The other comes after a web search or a feed, and with your next message. It names numbers and English quotes in the answer that aren't in anything the model read:

```
Not found in what it read: 88.7%, 4,321
```

**Limits.**

- You can't see what a company does with a request after it arrives.
- "Sent to" names files and commands. Your messages, search questions and the model's own words aren't in it, so no line doesn't mean that nothing was sent. For a command it says "output of #3", not which files that output came from.
- Each request holds the whole conversation again. The line names a file when it's new.
- "Not found" is a rough check. It can name a number that the model worked out correctly, and no line doesn't mean that the numbers are right: it skips years, whole numbers under 100 and what stands under "Doudou's note:" or "豆豆说：", it lets rounded numbers pass, it can't see that a number belongs to something else, and it names four at most. Quotes count only in straight quotation marks. It's off in a conversation with a photo or a PDF.
- `/sent today.md` goes by name. It doesn't know what a file was called before, or a copy of it.
- The record isn't signed. Whoever controls the machine can change it.
- `show_model = false` in `config.toml` takes the model's name off its answers. A model could then write a line that looks like one of Doudou's own, such as "#12 approved". `/log` has what really ran.

## User Control

Every file change and every command waits for your tap, and no setting skips that. A command runs on a copy of one folder, in a container without a network. If it changed something there, a second card lists all of it. You keep all or nothing, and what comes back is what the card listed, byte for byte. The card at the top of this page is such a list.

After a Deny, no answer or a restart, nothing runs and nothing is kept. A tap by someone else does nothing. `/undo` takes a whole change back, with a card of its own. If a crash cuts off a change that you approved, Doudou takes it back before it touches any file again. You also set [what each tool may do](#what-each-tool-may-do). The phone can make a tool stricter, never looser.

**Try it.** Copy a few photos into `workspace/photos/`, some of them twice, and send "Remove the duplicates in photos/". Tap Discard, or tap Keep and then send `/undo`.

**Limits.**

- If a command starts a script, the first card shows the command, not what's in the script.
- Discard doesn't take back what a command printed. The model has that.
- Of a file that isn't text, the card shows the name, the size and a fingerprint of new content.
- `/undo` works while the files are as that change left them, so undo later changes first. A second `/undo` brings the change back. To go further back, give the number of the call, like `/undo 12`.
- Doudou can't tell if you've read a card. Read it before you tap.

More about the copy, Keep and `/undo`: [docs/commands.md](docs/commands.md).

## Who sees what

| | Telegram | A cloud model's provider | Your machine |
|---|---|---|---|
| Your messages and the replies | yes | yes | yes |
| Files you send from the phone | yes | yes | yes, in the records |
| Commands, file changes, reminders and planned requests | yes | yes, the model wrote them | yes |
| File contents, command output and web searches | when a card, a reply, `/log` or `/sent` shows them | when the agent gets them; a search question always | yes |
| Files in `private/` | when a card, `/log`, `/sent`, a reminder or a local model's answer shows them | no | yes |
| The records | what `/log`, `/sent` and an `/undo` card show | no | yes |
| Bot token and API key | the token | the key | yes |

With an `ollama/...` model, the middle column is empty, and there's no web search. With Claude, a search [reaches others too](docs/web-search.md#who-else-sees-it). So do [feeds and posts](docs/bridge.md#who-gets-what), with any model. Anthropic says [how long it keeps data from the API](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention).

## Quick start

You need macOS or Linux, a Telegram account, [Docker with Compose](https://docs.docker.com/engine/install/) (Docker 28 or newer), and either a [Claude API key](https://platform.claude.com/) or [Ollama](https://ollama.com/). A Claude API key is billed by use, apart from a Claude subscription. Max, Ultra and Team plans include [monthly API credits](https://platform.claude.com/docs/en/about-claude/api-credits-for-subscribers), but you have to claim them. For a local model, a rented server or a computer without Docker, read [docs/setup.md](docs/setup.md) too.

1. In Telegram, send `/newbot` to [@BotFather](https://t.me/BotFather) and keep the token.
2. Get the code and make your settings. Pick a folder that iCloud or Dropbox doesn't sync, or that company gets a copy of everything in it.

   ```bash
   git clone https://github.com/EM917/doudou && cd doudou
   cp config.example.toml config.toml
   cp secrets.env.example secrets.env
   chmod 600 config.toml secrets.env
   mkdir -p workspace/private run data
   ```

3. Put the token, and the API key if you use Claude, in `secrets.env`. In `config.toml`, list your models and set `timezone`. `allowed_user_id` can stay `1` for now.
4. Start it:

   ```bash
   echo "DOUDOU_UID=$(id -u)" > .env
   docker compose up --build
   ```

   This terminal now shows what Doudou prints. Open a second one in the same folder for the next steps. Later, add `--detach` to keep it running in the background. If a setting is wrong, Docker starts Doudou again and again, and `docker compose logs daemon` says why.
5. Send your bot a message. It doesn't answer yet, but the daemon prints `dropped an update from user id ...`. Set `allowed_user_id` to that number and, in the second terminal, run `docker compose restart daemon`. Now your phone says "Doudou started".
6. Try it. Doudou works in the `workspace` folder, so put something there:

   ```bash
   printf '# Today\n- [ ] call the bank\n- [ ] buy milk\n' > workspace/today.md
   ```

   Then ask your bot "What is open in today.md?" With Claude, a card comes before `today.md` goes out. After that, send "I called the bank. Tick it off." The card shows the change.

## Upgrade

```bash
git pull
docker compose up --build --detach
```

`docker compose restart` isn't enough: it keeps the old image. If your old version had no `first` under `/tools`, it still ran commands on your real files. Then also:

- To get a card before a file goes to a company for the first time, send `/tools read_file first`. Or set `read_file = "first"` under `[tools]` in `config.toml`, in place of the line that is there, and run `docker compose restart daemon`. Without that, reading works as before.
- With that card, every file asks once more, also one that went out before the upgrade. If a planned request needs files, ask for them once on that day, or it waits for your tap.
- If your workspace has a folder named `private`, in any capitals, it closes at once for commands and for cloud models.
- `/undo` takes back what was changed from this version on. Older versions of files are in `/export`.
- A folder in the workspace that is a mount of its own can be read, but no longer changed.
- Without Docker, the model has no commands any more.
- If you go back to an older version with `read_file = "first"`, set it to `"ask"` before. The older one takes a file you sent from the phone for the file of that name in the workspace.

If it's from before web search and reminders, you need Docker 28 or newer, and the settings `web_search`, `plan` and `timezone` are new.

## Commands on the phone

| Command | What it does |
|---|---|
| `/start` | begins a new conversation |
| `/stop` | cancels the current task and denies anything pending |
| `/undo`, `/undo 12` | takes back the latest change, or that of call 12, after you approve |
| `/log`, `/log 12` | shows the last tool calls, or one in full |
| `/sent`, `/sent 12` | shows the last requests to a model, or one in full |
| `/sent today.md` | says where that file went, by the record |
| `/plans`, `/plans off 3` | shows your reminders and planned requests, or removes one |
| `/model`, `/model 2` | shows the models you trust, or switches |
| `/tools`, `/tools read_file ask` | shows what each tool may do, or makes one stricter |
| `/export` | writes your records to a folder on the computer |
| `/delete` | erases your records, after you confirm |

A message in place of a tap on Approve or Deny denies the call, and the model gets your words. The cards of Keep and `/undo` take no words and wait for your tap, a Keep card for an hour at most. On any card, no button counts in the first two seconds, so a double tap can't answer the next one.

## What each tool may do

You set each tool in `config.toml`. With `log` it runs without asking, and is logged.

| Tool | Settings | In `config.example.toml` |
|---|---|---|
| read a file | `log`, `first`, `ask`, `off` | `first`: asks before a company gets a file for the first time |
| write a file, run a command | `ask`, `off` | `ask` |
| search the web | `log`, `ask`, `off` | `log`, but asks if it sees a web address |
| plan a reminder or a request | `log`, `ask`, `off` | `log`, but a request asks |
| read a feed, if `bridge_url` is set | `log`, `ask`, `off` | `log`, but asks if the query is long or the model is local |
| send a post, if `bridge_url` is set | `ask`, `off` | `ask` |

If writing is off, a command still runs and prints, but nothing that it changes can be kept. To loosen a tool, edit `config.toml` on Doudou's machine, delete `data/phone.json` and restart. That drops all limits set on the phone.

## Web search

With a Claude model, the agent can look something up. Its question goes to Anthropic in a request of its own, without a file and without the rest of your conversation. But the model writes that question, so words from your files can end up in it. With `log`, a plain question goes out before you see it; `ask` shows you each one. Costs and limits: [docs/web-search.md](docs/web-search.md).

## Feeds and posts

This is off unless you set `bridge_url`. Then the agent can read Reddit, X and Hacker News, and prepare a post, through a second program on your computer. That program isn't in this repository yet, so for now this describes my own setup.

What the agent looks up goes to those services. The model writes the query, so words from your files can end up in it. A long query waits for your tap, and so does every one from a local model. A post always waits. I've read feeds this way, but not sent a post yet. Details: [docs/bridge.md](docs/bridge.md).

## Reminders and a morning report

Say "Remind me tomorrow at three to call the bank", and the bot will. You can also plan a request: "Every weekday at 8:00, read today.md and tell me what is open." Planning one always asks, and so does each file change and command in it, every time. The computer has to be on and awake. Details and limits: [docs/reminders.md](docs/reminders.md).

## How it is built

```
phone, Telegram
      |
      v
+-- your machine ---------------------------------------------+
|  daemon: secrets, records, approvals, plans                 | ---> the model you chose
|      |  passes on reads and approved calls                  |      (Claude, or Ollama here)
|      |                                                      | ---> the bridge, if you set one
|      v                                                      |
|  runner: the workspace folder; no secrets, no network       |
|      |  copies a folder, and compares the copy afterwards   |
|      v                                                      |
|  shell: one command on that copy; no real file, no secrets, |
|         no network                                          |
+-------------------------------------------------------------+
```

In Docker each has a container of its own. The shell leaves after each command, and Docker starts a clean one. They share a kernel, so this isn't as strict as separate computers.

A fourth container, the gateway, is the daemon's one way out. It connects the daemon to the addresses listed in `compose.yaml`: Telegram, the Claude API, and on this computer Ollama and the program behind `bridge_url`. It has no secrets, and what goes to Telegram and Claude passes through it encrypted. To check it, run this while Doudou runs. It ends with `403 Forbidden`:

```bash
docker compose exec daemon python -c 'from urllib.request import urlopen; urlopen("https://example.com")'
```

A bad package in the daemon could still send data out through Telegram, the Claude API, Ollama or that program.

The program is in `doudou/`, about 4,000 lines of Python. Start with `gate.py` (the approval), `agent.py` (the loop), `runner.py` (what touches your files), `changes.py` (what a card says about them) and `search.py` (what a web search sends).

## Tests

```bash
python3 -m venv ~/.venvs/doudou && ~/.venvs/doudou/bin/pip install -r requirements.txt
~/.venvs/doudou/bin/pip install pytest
~/.venvs/doudou/bin/python -m pytest tests
```

They run the real daemon and runner between a fake Telegram and fake model servers. They don't show how well a model does its job. `tests/check_containers.sh` checks the container setup and needs Docker.

The packages and the Python image are pinned, with hashes. So not even a security fix comes in until someone [changes the pinned versions](docs/setup.md#update-the-pinned-versions).

## Limits

These come on top of the ones beside the four points.

- One owner, one task at a time. No voice. While a Keep card waits, Doudou takes no other request, but reminders come.
- In the workspace, `read_file` reads text files. From the phone you can send text messages, photos up to 3.7 MB (JPEG, PNG, WebP, GIF, including multi-photo albums), and PDFs or UTF-8 text files up to 15 MB. Of a text file, the model gets the first 100,000 bytes. Local Ollama models read text attachments only.
- A command has Python 3.13 and the basic tools of Debian. It can't use the network, install anything or leave a program running, and it's stopped after two minutes. Links, `.git` and names of more than 255 bytes aren't in its copy. On a busy computer it can wait minutes for its fresh container.
- **Room for a command.** Its copy is in memory and takes about 200 MB and 24,000 files and folders. What a command changes can hold 30 MB, old and new contents together, without moved files and deleted duplicates. To make more room for the copy, raise `size` and `nr_inodes` of the volume `copy` at the end of `compose.yaml`. The note there has the steps. If you go far beyond that, raise `mem_limit` of `runner` and `shell` too.
- Never let two runners work on one workspace, such as one in Docker and one without. One can take back what the other is still changing.
- The conversation is kept in memory. A restart begins a new one, and so do `/start` and a planned request. A long one isn't shortened. At some point you get an error, and send `/start`.
- Text in a file, in command output or from the web can try to talk the model into something. No change and no command follows from that without your tap. But a plain search, a short query to a feed, a reminder, or a read of a file that this company had before can, unless you set `web_search`, `read_feed`, `plan` and `read_file` to `ask`.
- Whoever controls your Telegram account can approve calls, read the chat and erase the records. Turn on its two-step verification.
- Small local models make mistakes. Asked to change one line in a small file, `qwen3.5:4b` kept the rest in 4 of 6 tries, and in 12 of 12 after two more sentences in the prompt. That's a small sample, and the prompt has changed since. The card shows what a change would remove.
- Forwarded messages, and those that another bot wrote for you, aren't read. They aren't your own words.

## Similar projects

Other projects do these things too, and most do more:

- [OpenClaw](https://github.com/openclaw/openclaw) is a large assistant with many channels and local models. It has [approvals for commands](https://docs.openclaw.ai/tools/exec-approvals), also through Telegram; asking is off by default.
- [Hermes Agent](https://github.com/NousResearch/hermes-agent) is a large assistant for many chat apps and models. Its approvals can be switched off. A plugin, [Sluice](https://github.com/orjinameh/Airlock), runs commands on a copy and lets you apply or discard the changes from the chat. [try](https://github.com/binpash/try) does that in a Linux terminal, without an agent.
- [Talixio](https://github.com/fredolier/talixio-ai-assistant) shows under each answer in its web app what went to which service, and has spaces that a cloud model can't read.
- [Wirken](https://github.com/gebruder/wirken) has a hash-chained log and runs commands in a container without network. File changes in its folder don't ask, but it [can put back](https://github.com/gebruder/wirken/blob/main/docs/permissions-and-identity.md) what a command changed, from the terminal.
- [AgentVault](https://github.com/aashish254/agentvault) wraps an agent you already use, such as Claude Code, with phone approvals, a signed log and a network proxy.
- Anthropic's [Telegram plugin for Claude Code](https://code.claude.com/docs/en/channels) sends its permission prompts to your phone.

What Doudou has in return: no setting lets it change a file or run a command without your tap, and it's small enough to read before you trust it.

## The old version

Its scripts are in [`v1/`](v1/), with the issues found in them. The fixes came after the shutdown and never ran on a server. If you ran it, send `/revoke` to @BotFather and use the new token here: the old agent could read its token.

MIT License. See [LICENSE](LICENSE).
