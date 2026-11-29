"""The HTTP side of a delivery: one POST, no redirects, no retries of its own, short
timeouts, and errors reduced to short codes (an exception message from an HTTP library can
contain the URL, which may be a secret, so it is never kept or logged).

Subscribers' URLs go through the same address guard as watch folders (SSRF): the name is
resolved and every address checked, and the checked address is the one connected to. Slack
and GitHub are fixed public hosts; they may go through the sandbox/corporate HTTPS proxy.
"""

from __future__ import annotations

import os
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit

import urllib3

from claims_onboarding.ingestion.netguard import SourceHostRefused, guarded_network

TIMEOUT = urllib3.Timeout(connect=5.0, read=10.0)
MAX_RESPONSE_BYTES = 1_000_000  # a CRM answer is small; never read an unbounded body


class TransportError(Exception):
    """A delivery that didn't get an HTTP answer. ``code`` is short and safe to keep."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class TransportResponse:
    status: int
    headers: dict[str, str]
    body: bytes


class Requester(Protocol):
    """Any HTTP method, with the answer's headers and body (the HubSpot client needs ids
    and ``Retry-After`` back; Slack and webhooks only need the status)."""

    def request(self, method: str, url: str, body: bytes | None, headers: dict[str, str], *,
                guard: bool, proxy: bool) -> TransportResponse: ...  # fmt: skip


class Transport(Protocol):
    def post(self, url: str, body: bytes, headers: dict[str, str], *, guard: bool,
             proxy: bool) -> int: ...  # fmt: skip


class HttpTransport:
    """``urllib3``-based. ``guard`` checks addresses (subscribers); ``proxy`` allows the
    environment's HTTPS proxy (only ever for the fixed Slack, GitHub and HubSpot hosts)."""

    def post(self, url: str, body: bytes, headers: dict[str, str], *, guard: bool,
             proxy: bool) -> int:  # fmt: skip
        return self.request("POST", url, body, headers, guard=guard, proxy=proxy).status

    def request(self, method: str, url: str, body: bytes | None, headers: dict[str, str], *,
                guard: bool, proxy: bool) -> TransportResponse:  # fmt: skip
        parts = urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise TransportError("bad_url")
        ca = os.environ.get("SSL_CERT_FILE") or None
        proxy_url = (
            (os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")) if proxy else None
        )
        try:
            with guarded_network() if guard else nullcontext():
                pool: urllib3.PoolManager = (
                    urllib3.ProxyManager(proxy_url, ca_certs=ca) if proxy_url
                    else urllib3.PoolManager(ca_certs=ca)
                )  # fmt: skip
                response = pool.request(
                    method,
                    url,
                    body=body,
                    headers=headers,
                    redirect=False,
                    retries=False,
                    timeout=TIMEOUT,
                    preload_content=False,
                )
                try:
                    data = response.read(MAX_RESPONSE_BYTES + 1)[:MAX_RESPONSE_BYTES]
                    return TransportResponse(
                        int(response.status),
                        {k.lower(): v for k, v in response.headers.items()},
                        data,
                    )
                finally:
                    response.drain_conn()
                    response.release_conn()
        except SourceHostRefused:
            raise TransportError("host_refused") from None
        except urllib3.exceptions.NewConnectionError:  # (a subclass of the timeout error)
            raise TransportError("connect_error") from None
        except urllib3.exceptions.TimeoutError:
            raise TransportError("timeout") from None
        except urllib3.exceptions.SSLError:
            raise TransportError("tls_error") from None
        except (urllib3.exceptions.HTTPError, OSError):
            raise TransportError("connect_error") from None
