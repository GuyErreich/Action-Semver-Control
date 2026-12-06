"""Tests for promotion metadata helpers."""

from pathlib import Path
from typing import cast

import pytest
from git import GitCommandError
from pytest_mock import MockerFixture

from auto_semver.adapters.git import GitOps
from auto_semver.cli.utils import apply_promotion_metadata
from auto_semver.config import Config
from auto_semver.core.semver import SemverLock, Version

_BASE_CONFIG = """
start_version: "0.1.0"
suffixes:
  dev: "-dev"
  staging: "-rc"
  master: ""
promotions:
  - from_branch: dev
    to_branch: staging
    auto_promote: true
  - from_branch: staging
    to_branch: master
    auto_promote: false
version_files:
  - "version.txt"
changelog:
  file: "CHANGELOG.md"
  truncate: true
  template: |
    ## [{{version}}]

    {% for group in commit_groups -%}
    {% if group.commits -%}
    ### {{ group.title }}
    {% for commit in group.commits -%}
    - {{ commit.title }}
    {% endfor -%}
    {% endif -%}
    {% endfor -%}
commit_groups:
  - title: "Changes"
    patterns: ["^feat:"]
    priority: 1
pull_request:
  title: "Release {{version}}"
  body: "Release"
  labels: ["release"]
"""

_PREPEND_CONFIG = """
start_version: "0.1.0"
suffixes:
  dev: "-dev"
  staging: "-rc"
  master: ""
promotions:
  - from_branch: dev
    to_branch: staging
    auto_promote: true
  - from_branch: staging
    to_branch: master
    auto_promote: false
version_files:
  - "version.txt"
changelog:
  file: "CHANGELOG.md"
  truncate: false
  template: "## [{{version}}]\\n"
commit_groups:
  - title: "Changes"
    patterns: ["^feat:"]
    priority: 1
pull_request:
  title: "Release {{version}}"
  body: "Release"
  labels: ["release"]
"""


def _setup_promotion_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    config_text: str = _BASE_CONFIG,
    changelog_body: str = "# Changelog\n\n## [1.4.6-dev] - 30-08-2026\n\n### Changes\n- Example\n",
) -> Config:
    monkeypatch.chdir(tmp_path)

    changelog = tmp_path / "CHANGELOG.md"
    changelog.write_text(changelog_body, encoding="utf-8")
    version_file = tmp_path / "version.txt"
    version_file.write_text("1.4.6-dev\n", encoding="utf-8")
    (tmp_path / ".semver.lock").write_text(
        "version: 1.4.6-dev\nsource_branch: dev\ntarget_branch: dev\nfinalized: false\n",
        encoding="utf-8",
    )
    (tmp_path / "auto_semver_config.yml").write_text(config_text, encoding="utf-8")
    return Config()


def _gitops_fallback(mocker: MockerFixture) -> GitOps:
    """Mock gitops that has no previous channel tag, forcing header rename."""
    gitops = mocker.Mock(spec=GitOps)
    gitops.latest_channel_tag.return_value = None
    return cast(GitOps, gitops)


@pytest.mark.unit
def test_apply_promotion_metadata_updates_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> None:
    """Promotion should rewrite changelog, version files, and lock for the target channel."""
    mock_sync = mocker.patch("auto_semver.cli.utils.sync_package_locks", return_value=[])
    config = _setup_promotion_fixture(tmp_path, monkeypatch)
    changelog = tmp_path / "CHANGELOG.md"
    version_file = tmp_path / "version.txt"

    apply_promotion_metadata(
        config=config,
        source_branch="dev",
        source_version="1.4.6-dev",
        target_version="1.4.6-rc",
        target_branch="staging",
        merge_sha="abc123",
        repo_root=tmp_path,
        gitops=_gitops_fallback(mocker),
    )

    assert "[1.4.6-rc]" in changelog.read_text(encoding="utf-8")
    assert version_file.read_text(encoding="utf-8").strip() == "1.4.6-rc"
    mock_sync.assert_called_once_with(repo_root=tmp_path, config=config.data.lock_sync)

    lock = SemverLock.load_from_file()
    assert str(lock.version) == "1.4.6-rc"
    assert lock.source_branch == "dev"
    assert lock.target_branch == "staging"
    assert lock.source_branch != lock.target_branch
    assert lock.finalized is True
    assert lock.branch_role is None


@pytest.mark.unit
@pytest.mark.parametrize(
    ("source_branch", "target_branch", "source_version", "target_version"),
    [
        ("dev", "staging", "1.4.6-dev", "1.4.6-rc"),
        ("staging", "master", "1.4.6-rc", "1.4.6"),
    ],
)
def test_apply_promotion_metadata_lock_matches_config_promotion_pair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mocker: MockerFixture,
    source_branch: str,
    target_branch: str,
    source_version: str,
    target_version: str,
) -> None:
    """Lock source/target must mirror promotions[].from_branch and to_branch from config."""
    mocker.patch("auto_semver.cli.utils.sync_package_locks", return_value=[])
    config = _setup_promotion_fixture(tmp_path, monkeypatch)

    apply_promotion_metadata(
        config=config,
        source_branch=source_branch,
        source_version=source_version,
        target_version=target_version,
        target_branch=target_branch,
        merge_sha="abc123",
        repo_root=tmp_path,
        gitops=_gitops_fallback(mocker),
    )

    lock = SemverLock.load_from_file()
    assert lock.source_branch == source_branch
    assert lock.target_branch == target_branch
    assert str(lock.version) == target_version


@pytest.mark.unit
def test_apply_promotion_metadata_rebuilds_production_from_root_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> None:
    """Production notes cover every root commit since the previous production tag."""
    mocker.patch("auto_semver.cli.utils.sync_package_locks", return_value=[])
    config = _setup_promotion_fixture(tmp_path, monkeypatch)
    changelog = tmp_path / "CHANGELOG.md"

    gitops = mocker.Mock()
    gitops.latest_channel_tag.return_value = Version.parse("1.8.1")
    gitops.repo.git.rev_parse.return_value = "deadbeef"
    gitops.get_recent_commits.return_value = [
        "feat: add generated plugin catalog (#159)",
        "feat: show catalog as a searchable plugin card grid (#164)",
    ]

    apply_promotion_metadata(
        config=config,
        source_branch="staging",
        source_version="1.15.0-rc",
        target_version="1.15.0",
        target_branch="master",
        merge_sha="abc123",
        repo_root=tmp_path,
        gitops=gitops,
    )

    gitops.latest_channel_tag.assert_called_once_with(suffix="", below=Version.parse("1.15.0"))
    gitops.get_recent_commits.assert_called_once_with("1.8.1-dev", head="1.15.0-dev", config=config)
    text = changelog.read_text(encoding="utf-8")
    assert "## [1.15.0]" in text
    assert "add generated plugin catalog (#159)" in text
    assert "show catalog as a searchable plugin card grid (#164)" in text
    assert "[1.15.0-rc]" not in text


@pytest.mark.unit
def test_apply_promotion_metadata_rebuilds_rc_from_previous_rc_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> None:
    """RC notes use the previous RC's matching root tag as the range start."""
    mocker.patch("auto_semver.cli.utils.sync_package_locks", return_value=[])
    config = _setup_promotion_fixture(tmp_path, monkeypatch)
    changelog = tmp_path / "CHANGELOG.md"

    gitops = mocker.Mock()
    gitops.latest_channel_tag.return_value = Version.parse("1.14.0-rc")
    gitops.repo.git.rev_parse.return_value = "deadbeef"
    gitops.get_recent_commits.return_value = [
        "feat: require builder palettes (#175)",
    ]

    apply_promotion_metadata(
        config=config,
        source_branch="dev",
        source_version="1.15.0-dev",
        target_version="1.15.0-rc",
        target_branch="staging",
        merge_sha="abc123",
        repo_root=tmp_path,
        gitops=gitops,
    )

    gitops.latest_channel_tag.assert_called_once_with(
        suffix="-rc", below=Version.parse("1.15.0-rc")
    )
    gitops.get_recent_commits.assert_called_once_with(
        "1.14.0-dev", head="1.15.0-dev", config=config
    )
    text = changelog.read_text(encoding="utf-8")
    assert "## [1.15.0-rc]" in text
    assert "require builder palettes (#175)" in text


@pytest.mark.unit
def test_apply_promotion_metadata_falls_back_when_no_previous_channel_tag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> None:
    """First release on a channel keeps the header rename."""
    mocker.patch("auto_semver.cli.utils.sync_package_locks", return_value=[])
    config = _setup_promotion_fixture(tmp_path, monkeypatch)
    changelog = tmp_path / "CHANGELOG.md"

    apply_promotion_metadata(
        config=config,
        source_branch="dev",
        source_version="1.4.6-dev",
        target_version="1.4.6-rc",
        target_branch="staging",
        merge_sha="abc123",
        repo_root=tmp_path,
        gitops=_gitops_fallback(mocker),
    )

    assert "[1.4.6-rc]" in changelog.read_text(encoding="utf-8")
    assert "Example" in changelog.read_text(encoding="utf-8")


@pytest.mark.unit
def test_apply_promotion_metadata_falls_back_when_root_tag_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> None:
    """Missing root tags keep the header rename instead of failing the promote."""
    mocker.patch("auto_semver.cli.utils.sync_package_locks", return_value=[])
    config = _setup_promotion_fixture(
        tmp_path,
        monkeypatch,
        changelog_body="# Changelog\n\n## [1.15.0-rc] - 05-12-2026\n\n### Changes\n- Example\n",
    )
    changelog = tmp_path / "CHANGELOG.md"

    gitops = mocker.Mock()
    gitops.latest_channel_tag.return_value = Version.parse("1.8.1")
    gitops.repo.git.rev_parse.side_effect = GitCommandError("rev-parse", 128)

    apply_promotion_metadata(
        config=config,
        source_branch="staging",
        source_version="1.15.0-rc",
        target_version="1.15.0",
        target_branch="master",
        merge_sha="abc123",
        repo_root=tmp_path,
        gitops=gitops,
    )

    gitops.get_recent_commits.assert_not_called()
    assert "[1.15.0]" in changelog.read_text(encoding="utf-8")
    assert "Example" in changelog.read_text(encoding="utf-8")


@pytest.mark.unit
def test_apply_promotion_metadata_falls_back_for_prepend_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mocker: MockerFixture
) -> None:
    """Prepend mode keeps every historical section, so only the header is renamed."""
    mocker.patch("auto_semver.cli.utils.sync_package_locks", return_value=[])
    config = _setup_promotion_fixture(
        tmp_path,
        monkeypatch,
        config_text=_PREPEND_CONFIG,
        changelog_body="# Changelog\n\n## [1.15.0-rc] - 05-12-2026\n\n### Changes\n- Example\n",
    )
    changelog = tmp_path / "CHANGELOG.md"

    gitops = mocker.Mock()
    gitops.latest_channel_tag.return_value = Version.parse("1.8.1")

    apply_promotion_metadata(
        config=config,
        source_branch="staging",
        source_version="1.15.0-rc",
        target_version="1.15.0",
        target_branch="master",
        merge_sha="abc123",
        repo_root=tmp_path,
        gitops=gitops,
    )

    gitops.get_recent_commits.assert_not_called()
    assert "[1.15.0]" in changelog.read_text(encoding="utf-8")
    assert "Example" in changelog.read_text(encoding="utf-8")
