# Copyright (c) 2025-2026 Guy Erreich
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""CLI utility functions for auto_semver."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from git import GitCommandError

from auto_semver.adapters.github import GitHubEvent
from auto_semver.config import Config
from auto_semver.config.constants import PR_HIDDEN_MARKER
from auto_semver.core.changelog.manager import ChangelogManager
from auto_semver.core.semver import SemverLock, Version
from auto_semver.core.semver.updater import VersionFileUpdater
from auto_semver.lock_sync import sync_package_locks

if TYPE_CHECKING:
    from auto_semver.adapters.git import GitOps

logger = logging.getLogger(__package__)


def promotion_prefer_source_paths(config: Config) -> list[str]:
    """Paths that diverge by design during promotion and may take the source side."""
    paths: list[str] = [SemverLock.path]
    if config.data.changelog and config.data.changelog.file:
        paths.append(str(config.data.changelog.file))
    paths.extend(str(path) for path in config.data.version_files)
    return paths


def _tag_exists(*, gitops: GitOps, tag: str) -> bool:
    """Return whether ``tag`` resolves in the local repository."""
    try:
        gitops.repo.git.rev_parse(tag)
    except GitCommandError:
        return False
    return True


def _root_tag_for(*, version: Version, root_suffix: str) -> Version:
    """Map a channel version onto the root-branch tag with the same numbers."""
    return Version(
        major=version.major,
        minor=version.minor,
        patch=version.patch,
        suffix=root_suffix or None,
    )


def _channel_rebuild_range(
    *,
    config: Config,
    gitops: GitOps,
    target_branch: str,
    source_version: str,
    target_version: str,
) -> tuple[str, str] | None:
    """Resolve the root-tag range for a channel rebuild, or None to fall back."""
    changelog_cfg = config.data.changelog
    if not changelog_cfg or not changelog_cfg.file or not changelog_cfg.truncate:
        if changelog_cfg and changelog_cfg.file and not changelog_cfg.truncate:
            logger.info(
                "Changelog truncate is false; keeping header rename for %s → %s",
                source_version,
                target_version,
            )
        return None

    promoted = Version.parse(target_version)
    channel_suffix = promoted.suffix or ""
    previous = gitops.latest_channel_tag(suffix=channel_suffix, below=promoted)
    if previous is None:
        logger.info(
            "No previous %s channel tag below %s; keeping header rename",
            channel_suffix or "production",
            target_version,
        )
        return None

    try:
        root_branch = config.data.promotion_root(target_branch)
    except ValueError as err:
        logger.warning("Could not resolve promotion root for %s: %s", target_branch, err)
        return None

    root_suffix = config.data.suffixes.get(root_branch, "")
    previous_tag = str(_root_tag_for(version=previous, root_suffix=root_suffix))
    promoted_tag = str(_root_tag_for(version=promoted, root_suffix=root_suffix))
    for tag in (previous_tag, promoted_tag):
        if not _tag_exists(gitops=gitops, tag=tag):
            logger.warning(
                "Root tag %s is missing; keeping header rename for %s",
                tag,
                target_version,
            )
            return None

    logger.info(
        "Rebuilding %s notes from %s..%s (previous channel tag %s)",
        target_version,
        previous_tag,
        promoted_tag,
        previous,
    )
    return previous_tag, promoted_tag


def _rebuild_channel_changelog(
    *,
    config: Config,
    gitops: GitOps,
    target_branch: str,
    source_version: str,
    target_version: str,
) -> bool:
    """Rebuild the changelog for a promotion target from the root-tag range.

    Returns:
        True when the changelog was rebuilt. False when a fallback condition
        applies and the caller should rename the header instead.
    """
    tag_range = _channel_rebuild_range(
        config=config,
        gitops=gitops,
        target_branch=target_branch,
        source_version=source_version,
        target_version=target_version,
    )
    if tag_range is None:
        return False

    previous_tag, promoted_tag = tag_range
    messages = gitops.get_recent_commits(previous_tag, head=promoted_tag, config=config)
    manager = ChangelogManager.from_config(config)
    manager.update(
        version=target_version,
        messages=messages,
        commit_groups=config.data.commit_groups.groups,
    )
    return True


def apply_promotion_metadata(
    *,
    config: Config,
    source_branch: str,
    source_version: str,
    target_version: str,
    target_branch: str,
    merge_sha: str,
    repo_root: Path,
    gitops: GitOps,
    sync_locks: bool = True,
) -> None:
    """Rewrite changelog, version files, and lock for a promoted target branch."""
    rule = config.data.find_promotion_rule(from_branch=source_branch, to_branch=target_branch)
    if rule is None:
        logger.warning(
            "Promotion metadata for %s → %s does not match any promotions[] rule in config",
            source_branch,
            target_branch,
        )

    if config.data.changelog and config.data.changelog.file:
        try:
            rebuilt = _rebuild_channel_changelog(
                config=config,
                gitops=gitops,
                target_branch=target_branch,
                source_version=source_version,
                target_version=target_version,
            )
            if not rebuilt:
                manager = ChangelogManager.from_config(config)
                manager.update_version_in_header(
                    old_version=source_version, new_version=target_version
                )
        except Exception as err:
            logger.warning("Failed to update changelog during promotion: %s", err)

    promoted = Version.parse(target_version)
    for file_path in config.data.version_files:
        VersionFileUpdater(file_path=str(file_path), version=promoted).update()

    if sync_locks:
        sync_package_locks(repo_root=repo_root, config=config.data.lock_sync)

    try:
        lock = SemverLock.load_from_file()
        lock.as_promotion_baseline(
            source_branch=source_branch,
            target_branch=target_branch,
            version=promoted,
            merge_sha=merge_sha,
        )
        lock.save_to_file()
    except FileNotFoundError:
        logger.warning("No lockfile found during promotion metadata update")


def build_promotion_metadata_hook(
    *,
    config: Config,
    source_branch: str,
    target_branch: str,
    gitops: GitOps,
    sync_locks: bool = True,
) -> Callable[[str, str], None]:
    """Build a post-merge hook that applies dev/rc metadata on the target branch.

    Args:
        config: Loaded configuration.
        source_branch: Branch the version is leaving.
        target_branch: Branch receiving the promotion.
        gitops: Git operations for the current repo.
        sync_locks: When false, leave lockfiles for the runner CLI step.
    """

    def hook(source_version: str, target_version: str) -> None:
        apply_promotion_metadata(
            config=config,
            source_branch=source_branch,
            source_version=source_version,
            target_version=target_version,
            target_branch=target_branch,
            merge_sha=gitops.repo.head.commit.hexsha,
            repo_root=Path(gitops.repo.working_tree_dir or "."),
            gitops=gitops,
            sync_locks=sync_locks,
        )

    return hook


def is_finalized(*, config: Config, event: GitHubEvent) -> bool:
    """
    Check if the PR was generated by the script.

    If the PR is auto generated by the script then we should start the finalization workflow
    else its a bump workflow.

    Args:
        config (Config): Config object.
        event (GitHubEvent): GitHubEvent object.

    """
    logger.debug("Checking if the merged PR matches the finalized state")

    body: str = event.get_body()
    labels: list[str] = event.get_labels_safe()

    expected_labels: list[str] = config.data.pull_request.labels

    reasons = []

    # Labels
    missing_labels = set(expected_labels) - set(labels)
    if missing_labels:
        reasons.append(f"Missing labels: {sorted(missing_labels)}")
        reasons.append(f"   All PR labels: {sorted(labels)}")
        reasons.append(f"   Expected labels: {sorted(expected_labels)}")

    # Identity: marker + labels only. Title templates may include {{date}} and other
    # runtime vars that cannot be re-rendered identically at finalize time.

    # Body
    if PR_HIDDEN_MARKER not in body:
        reasons.append("Body mismatch:")
        reasons.append("    Hidden marker is not found in the body content.")
        reasons.append("    The body was not generated by semver auto.")

    if reasons:
        logger.info("Detected bump workflow (not a finalize release PR)")
        for reason in reasons:
            logger.debug(reason)
        return False

    logger.info("Detected finalize workflow")

    return True
