"""The SSRF guard for watch folders (ADR 0016): which addresses and hosts a source may use."""

from __future__ import annotations

import ipaddress
import socket
from collections.abc import Callable
from typing import Any

import pytest
from claims_onboarding.ingestion import netguard
from claims_onboarding.ingestion.netguard import (
    SourceHostRefused,
    allowed_hosts,
    check_port,
    clean_host,
    guarded_network,
    is_public,
    parse_endpoint,
    resolve_checked,
    validate_source_host,
)

type Dns = dict[str, list[str]]


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> Callable[[Dns], list[str]]:
    """Fake name resolution: ``dns({"name": ["1.2.3.4", ...]})``; returns the lookup log."""
    log: list[str] = []

    def install(table: Dns) -> list[str]:
        def fake(host: str, port: int, family: int = 0, kind: int = 0, *_a: object) -> list[Any]:
            log.append(host)
            if host not in table:
                raise socket.gaierror(socket.EAI_NONAME, "no such host")
            out = []
            for address in table[host]:
                fam = socket.AF_INET6 if ":" in address else socket.AF_INET
                out.append((fam, socket.SOCK_STREAM, 6, "", (address, port)))
            return out

        monkeypatch.setattr(netguard, "_REAL_GETADDRINFO", fake)
        return log

    return install


NOT_PUBLIC = [
    "127.0.0.1", "127.8.8.8", "0.0.0.0",  # loopback, "this host"  # noqa: S104
    "10.0.0.5", "172.16.0.1", "172.31.255.254", "192.168.1.1",  # RFC 1918
    "169.254.169.254", "169.254.0.1",  # link-local, incl. the cloud metadata service
    "100.64.0.1",  # carrier-grade NAT
    "224.0.0.1", "255.255.255.255", "240.0.0.1", "192.0.2.1", "198.51.100.1",
    "::1", "::", "fe80::1", "fc00::1", "fd12:3456::1", "ff02::1",  # IPv6 equivalents
    "::ffff:127.0.0.1", "::ffff:10.0.0.1", "::ffff:169.254.169.254",  # IPv4-mapped
    "2002:7f00:1::", "2002:a9fe:a9fe::1",  # 6to4 of 127.0.0.1 and 169.254.169.254
    "64:ff9b::7f00:1", "64:ff9b::a9fe:a9fe",  # NAT64 of the same
    "::7f00:1",  # IPv4-compatible
]  # fmt: skip
PUBLIC = ["8.8.8.8", "93.184.216.34", "2606:4700:4700::1111", "::ffff:8.8.8.8", "64:ff9b::808:808"]


@pytest.mark.parametrize("address", NOT_PUBLIC)
def test_non_public_addresses_are_refused(address: str) -> None:
    assert is_public(ipaddress.ip_address(address)) is False


@pytest.mark.parametrize("address", PUBLIC)
def test_public_addresses_are_allowed(address: str) -> None:
    assert is_public(ipaddress.ip_address(address)) is True


@pytest.mark.parametrize("address", ["127.0.0.1", "10.1.2.3", "169.254.169.254", "::1", "fe80::1",
                                     "fd00::5", "::ffff:127.0.0.1"])  # fmt: skip
def test_ip_literals_are_checked_after_resolution(
    address: str, dns: Callable[[Dns], list[str]]
) -> None:
    dns({str(ipaddress.ip_address(address)): [address]})  # the guard normalises literals
    with pytest.raises(SourceHostRefused, match="non-public"):
        resolve_checked(address, 22)


@pytest.mark.parametrize("host", ["localhost", "2130706433", "0x7f.1", "127.1", "017700000001"])
def test_names_that_mean_loopback_are_refused(host: str) -> None:
    """Resolved by the real resolver here: decimal, hex, short and octal IPv4 forms."""
    with pytest.raises(SourceHostRefused):
        resolve_checked(host, 22)


def test_a_hostname_that_points_inside_is_refused(dns: Callable[[Dns], list[str]]) -> None:
    dns({"evil.example": ["10.0.0.7"], "meta.example": ["169.254.169.254"],
         "mixed.example": ["93.184.216.34", "192.168.0.9"], "ok.example": ["93.184.216.34"],
         "v6.example": ["2606:4700:4700::1111"]})  # fmt: skip
    for bad in ("evil.example", "meta.example", "mixed.example"):
        with pytest.raises(SourceHostRefused):
            resolve_checked(bad, 22)  # one private address among public ones is enough
    assert resolve_checked("ok.example", 22)
    assert resolve_checked("v6.example", 22)
    with pytest.raises(SourceHostRefused, match="doesn't resolve"):
        resolve_checked("nowhere.example", 22)


def test_the_message_never_says_which_address(dns: Callable[[Dns], list[str]]) -> None:
    dns({"evil.example": ["10.99.88.77"]})
    with pytest.raises(SourceHostRefused) as info:
        resolve_checked("evil.example", 22)
    assert "10.99.88.77" not in str(info.value)


def test_allowed_source_hosts_lets_named_hosts_through(
    monkeypatch: pytest.MonkeyPatch, dns: Callable[[Dns], list[str]]
) -> None:
    dns({"sftp": ["172.18.0.3"], "evil.example": ["10.0.0.7"]})
    with pytest.raises(SourceHostRefused):
        resolve_checked("sftp", 22)
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "SFTP, objectstore  127.0.0.1")
    assert allowed_hosts() == {"sftp", "objectstore", "127.0.0.1"}
    assert resolve_checked("sftp", 22)  # exact (case-insensitive) match only
    with pytest.raises(SourceHostRefused):
        resolve_checked("evil.example", 22)
    with pytest.raises(SourceHostRefused):
        resolve_checked("sftp.evil.example", 22)  # no suffix or wildcard matching


@pytest.mark.parametrize("host", ["", " ", "a b", "http://x.example", "x.example/path",
                                  "user@x.example", "x.example:22", "-bad.example", "a..b",
                                  "x" * 300])  # fmt: skip
def test_malformed_hosts_are_refused(host: str) -> None:
    with pytest.raises(SourceHostRefused):
        clean_host(host)


def test_clean_host_normalises() -> None:
    assert clean_host(" SFTP.Example.COM. ") == "sftp.example.com"
    assert clean_host("[::1]") == "::1"
    assert clean_host("10.0.0.1") == "10.0.0.1"


def test_ports_are_checked() -> None:
    assert check_port(None, 22) == 22 and check_port(2222, 22) == 2222
    for bad in (0, -1, 65536):
        with pytest.raises(SourceHostRefused):
            check_port(bad, 22)


@pytest.mark.parametrize(
    "url",
    ["http://store.example.org", "ftp://store.example.org", "file:///etc/passwd",
     "gopher://x.example", "https://user:pw@store.example.org", "https://store.example.org/b/k",
     "https://store.example.org/?x=1", "https://store.example.org/#f", "https://",
     "https://store.example.org:99999", "//store.example.org", "store.example.org",
     "https://169.254.169.254:80"],
)  # fmt: skip
def test_endpoint_urls_must_be_plain_https_hosts(url: str, dns: Callable[[Dns], list[str]]) -> None:
    dns({"store.example.org": ["93.184.216.34"]})
    with pytest.raises(SourceHostRefused):
        validate_source_host(*_endpoint_host(url))


def _endpoint_host(url: str) -> tuple[str, int | None, int]:
    ep = parse_endpoint(url)
    return ep.host, ep.port, 443


def test_good_endpoints_and_http_only_for_allowed_hosts(
    monkeypatch: pytest.MonkeyPatch, dns: Callable[[Dns], list[str]]
) -> None:
    dns({"store.example.org": ["93.184.216.34"], "objectstore": ["172.18.0.9"]})
    ep = parse_endpoint("https://store.example.org")
    assert (ep.scheme, ep.host, ep.port) == ("https", "store.example.org", 443)
    assert parse_endpoint("https://store.example.org:9000/").port == 9000
    with pytest.raises(SourceHostRefused, match="http endpoints"):
        parse_endpoint("http://objectstore:8333")
    monkeypatch.setenv("ALLOWED_SOURCE_HOSTS", "objectstore")
    ep = parse_endpoint("http://objectstore:8333")
    assert (ep.scheme, ep.port) == ("http", 8333)


def test_a_source_is_checked_when_created_so_a_private_host_is_refused(
    dns: Callable[[Dns], list[str]],
) -> None:
    dns({"evil.example": ["10.0.0.7"], "ok.example": ["93.184.216.34"]})
    with pytest.raises(SourceHostRefused):
        validate_source_host("evil.example", None, 22)
    validate_source_host("ok.example", 2222, 22)


# ---------------------------------------------------------------- the connection itself


def test_inside_a_guard_every_name_lookup_is_checked_and_pinned(
    dns: Callable[[Dns], list[str]],
) -> None:
    """boto3 resolves names with socket.getaddrinfo: inside guarded_network() those are
    checked, so a redirect to an internal name, or a name answered differently the second
    time (DNS rebinding), can't reach an internal address."""
    log = dns({"store.example.org": ["93.184.216.34"], "internal.example": ["10.0.0.7"]})
    assert socket.getaddrinfo("internal.example", 443)  # outside a guard: unchanged behaviour
    with guarded_network(allowed_hosts()) as guard:
        first = socket.getaddrinfo("store.example.org", 443, socket.AF_UNSPEC, socket.SOCK_STREAM)
        assert first[0][4][0] == "93.184.216.34"
        # the answer changes to an internal address: the guard still returns the checked one
        dns({"store.example.org": ["127.0.0.1"], "internal.example": ["10.0.0.7"]})
        again = socket.getaddrinfo("store.example.org", 443, socket.AF_UNSPEC, socket.SOCK_STREAM)
        assert again[0][4][0] == "93.184.216.34"
        assert ("store.example.org", 443) in guard.pins
        with pytest.raises(SourceHostRefused):
            socket.getaddrinfo("internal.example", 443)
    assert log.count("store.example.org") == 1  # resolved once for the whole block
    assert socket.getaddrinfo("internal.example", 443)  # the guard is gone again


def test_the_guard_is_per_thread(dns: Callable[[Dns], list[str]]) -> None:
    import threading

    dns({"internal.example": ["10.0.0.7"]})
    seen: list[str] = []

    def other() -> None:
        seen.append(str(socket.getaddrinfo("internal.example", 443)[0][4][0]))  # no guard here

    with guarded_network(frozenset()):
        thread = threading.Thread(target=other)
        thread.start()
        thread.join()
    assert seen == ["10.0.0.7"]


def test_a_connection_goes_only_to_a_checked_address(dns: Callable[[Dns], list[str]]) -> None:
    dns({"evil.example": ["127.0.0.1"]})
    with pytest.raises(SourceHostRefused):
        netguard.connect_checked("evil.example", 22, 1.0)
