"""Push snapshots to HubSpot: companies, then deals, then the association (ADR 0018).

Repeats never create duplicates: every record is upserted by a unique custom property (the
company's client code, the deal's ``<tenant>:<code>``). The deal's stage is read first, and a
deal that is already at the final stage is never moved: only its counts, time and link update.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC
from typing import Any

from claims_onboarding.crm.config import CrmConfig
from claims_onboarding.crm.hubspot import HubSpotClient, HubSpotError
from claims_onboarding.crm.snapshot import Snapshot


@dataclass(frozen=True)
class Stages:
    pipeline_id: str
    ids: dict[str, str]  # stage label -> HubSpot stage id


@dataclass
class SyncResult:
    companies: int = 0
    deals: int = 0
    kept_final: int = 0  # deals left at the final stage
    associations: int = 0
    errors: list[str] = field(default_factory=list)


def find_stages(client: HubSpotClient, config: CrmConfig) -> Stages:
    """The pipeline and its stage ids, found by label. ``setup_needed`` if the account lacks
    them: ``python -m claims_onboarding.crm setup`` creates them."""
    for pipeline in client.pipelines():
        if pipeline.get("label") == config.pipeline_label:
            ids = {str(s["label"]): str(s["id"]) for s in pipeline.get("stages", [])}
            if all(label in ids for label in config.stage_labels):
                return Stages(str(pipeline["id"]), {k: ids[k] for k in config.stage_labels})
            break
    raise HubSpotError("setup_needed")


def _iso(value: Any) -> str:  # noqa: ANN401 - a datetime
    return str(value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))


class Syncer:
    """Holds the resolved stage ids between calls (they change only when someone edits the
    pipeline; a missing stage re-reads them once)."""

    def __init__(self, client: HubSpotClient, config: CrmConfig) -> None:
        self.client = client
        self.config = config
        self._stages: Stages | None = None

    def stages(self, *, refresh: bool = False) -> Stages:
        if self._stages is None or refresh:
            self._stages = find_stages(self.client, self.config)
        return self._stages

    def sync(self, snapshots: Sequence[Snapshot]) -> SyncResult:
        result = SyncResult()
        if not snapshots:
            return result
        cfg, hub = self.config, self.client
        companies = hub.batch_upsert(
            "companies", cfg.company_code, [(s.client_code, {"name": s.client_name})
                                            for s in snapshots])  # fmt: skip
        result.companies = len(companies)
        with_deal = [s for s in snapshots if s.has_deal and s.stage is not None]
        if not with_deal:
            return result
        stages = self.stages()
        existing = hub.batch_read("deals", cfg.deal_external_id,
                                  [s.external_id for s in with_deal], ["dealstage"])  # fmt: skip
        final_id = stages.ids[cfg.final_stage]
        items: list[tuple[str, dict[str, str]]] = []
        for s in with_deal:
            assert s.stage is not None  # noqa: S101 - filtered above
            props = {
                "dealname": f"{s.client_code} onboarding",
                cfg.deal_open_blockers: str(s.open_blockers),
            }
            if s.row_count is not None:
                props[cfg.deal_row_count] = str(s.row_count)
            if s.last_event_at is not None:
                props[cfg.deal_last_event_at] = _iso(s.last_event_at)
            if s.link:
                props[cfg.deal_link] = s.link
            at_final = existing.get(s.external_id, {}).get("dealstage") == final_id
            if at_final and s.stage != cfg.final_stage:
                result.kept_final += 1  # never moves back from the final stage
            else:
                props["pipeline"], props["dealstage"] = stages.pipeline_id, stages.ids[s.stage]
            items.append((s.external_id, props))
        deals = hub.batch_upsert("deals", cfg.deal_external_id, items)
        result.deals = len(deals)
        pairs = [(deals[s.external_id], companies[s.client_code]) for s in with_deal]
        hub.associate_deals_with_companies(pairs)
        result.associations = len(pairs)
        return result
