"""A small HubSpot CRM client (one-way: we only ever write).

Everything goes through a ``Requester``; the token is read from ``HUBSPOT_TOKEN`` by the
caller, used in one place (the ``Authorization`` header) and never logged: errors reach the
caller as short codes. A 429 is waited out (``Retry-After``, capped) a few times, then
reported as ``rate_limited`` so the outbox can try again later.

Limits worth knowing (Free): 100 requests per 10 seconds per app and 250,000 per day for the
account; one deal pipeline; ten custom properties in all.
"""

from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import quote

from claims_onboarding.notify.transport import Requester, TransportError

log = logging.getLogger("claims_onboarding.crm")

BASE = "https://api.hubapi.com"
MAX_429_RETRIES = 3
MAX_WAIT_SECONDS = 30.0
DEFAULT_WAIT_SECONDS = 10.0  # HubSpot's burst window


class HubSpotError(Exception):
    """A call failed. ``code`` is short and safe to keep; ``status`` is the HTTP status."""

    def __init__(self, code: str, status: int | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


# Codes that waiting won't fix: the outbox stops retrying (reconcile can redo it later).
FINAL_CODES = frozenset({"unauthorized", "forbidden", "invalid_request", "not_configured",
                         "stage_not_found", "setup_needed"})  # fmt: skip


def _code_for(status: int) -> str:
    if status == 401:
        return "unauthorized"
    if status == 403:
        return "forbidden"
    if status == 404:
        return "not_found"
    if status == 429:
        return "rate_limited"
    if 500 <= status < 600:
        return "server_error"
    return "invalid_request"


class HubSpotClient:
    def __init__(self, token: str, requester: Requester, *,
                 sleep: Callable[[float], Any] = time.sleep, base: str = BASE) -> None:  # fmt: skip
        self._token = token
        self._requester = requester
        self._sleep = sleep
        self._base = base

    def __repr__(self) -> str:  # never shows the token
        return "HubSpotClient()"

    def call(
        self,
        method: str,
        path: str,
        body: Any = None,  # noqa: ANN401 - JSON
        *,
        ok: Sequence[int] = (200, 201, 204, 207),
    ) -> Any:  # noqa: ANN401
        """One API call. Returns the decoded JSON (``None`` for no body). Raises
        ``HubSpotError`` with a code; sleeps and retries on 429."""
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "application/json",
                   "User-Agent": "claims-onboarding"}  # fmt: skip
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        for attempt in range(MAX_429_RETRIES + 1):
            try:
                response = self._requester.request(method, self._base + path, data, headers,
                                                   guard=False, proxy=True)  # fmt: skip
            except TransportError as exc:
                raise HubSpotError(exc.code) from None
            if response.status == 429 and attempt < MAX_429_RETRIES:
                wait = _retry_after(response.headers.get("retry-after"))
                log.info(
                    "hubspot rate limited", extra={"wait_seconds": wait, "attempt": attempt + 1}
                )
                self._sleep(wait)
                continue
            if response.status in ok:
                if not response.body:
                    return None
                try:
                    return json.loads(response.body)
                except ValueError:
                    raise HubSpotError("bad_response", response.status) from None
            raise HubSpotError(_code_for(response.status), response.status)
        raise HubSpotError("rate_limited", 429)  # pragma: no cover - the loop always returns

    # -- objects ------------------------------------------------------------------------

    def batch_upsert(self, object_type: str, id_property: str,
                     items: Sequence[tuple[str, dict[str, str]]]) -> dict[str, str]:  # fmt: skip
        """Create or update by the unique ``id_property``. Returns external id -> HubSpot id."""
        out: dict[str, str] = {}
        for chunk in _chunks(items, 100):
            inputs = [{"idProperty": id_property, "id": ext, "properties": props}
                      for ext, props in chunk]  # fmt: skip
            result = self.call("POST", f"/crm/v3/objects/{object_type}/batch/upsert",
                               {"inputs": inputs})  # fmt: skip
            found = (result or {}).get("results", [])
            if len(found) != len(chunk):
                raise HubSpotError("bad_response")
            for (ext, _props), item in zip(chunk, found, strict=True):
                out[ext] = str(item["id"])
        return out

    def batch_read(self, object_type: str, id_property: str, ids: Sequence[str],
                   properties: Sequence[str]) -> dict[str, dict[str, Any]]:  # fmt: skip
        """Properties of the records that exist, by external id (missing ones are absent)."""
        out: dict[str, dict[str, Any]] = {}
        for chunk in _chunks(list(ids), 100):
            result = self.call("POST", f"/crm/v3/objects/{object_type}/batch/read", {
                "idProperty": id_property, "properties": list(properties),
                "inputs": [{"id": i} for i in chunk]})  # fmt: skip
            for item in (result or {}).get("results", []):
                ext = (item.get("properties") or {}).get(id_property)
                if ext:
                    out[str(ext)] = dict(item.get("properties") or {}) | {"id": str(item["id"])}
        return out

    def associate_deals_with_companies(self, pairs: Sequence[tuple[str, str]]) -> None:
        """The default deal-to-company association (idempotent)."""
        for chunk in _chunks(pairs, 100):
            self.call("POST", "/crm/v4/associations/deals/companies/batch/associate/default", {
                "inputs": [{"from": {"id": d}, "to": {"id": c}} for d, c in chunk]})  # fmt: skip

    # -- schema (setup) -------------------------------------------------------------------

    def pipelines(self) -> list[dict[str, Any]]:
        return list((self.call("GET", "/crm/v3/pipelines/deals") or {}).get("results", []))

    def property_exists(self, object_type: str, name: str) -> bool:
        try:
            self.call("GET", f"/crm/v3/properties/{object_type}/{quote(name, safe='')}")
        except HubSpotError as exc:
            if exc.code == "not_found":
                return False
            raise
        return True


def _retry_after(value: str | None) -> float:
    try:
        wait = float(value) if value is not None else DEFAULT_WAIT_SECONDS
    except ValueError:
        wait = DEFAULT_WAIT_SECONDS
    return max(0.0, min(wait, MAX_WAIT_SECONDS))


def _chunks[T](items: Sequence[T], size: int) -> list[Sequence[T]]:
    return [items[i : i + size] for i in range(0, len(items), size)]
