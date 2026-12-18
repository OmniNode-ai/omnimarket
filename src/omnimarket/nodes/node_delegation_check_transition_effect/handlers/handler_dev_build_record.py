# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep each dev-lane rebuild the deploy agent completes, so a regression event can name the builds between two probe runs."""

from __future__ import annotations

from omnimarket.nodes.node_delegation_check_transition_effect.adapters.database_stores import (
    DatabaseDevBuildStore,
)
from omnimarket.nodes.node_delegation_check_transition_effect.models.model_regression import (
    ModelDevBuildRecorded,
    ModelRebuildCompletedObserved,
)
from omnimarket.nodes.node_delegation_check_transition_effect.overlay import (
    load_settings,
)
from omnimarket.nodes.node_delegation_check_transition_effect.protocols import (
    ProtocolDevBuildStore,
)
from omnimarket.protocols.protocol_projection_database_sync import DatabaseAdapter


class HandlerDevBuildRecord:
    """Record one rebuild-completed event of the watched runtime lane; an event of another lane is not recorded.

    The runtime builds it with no argument: the lane is read from the node's overlay on each request and the store is the
    dev build table of the contract's Postgres binding (or of ``database``). A caller that passes the store and the lane gets
    exactly those, and one of the two is refused."""

    def __init__(
        self,
        *,
        store: ProtocolDevBuildStore | None = None,
        runtime_lane: str | None = None,
        database: DatabaseAdapter | None = None,
    ) -> None:
        if (store is None) != (runtime_lane is None):
            raise ValueError("pass both the store and the runtime lane, or neither")
        self._store = store
        self._lane = runtime_lane
        self._database = database

    def handle(self, request: ModelRebuildCompletedObserved) -> ModelDevBuildRecorded:
        store, lane = self._store, self._lane
        if store is None or lane is None:
            settings = load_settings()
            if self._database is None:
                raise RuntimeError(
                    "no DatabaseAdapter is bound to this handler, so the build has nowhere to be kept"
                )
            store = DatabaseDevBuildStore(self._database)
            lane = settings.dev_runtime_lane
        recorded = request.runtime_lane == lane
        if recorded:
            store.append(request)
        return ModelDevBuildRecorded(
            git_sha=request.git_sha,
            completed_at=request.completed_at,
            runtime_lane=request.runtime_lane,
            recorded=recorded,
        )
