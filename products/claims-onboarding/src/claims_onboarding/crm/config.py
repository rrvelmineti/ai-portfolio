"""The HubSpot mapping, loaded from ``hubspot.yaml`` (or ``HUBSPOT_CONFIG``) and validated, so
a typo in the file fails at load time rather than in the middle of a sync."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from claims_onboarding.models import FileStatus

DEFAULT_PATH = Path(__file__).with_name("hubspot.yaml")
_PROPERTY = re.compile(r"^[a-z][a-z0-9_]{1,99}$")


class CrmConfigError(ValueError):
    """The mapping file is wrong (the message says what, never a token)."""


@dataclass(frozen=True)
class Stage:
    label: str
    probability: float
    closed: bool = False


@dataclass(frozen=True)
class CrmConfig:
    pipeline_label: str
    stages: tuple[Stage, ...]
    status_to_stage: dict[str, str]
    final_stage: str
    company_code: str  # the company's unique-value property
    deal_external_id: str  # the deal's unique-value property
    deal_row_count: str
    deal_open_blockers: str
    deal_last_event_at: str
    deal_link: str

    @property
    def stage_labels(self) -> list[str]:
        return [s.label for s in self.stages]

    @property
    def deal_properties(self) -> list[str]:
        return [self.deal_external_id, self.deal_row_count, self.deal_open_blockers,
                self.deal_last_event_at, self.deal_link]  # fmt: skip

    def stage_for(self, status: str) -> str:
        return self.status_to_stage[status]


def load(path: Path | str | None = None) -> CrmConfig:
    where = Path(path or os.environ.get("HUBSPOT_CONFIG") or DEFAULT_PATH)
    try:
        raw: Any = yaml.safe_load(where.read_text("utf-8"))
        stages = tuple(Stage(str(s["label"]), float(s["probability"]), bool(s.get("closed", False)))
                       for s in raw["stages"])  # fmt: skip
        mapping = {str(k): str(v) for k, v in raw["status_to_stage"].items()}
        props = raw["properties"]
        cfg = CrmConfig(
            pipeline_label=str(raw["pipeline"]["label"]), stages=stages, status_to_stage=mapping,
            final_stage=str(raw["final_stage"]),
            company_code=str(props["company"]["client_code"]),
            deal_external_id=str(props["deal"]["external_id"]),
            deal_row_count=str(props["deal"]["row_count"]),
            deal_open_blockers=str(props["deal"]["open_blockers"]),
            deal_last_event_at=str(props["deal"]["last_event_at"]),
            deal_link=str(props["deal"]["link"]),
        )  # fmt: skip
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        raise CrmConfigError(f"can't read the HubSpot mapping {where.name}: "
                             f"{type(exc).__name__}") from None  # fmt: skip
    problems = []
    labels = cfg.stage_labels
    if len(set(labels)) != len(labels) or not labels:
        problems.append("stage labels must be unique and not empty")
    if missing := {s.value for s in FileStatus} - set(cfg.status_to_stage):
        problems.append(f"status_to_stage lacks: {', '.join(sorted(missing))}")
    if unknown := set(cfg.status_to_stage.values()) - set(labels):
        problems.append(
            f"status_to_stage names stages that don't exist: {', '.join(sorted(unknown))}"
        )
    if cfg.final_stage not in labels:
        problems.append("final_stage isn't one of the stages")
    names = [cfg.company_code, *cfg.deal_properties]
    if any(not _PROPERTY.match(n) for n in names) or len(set(names)) != len(names):
        problems.append("property names must be distinct, lower-case HubSpot names")
    if problems:
        raise CrmConfigError("; ".join(problems))
    return cfg
