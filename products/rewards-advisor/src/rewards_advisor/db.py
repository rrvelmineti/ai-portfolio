"""The Rewards database: its own Neon project, its own app role (ADR 0029).

Phase 0 stores nothing of its own, so there are no product tables yet and no product
grants; the platform tables (auth, audit log, ``llm_calls``) are migrated by the deploy
script exactly as for Claims, in this product's own database. A table added later must be
listed in ``REWARDS_GRANTS`` (``"schema.table": privileges``), or the bootstrap refuses.
"""

from __future__ import annotations

from collections.abc import Mapping

REWARDS_GRANTS: Mapping[str, tuple[str, ...]] = {}
