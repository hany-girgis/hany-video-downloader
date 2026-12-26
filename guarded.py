"""Run the installed yt-dlp CLI with public-network-only address resolution."""

import ipaddress
import os
import socket
from urllib.parse import urlsplit

import yt_dlp

resolver = socket.getaddrinfo


def public_addresses(host, port, *args, **kwargs):
    proxy = urlsplit(os.getenv("VIDEO_PROXY", ""))
    if proxy.hostname and host == proxy.hostname and str(port) == str(proxy.port):
        return resolver(host, port, *args, **kwargs)
    results = resolver(host, port, *args, **kwargs)
    for row in results:
        ip = ipaddress.ip_address(row[4][0])
        if not ip.is_global or ip.is_multicast or ip.is_reserved:
            raise OSError("Non-public media destination.")
    return results


if __name__ == "__main__":
    socket.getaddrinfo = public_addresses
    yt_dlp.main()
