# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Record a merge another producer published, so the mirror does not repeat it.

The node's second handler (OMN-19834): it consumes
``onex.evt.github.pr-merged.v1`` and writes the PR into the mirror's published
ledger. The mirror's own events come back on the same topic and are already
there. It reads no git remote, calls no GitHub API and publishes nothing.
"""

from __future__ import annotations

import asyncio
from typing import Literal
from uuid import uuid4

from omnibase_core.models.dispatch.model_handler_output import ModelHandlerOutput

from omnimarket.nodes.node_git_query_mirror_effect.git_mirror import (
    GitQueryMirror,
    resolve_mirror_root,
)
from omnimarket.nodes.node_git_query_mirror_effect.models.model_git_query_mirror import (
    ModelObservedPrMerged,
)

_HANDLER_ID = "node_git_query_mirror_effect"


class HandlerGitMirrorRecordPublished:
    """EFFECT: write one published merge into the mirror's ledger."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    async def handle(self, request: ModelObservedPrMerged) -> ModelHandlerOutput[None]:
        """Record the PR when this host mirrors its repository; emit nothing."""
        mirror = GitQueryMirror(root=resolve_mirror_root())
        await asyncio.to_thread(
            mirror.record_published, request.repo, request.pr_number
        )
        correlation_id = uuid4()
        return ModelHandlerOutput.for_effect(
            input_envelope_id=uuid4(),
            correlation_id=correlation_id,
            handler_id=_HANDLER_ID,
        )


__all__: list[str] = ["HandlerGitMirrorRecordPublished"]
