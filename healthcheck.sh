#!/bin/bash
# Doudou 健康检查 — 每 5 分钟由 root 的 cron 调用 (输出由 crontab 重定向到 /var/log/doudou/healthcheck.log)
# 检测 tmux session / claude 进程 / bun (telegram) 进程是否存活, 任何一个死了就触发 restart_claude.sh
# 安装位置: /usr/local/sbin/healthcheck.sh (root:root 0755)。

# 先脱离终端再执行: 手动从 SSH 运行时, doudu 的进程拿不到管理员的 tty (防 TIOCSTI)
if [ -z "${DOUDOU_DETACHED:-}" ]; then
    DOUDOU_DETACHED=1 exec /usr/bin/setsid -w /bin/bash "$0" "$@" </dev/null
fi

export PATH=/usr/sbin:/usr/bin:/sbin:/bin   # root 自己执行的命令不从 /usr/local 取

SESSION=doudu
RESTART=/usr/local/sbin/restart_claude.sh
COOLDOWN=240                                # 重启后 4 分钟内不检查, 留给 claude 和 bun 启动
TS=$(date '+%Y-%m-%d %H:%M:%S')

# 刚重启过就先不查
if [ -f /run/doudou/last-restart ] && [ $(( $(date +%s) - $(stat -c %Y /run/doudou/last-restart) )) -lt "$COOLDOWN" ]; then
    exit 0
fi

restart() {
    echo "[$TS] $1 — restarting"
    "$RESTART"
    exit 0
}

# 检查 1: tmux session — 建在 doudu 自己的 tmux socket 上, 必须以 doudu 身份查 (Issue #1)
timeout -k 5 15 sudo -H -u doudu tmux has-session -t "=$SESSION" </dev/null >/dev/null 2>&1 \
    || restart "tmux session missing"

# 检查 2: doudu 用户下的 claude 进程 (-x 精确匹配进程名)
pgrep -u doudu -x claude > /dev/null || restart "claude process dead"

# 检查 3: doudu 用户下的 bun 进程 (telegram plugin)
pgrep -u doudu -x bun > /dev/null || restart "bun/telegram plugin dead"

exit 0
