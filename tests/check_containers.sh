#!/bin/bash
# Checks compose.yaml with made-up secrets, in a temporary copy of the repo. Needs Docker.
# Telegram's name leads back into the container here, so nothing contacts Telegram or a model API.
set -euo pipefail

copy=$(mktemp -d "${TMPDIR:-/tmp}/doudou-check.XXXXXX")  # Docker has to be able to see this folder
cp -R "$(dirname "$0")/../." "$copy"
cd "$copy"
canary="canary-$RANDOM$RANDOM" probe="probe-$RANDOM$RANDOM"
sed 's/^allowed_user_id = 0/allowed_user_id = 1/' config.example.toml > config.toml
printf 'TELEGRAM_BOT_TOKEN=%s\nANTHROPIC_API_KEY=%s\n' "$canary" "$canary" > secrets.env
chmod 600 config.toml secrets.env
mkdir -p data workspace
printf 'services: {daemon: {extra_hosts: ["api.telegram.org:127.0.0.1"]}}\n' > no-telegram.yaml
DOUDOU_UID=$(id -u)
export DOUDOU_UID COMPOSE_PROJECT_NAME="doudou-check-$RANDOM" COMPOSE_FILE=compose.yaml:no-telegram.yaml
trap 'docker compose down --volumes --rmi local; rm -rf "$copy"' EXIT

fail() { echo "FAILED: $1"; docker compose logs; exit 1; }
in_runner() { docker compose exec -T runner "$@"; }
in_daemon() { docker compose run --rm -T --no-deps --entrypoint python daemon -c "$1"; }
connect='import socket; socket.create_connection(("1.1.1.1", 443), 10)'

docker compose build
docker compose up -d runner
for _ in {1..50}; do in_runner test -S /run/doudou/runner.sock && break; sleep 0.2; done
in_runner test -S /run/doudou/runner.sock || fail "the runner did not start"

echo "== the runner has no network, and the daemon does"
runner=$(docker compose ps -q runner)
[ "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$runner")" = none ] || fail "the runner is on a network"
if in_runner python -c "$connect"; then fail "the runner reached the internet"; fi
in_daemon "$connect" || fail "the daemon has no network, so the check above proves nothing"

echo "== the runner cannot see the secrets or the log"
mounts=$(docker inspect -f '{{range .Mounts}}{{.Destination}} {{end}}' "$runner" | tr ' ' '\n' | sort | xargs)
[ "$mounts" = "/run/doudou /workspace" ] || fail "unexpected mounts: $mounts"
settings=$(docker inspect "$runner")
[[ $settings != *"$canary"* ]] || fail "a secret is in the container settings"
environments=$(in_runner sh -c 'cat /proc/[0-9]*/environ | tr "\0" "\n"')
[[ $environments == *PATH=* ]] || fail "no environment could be read, so the next check would prove nothing"
[[ $environments != *"$canary"* ]] || fail "a secret is in an environment"
find_in_runner() { in_runner grep -rqs --exclude-dir=proc --exclude-dir=sys "$1" /; }
echo "$probe" > workspace/probe
find_in_runner "$probe" || fail "the file search does not work, so the next check would prove nothing"
if find_in_runner "$canary"; then fail "a secret is in a file"; fi

echo "== the daemon loads its setup, writes the log and reaches the runner"
in_daemon '
import threading
from doudou import config
from doudou.agent import encode
from doudou.store import Store
from doudou.tools import call_runner
c = config.load("/doudou/config.toml")
assert config.IN_DOCKER, "host.docker.internal would be refused as the address of Ollama"
Store(c.data).record("model", "host", "run_command", {})
request = encode(tool="run_command", args={"command": "touch from-runner"})
reply = call_runner(c.socket, request, threading.Event())
assert reply["ok"], reply
' || fail "the daemon could not use the runner"
[ -s data/log.db ] || fail "no log was written"
[ -O workspace/from-runner ] || fail "the command did not run as this user in the workspace"

echo "== both run in the background, and the daemon comes back when it dies"
starts() { docker compose logs daemon | grep -c "daemon: polling Telegram"; }
wait_for_starts() {
    for _ in {1..100}; do
        [ "$(starts)" = "$1" ] && break
        sleep 0.3
    done
    sleep 10  # a daemon that cannot stay up would have started again by now
    [ "$(starts)" = "$1" ]
}
docker compose up --detach
wait_for_starts 1 || fail "the daemon did not start"
docker compose exec -T daemon python -c '
import os, signal
for pid in map(int, filter(str.isdigit, os.listdir("/proc"))):
    if pid not in (1, os.getpid()) and b"doudou.daemon" in open(f"/proc/{pid}/cmdline", "rb").read():
        os.kill(pid, signal.SIGKILL)
' || true  # the container ends under this command
wait_for_starts 2 || fail "the daemon did not come back"
in_runner test -S /run/doudou/runner.sock || fail "the runner is gone"

echo "All container checks passed."
