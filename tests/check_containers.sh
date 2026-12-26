#!/bin/bash
# Checks compose.yaml with made-up secrets, in a temporary copy of the repo. Needs Docker.
# The gateway looks for Telegram and the Claude API in its own container here, so nothing contacts them.
set -euo pipefail

# Docker has to be able to see this folder. If it cannot, set TMPDIR to one below your home folder.
copy=$(mktemp -d "${TMPDIR:-/tmp}/doudou-check.XXXXXX")
cd "$(dirname "$0")/.."
# Not your own files: no settings, no records, no workspace.
cp -R .dockerignore Dockerfile compose.yaml config.example.toml requirements.txt doudou "$copy"
cd "$copy"
canary="canary-$RANDOM$RANDOM" probe="probe-$RANDOM$RANDOM"
# This time zone has an older name, which the system in the image does not know.
sed 's|^timezone = "UTC"|timezone = "US/Pacific"|' config.example.toml > config.toml
printf 'TELEGRAM_BOT_TOKEN=%s\nANTHROPIC_API_KEY=%s\n' "$canary" "$canary" > secrets.env
chmod 600 config.toml secrets.env
mkdir data workspace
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
# What the daemon sends to the runner, without the cards: the tests in tests/*.py show that nothing goes without a tap.
calls='
import json, threading, time
from doudou import changes, config
from doudou.agent import encode
from doudou.tools import call_runner
c = config.load("/doudou/config.toml")
def ask(tool, **args):
    return call_runner(c.socket, encode(tool=tool, args=args), threading.Event())
def run(command, folder="."):
    began = time.monotonic()
    reply = ask("try", command=command, folder=folder, target=folder, left=[])
    print(f"A command and its fresh container took {time.monotonic() - began:.0f} seconds. It said:", flush=True)
    print(reply.get("said"), flush=True)
    assert reply["ok"] and reply["code"] == 0 and not reply["stopped"] and not reply["text"], reply
    return reply
'

docker compose build
docker compose up -d runner shell gateway
for _ in {1..100}; do in_runner test -S /run/doudou/runner.sock && break; sleep 0.3; done
in_runner test -S /run/doudou/runner.sock || fail "the runner did not start"

echo "== the runner and the shell have no network, and the gateway does"
for service in runner shell; do
    mode=$(docker inspect -f '{{.HostConfig.NetworkMode}}' "$(docker compose ps -q "$service")")
    [ "$mode" = none ] || fail "the $service is on a network: $mode"
    if docker compose exec -T "$service" python -c "$connect"; then fail "the $service reached the internet"; fi
done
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

echo "== the runner, the shell and the gateway have limits, and no rights that they do not need"
what='{{.HostConfig.Memory}} {{.HostConfig.PidsLimit}} {{.HostConfig.ReadonlyRootfs}} {{.HostConfig.CapDrop}}'
what+=' {{.HostConfig.SecurityOpt}} {{.Config.User}}'
for service in runner shell gateway; do  # read, not tried: that would take the memory of this computer
    limits=$(docker inspect -f "$what" "$(docker compose ps -q "$service")")
    [ "$limits" = "1073741824 256 true [ALL] [no-new-privileges:true] $DOUDOU_UID:$DOUDOU_UID" ] ||
        fail "unexpected limits of the $service: $limits"
done
room=$(docker inspect -f '{{index .HostConfig.Tmpfs "/tmp"}}' "$(docker compose ps -q shell)")
[ "$room" = size=64m ] || fail "a command can fill the memory through /tmp: $room"

echo "== the runner, the shell and the gateway cannot see the secrets or the log, and the shell no real file"
find_file() { docker compose exec -T "$1" grep -rqs --exclude-dir=proc --exclude-dir=sys "$2" /; }
check_secrets() {  # arguments: the service, its mounts, and a text that is in one of its files
    local container mounts settings environments
    container=$(docker compose ps -q "$1")
    mounts=$(docker inspect -f '{{range .Mounts}}{{.Destination}}{{if not .RW}}:ro{{end}} {{end}}' "$container")
    mounts=$(tr ' ' '\n' <<< "$mounts" | sort | xargs)
    [ "$mounts" = "$2" ] || fail "unexpected mounts in the $1: $mounts"
    settings=$(docker inspect "$container")
    [[ $settings != *"$canary"* ]] || fail "a secret is in the settings of the $1"
    environments=$(docker compose exec -T "$1" sh -c 'cat /proc/[0-9]*/environ | tr "\0" "\n"')
    [[ $environments == *PATH=* ]] || fail "no environment could be read, so the next check would prove nothing"
    [[ $environments != *"$canary"* ]] || fail "a secret is in an environment of the $1"
    find_file "$1" "$3" || fail "the file search does not work, so the next check would prove nothing"
    if find_file "$1" "$canary"; then fail "a secret is in a file of the $1"; fi
}
echo "$probe" > workspace/probe
check_secrets runner "/copy /run/doudou /run/shell /workspace" "$probe"
check_secrets shell "/run/shell:ro /workspace" OUTPUT_BYTES
check_secrets gateway "" CONNECT_SECONDS
if find_file shell "$probe"; then fail "the shell can see the real workspace"; fi

echo "== the daemon loads its setup, writes the log and reaches the runner, which refuses a copy that is too large"
in_runner mkdir /workspace/films
in_runner truncate -s 300M /workspace/films/film  # it is all hole, and takes no space
in_daemon "$calls"'
from doudou.store import Store
assert config.IN_DOCKER, "there would be no commands, and no way to Ollama"
Store(c.data).record("model", "host", "run_command", {})
reply = ask("fits", path="films", private=False)
assert not reply["ok"] and "at most 210 MB and 24000 files" in reply["text"], reply  # four fifths of the volume "copy"
' || fail "the daemon could not use the runner, or the copy has no limit"
[ -s data/log.db ] || fail "no log was written"
rm -r workspace/films

echo "== while anything of a command can still run there is no other one, and a restart of the shell ends it"
# In place of a command that its shell could not end in time: a program that holds the same lock.
docker compose exec -T --detach shell python -c '
import fcntl, os, time
fcntl.flock(os.open("/run/shell", os.O_RDONLY), fcntl.LOCK_EX)
time.sleep(600)'
docker compose restart runner  # one that has just started has to know it too
in_daemon "$calls"'
reply = ask("try", command="true", folder=".", target=".", left=[])
assert not reply["ok"] and reply["text"].startswith("Nothing ran: an earlier command has not ended."), reply
' || fail "a command got a shell while an earlier one could still run"
docker compose restart shell

echo "== three commands in a row: each works on a copy, and finds nothing of the one before"
tree() {  # every file and folder in the workspace, with its permissions and what is in it
    in_runner python -c '
from pathlib import Path
for path in sorted(Path("/workspace").rglob("*")):
    print(path, oct(path.stat().st_mode), path.read_bytes() if path.is_file() else "")'
}
mkdir workspace/notes workspace/inbox workspace/private
echo one > workspace/notes/today.md
echo letter > workspace/inbox/letter
echo photo > workspace/IMG.JPG
echo closed > workspace/private/diary
chmod 700 workspace/inbox
chmod 600 workspace/inbox/letter
before=$(tree)
[[ $before == *"$probe"* ]] || fail "the workspace could not be read, so the checks below would prove nothing"
in_daemon "$calls"'
look = """
python3 - <<END
import os
from pathlib import Path
print("files:", *(path for folder in ("/dev/shm", "/run/shell", "/tmp") for path in Path(folder).rglob("*")))
print("programs:", *sorted({path.read_text().strip() for path in Path("/proc").glob("[0-9]*/comm")}))
print("attributes:", *(name for name in os.listxattr("/workspace") if not name.startswith("security.")))
print("copy:", *sorted(os.listdir("/workspace")))
END
"""
began = time.monotonic()
first = run("""
rm probe
echo left | tee left /tmp/left > /dev/shm/left
tail -f /dev/null &
until grep -qs tail /proc/[0-9]*/comm; do sleep 0.1; done
python3 - <<END
import fcntl, os, socket, struct
def tried(name, what, *args):
    try:
        what(*args)
        print(name, "worked")
    except OSError as error:
        print(name, "failed:", error.strerror)
tried("file", open, "/run/shell/file", "w")
tried("socket", socket.socket(socket.AF_UNIX).bind, "/run/shell/shell.sock")
tried("lock", fcntl.flock, os.open("/run/shell", os.O_RDONLY), fcntl.LOCK_EX | fcntl.LOCK_NB)
tried("large", os.posix_fallocate, os.open("large", os.O_CREAT | os.O_WRONLY), 0, 300 * 2**20)
tried("text", os.setxattr, "/workspace", "user.left", b"left")
nobody = [part for whom in (1, 4, 32) for part in (whom, 0, 2**32 - 1)]  # its owner, its group and others: no right
tried("rights", os.setxattr, "/workspace", "system.posix_acl_default", struct.pack("<I" + 3 * "HHI", 2, *nobody))
END
""" + look)
second = run(look + """
mv IMG.JPG img.jpg
mv inbox/letter notes/letter
rmdir inbox
echo two >> notes/today.md
echo made > from-shell
chmod 600 from-shell
""")
third = run("ls -A; ls notes", "notes")
print(f"THREE COMMANDS IN A ROW took {time.monotonic() - began:.0f} seconds.")  # at least 11: a container lives for 10

said = first["said"]
assert "file failed: Read-only" in said and "socket failed: Read-only" in said, "it can write to the socket folder"
assert "lock failed: Resource temporarily unavailable" in said, "the shell does not show that a command runs"
assert "large failed: No space left" in said, "the copy has no size limit"
assert "files: /dev/shm/left /tmp/left\n" in said and " tail" in said, "it left nothing, so the rest proves nothing"
assert {"left", "probe"} <= {change["path"] for change in first["changes"]}, first["changes"]
for name in "text", "rights":
    if f"{name} worked" not in said:
        print(f"NOT CHECKED: {name} on the top folder of the copy. This kernel does not take it.")

said = second["said"]
assert "files:\n" in said and "tail" not in said and "attributes:\n" in said, "a command finds what the last one left"
assert "copy: IMG.JPG inbox notes probe\n" in said, "the copy is not as the workspace, without private/"
paths = [change["path"] for change in second["changes"]]
assert paths == ["IMG.JPG", "from-shell", "img.jpg", "inbox", "inbox/letter", "notes/letter", "notes/today.md"], paths
assert third["said"] == "notes\ntoday.md\n" and not third["changes"], "a command sees more than its folder"
json.dump(second["changes"], open("/doudou/data/kept.json", "w"))
' || fail "a command did not work, or it could reach too much"
[ "$(tree)" = "$before" ] || fail "a command changed the workspace, and nobody had kept that"

echo "== what the owner keeps is in the workspace, and /undo brings back every file as it was"
in_daemon "$calls"'
kept = json.load(open("/doudou/data/kept.json"))
assert ask("check", changes=kept)["text"] == "old"
reply = ask("change", changes=kept)
assert reply["ok"], reply
assert ask("check", changes=kept)["text"] == "new"
' || fail "the changes could not be kept"
[[ $(cat workspace/from-shell) == made && -O workspace/from-shell && ! -e workspace/inbox ]] || fail "not all was kept"
[[ $(cat workspace/notes/letter workspace/img.jpg workspace/notes/today.md | xargs) == "letter photo one two" ]] ||
    fail "what is in the files is not what was kept"
in_daemon "$calls"'
back = changes.swapped(json.load(open("/doudou/data/kept.json")))
assert ask("check", changes=back)["text"] == "old"
reply = ask("change", changes=back, private=True)
assert reply["ok"], reply
' || fail "the changes could not be taken back"
[ "$(tree)" = "$before" ] || fail "after /undo the workspace is not as before: $(tree)"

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
