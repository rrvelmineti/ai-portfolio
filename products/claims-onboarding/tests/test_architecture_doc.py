"""The architecture doc says what runs today (Render, 512 MB, light profile) and keeps the
planned AWS path apart from it (QA-05)."""

from __future__ import annotations

from claims_onboarding.showcase.results import repo_root


def test_architecture_names_the_real_host_and_labels_planned_infrastructure() -> None:
    text = (repo_root() / "docs/architecture.md").read_text("utf-8")
    assert "Render" in text and "512 MB" in text and "light profile" in text
    assert "](../render.yaml)" in text and "](deploy-profiles.md)" in text
    assert "Planned, not running" in text and "Runs today" in text
    assert "still open" not in text and "host undecided" not in text
    assert "serverless container, 2 GB" not in text
    assert (repo_root() / "render.yaml").is_file()
