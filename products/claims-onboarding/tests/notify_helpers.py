"""Fakes for the notification tests: a scripted transport, and one that hands the request
to the receiver app exactly as an HTTP server would."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from claims_onboarding.notify.transport import TransportError
from fastapi.testclient import TestClient

SLACK_URL = "https://hooks.slack.com/services/T0SENTINEL/B0SENTINEL/slackSENTINELtoken"
GITHUB_TOKEN = "ghp_SENTINELgithubtoken0123456789"
SUBSCRIBER_URL = "http://127.0.0.1:9/in/SENTINELpath?key=SENTINELquery"


@dataclass
class Call:
    url: str
    body: bytes
    headers: dict[str, str]
    guard: bool
    proxy: bool


@dataclass
class FakeTransport:
    """Records every POST; ``script`` gives each answer (a status, or an exception to raise);
    when it runs out, ``default`` is returned."""

    script: list[int | Exception] = field(default_factory=list)
    default: int = 204
    calls: list[Call] = field(default_factory=list)

    def post(self, url: str, body: bytes, headers: dict[str, str], *, guard: bool,
             proxy: bool) -> int:  # fmt: skip
        self.calls.append(Call(url, body, dict(headers), guard, proxy))
        step = self.script.pop(0) if self.script else self.default
        if isinstance(step, Exception):
            raise step
        return step


@dataclass
class ReceiverTransport:
    """Delivers to a receiver app in-process (headers and body exactly as sent)."""

    client: TestClient
    calls: list[Call] = field(default_factory=list)

    def post(self, url: str, body: bytes, headers: dict[str, str], *, guard: bool,
             proxy: bool) -> int:  # fmt: skip
        self.calls.append(Call(url, body, dict(headers), guard, proxy))
        return self.client.post("/hook", content=body, headers=headers).status_code


def failing(code: str) -> TransportError:
    return TransportError(code)


Hook = Callable[[Call], Any]
