# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The same bound result controls reuse and post-merge dispatch."""

import re
from datetime import datetime

from omnimarket.enums.enum_dod_contract_source import EnumDodContractSource
from omnimarket.enums.enum_dod_verify_status import EnumDodVerifyStatus
from omnimarket.events.github import pr_merged_event_id
from omnimarket.models.model_dod_verify_state import ModelDodVerifyState
from omnimarket.nodes.node_dod_verify.models.model_dod_verify_merge_command import (
    ModelDodVerifyMergeCommand,
)


def matches_merge(
    command: ModelDodVerifyMergeCommand,
    state: ModelDodVerifyState,
) -> bool:
    """Unbound producers still get an ordinary verdict, without a closer trigger."""
    merged = command.merged
    try:
        when = datetime.fromisoformat(merged.merged_at)
        if when.tzinfo is None or not when <= state.started_at < state.completed_at:
            return False
    except (TypeError, ValueError):
        return False
    sha = state.contract_commit_sha or ""
    return (
        state.status is EnumDodVerifyStatus.VERIFIED
        and not state.dry_run
        and state.ticket_id == command.ticket_id
        and state.correlation_id == command.correlation_id
        and state.contract_source is EnumDodContractSource.PRODUCT_REPOSITORY
        and state.contract_repository == merged.repo
        and state.contract_repo_path == f"contracts/{command.ticket_id}.yaml"
        and re.fullmatch("[a-f0-9]{40}", sha) is not None
        and merged.event_id
        == str(pr_merged_event_id(merged.repo, merged.pr_number, sha))
    )
