"""Tests for GitReleasePr.latest_channel_tag."""

from __future__ import annotations

from typing import Any

import pytest
from pytest_mock import MockerFixture

from auto_semver.adapters.git.ops import GitOps
from auto_semver.core.semver import Version


def _gitops_with_tags(mocker: MockerFixture, tags: str) -> Any:
    mock_repo = mocker.MagicMock()
    mock_repo.git.tag.return_value = tags
    mock_remote = mocker.MagicMock()
    mock_remote.url = "git@github.com:owner/repo.git"
    mock_repo.remote.return_value = mock_remote
    mocker.patch("auto_semver.adapters.git.local.Repo", return_value=mock_repo)
    return GitOps()


@pytest.mark.unit
def test_latest_channel_tag_matching_suffix(mocker: MockerFixture) -> None:
    """Returns the highest tag with the requested suffix below the bound."""
    gitops = _gitops_with_tags(
        mocker,
        "\n".join(
            [
                "1.8.1-rc",
                "1.14.0-rc",
                "1.15.0-rc",
                "1.14.0-dev",
                "not-a-version",
            ]
        ),
    )

    result = gitops.latest_channel_tag(suffix="-rc", below=Version.parse("1.15.0-rc"))

    assert result == Version.parse("1.14.0-rc")


@pytest.mark.unit
def test_latest_channel_tag_empty_suffix_matches_production_only(mocker: MockerFixture) -> None:
    """An empty suffix selects production tags and ignores prerelease tags."""
    gitops = _gitops_with_tags(
        mocker,
        "\n".join(
            [
                "1.6.9",
                "1.8.1",
                "1.8.1-rc",
                "1.8.1-dev",
                "1.15.0-rc",
            ]
        ),
    )

    result = gitops.latest_channel_tag(suffix="", below=Version.parse("1.15.0"))

    assert result == Version.parse("1.8.1")


@pytest.mark.unit
def test_latest_channel_tag_skips_unparseable_tags(mocker: MockerFixture) -> None:
    """Tags that are not semver versions are ignored."""
    gitops = _gitops_with_tags(mocker, "v1\nnightly\n1.2.3-rc\n")

    result = gitops.latest_channel_tag(suffix="-rc", below=Version.parse("2.0.0-rc"))

    assert result == Version.parse("1.2.3-rc")


@pytest.mark.unit
def test_latest_channel_tag_returns_none_when_nothing_below(mocker: MockerFixture) -> None:
    """Returns None when every matching tag is at or above the bound."""
    gitops = _gitops_with_tags(mocker, "1.15.0\n1.16.0\n")

    result = gitops.latest_channel_tag(suffix="", below=Version.parse("1.15.0"))

    assert result is None
