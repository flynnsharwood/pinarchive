"""Downloads images from URLs that web pages choose, so it only talks to public addresses."""

import http.client
import ipaddress
import socket
import ssl
from urllib.parse import quote, urljoin, urlsplit

from . import __version__

MAX_BYTES = 30_000_000
TIMEOUT = 15
AGENT = f"pinarchive/{__version__}"


class FetchError(Exception):
    pass


def public_address(host, port):
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise FetchError(f"cannot resolve {host}") from exc
    for *_, address in found:
        if not ipaddress.ip_address(address[0].split("%")[0]).is_global:
            raise FetchError(f"{host} is not a public address")
    return found[0][4][0]


def _connect(url):
    """Connects to the address that was checked, so that DNS can't change in between."""
    if url.scheme not in ("http", "https") or not url.hostname:
        raise FetchError("not a web address")
    port = url.port or (443 if url.scheme == "https" else 80)
    address = public_address(url.hostname, port)
    connection = http.client.HTTPConnection(url.hostname, port, timeout=TIMEOUT)
    sock = socket.create_connection((address, port), timeout=TIMEOUT)
    if url.scheme == "https":
        sock = ssl.create_default_context().wrap_socket(sock, server_hostname=url.hostname)
    connection.sock = sock
    return connection


def fetch_image(address):
    """Returns (bytes, final url). Raises FetchError."""
    try:
        for _ in range(5):
            url = urlsplit(address)
            connection = _connect(url)
            try:
                target = quote(url.path or "/", safe="/%:@!$&'()*+,;=~")
                if url.query:
                    target += "?" + quote(url.query, safe="/%:@!$&'()*+,;=~?")
                connection.request(
                    "GET", target, headers={"User-Agent": AGENT, "Accept": "image/*"}
                )
                response = connection.getresponse()
                if response.status in (301, 302, 303, 307, 308):
                    address = urljoin(address, response.headers.get("Location", ""))
                    continue
                if response.status != 200:
                    raise FetchError(f"HTTP {response.status}")
                if not response.headers.get("Content-Type", "").startswith("image/"):
                    raise FetchError("not an image")
                body = response.read(MAX_BYTES + 1)
                if len(body) > MAX_BYTES:
                    raise FetchError("too large")
                return body, address
            finally:
                connection.close()
        raise FetchError("too many redirects")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise FetchError(str(exc) or type(exc).__name__) from exc
