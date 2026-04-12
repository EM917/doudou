#!/bin/bash
export HOME=/root
export TERM=xterm-256color
export PATH=/usr/local/bin:/usr/bin:/bin:/usr/local/sbin:/usr/sbin:/sbin

echo "[$(date)] Restarting Claude..."

pkill -u doudu claude 2>/dev/null
pkill -u doudu bun 2>/dev/null
sleep 5

tmux kill-session -t doudou 2>/dev/null
sleep 2

tmux new-session -d -s doudou
tmux send-keys -t doudou "su - doudu" Enter
sleep 3
tmux send-keys -t doudou "claude --channels plugin:telegram@claude-plugins-official --dangerously-skip-permissions" Enter

echo "[$(date)] Restart complete"