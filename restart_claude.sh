#!/bin/bash
# 干净重启 Doudou — 由 root 的 cron 每日 11:00 (系统时区, droplet 默认 UTC) 调用,或由 healthcheck 触发
# 安装位置: /usr/local/sbin/restart_claude.sh (root:root 0755)。
# 不要放在 /home/doudu 下: root 会执行它,而 doudu 能替换自己目录里的任何文件。

# 先脱离终端再执行: 手动从 SSH 运行时, doudu 的进程拿不到管理员的 tty (防 TIOCSTI 往 root shell 塞命令)。
# 副作用: 手动运行时 Ctrl-C 只会结束等待的父进程, 重启本身会继续做完。
if [ -z "${DOUDOU_DETACHED:-}" ]; then
    DOUDOU_DETACHED=1 exec /usr/bin/setsid -w /bin/bash "$0" "$@" </dev/null
fi

export PATH=/usr/sbin:/usr/bin:/sbin:/bin   # root 自己执行的命令不从 /usr/local 取 (经 sudo 的 tmux 仍按 sudo 的 secure_path 查找)
export TERM=xterm-256color

SESSION=doudu
WORKDIR=/home/doudu                          # Claude 的工作目录
RUNDIR=/run/doudou                           # 锁和冷却时间戳, root 0700; /run 开机清空, 所以每次都建

install -d -m 0700 -o root -g root "$RUNDIR"

# 以 doudu 身份执行: 带超时; 不给它终端、不给它 root 打开的日志 fd、不给它锁的 fd 9
as_doudu() { timeout -k 5 20 sudo -H -u doudu "$@" </dev/null >/dev/null 2>&1 9>&-; }

# 同一时间只允许一个重启 (每日重启和 healthcheck 可能同时触发) (Issue #2)
exec 9>"$RUNDIR/restart.lock" && flock -n 9 || { echo "[$(date)] Restart already running, skipping"; exit 0; }
touch "$RUNDIR/last-restart"                 # healthcheck 的冷却期从这里算起

echo "[$(date)] Restarting Claude..."

# 杀掉 doudu 用户下的 claude 和 bun 进程 (-x 精确匹配进程名); 5 秒没退出的强制杀掉,
# 避免旧 bun 和新 bun 同时用一个 bot token 轮询 (Telegram 会返回 409)
pkill -u doudu -x claude
pkill -u doudu -x bun
sleep 5
if pgrep -u doudu -x 'claude|bun' >/dev/null; then
    echo "[$(date)] SIGTERM ignored, sending SIGKILL"
    pkill -KILL -u doudu -x claude
    pkill -KILL -u doudu -x bun
    sleep 1
    if pgrep -u doudu -x 'claude|bun' >/dev/null; then
        echo "[$(date)] claude/bun still running after SIGKILL, not starting another"
        exit 1
    fi
fi

# 杀掉旧 tmux session (=doudu 表示精确匹配, 不会误中 doudu-xxx)
as_doudu tmux kill-session -t "=$SESSION"
sleep 2
if as_doudu tmux has-session -t "=$SESSION"; then
    echo "[$(date)] old tmux session is still there, not starting a second claude (needs a human: sudo -u doudu tmux kill-server)"
    exit 1
fi

# 直接以 doudu 身份建 tmux session — 避开 root→su 的 PTY 初始化竞态
# -c 固定 tmux 的起始目录, 不再取决于调用本脚本时所在的目录 (Issue #3)
as_doudu tmux new-session -d -s "$SESSION" -c "$WORKDIR"
rc=$?
if [ "$rc" -ne 0 ]; then
    echo "[$(date)] tmux new-session failed rc=$rc (124 = timed out), not sending the start command"
    exit 1
fi
sleep 2

# 在 doudu 的 tmux session 里启动 claude + telegram 插件
as_doudu tmux send-keys -t "=$SESSION:" "claude --channels plugin:telegram@claude-plugins-official --dangerously-skip-permissions" Enter
rc=$?
if [ "$rc" -ne 0 ]; then
    echo "[$(date)] tmux send-keys failed rc=$rc, claude was not started"
    exit 1
fi

touch "$RUNDIR/last-restart"
echo "[$(date)] Restart complete"
