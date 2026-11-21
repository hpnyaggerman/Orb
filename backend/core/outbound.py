"""Which proxy an outbound connection uses.

A connection that has a proxy setting of its own uses it when it is filled. Otherwise the global proxy applies while it is
switched on, except to an address on this machine or a private network, which is not outbound. The switch and its address are
settings; the database layer hands them over whenever it reads the settings row, so this module is the one place a caller asks.
"""

from __future__ import annotations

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
    host = (parts.hostname or "").lower()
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
