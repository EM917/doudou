#!/bin/bash
# Doudou launch script — runs Claude Code directly

echo "⏳ Waiting 3s for old processes to exit..."
sleep 3

echo "🚀 Starting Doudou..."
cd /home/doudu
exec claude --dangerously-skip-permissions