# Doudou

A personal AI assistant I use every day. Telegram is the interface,
Claude is the brain, a 1 vCPU / 2 GB Ubuntu droplet keeps it alive.

I built Doudou because every off-the-shelf AI app I tried was
stateless — none of them actually knew who I was, what I was working
on this week, or what I'd asked yesterday. I wanted one that did.

This repo is the **configuration and design**, not a copy-paste
template. The point is to show the choices and trade-offs, not to
hand out infrastructure.

## What it does

Five small utilities I actually use:

- **Reminders** — deadline-based ("remind me 2 days before the COGS 127 deadline") and quick ones ("ping me in 30 minutes")
- **Daily reports** — morning briefing of what's coming, evening recap of what got done
- **Todo list** — natural-language add / list / complete
- **Expense tracking** — log spend in plain English
- **Countdowns** — for ongoing things I want to keep an eye on

Plus a **self-iteration mechanism**: Doudou can propose changes to
its own behavior, and after I confirm them, it rewrites the relevant
section of `CLAUDE.md`. The bot evolves through conversation, not
just through redeploys.

## Stack

```
┌──────┐    ┌──────────┐    ┌──────────────────┐    ┌──────────┐
│ YOU  │───>│ TELEGRAM │───>│ DOUDOU (VPS)     │───>│ CLAUDE   │
└──────┘    └──────────┘    │ tmux + cron      │    └──────────┘
                            │ CLAUDE.md config │
                            └──────────────────┘
```

- **Brain**: Claude, via the Anthropic API, routed through Claude
  Code with the official Telegram channel plugin
- **Interface**: Telegram (private chat between me and the bot)
- **Host**: DigitalOcean Ubuntu droplet · 1 vCPU · 2 GB RAM
- **Persistence**: a long-lived `tmux` session so the process
  survives SSH disconnects
- **Recovery**: a root cron job runs `restart_claude.sh` daily, in
  case the session dies overnight

## How it stays alive

The hardest lesson: production AI systems fail silently.

Doudou kept dying overnight from context-window overflow — no error,
no log, just a bot that stopped replying. The fix wasn't elegant.
It was a `tmux` session for persistence and a `cron` job for
auto-restart. Boring infrastructure, but it's the difference between
a demo and something I rely on every morning.

## What's in this repo

- `CLAUDE.md` — the system prompt and behavior config (personal data
  redacted, no API keys)
- `restart_claude.sh` — the recovery script invoked by cron
- `crontab.txt` — the cron schedule
- `start-doudou.sh` — initial launch script

## What's NOT in this repo (and why)

- API keys, bot tokens, `.env` files — secrets stay on the server
- My actual reminders, todos, expenses, summaries — that's my data
- `.claude.json` and `~/.claude/` — implementation details tied to
  my account, contains OAuth tokens

If you want to build something similar, the value here is the
**shape** of the system, not the code. Pick up Claude Code, install
the Telegram channel, write your own `CLAUDE.md`, put it on a cheap
VPS. That's all this is.

## What I learned shipping this

- **Silent failure is the enemy.** Crash recovery isn't optional for
  anything you actually rely on.
- **Self-iteration > redeploys.** Letting the bot edit its own config
  (with my approval) made it improve faster than any release cycle
  I could maintain alone.
- **A 2 GB droplet is plenty.** The hard part isn't compute; it's
  staying running.

## Status

Live since August 2025. Maintained by me, alone. Not accepting
contributions — this is a personal product, not an open-source
project. The repo is public so you can see how I think about
shipping AI tools, not so you can fork it.

— [YiLong (Elon) Mei](https://github.com/EM917)
