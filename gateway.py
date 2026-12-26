"""A loopback-published ingress and an isolated HTTPS CONNECT gateway for the worker."""

import asyncio
import ipaddress
import re
import socket
from contextlib import suppress

MAX_CONNECTIONS = 64
active = 0


async def external(host):
    rows = await asyncio.get_running_loop().getaddrinfo(
        host, 443, family=socket.AF_INET, type=socket.SOCK_STREAM
    )
    ips = [ipaddress.ip_address(row[4][0]) for row in rows]
    if not ips or not all(
        ip.is_global and not ip.is_multicast and not ip.is_reserved for ip in ips
    ):
        raise ValueError("Not public")
    return await asyncio.open_connection(str(ips[0]), 443)


async def pipe(source, target, idle):
    while data := await source.read(65536):
        idle.reschedule(asyncio.get_running_loop().time() + 90)
        target.write(data)
        await target.drain()


async def client(reader, writer, *, ingress=False):
    global active
    peer = None
    active += 1
    try:
        if active > MAX_CONNECTIONS:
            return
        async with asyncio.timeout(16):
            if ingress:
                remote, peer = await asyncio.open_connection("app", 8764)
            else:
                first = await reader.readuntil(b"\r\n\r\n")
                match = re.fullmatch(
                    rb"CONNECT ((?:[a-zA-Z0-9-]+\.)+[a-zA-Z]{2,40}):443 HTTP/1\.[01]",
                    first.split(b"\r\n", 1)[0],
                )
                if not match:
                    return
                remote, peer = await external(match[1].decode("ascii"))
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
        async with asyncio.timeout(900), asyncio.timeout(90) as idle:
            tasks = [
                asyncio.create_task(pipe(reader, peer, idle)),
                asyncio.create_task(pipe(remote, writer, idle)),
            ]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except (
        OSError,
        ValueError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
    ):
        pass
    finally:
        active -= 1
        for stream in (writer, peer):
            if stream:
                stream.close()
                with suppress(OSError):
                    await stream.wait_closed()


async def main():
    # The proxy only listens on the private downloader network.
    local_ip = socket.gethostbyname("exit-only")
    proxy = await asyncio.start_server(client, local_ip, 3128, limit=16384)
    web = await asyncio.start_server(
        lambda r, w: client(r, w, ingress=True), "0.0.0.0", 8080
    )
    async with proxy, web:
        await asyncio.gather(proxy.serve_forever(), web.serve_forever())


if __name__ == "__main__":
    asyncio.run(main())
