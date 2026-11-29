"""An in-memory HubSpot for the CRM tests: the parts of the CRM API the sync uses, with the
behaviours that matter (unique-property upserts, unknown-property errors, 429 with
``Retry-After``, a plan limited to one deal pipeline, stages that can't be deleted while they
hold deals). It plays the part of ``Requester``."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from claims_onboarding.notify.transport import TransportResponse

DEFAULT_STAGES = [
    ("appointmentscheduled", "Appointment Scheduled", False),
    ("qualifiedtobuy", "Qualified To Buy", False),
    ("closedwon", "Closed Won", True),
    ("closedlost", "Closed Lost", True),
]


@dataclass
class Seen:
    method: str
    path: str
    body: Any
    authorization: str | None
    guard: bool
    proxy: bool


@dataclass
class FakeHubSpot:
    token: str = "pat-na1-SENTINEL-hubspot-token"
    max_pipelines: int = 2  # 1 = the Free plan
    throttle: int = 0  # answer the next N requests with 429
    retry_after: str | None = "3"
    fail: dict[str, int] = field(default_factory=dict)  # path fragment -> status to answer
    seen: list[Seen] = field(default_factory=list)
    properties: dict[str, dict[str, dict[str, Any]]] = field(
        default_factory=lambda: {
            "companies": {"name": {}},
            "deals": {"dealname": {}, "pipeline": {}, "dealstage": {}},
        }
    )  # fmt: skip
    companies: dict[str, dict[str, Any]] = field(default_factory=dict)  # by unique id
    deals: dict[str, dict[str, Any]] = field(default_factory=dict)
    associations: set[tuple[str, str]] = field(default_factory=set)
    created: dict[str, int] = field(default_factory=lambda: {"companies": 0, "deals": 0})
    updated: dict[str, int] = field(default_factory=lambda: {"companies": 0, "deals": 0})
    hook: Callable[[Seen], None] | None = None  # called on every request, before it is answered
    _next: int = 1000

    def __post_init__(self) -> None:
        self.pipelines: list[dict[str, Any]] = [{
            "id": "default", "label": "Sales Pipeline",
            "stages": [self._stage(i, *s) for i, s in enumerate(DEFAULT_STAGES)],
        }]  # fmt: skip

    # -- helpers --------------------------------------------------------------------------

    def _new_id(self) -> str:
        self._next += 1
        return str(self._next)

    def _stage(self, order: int, sid: str, label: str, closed: bool) -> dict[str, Any]:
        return {
            "id": sid,
            "label": label,
            "displayOrder": order,
            "metadata": {"isClosed": "true" if closed else "false", "probability": "0.5"},
        }

    def stage_label(self, stage_id: str | None) -> str | None:
        for pipeline in self.pipelines:
            for stage in pipeline["stages"]:
                if stage["id"] == stage_id:
                    return str(stage["label"])
        return None

    def stage_id(self, label: str) -> str:
        for pipeline in self.pipelines:
            for stage in pipeline["stages"]:
                if stage["label"] == label:
                    return str(stage["id"])
        raise KeyError(label)

    def deal_stage(self, external_id: str) -> str | None:
        return self.stage_label(self.deals[external_id]["properties"].get("dealstage"))

    def bodies(self) -> str:
        """Every request body sent, as one string (for 'nothing sensitive was sent' checks)."""
        return "\n".join(json.dumps(s.body) for s in self.seen if s.body is not None)

    # -- the API -------------------------------------------------------------------------

    def request(self, method: str, url: str, body: bytes | None, headers: dict[str, str], *,
                guard: bool, proxy: bool) -> TransportResponse:  # fmt: skip
        path = url.removeprefix("https://api.hubapi.com")
        data = json.loads(body) if body else None
        self.seen.append(Seen(method, path, data, headers.get("Authorization"), guard, proxy))
        if self.hook is not None:
            self.hook(self.seen[-1])
        if headers.get("Authorization") != f"Bearer {self.token}":
            return self._answer(401, {"message": "bad token"})
        if self.throttle > 0:
            self.throttle -= 1
            extra = {"Retry-After": self.retry_after} if self.retry_after else {}
            return self._answer(429, {"message": "rate limited"}, extra)
        for fragment, status in self.fail.items():
            if fragment in path:
                return self._answer(status, {"message": "injected failure"})
        return self._route(method, path, data)

    @staticmethod
    def _answer(status: int, body: Any = None, headers: dict[str, str] | None = None  # noqa: ANN401
                ) -> TransportResponse:  # fmt: skip
        raw = json.dumps(body).encode() if body is not None else b""
        return TransportResponse(status, {k.lower(): v for k, v in (headers or {}).items()}, raw)

    def _route(self, method: str, path: str, data: Any) -> TransportResponse:  # noqa: ANN401, C901
        if (m := re.fullmatch(r"/crm/v3/properties/(\w+)/(\w+)", path)) and method == "GET":
            found = self.properties.get(m[1], {}).get(m[2])
            return self._answer(200, found) if found is not None else self._answer(404, {})
        if (m := re.fullmatch(r"/crm/v3/properties/(\w+)", path)) and method == "POST":
            self.properties.setdefault(m[1], {})[data["name"]] = data
            return self._answer(201, data)
        if path == "/crm/v3/pipelines/deals" and method == "GET":
            return self._answer(200, {"results": self.pipelines})
        if path == "/crm/v3/pipelines/deals" and method == "POST":
            if len(self.pipelines) >= self.max_pipelines:
                return self._answer(403, {"message": "pipeline limit reached"})
            pipeline = {
                "id": self._new_id(),
                "label": data["label"],
                "stages": [{**s, "id": self._new_id()} for s in data["stages"]],
            }
            self.pipelines.append(pipeline)
            return self._answer(201, pipeline)
        if m := re.fullmatch(r"/crm/v3/pipelines/deals/(\w+)", path):
            pipeline = next(p for p in self.pipelines if p["id"] == m[1])
            if method == "PATCH":
                pipeline["label"] = data["label"]
            return self._answer(200, pipeline)
        if m := re.fullmatch(r"/crm/v3/pipelines/deals/(\w+)/stages", path):
            pipeline = next(p for p in self.pipelines if p["id"] == m[1])
            pipeline["stages"].append({**data, "id": self._new_id()})
            return self._answer(201, pipeline["stages"][-1])
        if m := re.fullmatch(r"/crm/v3/pipelines/deals/(\w+)/stages/(\w+)", path):
            pipeline = next(p for p in self.pipelines if p["id"] == m[1])
            if any(d["properties"].get("dealstage") == m[2] for d in self.deals.values()):
                return self._answer(400, {"message": "stage has deals"})
            pipeline["stages"] = [s for s in pipeline["stages"] if s["id"] != m[2]]
            return self._answer(204)
        if m := re.fullmatch(r"/crm/v3/objects/(companies|deals)/batch/upsert", path):
            return self._upsert(m[1], data)
        if path == "/crm/v3/objects/deals/batch/read":
            results = []
            for item in data["inputs"]:
                deal = self.deals.get(item["id"])
                if deal is not None:
                    keep = {k: v for k, v in deal["properties"].items()
                            if k in data["properties"] or k == data["idProperty"]}  # fmt: skip
                    results.append({"id": deal["id"], "properties": keep})
            return self._answer(200, {"results": results})
        if path == "/crm/v4/associations/deals/companies/batch/associate/default":
            for item in data["inputs"]:
                self.associations.add((item["from"]["id"], item["to"]["id"]))
            return self._answer(200, {"status": "COMPLETE"})
        return self._answer(404, {"message": f"no route {method} {path}"})

    def _upsert(self, kind: str, data: Any) -> TransportResponse:  # noqa: ANN401
        store = self.companies if kind == "companies" else self.deals
        results = []
        for item in data["inputs"]:
            known = self.properties.get(kind, {})
            unknown = [k for k in (*item["properties"], item["idProperty"]) if k not in known]
            if unknown:
                return self._answer(400, {"message": f"property {unknown[0]} does not exist"})
            current = store.get(item["id"])
            if current is None:
                current = {"id": self._new_id(), "properties": {item["idProperty"]: item["id"]}}
                store[item["id"]] = current
                self.created[kind] += 1
            else:
                self.updated[kind] += 1
            current["properties"].update(item["properties"])
            results.append({"id": current["id"], "properties": current["properties"]})
        return self._answer(200, {"status": "COMPLETE", "results": results})
