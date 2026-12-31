# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the alerting rules of a Prometheus and their firing series (OMN-23934), read only."""

from __future__ import annotations

import http.client
import json
import urllib.request
from typing import Any

from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_firing_alerts import (
    ModelAlertRuleRead,
    ModelAlertRulesReading,
    ModelAlertRulesRequest,
    ModelFiringAlertInstance,
)
from omnimarket.nodes.node_lab_alarm.protocols import AlertRulesUnreadableError


class HandlerFiringAlertRules:
    """``GET <url>/api/v1/rules?type=alert``."""

    def handle(self, request: ModelAlertRulesRequest) -> ModelAlertRulesReading:
        """Every alerting rule with its firing series, or raise AlertRulesUnreadableError."""
        try:
            with (
                urllib.request.urlopen(  # no-contract-check: adapter boundary; the Prometheus url is injected by the overlay
                    request.url.rstrip("/") + "/api/v1/rules?type=alert",
                    timeout=request.timeout_seconds,
                ) as response
            ):
                body = response.read()
        except (OSError, ValueError, http.client.HTTPException) as exc:
            # The url is not carried: it names the host.
            raise AlertRulesUnreadableError(
                f"the rules could not be read ({type(exc).__name__})"
            ) from None
        try:
            return ModelAlertRulesReading(rules=self._rules(json.loads(body)))
        except (ValueError, KeyError, TypeError, AttributeError):
            raise AlertRulesUnreadableError("the answer is not a rule list") from None

    @staticmethod
    def _rules(document: Any) -> tuple[ModelAlertRuleRead, ...]:
        """Every rule of a rules answer with its firing series; a wrong shape raises."""
        if document["status"] != "success":
            raise ValueError("the answer does not report success")
        return tuple(
            ModelAlertRuleRead(
                name=rule["name"],
                health=rule["health"],
                firing=tuple(
                    ModelFiringAlertInstance(
                        labels={
                            key: value
                            for key, value in series["labels"].items()
                            if key != "alertname"
                        },
                        summary=(series.get("annotations") or {}).get("summary", ""),
                        active_since=series.get("activeAt") or "",
                    )
                    for series in rule["alerts"]
                    if series["state"] == "firing"
                ),
            )
            for group in document["data"]["groups"]
            for rule in group["rules"]
        )


__all__ = ["HandlerFiringAlertRules"]
