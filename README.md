# Doudou

> **Status: retired.** Doudou no longer runs, and its droplet has been deleted. The repo stays up as a reference. The fixes under [Security](#security) and [Known issues fixed after retirement](#known-issues-fixed-after-retirement) were made later and have never run on a real server.

Ops scripts and config from **Doudou** — a self-hosted Telegram AI assistant I built on top of Claude and ran daily from December 2025 until I retired it.

**Live case study:** [em917.github.io](https://em917.github.io/#work)

---

## What this repo is

This is not application source code. Doudou ran on top of the [Claude Code CLI](https://code.claude.com/docs) with the official [Telegram plugin](https://github.com/anthropics/claude-plugins-official/tree/main/external_plugins/telegram) — there is no custom binary to publish. What this repo contains is the **operational scaffolding** that kept it running unattended on a $12/month VPS:

- `healthcheck.sh` — every 5 minutes, detects a dead tmux session / Claude process / Telegram plugin, triggers `restart_claude.sh`
- `restart_claude.sh` — clean-kills the stack and relaunches Claude with the Telegram plugin in a fresh tmux session, one restart at a time
- `crontab.example` — the two cron entries that tie it all together
- `CLAUDE.md.example` — a stripped skeleton of the system prompt (the real one contains personal context and is not committed)

## Architecture

```
┌──────────────────────────────────────────────────────────┐
│  DigitalOcean Ubuntu droplet ($12/month)                 │
│                                                          │
│  ┌────────────────────────────────────────────────────┐  │
│  │  tmux session "doudu" (doudu's own tmux server)    │  │
│  │    └── claude (as user 'doudu', cwd /home/doudu)   │  │
│  │         └── bun / telegram plugin                  │  │
│  └────────────────────────────────────────────────────┘  │
│                    ▲                                     │
│                    │ restarts if dead                    │
│  ┌─────────────────┴──────────────────────────────────┐  │
│  │  cron (root), scripts in /usr/local/sbin:          │  │
│  │    */5 * * * *  healthcheck.sh    (self-heal)      │  │
│  │    0 11 * * *   restart_claude.sh (daily)          │  │
│  │  logs in /var/log/doudou                           │  │
│  └────────────────────────────────────────────────────┘  │
│                                                          │
│  /etc/claude-code/CLAUDE.md — system prompt, root-owned  │
│    (Doudou can READ it, not WRITE it)                    │
└──────────────────────────────────────────────────────────┘
```

Two layers kept the system running without attention:

1. **Preventive** — a daily restart at 11:00 UTC (03:00 PST / 04:00 PDT) cleared Claude's context window before it overflowed (Doudou searched the web aggressively; a 24h session ballooned past 200K tokens).
2. **Reactive** — every 5 minutes, `healthcheck.sh` verifies the tmux session + `claude` + `bun` processes are alive. Any one missing → `restart_claude.sh` fires. It skips its checks for 4 minutes after a restart so Claude and the plugin have time to come up. Observed recovery: ~10 seconds.

## Security

Doudou runs as the unprivileged user `doudu`, with `--dangerously-skip-permissions` and web search enabled. Assume that a prompt injection (say, from a malicious news article) can run any command as `doudu`. The setup is built so that this does not turn into root:

- **Root only runs and writes root-owned files.** cron runs `/usr/local/sbin/restart_claude.sh` and `/usr/local/sbin/healthcheck.sh`, and their output goes to `/var/log/doudou/`. `doudu` can write to none of these paths. Keep anything root executes or writes out of `/home/doudu`: `doudu` owns that directory, so it can rename and replace any file in it, including a root-owned `chmod 444` one.
- **The scripts never hand `doudu` root's terminal or open files.** Both scripts detach from the terminal before they start anything as `doudu`. Every `sudo -u doudu` call gets no TTY, no log file descriptor and a timeout. The restart lock lives in `/run/doudou`, which only root can enter.
- **Look at the bot only as `doudu`:** `sudo -u doudu tmux attach -t =doudu`. Never point a root `tmux` at `doudu`'s socket, and don't use `su - doudu` from a root shell.

The system prompt lives in `/etc/claude-code/CLAUDE.md`, Claude Code's [managed memory](https://code.claude.com/docs/en/memory) location. It is root-owned, loads by default in every session whatever the working directory, and can't be skipped with `claudeMdExcludes`. Doudou can read it but cannot rewrite it.

**What this does not stop.** An injected session runs as `doudu`, so it can still change what later sessions load or run, for example `~/CLAUDE.md` (Claude starts in `/home/doudu`, so this loads as project instructions), `~/.claude/CLAUDE.md`, hooks in `~/.claude/settings.json`, auto memory, or `~/.bashrc`, which runs before the launch command and can change how `claude` starts, including whether it loads any CLAUDE.md at all. It can also read anything `doudu` can, such as the Telegram bot token and Claude's login. So the root-owned prompt only stops the model from being talked into editing that one file; it is not an isolation boundary. The boundary this setup relies on is the Unix user: root never runs or writes any of those files, so none of them gets `doudu` to root.

Self-iteration ("evolve": Doudou proposes a diff, I apply it) doesn't need write access: a human applies the change to `/etc/claude-code/CLAUDE.md` as root.

> **If you deployed an earlier version of this repo:** it put the scripts, the logs and `CLAUDE.md` in `/home/doudu`, which the service user owns. Root's cron ran and wrote files there, so anything running as `doudu`, including a prompt-injected Doudou, could get root. To fix it:
> - Don't move the old files: `doudu` could have changed them. Install fresh copies from this repo as in [Setup](#setup-for-your-own-server), replace both lines in root's crontab, and overwrite `/etc/logrotate.d/doudou`.
> - Read the old `/home/doudu/CLAUDE.md` before reusing any of it, then delete it and the old `restart_claude.sh` and `healthcheck.sh` from `/home/doudu`. A `CLAUDE.md` left there still loads as project instructions.
> - If Doudou read untrusted web content while the old layout was live, you can't rule out that root was taken. Rebuild the server rather than patching it, and rotate the Telegram bot token and the Claude login.

## Operational hardening

Small pieces of infrastructure that aren't flashy but keep the system from dying silently:

- **Log rotation** via `/etc/logrotate.d/doudou` — `healthcheck.log` and `cron.log` live in root-owned `/var/log/doudou`, rotate daily, keep 7 days compressed. Without this, a runaway restart loop could fill the droplet's disk overnight.
- **One restart at a time** — `restart_claude.sh` takes an `flock` lock, so the daily restart and a healthcheck restart that fire in the same minute don't both type the launch command.
- **Fail closed** — if the old tmux session won't die or a new one can't be created, the restart stops and logs why instead of typing the launch command into whatever is there. Leftover `claude` / `bun` processes get `SIGKILL` after 5 seconds, and the restart stops if any survive, so the old plugin isn't left polling the same bot token as the new one.

## Setup (for your own server)

Assumes an Ubuntu droplet with `tmux`, `bun`, and the Claude Code CLI installed.

```bash
# 1. Create the service user (keep it out of sudo, adm and staff)
sudo useradd -m -s /bin/bash doudu

# 2. Log in and install the Telegram plugin as that user (follow prompts).
#    -i uses doudu's own PATH and starts in /home/doudu
sudo -iu doudu claude

# 3. Write your system prompt — root-owned, outside doudu's home
sudo install -d -m 0755 -o root -g root /etc/claude-code
sudo install -m 0644 -o root -g root CLAUDE.md.example /etc/claude-code/CLAUDE.md
sudoedit /etc/claude-code/CLAUDE.md        # add your personal context

# 4. Install scripts and the log directory — root-owned, outside doudu's home
sudo install -o root -g root -m 0755 restart_claude.sh healthcheck.sh /usr/local/sbin/
sudo install -d -m 0750 -o root -g adm /var/log/doudou
sudo -u doudu mkdir -p /home/doudu/doudu-data   # Doudou's own data files

# 5. Configure log rotation
sudo tee /etc/logrotate.d/doudou > /dev/null <<'LOGROTATE'
/var/log/doudou/*.log {
    daily
    missingok
    rotate 7
    compress
    delaycompress
    notifempty
    create 0640 root adm
}
LOGROTATE
sudo logrotate -d /etc/logrotate.d/doudou   # dry run; should report no errors

# 6. Start it once by hand and finish first-run setup
sudo /usr/local/sbin/restart_claude.sh
sudo -u doudu tmux attach -t =doudu
# accept the first-run prompts (bypass-permissions warning, folder trust),
# then run /context all: Memory files should list /etc/claude-code/CLAUDE.md
# detach with Ctrl-b d, then check the healthcheck can see both processes:
pgrep -u doudu -x claude && pgrep -u doudu -x bun

# 7. Install cron last (root crontab) — /var/log/doudou must exist first
sudo crontab -e
# paste the two lines from crontab.example
```

## While it ran

Doudou ran daily on 1 vCPU / 2 GB and recovered from crashes without help. The one failure no script could fix: when Claude's Anthropic OAuth token expired, a human had to run `/login`.

## Known issues fixed after retirement

Matt Abate reported the first three after reading the code; the fourth was reported privately. All four were fixed after Doudou was retired:

- [#1](https://github.com/EM917/doudou/issues/1) — as committed, `healthcheck.sh` looked for the tmux session as root, on root's tmux socket, while the session lives on `doudu`'s. A box running this copy would fail check 1 every time, restart Claude every 5 minutes and never reach checks 2 and 3. It now checks as `doudu`.
- [#2](https://github.com/EM917/doudou/issues/2) — the daily restart and the healthcheck both run at 11:00, and nothing stopped two restarts from overlapping, so a second launch command could be typed into the running Claude. `restart_claude.sh` now takes a lock and won't send the launch command unless it created a fresh session, and the healthcheck skips its checks for 4 minutes after a restart.
- [#3](https://github.com/EM917/doudou/issues/3) — `tmux new-session` had no `-c`, so a manual run from another directory started Claude there, where it never found `/home/doudu/CLAUDE.md` and ran without its system prompt. The session now always starts in `/home/doudu`, and the system prompt now lives in `/etc/claude-code/`, which loads whatever the directory.
- Reported privately: the scripts and logs that root's cron uses lived in a directory the service user owns, which gave the service user a path to root. See [Security](#security).

## Roadmap

What a v2 would have changed:

- **Drop the CLI for the Anthropic Python SDK** — replaces tmux + simulated keystrokes with a proper daemon (systemd or Docker). Also eliminates the fixed `sleep` in `restart_claude.sh` before the launch command is typed, which shell-init time can exceed under CPU pressure.
- **Separate state layers** — short-term conversation / long-term structured data (SQLite) / retrieval memory (vector DB + RAG), instead of concatenating everything into one Markdown file.
- **Sandbox `web_search`** — allowlist trusted sources to shrink the prompt-injection surface.
- **Tighten the permission model beyond `CLAUDE.md`** — `--dangerously-skip-permissions` lets Claude do anything `doudu` can, including rewriting the user-level files Claude Code loads as instructions (see [Security](#security)). Once long-term state moves to SQLite + a vector store, those files need the same root-owned treatment (or structured read-only paths) that the system prompt has. A root-owned `/etc/claude-code/managed-settings.json` can turn off auto memory (`autoMemoryEnabled`) and non-managed hooks (`allowManagedHooksOnly`), but that only holds if Claude is launched by a root-controlled unit rather than from `doudu`'s shell. The trust boundary should shrink as persistent data grows, not the other way around.
- **Liveness vs. readiness health checks** — `pgrep` proves the process is alive, not that it's still responding. In v2, each successful Telegram reply would `touch` a heartbeat file, and healthcheck would trip on stale timestamps rather than missing PIDs.

While it ran, I deliberately held off on the v2 rewrite: the system ran every day and the ugliness was survivable. Every refactor is a new bug opportunity, and a working system with 100+ days of uptime earns patience.

---

MIT License. Bring your own Claude subscription.
