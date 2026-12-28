# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The goal binding of a dispatch: who gets one, what it says, what matches it (OMN-28612).

The contract names the stored setting (``landing_goal_binding``) and holds no
value. Unset, unreadable, invalid and false all read as off. The binding is made
once, by the dispatch that wins the row, and carried unchanged by the command and
by the flight that records it.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING
from uuid import UUID, uuid5

from omnimarket.events.pr_landing_github.enum_pr_landing_github_operation import (
    EnumPrLandingGithubOperation,
)
from omnimarket.events.pr_landing_github.model_pr_landing_github_request import (
    ModelPrLandingGithubRequest,
)
from omnimarket.handlers.overlay_store.customer_path_settings import (
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.models.overlay_documents.model_pr_landing_goal_binding_overlay import (
    ModelPrLandingGoalBindingOverlay,
)
from omnimarket.models.pr_landing_goal import ModelPrLandingGoalJudged
from omnimarket.models.pr_landing_goal.model_pr_landing_goal_binding import (
    ModelPrLandingGoalBinding,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.enum_pr_landing_intent_kind import (
    EnumPrLandingIntentKind,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_goal_binding_dispatch import (
    ModelPrLandingGoalBindingRequest,
    ModelPrLandingGoalBindingResult,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_ingress import (
    ModelPrLandingGithubCompletedIngress,
    ModelPrLandingGithubFailedIngress,
)
from omnimarket.nodes.node_pr_landing_orchestrator.models.model_pr_landing_workflow_row import (
    ModelPrLandingInFlight,
    ModelPrLandingWorkflowRow,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

_log = logging.getLogger(__name__)

GOAL_BINDING_OVERLAY_ID = "node_pr_landing_orchestrator_goal_binding"

# Fixed forever: stored bindings are compared with identities derived under it.
_JUDGMENT_NAMESPACE = UUID("9b7d2f0a-3c61-4a58-8f1e-6d0a5c2b7e94")
_OPERATION_BY_KIND: Mapping[EnumPrLandingIntentKind, EnumPrLandingGithubOperation] = {
    EnumPrLandingIntentKind.GITHUB_ARM: EnumPrLandingGithubOperation.ARM_AUTO_MERGE,
    EnumPrLandingIntentKind.GITHUB_ENQUEUE: EnumPrLandingGithubOperation.ENQUEUE,
    EnumPrLandingIntentKind.GITHUB_DISARM: EnumPrLandingGithubOperation.DISARM,
    EnumPrLandingIntentKind.GITHUB_RERUN: EnumPrLandingGithubOperation.RERUN_RUNS,
    EnumPrLandingIntentKind.GITHUB_UPDATE_BRANCH: EnumPrLandingGithubOperation.UPDATE_BRANCH,
    EnumPrLandingIntentKind.GITHUB_READ_HEAD_CHECKS: EnumPrLandingGithubOperation.READ_HEAD_CHECKS,
    EnumPrLandingIntentKind.GITHUB_READ_PR_STATE: EnumPrLandingGithubOperation.READ_PR_STATE,
}
_LANDING_WRITE_KINDS = frozenset(
    {EnumPrLandingIntentKind.GITHUB_ARM, EnumPrLandingIntentKind.GITHUB_ENQUEUE}
)


def judgment_identity(judged: ModelPrLandingGoalJudged) -> UUID:
    """The identity of one judgment, derived from everything it says.

    The producer's pass id alone does not name a judgment: a pass request that
    is delivered again judges again under the same id.
    """
    return uuid5(_JUDGMENT_NAMESPACE, judged.model_dump_json())


def match_in_flight(
    row: ModelPrLandingWorkflowRow,
    message: ModelPrLandingGithubRequest
    | ModelPrLandingGithubCompletedIngress
    | ModelPrLandingGithubFailedIngress,
) -> ModelPrLandingInFlight | None:
    """Match a command or its reply against the outstanding dispatch."""
    in_flight = row.effect_in_flight
    if in_flight is None or in_flight.correlation_id != message.correlation_id:
        return None
    intent = in_flight.intent
    head = intent.head_sha or (row.landing.head_sha if row.landing else None)
    if (
        message.repository != row.repository
        or message.pr_number != row.pr_number
        or message.operation is not _OPERATION_BY_KIND.get(intent.kind)
        or message.head_sha != head
    ):
        return None
    # A command must be the one this dispatch bound, or unbound like it. A
    # reply carries no binding and is never asked for one (OMN-28612).
    if (
        isinstance(message, ModelPrLandingGithubRequest)
        and message.goal_binding != in_flight.goal_binding
    ):
        return None
    if (
        not isinstance(message, ModelPrLandingGithubRequest)
        and message.pr_state is not None
        and message.pr_state.pr_number != row.pr_number
    ):
        return None
    return in_flight


class HandlerPrLandingGoalBinding:
    """Asks the settings store at each dispatch, so switching off stops new bindings."""

    def __init__(
        self,
        *,
        store: ProtocolOverlayStore | None = None,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._store = store
        self._environ = environ

    def writes_goal_binding(self) -> bool:
        try:
            setting = load_store_setting(
                GOAL_BINDING_OVERLAY_ID,
                ModelPrLandingGoalBindingOverlay,
                self._environ,
                store=self._store,
            )
        except NodeOverlayError as exc:
            _log.info("pr-landing goal binding not written: %s", exc)
            return False
        return setting.write_goal_binding

    def handle(
        self, request: ModelPrLandingGoalBindingRequest
    ) -> ModelPrLandingGoalBindingResult:
        """The binding of this dispatch: only an arm or enqueue the goal admitted."""
        judged, intent = request.judged, request.intent
        if (
            request.goal_fact_max_age is None
            or intent.kind not in _LANDING_WRITE_KINDS
            or intent.target_pr is not None
            or judged is None
            or judged.head_sha != intent.head_sha
            or not self.writes_goal_binding()
        ):
            return ModelPrLandingGoalBindingResult()
        return ModelPrLandingGoalBindingResult(
            binding=ModelPrLandingGoalBinding(
                generation=request.generation,
                judgment_id=judgment_identity(judged),
                repository=judged.repository,
                pr_number=judged.pr_number,
                head_sha=judged.head_sha,
            )
        )


__all__: list[str] = [
    "GOAL_BINDING_OVERLAY_ID",
    "HandlerPrLandingGoalBinding",
    "judgment_identity",
    "match_in_flight",
]
