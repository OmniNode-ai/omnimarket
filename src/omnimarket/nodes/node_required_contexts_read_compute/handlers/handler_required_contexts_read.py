# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Answer the required contexts of one repository and branch from the projection (OMN-26316).

No file is read: the rows come from the source, the projection's table in production. An unknown repository, and an
unknown branch of a known repository, are refused by name; the handler never answers with an empty list for a key
the projection does not hold, because an empty list reads as "nothing required".
"""

from __future__ import annotations

from omnimarket.nodes.node_required_contexts_read_compute.models import (
    ModelRequiredContextsAnswer,
    ModelRequiredContextsQuery,
)
from omnimarket.protocols.protocol_required_contexts_source import (
    ProtocolRequiredContextsSource,
)


class RequiredContextsRefusedError(LookupError):
    """The projection holds no required contexts for the asked repository, or repository and branch."""


class HandlerRequiredContextsRead:
    def __init__(self, source: ProtocolRequiredContextsSource | None = None) -> None:
        # Optional so the runtime can construct the handler at boot; the source
        # is bound before the first read and a read without one is refused.
        self._source = source

    def handle(
        self, request: ModelRequiredContextsQuery
    ) -> ModelRequiredContextsAnswer:
        if self._source is None:
            msg = "no required-contexts source is bound to the handler"
            raise RuntimeError(msg)
        rows = self._source.read_rows()
        of_repo = [row for row in rows if row.repo == request.repo]
        if not of_repo:
            known = ", ".join(sorted({row.repo for row in rows})) or "none"
            msg = (
                f"unknown repository {request.repo!r}: the required-contexts projection holds no row for it "
                f"(repositories held: {known})"
            )
            raise RequiredContextsRefusedError(msg)
        for row in of_repo:
            if row.branch == request.branch:
                return ModelRequiredContextsAnswer(
                    repo=row.repo,
                    branch=row.branch,
                    contexts=row.contexts,
                    audited_at=row.audited_at,
                )
        held = ", ".join(sorted(row.branch for row in of_repo))
        msg = (
            f"repository {request.repo!r} has no required contexts for branch {request.branch!r} in the projection "
            f"(branches held: {held})"
        )
        raise RequiredContextsRefusedError(msg)


__all__ = [
    "HandlerRequiredContextsRead",
    "RequiredContextsRefusedError",
]
