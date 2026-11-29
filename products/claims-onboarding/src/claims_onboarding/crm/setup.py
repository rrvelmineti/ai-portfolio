"""``crm setup``: make the HubSpot account ready, idempotently (ADR 0018).

- creates the custom properties (unique-value ones for the two ids) if they are missing;
- finds the pipeline by label, or creates it, or, if the account's plan allows only one deal
  pipeline (HubSpot Free), renames the default pipeline to the configured label;
- adds any missing stages from the config; with ``prune_default_stages`` it also deletes the
  default sample stages that are not in the config (never a closed stage, and HubSpot refuses
  to delete a stage that has deals).
"""

from __future__ import annotations

from typing import Any

from claims_onboarding.crm.config import CrmConfig
from claims_onboarding.crm.hubspot import HubSpotClient, HubSpotError


def _property(name: str, label: str, type_: str, field_type: str, group: str,
              unique: bool = False) -> dict[str, Any]:  # fmt: skip
    body: dict[str, Any] = {"name": name, "label": label, "type": type_,
                            "fieldType": field_type, "groupName": group}  # fmt: skip
    if unique:
        body["hasUniqueValue"] = True
    return body


def wanted_properties(cfg: CrmConfig) -> list[tuple[str, dict[str, Any]]]:
    return [
        ("companies", _property(cfg.company_code, "Claims client code", "string", "text",
                                "companyinformation", unique=True)),
        ("deals", _property(cfg.deal_external_id, "Claims external id", "string", "text",
                            "dealinformation", unique=True)),
        ("deals", _property(cfg.deal_row_count, "Claims row count", "number", "number",
                            "dealinformation")),
        ("deals", _property(cfg.deal_open_blockers, "Claims open blockers", "number", "number",
                            "dealinformation")),
        ("deals", _property(cfg.deal_last_event_at, "Claims last event", "datetime", "date",
                            "dealinformation")),
        ("deals", _property(cfg.deal_link, "Claims link", "string", "text", "dealinformation")),
    ]  # fmt: skip


def _stage_body(cfg: CrmConfig, index: int) -> dict[str, Any]:
    stage = cfg.stages[index]
    metadata = {"probability": f"{stage.probability:g}"}
    if stage.closed:
        metadata["isClosed"] = "true"
    return {"label": stage.label, "displayOrder": index, "metadata": metadata}


def run(
    hub: HubSpotClient, cfg: CrmConfig, *, prune_default_stages: bool = False
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "properties_created": [],
        "pipeline": cfg.pipeline_label,
        "pipeline_created": False,
        "pipeline_renamed": False,
        "stages_created": [],
        "stages_removed": [],
        "unused_stages": [],
    }
    for object_type, body in wanted_properties(cfg):
        if not hub.property_exists(object_type, body["name"]):
            hub.call("POST", f"/crm/v3/properties/{object_type}", body)
            report["properties_created"].append(body["name"])

    pipelines = hub.pipelines()
    target = next((p for p in pipelines if p.get("label") == cfg.pipeline_label), None)
    if target is None:
        try:
            target = hub.call("POST", "/crm/v3/pipelines/deals", {
                "label": cfg.pipeline_label, "displayOrder": len(pipelines),
                "stages": [_stage_body(cfg, i) for i in range(len(cfg.stages))]})  # fmt: skip
            report["pipeline_created"] = True
        except HubSpotError as exc:
            if exc.code not in ("forbidden", "invalid_request") or not pipelines:
                raise
            # one pipeline only on this plan: rename the default one and give it our stages
            default = next((p for p in pipelines if p.get("id") == "default"), pipelines[0])
            target = hub.call("PATCH", f"/crm/v3/pipelines/deals/{default['id']}",
                              {"label": cfg.pipeline_label})  # fmt: skip
            report["pipeline_renamed"] = True
    assert target is not None  # noqa: S101
    target = _reload(hub, str(target["id"]), target)
    have = {str(s["label"]) for s in target.get("stages", [])}
    for index, stage in enumerate(cfg.stages):
        if stage.label not in have:
            hub.call("POST", f"/crm/v3/pipelines/deals/{target['id']}/stages",
                     _stage_body(cfg, index))  # fmt: skip
            report["stages_created"].append(stage.label)
    target = _reload(hub, str(target["id"]), target)
    wanted = set(cfg.stage_labels)
    for stage_info in target.get("stages", []):
        label = str(stage_info["label"])
        closed = str((stage_info.get("metadata") or {}).get("isClosed", "false")).lower() == "true"
        if label in wanted or closed:
            continue
        if prune_default_stages:
            try:
                hub.call("DELETE", f"/crm/v3/pipelines/deals/{target['id']}/stages/"
                         f"{stage_info['id']}")  # fmt: skip
                report["stages_removed"].append(label)
                continue
            except HubSpotError:
                pass  # it has deals: leave it
        report["unused_stages"].append(label)
    return report


def _reload(hub: HubSpotClient, pipeline_id: str, fallback: dict[str, Any]) -> dict[str, Any]:
    return next((p for p in hub.pipelines() if str(p.get("id")) == pipeline_id), fallback)
