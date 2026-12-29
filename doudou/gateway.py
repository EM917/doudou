"""The gateway: when Doudou runs in Docker, the daemon's one way out.

The daemon's network leads nowhere but here, and this opens a tunnel only to the addresses it was started with. TLS runs
from end to end through a tunnel, so the gateway sees the name of the host and no content. It has no secrets and no
files, and it uses the standard library alone, so its container needs no other part of Doudou.

Usage: python gateway.py ADDRESS:PORT HOST:PORT... PORT=HOST:PORT
It listens on the first and opens tunnels to those in the middle. What arrives on the port in the last goes on to the
address behind it, without a request and without TLS: that is for Ollama.
"""
import asyncio
import contextlib
import socket
import sys

HEAD_SECONDS = 10
CONNECT_SECONDS = 20  # less than the daemon waits for Telegram, so that it gets the 502
LAST_SECONDS = 600  # for the rest of an answer, once one side has ended
KEEP_ALIVE_SECONDS = 60  # after this much silence, show the routers on the way that a connection is still in use
KEEP_ALIVE = socket.TCP_KEEPIDLE if sys.platform == "linux" else socket.TCP_KEEPALIVE  # its name on a Mac


async def asked_for(reader, allowed):
    """Return the address in a CONNECT request if it is on the list, spelled exactly like that. Otherwise None."""
    with contextlib.suppress(OSError, EOFError, asyncio.LimitOverrunError):  # too slow, cut off or too long
        async with asyncio.timeout(HEAD_SECONDS):
            head = await reader.readuntil(b"\r\n\r\n")
        match head.decode("latin-1").split("\r\n")[0].split(" "):
            case ["CONNECT", address, "HTTP/1.0" | "HTTP/1.1"]:
                if address in allowed:
                    return address
                print(f"gateway: refused {address[:100]!a}", file=sys.stderr, flush=True)
    return None


async def pump(reader, writer):
    """Pass bytes on until they end, then pass on the end. Return whether the connections still hold."""
    with contextlib.suppress(OSError):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        writer.write_eof()
        return True
    return False


async def tunnel(reader, writer, address, ready=b"", failed=b""):
    """Pass bytes both ways between a client and `address`. Silence has no limit: a poll waits, and a model can think
    for minutes. But when one side has ended, the other may be gone without a word, so then it gets LAST_SECONDS."""
    try:
        async with asyncio.timeout(CONNECT_SECONDS):
            from_server, to_server = await asyncio.open_connection(*address.split(":"))
    except OSError:
        writer.write(failed)
        return
    with contextlib.closing(to_server):
        connection = to_server.get_extra_info("socket")
        connection.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
        connection.setsockopt(socket.IPPROTO_TCP, KEEP_ALIVE, KEEP_ALIVE_SECONDS)
        writer.write(ready)
        pumps = [asyncio.create_task(pump(*ends)) for ends in ((reader, to_server), (from_server, writer))]
        try:
            ended, _ = await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
            if all(task.result() for task in ended):
                await asyncio.wait(pumps, timeout=LAST_SECONDS)
        finally:
            for task in pumps:
                task.cancel()
            await asyncio.gather(*pumps, return_exceptions=True)


async def main(listen, *arguments, plain=()):
    async def proxy(reader, writer):
        with contextlib.closing(writer):
            if address := await asked_for(reader, allowed):
                await tunnel(reader, writer, address, b"HTTP/1.1 200 OK\r\n\r\n", b"HTTP/1.1 502 Bad Gateway\r\n\r\n")
            else:
                writer.write(b"HTTP/1.1 403 Forbidden\r\n\r\n")

    def forwarder(target):
        async def pass_on(reader, writer):
            with contextlib.closing(writer):
                await tunnel(reader, writer, target)
        return pass_on

    all_args = (*arguments, *((plain,) if isinstance(plain, str) else plain))
    allowed = tuple(item for item in all_args if "=" not in item)
    plains = [item.split("=", 1) for item in all_args if "=" in item]
    here, port = listen.split(":")
    async with contextlib.AsyncExitStack() as stack:
        await stack.enter_async_context(await asyncio.start_server(proxy, here, port))
        for plain_port, target in plains:
            await stack.enter_async_context(await asyncio.start_server(forwarder(target), here, plain_port))
        print("gateway: ready", file=sys.stderr, flush=True)
        await asyncio.Event().wait()


if __name__ == "__main__":
    asyncio.run(main(*sys.argv[1:]))
