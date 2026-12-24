#!/bin/bash
# Checks compose.yaml with made-up secrets, in a temporary copy of the repo. Needs Docker.
# The gateway looks for Telegram and the Claude API in its own container here, so nothing contacts them.
set -euo pipefail

copy=$(mktemp -d "${TMPDIR:-/tmp}/doudou-check.XXXXXX")  # Docker has to be able to see this folder
cp -R "$(dirname "$0")/../." "$copy"
cd "$copy"
canary="canary-$RANDOM$RANDOM" probe="probe-$RANDOM$RANDOM"
# This time zone has an older name, which the system in the image does not know.
sed -e 's/^allowed_user_id = 0/allowed_user_id = 1/' -e 's|^timezone = "UTC"|timezone = "US/Pacific"|' \
    config.example.toml > config.toml
printf 'TELEGRAM_BOT_TOKEN=%s\nANTHROPIC_API_KEY=%s\n' "$canary" "$canary" > secrets.env
chmod 600 config.toml secrets.env
mkdir -p data workspace
printf 'services: {gateway: {extra_hosts: [api.telegram.org:127.0.0.1, api.anthropic.com:127.0.0.1]}}\n' > no-api.yaml
DOUDOU_UID=$(id -u)
export DOUDOU_UID COMPOSE_PROJECT_NAME="doudou-check-$RANDOM" COMPOSE_FILE=compose.yaml:no-api.yaml
trap 'docker compose down --volumes --rmi local; rm -rf "$copy"' EXIT

fail() { echo "FAILED: $1"; docker compose logs; exit 1; }
in_runner() { docker compose exec -T runner "$@"; }
in_gateway() { docker compose exec -T gateway "$@"; }
in_daemon() {  # HTTPS_PROXY as Docker sets it when a proxy is in its own settings; ours has to win
    docker compose run --rm -T --no-deps -e HTTPS_PROXY=http://127.0.0.1:9 --entrypoint python daemon -c "$1"
}
connect='import socket; socket.create_connection(("1.1.1.1", 443), 10)'

docker compose build
docker compose up -d runner gateway
for _ in {1..50}; do in_runner test -S /run/doudou/runner.sock && break; sleep 0.2; done
in_runner test -S /run/doudou/runner.sock || fail "the runner did not start"

echo "== the runner has no network, and the gateway does"
runner=$(docker compose ps -q runner)
[ "$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$runner")" = none ] || fail "the runner is on a network"
if in_runner python -c "$connect"; then fail "the runner reached the internet"; fi
in_gateway python -c "$connect" || fail "the gateway has no network, so the checks above and below prove nothing"

echo "== the daemon has no way out but the gateway, and that one leads to Telegram and the Claude API alone"
in_gateway python -c 'import socket; socket.getaddrinfo("example.com", 443)' || fail "the gateway finds no names"
in_daemon '
import socket
from urllib.request import urlopen
def problem(attempt, *args):
    try:
        return f"none: {attempt(*args)}"
    except OSError as error:
        return str(error)
def check(expected, *attempt):
    assert expected in problem(*attempt), (attempt, problem(*attempt))
check("unreachable", socket.create_connection, ("1.1.1.1", 443), 10)
check("name resolution", socket.getaddrinfo, "example.com", 443)
check("403", urlopen, "https://example.com")
check("502", urlopen, "https://api.telegram.org")  # past the list, and then nobody is there
check("502", urlopen, "https://api.anthropic.com")
assert socket.gethostbyname("host.docker.internal") == socket.gethostbyname("gateway"), "no way to Ollama"
' || fail "the daemon can reach too much or too little"
addresses() { docker network inspect -f '{{json .IPAM.Config}}' "${COMPOSE_PROJECT_NAME}_$1"; }
[[ $(addresses default) == *Gateway* && $(addresses inside) == *Subnet* ]] ||
    fail "no address could be read, so the next check would prove nothing"
[[ $(addresses inside) != *Gateway* ]] || fail "the daemon can reach this computer. Is Docker older than 28?"
# Read, not tried: a connection would go on to a real Ollama if there is one.
command=$(docker inspect -f '{{.Config.Cmd}}' "$(docker compose ps -q gateway)")
[[ $command == *" 11434=host.docker.internal:11434]" ]] || fail "the gateway does not lead to Ollama: $command"
in_gateway grep -q host.docker.internal /etc/hosts || fail "the gateway does not know the address of this computer"

echo "== the runner and the gateway cannot see the secrets or the log"
check_secrets() {  # arguments: the service, its mounts, and a text that is in one of its files
    local container mounts settings environments
    container=$(docker compose ps -q "$1")
    mounts=$(docker inspect -f '{{range .Mounts}}{{.Destination}} {{end}}' "$container" | tr ' ' '\n' | sort | xargs)
    [ "$mounts" = "$2" ] || fail "unexpected mounts in the $1: $mounts"
    settings=$(docker inspect "$container")
    [[ $settings != *"$canary"* ]] || fail "a secret is in the settings of the $1"
    environments=$(docker compose exec -T "$1" sh -c 'cat /proc/[0-9]*/environ | tr "\0" "\n"')
    [[ $environments == *PATH=* ]] || fail "no environment could be read, so the next check would prove nothing"
    [[ $environments != *"$canary"* ]] || fail "a secret is in an environment of the $1"
    find_file() { docker compose exec -T "$1" grep -rqs --exclude-dir=proc --exclude-dir=sys "$2" /; }
    find_file "$1" "$3" || fail "the file search does not work, so the next check would prove nothing"
    if find_file "$1" "$canary"; then fail "a secret is in a file of the $1"; fi
}
echo "$probe" > workspace/probe
check_secrets runner "/run/doudou /workspace" "$probe"
check_secrets gateway "" CONNECT_SECONDS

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

echo "== all run in the background, and the daemon comes back when it dies"
starts() { docker compose logs daemon | grep -c "daemon: polling Telegram"; }
wait_for_starts() {  # arguments: how many, and how many seconds to watch after that
    for _ in {1..100}; do
        [ "$(starts)" = "$1" ] && break
        sleep 0.3
    done
    sleep "$2"  # a daemon that cannot stay up would have started again by now
    [ "$(starts)" = "$1" ]
}
docker compose up --detach
wait_for_starts 1 10 || fail "the daemon did not start"
docker compose exec -T daemon python -c '
import os, signal
for pid in map(int, filter(str.isdigit, os.listdir("/proc"))):
    if pid not in (1, os.getpid()) and b"doudou.daemon" in open(f"/proc/{pid}/cmdline", "rb").read():
        os.kill(pid, signal.SIGKILL)
' || true  # the container ends under this command
wait_for_starts 2 5 || fail "the daemon did not come back"
in_runner test -S /run/doudou/runner.sock || fail "the runner is gone"

echo "All container checks passed."
