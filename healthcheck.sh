#!/bin/bash
# Doudou 健康检查 — 每 5 分钟由 cron 调用
# 检测 tmux session / claude 进程 / bun (telegram) 进程是否存活
# 任何一个死了就触发 restart_claude.sh

export PATH=/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin
LOG=/home/doudu/doudu-data/healthcheck.log
TS=$(date '+%Y-%m-%d %H:%M:%S')

# 检查 1: tmux session
if ! tmux has-session -t doudu 2>/dev/null; then
    echo "[$TS] tmux session missing — restarting" >> "$LOG"
    /home/doudu/restart_claude.sh >> "$LOG" 2>&1
    exit 0
fi

# 检查 2: doudu 用户下的 claude 进程 (-x 精确匹配进程名)
if ! pgrep -u doudu -x claude > /dev/null; then
    echo "[$TS] claude process dead — restarting" >> "$LOG"
    /home/doudu/restart_claude.sh >> "$LOG" 2>&1
    exit 0
fi

# 检查 3: doudu 用户下的 bun 进程 (telegram plugin)
if ! pgrep -u doudu -x bun > /dev/null; then
    echo "[$TS] bun/telegram plugin dead — restarting" >> "$LOG"
    /home/doudu/restart_claude.sh >> "$LOG" 2>&1
    exit 0
fi

exit 0
