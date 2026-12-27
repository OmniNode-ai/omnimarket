# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The declared repository list, and the OWNER/REPO of a repository named on it (OMN-20655, OMN-27013).

The list is the ``pr_repositories`` and ``github_owner`` of the closeout scope overlay: the deployed
document when the host holds one, else the packaged one, which names the public repositories.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    resolve_overlay_file,
)
from omnimarket.models.closeout_scope_overlay import (
    ModelCloseoutScopeOverlay,
)

NODE_NAME = "node_dod_closeout_sweep_compute"
PACKAGED_OVERLAY = (
    Path(__file__).resolve().parent.parent / "nodes" / NODE_NAME / "overlay.yaml"
)
OVERLAY_FILE_ENV = "OMNIMARKET_CLOSEOUT_SCOPE_OVERLAY"


class UndeclaredRepositoryError(RuntimeError):
    """A bare repository name the declared list does not carry; no retry changes that answer."""


def load_scope_overlay(path: Path | None = None) -> ModelCloseoutScopeOverlay:
    """The overlay at ``path``, else the deployed overlay (the file OMNIMARKET_CLOSEOUT_SCOPE_OVERLAY
    names, else ``<root>/node_dod_closeout_sweep_compute/overlay.yaml`` under the first root in
    ONEX_SKILL_OVERLAY_ROOTS that holds one), else the node's packaged overlay.yaml. A missing,
    unreadable or invalid overlay raises; nothing falls back to a value written in code."""
    source = path or resolve_overlay_file(
        NODE_NAME, PACKAGED_OVERLAY, env_var=OVERLAY_FILE_ENV
    )
    data = yaml.safe_load(source.read_text(encoding="utf-8"))
    return ModelCloseoutScopeOverlay.model_validate(data)


def owner_repo(repo: str) -> str:
    """``repo`` as OWNER/REPO: kept when it names an owner, else owned as the declared list says.

    Raises :class:`UndeclaredRepositoryError` for a bare name the list does not carry, and
    ``RuntimeError`` when the list cannot be read.
    """
    if "/" in repo:
        return repo
    try:
        declared = load_scope_overlay()
    except (OSError, ValueError, yaml.YAMLError, NodeOverlayError) as exc:
        raise RuntimeError(
            f"the declared repository list is unreadable ({type(exc).__name__})"
        ) from exc
    if repo not in declared.default_branches():
        raise UndeclaredRepositoryError(
            f"{repo!r} is not in the declared repository list; name it as OWNER/REPO"
        )
    return f"{declared.github_owner}/{repo}"


def landing_branch(repo: str) -> str:
    """The branch ``repo`` lands on, as the declared list says; ``repo`` is a bare name or OWNER/REPO.

    Raises :class:`UndeclaredRepositoryError` for a repository the list does not carry.
    """
    name = repo.rpartition("/")[2]
    branch = load_scope_overlay().default_branches().get(name)
    if branch is None:
        raise UndeclaredRepositoryError(
            f"{repo!r} is not in the declared repository list, so its landing branch is unknown; name base="
        )
    return branch
