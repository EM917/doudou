#!/bin/bash
# 干净重启 Doudou — 由 cron 每日凌晨 4am PDT (11am UTC) 调用,或 healthcheck 触发

export HOME=/root
export TERM=xterm-256color
export PATH=/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin

echo "[$(date)] Restarting Claude..."

# 杀掉 doudu 用户下的 claude 和 bun 进程
pkill -u doudu claude 2>/dev/null
pkill -u doudu bun 2>/dev/null
sleep 5

# 杀掉旧 tmux session
sudo -u doudu tmux kill-session -t doudu 2>/dev/null
sleep 2

# 直接以 doudu 身份建 tmux session — 避开 root→su 的 PTY 初始化竞态
sudo -u doudu tmux new-session -d -s doudu
sleep 2

# 在 doudu 的 tmux session 里启动 claude + telegram 插件
sudo -u doudu tmux send-keys -t doudu "claude --channels plugin:telegram@claude-plugins-official --dangerously-skip-permissions" Enter

echo "[$(date)] Restart complete"
