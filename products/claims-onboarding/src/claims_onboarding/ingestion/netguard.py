"""Outbound-connection guard for watch folders (SSRF; ADR 0016).

A source's host or endpoint is typed in by an admin, so it can be made to point inside our
own network: ``localhost``, a private address, the cloud metadata service
(169.254.169.254), or a public name whose DNS answer is private. The guard:

- **resolves** the host and refuses, unless the host is in ``ALLOWED_SOURCE_HOSTS``, any
  name that has even one address that isn't a public one: loopback, private (RFC 1918),
  link-local, carrier-grade NAT, unique-local, multicast, reserved or unspecified, in IPv4
  or IPv6, including IPv6 forms that embed an IPv4 address (``::ffff:127.0.0.1``, 6to4,
  Teredo, NAT64);
- checks **the addresses we really connect to**: SFTP connects to the checked address
  itself, and inside ``guarded_network()`` every name boto3 (urllib3) resolves is checked
  and pinned for that thread, so a name can't be answered differently between the check
  and the connection (DNS rebinding), nor can a redirect lead somewhere else;
- runs when a source is created or changed (``validate_source_host``) and again before
  every connection.

``ALLOWED_SOURCE_HOSTS`` is a comma- or space-separated list of exact host names or IP
addresses (no wildcards). The local demo sets it to its compose services.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from ai_platform_common.config import get_env

ALLOWED_ENV = "ALLOWED_SOURCE_HOSTS"

Address = ipaddress.IPv4Address | ipaddress.IPv6Address
AddrInfo = tuple[Any, Any, Any, str, Any]


class SourceHostRefused(ValueError):  # noqa: N818 - a refusal, not a fault
    """The host isn't one we may connect to. The message is safe to show: it never says
    which address a name resolved to."""


def allowed_hosts(environ: Mapping[str, str] | None = None) -> frozenset[str]:
    raw = get_env(ALLOWED_ENV, environ) or ""
    return frozenset(h.strip().lower() for h in re.split(r"[,\s]+", raw) if h.strip())


# ---------------------------------------------------------------- addresses

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_V4_COMPATIBLE = ipaddress.ip_network("::/96")


def _embedded_v4(ip: Address) -> list[ipaddress.IPv4Address]:
    if not isinstance(ip, ipaddress.IPv6Address):
        return []
    found: list[ipaddress.IPv4Address] = []
    if ip.ipv4_mapped is not None:
        found.append(ip.ipv4_mapped)
    if ip.sixtofour is not None:
        found.append(ip.sixtofour)
    if ip.teredo is not None:
        found.extend(ip.teredo)
    if ip in _NAT64:
        found.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    return found


def is_public(ip: Address) -> bool:
    """A globally routable unicast address, and no embedded IPv4 address that isn't."""
    if not ip.is_global or ip.is_multicast:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip in _V4_COMPATIBLE:
        return False
    return all(is_public(v4) for v4 in _embedded_v4(ip))


# ---------------------------------------------------------------- host names

_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOST = re.compile(rf"^{_LABEL}(?:\.{_LABEL})*$")


def clean_host(host: str) -> str:
    """A normalised host name or IP literal, or ``SourceHostRefused``."""
    text = (host or "").strip().lower().rstrip(".")
    if not text or len(text) > 253:
        raise SourceHostRefused("the host is missing or too long")
    try:
        return str(ipaddress.ip_address(text.strip("[]")))
    except ValueError:
        pass
    if not _HOST.match(text):
        raise SourceHostRefused("not a valid host name (no scheme, path, port or spaces)")
    return text


def check_port(port: int | None, default: int) -> int:
    value = default if port is None else port
    if not 1 <= value <= 65535:
        raise SourceHostRefused("the port must be between 1 and 65535")
    return value


_REAL_GETADDRINFO = getattr(socket.getaddrinfo, "__wrapped__", socket.getaddrinfo)


def resolve_checked(
    host: str, port: int, *, allow: frozenset[str] | None = None, family: int = 0
) -> list[AddrInfo]:
    """Resolve ``host`` and refuse it unless every address is public (or it's allowed)."""
    allow = allowed_hosts() if allow is None else allow
    name = clean_host(host)
    try:
        infos = _REAL_GETADDRINFO(name, port, family, socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise SourceHostRefused("the host name doesn't resolve") from None
    if not infos:
        raise SourceHostRefused("the host name doesn't resolve")
    if name in allow:
        return list(infos)
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%", 1)[0])
        if not is_public(ip):
            raise SourceHostRefused(
                "the host resolves to a non-public address (loopback, private, link-local "
                f"or reserved); only hosts listed in {ALLOWED_ENV} may do that"
            )
    return list(infos)


def validate_source_host(host: str, port: int | None, default_port: int) -> None:
    """Create/update-time check: the host resolves, and only to addresses we may use."""
    resolve_checked(host, check_port(port, default_port))


@dataclass(frozen=True)
class Endpoint:
    scheme: str
    host: str
    port: int


def parse_endpoint(url: str, *, allow: frozenset[str] | None = None) -> Endpoint:
    """An S3-compatible endpoint URL: ``https://host[:port]`` (plain ``http`` only for an
    allowed host, i.e. the local demo's store). No credentials, path, query or fragment."""
    allow = allowed_hosts() if allow is None else allow
    parts = urlsplit((url or "").strip())
    if parts.scheme not in ("https", "http"):
        raise SourceHostRefused("the endpoint must be an https:// URL")
    if parts.username or parts.password:
        raise SourceHostRefused("the endpoint must not contain a user name or password")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise SourceHostRefused("the endpoint must be just a scheme, host and optional port")
    try:
        port = parts.port
    except ValueError:
        raise SourceHostRefused("the endpoint's port isn't valid") from None
    host = clean_host(parts.hostname or "")
    if parts.scheme == "http" and host not in allow:
        raise SourceHostRefused(f"http endpoints are only for hosts listed in {ALLOWED_ENV}")
    return Endpoint(parts.scheme, host, check_port(port, 443 if parts.scheme == "https" else 80))


# ---------------------------------------------------------------- connecting


def connect_checked(
    host: str, port: int, timeout: float, *, allow: frozenset[str] | None = None
) -> socket.socket:
    """A TCP connection to a *checked* address of ``host`` (no second DNS lookup)."""
    last: OSError | None = None
    for family, kind, proto, _canon, sockaddr in resolve_checked(host, port, allow=allow):
        sock = socket.socket(family, kind, proto)
        sock.settimeout(timeout)
        try:
            sock.connect(sockaddr)
        except OSError as exc:
            sock.close()
            last = exc
            continue
        return sock
    raise last or ConnectionError("no address to connect to")


@dataclass
class NetworkGuard:
    """What ``guarded_network`` installs for one thread: every name resolved in it is
    checked, and its answer is pinned for the rest of the block."""

    allow: frozenset[str]
    pins: dict[tuple[str, int], list[AddrInfo]] = field(default_factory=dict)

    def resolve(self, host: object, port: object, family: int = 0, *_rest: object,
                **_kw: object) -> list[AddrInfo]:  # fmt: skip
        key = (str(host).lower().rstrip("."), int(str(port or 0)))
        if key not in self.pins:
            self.pins[key] = resolve_checked(str(host), key[1], allow=self.allow)
        return [i for i in self.pins[key] if family in (0, i[0])]


_local = threading.local()


def _guarded_getaddrinfo(host: Any, port: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
    guard: NetworkGuard | None = getattr(_local, "guard", None)
    if guard is None:  # outside guarded_network(): the normal behaviour
        return _REAL_GETADDRINFO(host, port, *args, **kwargs)
    return guard.resolve(host, port, *args, **kwargs)


_guarded_getaddrinfo.__wrapped__ = _REAL_GETADDRINFO  # type: ignore[attr-defined]
socket.getaddrinfo = _guarded_getaddrinfo  # inert outside a guard


@contextmanager
def guarded_network(allow: frozenset[str] | None = None) -> Iterator[NetworkGuard]:
    """Inside the block, this thread's name lookups (boto3's connections) are checked."""
    guard = NetworkGuard(allowed_hosts() if allow is None else allow)
    previous: NetworkGuard | None = getattr(_local, "guard", None)
    _local.guard = guard
    try:
        yield guard
    finally:
        _local.guard = previous
