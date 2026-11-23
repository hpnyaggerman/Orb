"""Which proxy an outbound connection uses, and which addresses are fetched on someone else's word.

A connection that has a proxy setting of its own uses it when it is filled. Otherwise the global proxy applies while it is
switched on, except to an address on this machine or a private network, which is not outbound. The switch and its address are
settings; the database layer hands them over whenever it reads the settings row, so this module is the one place a caller asks.
"""

from __future__ import annotations

import asyncio
import ipaddress
from urllib.parse import urlsplit

_PROXIED_SCHEMES = ("http", "https", "ws", "wss")
_LOCAL_SUFFIXES = (".localhost", ".local")

# The global proxy while it is switched on, else "". A copy of the settings row, which stays the truth.
_global_proxy = ""


def set_global_proxy(url: str) -> None:
    """Record the global proxy in force: its address while the switch is on, "" otherwise."""
    global _global_proxy
    _global_proxy = url.strip()


def public_proxy() -> str | None:
    """The proxy for a client that only ever reaches public addresses: the global one while it is on."""
    return _global_proxy or None


def _is_outbound(target: str) -> bool:
    """Whether *target* lies beyond this machine and its private network."""
    parts = urlsplit(target)
    # A name may be written with the dot that ends it.
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme.lower() not in _PROXIED_SCHEMES or not host:
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        # A name without a dot is a machine on the local network, never a public site.
        return "." in host and not host.endswith(_LOCAL_SUFFIXES)


def outbound_proxy(target: str, own: str | None = None) -> str | None:
    """The proxy for a connection to *target*, or None for a direct one.

    *own* is the connection's own proxy setting, for the kinds that have one; filled, it wins.
    """
    if own and own.strip():
        return own.strip()
    return _global_proxy if _global_proxy and _is_outbound(target) else None


class AddressRefused(ValueError):
    """An address that is not fetched on someone else's word.

    ``reason`` is ``"scheme"`` (not http or https, or no host), ``"private"`` (this machine or its network) or
    ``"unresolved"`` (no such name).
    """

    def __init__(self, reason: str, host: str) -> None:
        super().__init__(f"{reason}: {host}")
        self.reason = reason
        self.host = host


async def require_public(url: str) -> None:
    """Raise :class:`AddressRefused` unless *url* is an http(s) address on the public internet.

    For an address someone else chose (a model, a card, a redirect), so that fetching it never reaches this machine's own
    services or its network. With the global proxy on, the name is not looked up here: that DNS query would go out directly,
    around the proxy. The proxy resolves it instead, and what the address itself shows to be local is still refused.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        raise AddressRefused("scheme", "") from None
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise AddressRefused("scheme", host)
    if _global_proxy:
        if not _is_outbound(url):
            raise AddressRefused("private", host)
        return
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, None)
    except OSError:
        raise AddressRefused("unresolved", host) from None
    if any(not ipaddress.ip_address(str(info[4][0]).split("%")[0]).is_global for info in found):
        raise AddressRefused("private", host)
