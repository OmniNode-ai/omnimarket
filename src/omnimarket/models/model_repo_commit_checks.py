# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Request and result of the selection of a repository's commit-stage ratchets for the paths a code line declares."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict


class ModelRepoCommitChecksRequest(BaseModel):
    """The text of a repository's ``.pre-commit-config.yaml``, the paths the work declares there and its contract."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    config_text: str
    paths: tuple[str, ...]
    contract_path: str = ""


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
    #: Ids of the ratchets that run at the manual stage only, whatever paths are declared.
    manual_ratchets: tuple[str, ...] = ()
    unreadable: str = ""
