"""The gateway opens tunnels to the addresses it was given and to nothing else, and it holds on to nothing."""
import re
import socket
import subprocess
import sys
import threading
import types
import urllib.request

import anthropic
import pytest
from conftest import REPO, wait_until

from doudou.models import Model
from doudou.phone import Phone, TelegramError

START = """
import asyncio, sys
from doudou import gateway
{}
asyncio.run(gateway.main(*sys.argv[1:-1], plain=sys.argv[-1]))
"""
OPENED, REFUSED, UNREACHABLE = (f"HTTP/1.1 {status}\r\n\r\n".encode()
                                for status in ("200 OK", "403 Forbidden", "502 Bad Gateway"))


def free_port():
    with socket.create_server(("127.0.0.1", 0)) as server:
        return server.getsockname()[1]


class Gateway:
    """The gateway as a process, with `far` in place of the services: a test takes the connections itself."""

    def __init__(self, change="", files=256):
        self.far = socket.create_server(("127.0.0.1", 0))
        self.far.settimeout(10)
        self.port, self.plain_port, self.closed_port = free_port(), free_port(), free_port()
        self.far_port = self.far.getsockname()[1]
        command = [sys.executable, "-c", START.format(change), f"127.0.0.1:{self.port}",
                   f"localhost:{self.far_port}", f"localhost:{self.closed_port}",
                   f"{self.plain_port}=localhost:{self.far_port}"]
        self.process = subprocess.Popen(["sh", "-c", f'ulimit -n {files}; exec "$@"', "sh", *command], cwd=REPO,
                                        stderr=subprocess.PIPE, text=True)
        assert self.process.stderr.readline() == "gateway: ready\n"

    def connect(self, port=None):
        return socket.create_connection(("127.0.0.1", port or self.port), timeout=10)

    def ask(self, line):
        near = self.connect()
        near.sendall(line.format(port=self.far_port, closed=self.closed_port).encode() + b"\r\nHost: x\r\n\r\n")
        return near

    def tunnel(self):
        """Return both ends of an open tunnel."""
        near = self.ask("CONNECT localhost:{port} HTTP/1.1")
        far, _ = self.far.accept()
        far.settimeout(10)
        assert near.recv(100) == OPENED
        return near, far

    def output(self):
        """End it, and return what it wrote to stderr since it was ready."""
        self.process.kill()
        return self.process.stderr.read()

    def close(self):
        self.process.kill()
        self.process.wait()
        self.process.stderr.close()
        self.far.close()


@pytest.fixture
def start():
    started = []

    def start(*args, **options):
        started.append(Gateway(*args, **options))
        return started[-1]

    yield start
    for gateway in started:
        gateway.close()


def everything(connection):
    """Read until the other side ends."""
    return b"".join(iter(lambda: connection.recv(65536), b""))


def opens(gateway):
    try:
        return gateway.ask("CONNECT localhost:{port} HTTP/1.1").recv(100) == OPENED
    except ConnectionError:
        return False


def test_a_tunnel_carries_data_both_ways_and_a_half_close(start):
    near, far = start().tunnel()
    data = bytes(range(256)) * 4000
    for sender, receiver in ((near, far), (far, near)):  # each ends its own direction while the other stays open
        sending = threading.Thread(target=lambda: (sender.sendall(data), sender.shutdown(socket.SHUT_WR)))
        sending.start()
        assert everything(receiver) == data
        sending.join()


def test_what_the_other_side_does_not_read_is_not_piled_up(start):
    near, _far = start().tunnel()
    near.settimeout(0.5)
    with pytest.raises(TimeoutError):
        near.sendall(bytes(50_000_000))


@pytest.mark.parametrize("line", [
    "CONNECT example.com:443 HTTP/1.1", "CONNECT localhost:443 HTTP/1.1", "CONNECT 127.0.0.1:{port} HTTP/1.1",
    "CONNECT LOCALHOST:{port} HTTP/1.1", "CONNECT localhost.:{port} HTTP/1.1", "CONNECT localhost:0{port} HTTP/1.1",
    "CONNECT x@localhost:{port} HTTP/1.1", "CONNECT localhost:{port}/ HTTP/1.1", "CONNECT localhost HTTP/1.1",
    "CONNECT  localhost:{port} HTTP/1.1", "CONNECT localhost:{port}", "connect localhost:{port} HTTP/1.1",
    "GET http://localhost:{port}/secret HTTP/1.1", "", "\x16\x03\x01\xff"])
def test_anything_else_is_refused(start, line):
    gateway = start()
    assert everything(gateway.ask(line)) == REFUSED
    gateway.far.setblocking(False)
    with pytest.raises(BlockingIOError):  # nobody came
        gateway.far.accept()
    named = re.fullmatch(r"CONNECT (\S+) HTTP/1.1", line.format(port=gateway.far_port))
    assert gateway.output() == (f"gateway: refused '{named[1]}'\n" if named else "")


def test_a_head_that_does_not_end_is_cut_off(start):
    gateway = start("gateway.HEAD_SECONDS = 0.5")
    slow, long = gateway.connect(), gateway.connect()
    slow.sendall(b"CONNECT localhost:")
    long.sendall(b"x" * (2 ** 16 + 4))  # the shortest that is too long
    assert everything(slow) == everything(long) == REFUSED


def test_an_address_that_does_not_answer_or_not_in_time_is_a_502(start):
    assert everything(start().ask("CONNECT localhost:{closed} HTTP/1.1")) == UNREACHABLE
    assert everything(start("gateway.CONNECT_SECONDS = 0").ask("CONNECT localhost:{port} HTTP/1.1")) == UNREACHABLE


def test_the_plain_port_leads_to_its_one_address(start):
    gateway = start()
    near = gateway.connect(gateway.plain_port)
    near.sendall(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")  # not read as a request here
    far, _ = gateway.far.accept()
    assert far.recv(100) == b"CONNECT example.com:443 HTTP/1.1\r\n\r\n"
    far.sendall(b"hello")
    far.close()
    assert everything(near) == b"hello"
    gateway.far.close()
    assert everything(gateway.connect(gateway.plain_port)) == b""


def test_silence_has_no_limit_until_one_side_is_gone(start):
    gateway = start("gateway.HEAD_SECONDS = gateway.CONNECT_SECONDS = gateway.LAST_SECONDS = 0.5")
    near, far = gateway.tunnel()
    far.settimeout(1.5)
    with pytest.raises(TimeoutError):
        far.recv(1)
    near.sendall(b"still here")
    assert far.recv(100) == b"still here"
    near.shutdown(socket.SHUT_WR)
    assert everything(far) == b""
    assert everything(near) == b""  # the far side does not end, so the gateway does
    assert gateway.output() == ""


@pytest.mark.skipif(sys.platform != "linux", reason="reads /proc")
def test_a_silent_connection_to_a_service_is_kept_alive(start):
    _near, far = start().tunnel()
    with open("/proc/net/tcp") as table:
        rows = [line.split() for line in table]
    timer = next(row[5] for row in rows if row[1].endswith(f":{far.getpeername()[1]:04X}"))
    kind, hundredths = timer.split(":")
    assert kind == "02" and int(hundredths, 16) <= 6000  # the timer for keepalive, and at most a minute


def test_it_outlives_many_clients_and_leaks_nothing(start):
    # A tunnel takes two files, so a leak would soon show. When they run out Python logs a lot, which nobody reads here.
    gateway = start("import logging; logging.disable()", files=40)
    for _ in range(50):
        for near in (gateway.ask("GET / HTTP/1.1"), gateway.ask("CONNECT localhost:{closed} HTTP/1.1"),
                     gateway.connect()):
            near.close()
        near, far = gateway.tunnel()
        near.close()
        assert everything(far) == b""
        far.close()
    crowd = [gateway.connect() for _ in range(100)]  # more than it can have open
    for near in crowd:
        near.close()
    wait_until(lambda: opens(gateway))


def test_telegram_and_the_claude_client_go_through_it(start, monkeypatch):
    gateway = start()
    monkeypatch.setenv("https_proxy", f"http://127.0.0.1:{gateway.port}")
    monkeypatch.setenv("no_proxy", "")  # or the request below could go to the real Claude API
    monkeypatch.setattr(urllib.request, "_opener", None)  # it keeps the proxies of the first call
    with pytest.raises(TelegramError):
        Phone("token", 1, "https://telegram.invalid").call("getMe", {})
    store = types.SimpleNamespace(lock=threading.Lock(), sent=lambda *args: 1)
    model = Model("claude-test", types.SimpleNamespace(api_key="key"), store, None)
    with pytest.raises(anthropic.APIConnectionError) as caught:
        model.ask(threading.Event(), messages=[{"role": "user", "content": "hi"}])
    assert not caught.value.left  # only the gateway was asked, so the phone says that the API could not be reached
    assert gateway.output() == "gateway: refused 'telegram.invalid:443'\ngateway: refused 'api.anthropic.com:443'\n"


def test_a_broken_tunnel_leaves_no_pump_behind(monkeypatch):
    import asyncio
    from doudou import gateway

    monkeypatch.setattr(gateway, "LAST_SECONDS", 0.05)

    async def check():
        held = []
        far = await asyncio.start_server(lambda r, w: held.append((r, w)), "127.0.0.1", 0)
        far_port = far.sockets[0].getsockname()[1]
        async with far:
            broken = types.SimpleNamespace(read=self_reset)
            silent_writer = types.SimpleNamespace(write=lambda *_: None, drain=asyncio.sleep, write_eof=lambda: None)
            await gateway.tunnel(broken, silent_writer, f"127.0.0.1:{far_port}")
            assert [task for task in asyncio.all_tasks() if task is not asyncio.current_task()] == []
            for _, writer in held:
                writer.close()

    async def self_reset(_):
        raise ConnectionResetError

    asyncio.run(check())
