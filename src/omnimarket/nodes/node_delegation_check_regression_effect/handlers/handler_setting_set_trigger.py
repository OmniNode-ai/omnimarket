# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings-change trigger of the delegation check regression run.

One settings audit row (who set which setting of which overlay, the value before and after) is one settings-store change.
The row's setting path is slash-joined, the form the key-to-check rules match, so the row becomes one request of change
kind settings_store and runs through HandlerCheckRegression. The lane the checks run against is the settings'
``trigger_target``, never a constant here.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from omnimarket.models.overlay_store.model_overlay_setting_audit import (
    ModelOverlaySettingAudit,
)
from omnimarket.nodes.node_delegation_check_regression_effect.adapters.unread_source import (
    UnreadCheckSource,
)
from omnimarket.nodes.node_delegation_check_regression_effect.handlers.handler_check_regression import (
    HandlerCheckRegression,
)
from omnimarket.nodes.node_delegation_check_regression_effect.models.model_check_regression import (
    EnumChangeKind,
    ModelCheckRegressionRequest,
    ModelCheckRegressionResult,
)
from omnimarket.nodes.node_delegation_check_regression_effect.overlay import (
    ModelCheckRegressionSettings,
    load_settings,
)
from omnimarket.nodes.node_delegation_check_regression_effect.protocols import (
    ProtocolAlarmDelivery,
    ProtocolCheckHistory,
    ProtocolCheckRunner,
)

#: The node's declared default settings, loaded as the replay command loads them.
_DECLARED_SETTINGS = load_settings()
#: The check source of a process with no live one.
_UNREAD = UnreadCheckSource()


class HandlerCheckRegressionOnSettingSet:
    """Auto-wiring builds this with no arguments, so each dependency it does not pass is the declared default.

    The settings are the node's declared defaults. There is no live check source yet, so a runner or history not passed
    reads every check as unread, and a result that selected checks says so in ``failure``: an audit row is handled, and
    it is never reported as a set of checks that read green.
    """

    def __init__(
        self,
        *,
        settings: ModelCheckRegressionSettings = _DECLARED_SETTINGS,
        runner: ProtocolCheckRunner = _UNREAD,
        history: ProtocolCheckHistory = _UNREAD,
        delivery: ProtocolAlarmDelivery | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._runner = runner
        self._history = history
        self._delivery = delivery
        self._clock = clock

    def handle(self, request: ModelOverlaySettingAudit) -> ModelCheckRegressionResult:
        settings = self._settings
        result = HandlerCheckRegression(
            settings=settings,
            runner=self._runner,
            history=self._history,
            delivery=self._delivery,
            clock=self._clock,
        ).handle(
            ModelCheckRegressionRequest(
                correlation_id=f"check-regression:{request.overlay_id}:{request.document_digest}",
                change_kind=EnumChangeKind.SETTINGS_STORE,
                subject=request.overlay_id,
                changed_keys=(request.setting_path,),
                applied_at=request.set_at,
                actor=request.actor,
                target=settings.trigger_target,
            )
        )
        unread = [
            name
            for name, source in (("runner", self._runner), ("history", self._history))
            if source is _UNREAD
        ]
        if not unread or not result.selected_checks:
            return result
        return result.model_copy(
            update={
                "failure": f"no-live-check-source: {', '.join(unread)} not supplied, "
                f"so {len(result.selected_checks)} selected checks were not read and no alarm can be raised"
            }
        )


__all__ = ["HandlerCheckRegressionOnSettingSet"]
