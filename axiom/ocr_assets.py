"""Download bounded OCR assets over credential-free, address-pinned HTTPS."""

import ipaddress
import logging
import os
import re
import socket
import time
from contextlib import AbstractContextManager

import httpx

_MIB = 1024 * 1024
_MAX_RESULT = 24 * _MIB
_MAX_FIGURE = 4 * _MIB
_MAX_FIGURE_BYTES = 24 * _MIB
_MAX_FIGURES = 64
_HOSTNAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{0,62}\Z")
_TRANSLATED = (ipaddress.IPv6Network("64:ff9b::/96"), ipaddress.IPv6Network("64:ff9b:1::/48"))
log = logging.getLogger(__name__)


def _public(address):
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            address = address.ipv4_mapped
        elif address.sixtofour or address.teredo or any(address in network for network in _TRANSLATED):
            return False
    return address.is_global and not address.is_multicast and not address.is_reserved


def _endpoints(raw_url, hosts):
    if not isinstance(raw_url, str) or len(raw_url) > 16384:
        raise ValueError("Invalid OCR asset URL")
    try:
        url = httpx.URL(raw_url)
    except httpx.InvalidURL:
        raise ValueError("Invalid OCR asset URL") from None
    hostname = url.raw_host.decode("ascii").lower()
    if (url.scheme != "https" or url.port not in (None, 443) or b"@" in url.netloc or url.userinfo or url.fragment
            or not _HOSTNAME.fullmatch(hostname) or (hosts and hostname not in hosts)):
        raise ValueError("Invalid OCR asset destination")

    records = socket.getaddrinfo(hostname + ".", 443, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
    addresses = tuple(dict.fromkeys(ipaddress.ip_address(record[4][0]) for record in records))
    if not addresses or any(not _public(address) for address in addresses):
        raise ValueError("OCR asset resolved outside public networks")
    return url, hostname, addresses


class OCRAssets(AbstractContextManager):
    def __init__(self, deadline):
        self.deadline = deadline
        self.hosts = {host.strip().lower() for host in os.getenv("AXIOM_OCR_ASSET_HOSTS", "").split(",") if host.strip()}
        self.remaining_bytes = _MAX_FIGURE_BYTES
        self.remaining_figures = _MAX_FIGURES
        # Each signed URL gets its own TLS connection even when two hostnames share an address.
        self.client = httpx.Client(trust_env=False, follow_redirects=False, limits=httpx.Limits(max_keepalive_connections=0))

    def __exit__(self, *_):
        self.client.close()

    def _remaining(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("OCR asset download timed out")
        return remaining

    def _fetch(self, raw_url, maximum, timeout, *, figure=False):
        self._remaining()
        url, hostname, addresses = _endpoints(raw_url, self.hosts)
        for address in addresses[:3]:
            pinned = url.copy_with(host=str(address))
            try:
                self.client.cookies.clear()
                with self.client.stream("GET", pinned, headers={"Host": hostname, "Accept-Encoding": "identity"},
                                        extensions={"sni_hostname": hostname}, timeout=min(timeout, self._remaining())) as response:
                    response.raise_for_status()
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise ValueError("Unexpected OCR asset encoding")
                    size = response.headers.get("Content-Length")
                    if size is not None and not 0 <= int(size) <= maximum:
                        raise ValueError("OCR asset exceeds its size limit")
                    body = bytearray()
                    for chunk in response.iter_bytes(chunk_size=64 * 1024):
                        self._remaining()
                        if figure:
                            self.remaining_bytes -= len(chunk)
                        if len(body) + len(chunk) > maximum:
                            raise ValueError("OCR asset exceeds its size limit")
                        body.extend(chunk)
                    return bytes(body)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue
        raise OSError("Could not connect to OCR asset host")

    def result(self, url):
        return self._fetch(url, _MAX_RESULT, 20)

    @property
    def figures_exhausted(self):
        return self.remaining_figures <= 0 or self.remaining_bytes <= 0 or time.monotonic() >= self.deadline

    def figure(self, url):
        if not url or self.figures_exhausted:
            return None
        self.remaining_figures -= 1
        try:
            data = self._fetch(url, min(_MAX_FIGURE, self.remaining_bytes), 8, figure=True)
        except (httpx.HTTPError, OSError, ValueError):
            log.warning("Could not download an OCR figure")
            return None
        if data.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF87a", b"GIF89a")):
            return data
        log.warning("OCR figure has an unsupported image format")
        return None
