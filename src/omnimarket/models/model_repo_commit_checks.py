# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the selection of a repository's commit-stage ratchets for the paths a code line declares."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelRepoSiteFile(BaseModel):
    """A declared site as the base branch holds it, with its node's contract; ``text`` is None for a new file."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    path: str
    text: str | None = None
    contract_text: str | None = None


class ModelRepoCommitChecksRequest(BaseModel):
    """The text of a repository's ``.pre-commit-config.yaml``, the paths the work declares there and its contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: None when the config could not be read.
    config_text: str | None
    paths: tuple[str, ...]
    contract_path: str = ""
    #: ``repo@base``, as the rendered lines name the repository.
    at: str = ""
    sites: tuple[ModelRepoSiteFile, ...] = ()
    #: The contract that declares the architecture check's policy, at the base branch.
    policy_text: str | None = None


class ModelRepoCommitCheck(BaseModel):
    """One selected hook: its id, the declared paths it covers and the comment the config carries for it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    hook_id: str
    paths: tuple[str, ...]
    comment: tuple[str, ...] = ()


class ModelRepoCommitChecksResult(BaseModel):
    """The selected hooks in config order; ``unreadable`` says why a config gave no answer."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    checks: tuple[ModelRepoCommitCheck, ...] = ()
    unreadable: str = ""
    #: The lines a brief carries for these checks.
    said: tuple[str, ...] = ()
