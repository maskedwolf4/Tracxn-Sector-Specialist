"""L3 network guard: scheme/host/IP checks. DNS resolution is injected by tools/fetch.py."""

from __future__ import annotations

import ipaddress
from collections.abc import Callable
from urllib.parse import urlsplit

from sector_analyst.config import load_settings


class SSRFBlocked(Exception):
    pass


def _ip_blocked(ip: str) -> bool:
    addr = ipaddress.ip_address(ip.split("%")[0])
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return (
        addr.is_private
        or addr.is_loopback
        or addr.is_link_local
        or addr.is_reserved
        or addr.is_multicast
        or addr.is_unspecified
    )


def check_url(url: str, resolve: Callable[[str], list[str]]) -> None:
    """Raise SSRFBlocked unless `url` is http(s) to a public host. `resolve(host)` returns IP strings."""
    cfg = load_settings().guardrails.ssrf
    parts = urlsplit(url)
    if parts.scheme.lower() not in cfg.allowed_schemes:
        raise SSRFBlocked(f"scheme not allowed: {parts.scheme!r}")
    host = (parts.hostname or "").lower().rstrip(".")
    if not host:
        raise SSRFBlocked("no host")
    if host in cfg.blocked_hosts or host.endswith(".localhost") or host.endswith(".internal"):
        raise SSRFBlocked(f"blocked host: {host}")
    try:
        ips = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            ips = resolve(host)
        except Exception as e:  # unresolvable hosts are not fetched
            raise SSRFBlocked(f"dns failure for {host}: {e}") from e
    if not ips:
        raise SSRFBlocked(f"no address for {host}")
    if cfg.block_private_ranges and any(_ip_blocked(ip) for ip in ips):
        raise SSRFBlocked(f"private/reserved address for {host}: {ips}")
