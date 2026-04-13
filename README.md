# Doudou

Production artifacts from **Doudou** — a self-hosted Telegram AI assistant I built on top of Claude and have been running daily since December 2025.

**Live case study:** [em917.github.io/doudou.html](https://em917.github.io/doudou.html)

---

## What this repo is

This is not application source code. Doudou itself runs on top of the [Claude Code CLI](https://docs.claude.com/en/docs/claude-code) with the official [Telegram plugin](https://github.com/anthropics/claude-plugins) — there is no custom binary to publish. What this repo contains is the **operational scaffolding** that makes it survive unattended on a $12/month VPS:

- `healthcheck.sh` — every 5 minutes, detects a dead tmux session / Claude process / Telegram plugin, triggers `restart_claude.sh`
- `restart_claude.sh` — clean-kills the stack and relaunches Claude with the Telegram plugin in a fresh tmux session
- `crontab.example` — the two cron entries that tie it all together
- `CLAUDE.md.example` — a stripped skeleton of the system prompt (the real one contains personal context and is not committed)

## Architecture

```
┌─────────────────────────────────────────────────────┐
│  DigitalOcean Ubuntu droplet ($12/month)            │
│                                                     │
│  ┌───────────────────────────────────────────────┐  │
│  │  tmux session "doudu"                         │  │
│  │    └── claude (as user 'doudu')               │  │
│  │         └── bun / telegram plugin             │  │
│  └───────────────────────────────────────────────┘  │
│                    ▲                                │
│                    │ restarts if dead               │
│  ┌─────────────────┴──────────────────────────────┐ │
│  │  cron (root):                                  │ │
│  │    */5 * * * *  healthcheck.sh   (self-heal)   │ │
│  │    0 11 * * *   restart_claude.sh (daily)      │ │
│  └────────────────────────────────────────────────┘ │
│                                                     │
│  /home/doudu/CLAUDE.md — owned by root, chmod 444   │
│    (Doudou can READ its system prompt, not WRITE)   │
└─────────────────────────────────────────────────────┘
```

Two layers keep the system running without attention:

1. **Preventive** — daily ~4am Pacific restart clears Claude's context window before it overflows (Doudou web-searches aggressively; a 24h session balloons past 200K tokens).
2. **Reactive** — every 5 minutes, `healthcheck.sh` verifies tmux + `claude` + `bun` processes are alive. Any one missing → `restart_claude.sh` fires. Observed recovery: ~10 seconds.

## Security

The system prompt (`CLAUDE.md`) lives at `/home/doudu/CLAUDE.md` with:

```bash
chown root:root /home/doudu/CLAUDE.md
chmod 444 /home/doudu/CLAUDE.md
```

Doudou runs as unprivileged user `doudu`. It can read its own instructions but **cannot write them**. This matters because Doudou has `web_search` enabled — a malicious news article could otherwise instruct it to rewrite `CLAUDE.md`. The OS stops that attack before it becomes a question of model behavior.

Self-iteration ("evolve" — Doudou proposes config changes, I apply them) still works. It just routes through a human manually editing the file as root.

## Operational hardening

Small pieces of infrastructure that aren't flashy but keep the system from dying silently:

- **Log rotation** via `/etc/logrotate.d/doudou` — `healthcheck.log` and `cron.log` rotate daily, keep 7 days compressed. Without this, a runaway restart loop could fill the droplet's disk overnight. Config uses `su doudu doudu` so logrotate drops to the unprivileged user before touching files it owns, satisfying the "insecure parent directory" safety check.

## Setup (for your own server)

Assumes an Ubuntu droplet with `tmux`, `bun`, and the Claude Code CLI installed.

```bash
# 1. Create the service user
sudo useradd -m -s /bin/bash doudu

# 2. Install Telegram plugin as that user (follow prompts)
sudo -u doudu claude

# 3. Write your system prompt
sudo cp CLAUDE.md.example /home/doudu/CLAUDE.md
# edit it with your personal context, then lock:
sudo chown root:root /home/doudu/CLAUDE.md
sudo chmod 444 /home/doudu/CLAUDE.md

# 4. Install scripts
sudo cp restart_claude.sh healthcheck.sh /home/doudu/
sudo chmod +x /home/doudu/restart_claude.sh /home/doudu/healthcheck.sh
sudo mkdir -p /home/doudu/doudu-data
sudo chown doudu:doudu /home/doudu/doudu-data

# 5. Install cron (root crontab)
sudo crontab -e
# paste the two lines from crontab.example

# 6. Configure log rotation
sudo tee /etc/logrotate.d/doudou > /dev/null <<'LOGROTATE'
/home/doudu/doudu-data/*.log {
    su doudu doudu
    daily
    missingok
    rotate 7
    compress
    delaycompress
    notifempty
    create 0640 doudu doudu
}
LOGROTATE

# 7. Start it
sudo /home/doudu/restart_claude.sh
```

## Status

Running daily since December 2025 on 1 vCPU / 2 GB. Recovers from crashes unattended. Known remaining failure mode: if Claude's Anthropic OAuth token expires, no script can log it back in — that requires a human `/login`.

## Roadmap

Hacks the current architecture works around that a v2 would solve cleanly:

- **Drop the CLI for the Anthropic Python SDK** — replaces tmux + simulated keystrokes with a proper daemon (systemd or Docker). Also eliminates the `sleep 3` race in `restart_claude.sh` where shell-init time can exceed the hardcoded wait under CPU pressure.
- **Separate state layers** — short-term conversation / long-term structured data (SQLite) / retrieval memory (vector DB + RAG), instead of concatenating everything into one Markdown file.
- **Sandbox `web_search`** — allowlist trusted sources to shrink the prompt-injection surface.
- **Tighten the permission model beyond `CLAUDE.md`** — `--dangerously-skip-permissions` currently lets Claude read and write anywhere under `/home/doudu/`. That's fine today because nothing persistent lives there besides rotating logs. Once long-term state moves to SQLite + a vector store, those files need the same chmod-444 treatment (or structured read-only paths) that the system prompt has. The trust boundary should shrink as persistent data grows, not the other way around.
- **Liveness vs. readiness health checks** — `pgrep` proves the process is alive, not that it's still responding. In v2, each successful Telegram reply would `touch` a heartbeat file, and healthcheck would trip on stale timestamps rather than missing PIDs.

I'm deliberately holding off on the v2 rewrite. The current system runs every day and the ugliness is survivable. Every refactor is a new bug opportunity, and a working system with 100+ days of uptime earns patience.

---

MIT License. Bring your own Claude subscription.
