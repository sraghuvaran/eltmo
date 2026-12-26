"""Outbound requests to addresses an admin typed (alert webhooks, BI tools): refuse the places a
server should never be talked into calling, such as the cloud metadata service and, for webhooks,
the private network. Redirects are not followed, so a public URL cannot bounce to an internal one.

ELTMO_ALLOW_PRIVATE_URLS=true lifts the private-network rule (a Metabase or webhook receiver on
your own network), never the one for link-local addresses (169.254.x.x, fe80::), where metadata lives.
"""
from __future__ import annotations

import http.client
import ipaddress
import socket
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import config


class BlockedURL(ValueError):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _addresses(host: str, port: int) -> list[ipaddress._BaseAddress]:
    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise BlockedURL(f"Could not resolve {host}") from exc
    return [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]


def _allow_private_default() -> bool:
    return (config.env("ELTMO_ALLOW_PRIVATE_URLS") or "").lower() == "true"


def _check_ip(ip: ipaddress._BaseAddress, allow_private: bool) -> None:
    if ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
        raise BlockedURL("That address is not allowed (link-local, reserved or multicast)")
    if not allow_private and (ip.is_private or ip.is_loopback):
        raise BlockedURL("That address is on a private network. Set ELTMO_ALLOW_PRIVATE_URLS=true "
                         "on the server if Eltmo should call it")


def check(url: str, allow_private: bool | None = None) -> None:
    """Raise BlockedURL unless the URL may be called."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise BlockedURL("Use an http:// or https:// address")
    if allow_private is None:
        allow_private = _allow_private_default()
    for ip in _addresses(parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)):
        _check_ip(ip, allow_private)


def checked_addresses(host: str, port: int, allow_private: bool | None = None) -> list[str]:
    """The addresses of a host, each of them allowed, for a client that then connects to one of these."""
    if allow_private is None:
        allow_private = _allow_private_default()
    ips = _addresses(host, port)
    for ip in ips:
        _check_ip(ip, allow_private)
    return [str(ip) for ip in ips]


def _connect_checked(conn: Any, allow_private: bool) -> socket.socket:
    """Resolve the host once, check every address, and connect to the one that was checked, so a DNS
    answer that changes between the check and the connection (DNS rebinding) changes nothing."""
    ips = _addresses(conn.host, conn.port)
    for ip in ips:
        _check_ip(ip, allow_private)
    last: OSError | None = None
    for ip in ips:
        try:
            return socket.create_connection((str(ip), conn.port), conn.timeout, conn.source_address)
        except OSError as exc:
            last = exc
    raise last or OSError(f"Could not connect to {conn.host}")


def _connection_classes(allow_private: bool) -> tuple[type, type]:
    class Plain(http.client.HTTPConnection):
        def connect(self) -> None:
            if self._tunnel_host:  # through a proxy the proxy does the lookup; the address check above still ran
                return super().connect()
            self.sock = _connect_checked(self, allow_private)

    class Secure(http.client.HTTPSConnection):
        def connect(self) -> None:
            if self._tunnel_host:
                return super().connect()
            sock = _connect_checked(self, allow_private)
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)  # certificate checked against the name

    return Plain, Secure


def _opener(allow_private: bool) -> urllib.request.OpenerDirector:
    plain, secure = _connection_classes(allow_private)

    class HTTP(urllib.request.HTTPHandler):
        def http_open(self, req):  # noqa: ANN001
            return self.do_open(plain, req)

    class HTTPS(urllib.request.HTTPSHandler):
        def https_open(self, req):  # noqa: ANN001
            return self.do_open(secure, req, context=self._context)

    return urllib.request.build_opener(_NoRedirect, HTTP, HTTPS)


def urlopen(req: urllib.request.Request | str, timeout: float = 15, allow_private: bool | None = None) -> Any:
    """urllib's urlopen with the checks above, made again at connection time, and no redirects."""
    url = req if isinstance(req, str) else req.full_url
    if allow_private is None:
        allow_private = _allow_private_default()
    try:
        check(url, allow_private)
        parts = urllib.parse.urlsplit(url)
        if urllib.request.getproxies().get(parts.scheme) and not urllib.request.proxy_bypass(parts.netloc):
            # an outbound proxy does the lookup and the connection; only the address check above applies
            return urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout)
        return _opener(allow_private).open(req, timeout=timeout)
    except BlockedURL as exc:
        raise urllib.error.URLError(str(exc)) from exc
