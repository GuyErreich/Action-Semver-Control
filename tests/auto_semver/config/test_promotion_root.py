"""Tests for ConfigData.promotion_root."""

from __future__ import annotations

from pathlib import Path

import pytest

from auto_semver.config import ChangelogConfig, ConfigData, PromotionRule, PullRequestConfig
from auto_semver.core.semver import Version


def _config(*, promotions: list[PromotionRule]) -> ConfigData:
    return ConfigData(
        start_version=Version.parse("0.1.0"),
        suffixes={"dev": "-dev", "staging": "-rc", "main": ""},
        promotions=promotions,
        version_files=["version.txt"],
        pull_request=PullRequestConfig(
            title="Release {{version}}", body="body", labels=["release"]
        ),
        changelog=ChangelogConfig(file=Path("CHANGELOG.md")),
    )


@pytest.mark.unit
def test_promotion_root_two_step_chain() -> None:
    """Main resolves through staging to the unpromoted root branch."""
    config = _config(
        promotions=[
            PromotionRule(from_branch="dev", to_branch="staging", auto_promote=True),
            PromotionRule(from_branch="staging", to_branch="main", auto_promote=False),
        ]
    )

    assert config.promotion_root("main") == "dev"
    assert config.promotion_root("staging") == "dev"


@pytest.mark.unit
def test_promotion_root_direct_root() -> None:
    """A branch that is never a promotion target is already the root."""
    config = _config(
        promotions=[
            PromotionRule(from_branch="dev", to_branch="staging", auto_promote=True),
        ]
    )

    assert config.promotion_root("dev") == "dev"


@pytest.mark.unit
def test_promotion_root_cycle_raises() -> None:
    """A cycle in the promotion graph raises a clear error."""
    # Bypass model validators that reject reverse promotion rules so we can
    # exercise the cycle guard in promotion_root itself.
    config = ConfigData.model_construct(
        start_version=Version.parse("0.1.0"),
        suffixes={"dev": "-dev", "staging": "-rc"},
        promotions=[
            PromotionRule(from_branch="dev", to_branch="staging", auto_promote=True),
            PromotionRule(from_branch="staging", to_branch="dev", auto_promote=False),
        ],
        version_files=["version.txt"],
        pull_request=PullRequestConfig(
            title="Release {{version}}", body="body", labels=["release"]
        ),
        changelog=ChangelogConfig(file=Path("CHANGELOG.md")),
    )

    with pytest.raises(ValueError, match="Cycle detected"):
        config.promotion_root("staging")
