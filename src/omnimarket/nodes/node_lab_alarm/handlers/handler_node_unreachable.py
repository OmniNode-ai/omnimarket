# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The node-unreachable condition: a Ready node whose kubelet the API server cannot reach (OMN-27589).

A lab worker lost its agent tunnel on 2026-12-24. The node kept reading Ready for hours, so the scheduler kept placing
jobs there, while every exec and log read into its pods answered 502. Each Ready node of the live node list has its
kubelet health path read through the API server's node proxy. An answer from the API server saying it could not reach
the node (502, or a dial error) alarms, one subject per node; a later successful read of that node ends its episode.
A read that was not made (no permission, API server down, a command that hung) is INDETERMINATE, never OK.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from importlib import resources
from importlib.resources.abc import Traversable

import yaml

from omnimarket.models.lab_alarm_delivery import (
    EnumDeliveryCondition,
    EnumDeliveryOutcome,
    ModelLabAlarm,
    ModelLabAlarmDeliveryRequest,
)
from omnimarket.nodes.node_lab_alarm.models.model_lab_alarm_node_unreachable import (
    EnumNodeUnreachableOutcome,
    ModelKubeletRead,
    ModelNodeUnreachableCommand,
    ModelNodeUnreachableResult,
)
from omnimarket.nodes.node_lab_alarm.overlay import ModelNodeUnreachableSettings
from omnimarket.nodes.node_lab_alarm.protocols import (
    NodeKubeletUnreadableError,
    ProtocolAlarmDelivery,
    ProtocolNodeKubeletReader,
)

CONTRACT = resources.files("omnimarket.nodes.node_lab_alarm") / "contract.yaml"

CONDITION = "node_unreachable"

_DETAIL_LIMIT: int = yaml.safe_load(CONTRACT.read_text(encoding="utf-8"))[
    "node_unreachable_bounds"
]["detail_limit"]
#: kubectl prefixes an answer of the API server with this; a client that never reached the server does not.
_SERVER_ANSWER = "Error from server"
_UNREACHED = re.compile(
    r"error trying to reach service|\bcode 502\b|502 Bad Gateway|\(BadGateway\)|\bdial (?:tcp|udp|backend)\b"
)


def load_topics(path: Traversable = CONTRACT) -> dict[str, str]:
    """Topics by role from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return dict(contract["topics"])


def _ready_nodes(document: str) -> list[str]:
    """The names of the nodes whose Ready condition is True, or raise NodeKubeletUnreadableError."""
    try:
        items = json.loads(document)["items"]
        return sorted(
            str(item["metadata"]["name"])
            for item in items
            if any(
                c.get("type") == "Ready" and c.get("status") == "True"
                for c in item["status"]["conditions"]
            )
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        raise NodeKubeletUnreadableError("the answer is not a node list") from None


def _unreached(read: ModelKubeletRead) -> bool:
    return (
        read.returncode != 0
        and _SERVER_ANSWER in read.stderr
        and _UNREACHED.search(read.stderr) is not None
    )


class HandlerNodeUnreachable:
    """Read every Ready node's kubelet through the API server; each one it cannot reach alarms."""

    def __init__(
        self,
        *,
        settings: ModelNodeUnreachableSettings,
        reader: ProtocolNodeKubeletReader,
        delivery: ProtocolAlarmDelivery | None,
    ) -> None:
        self._settings = settings
        self._reader = reader
        self._delivery = delivery

    def handle(
        self, request: ModelNodeUnreachableCommand
    ) -> ModelNodeUnreachableResult:
        timeout = self._settings.timeout_seconds
        kubectl = self._settings.kubectl_command
        breaches: dict[str, str] = {}
        unmeasured: dict[str, str] = {}
        reachable: list[str] = []
        nodes: list[str] = []
        try:
            nodes = _ready_nodes(self._reader.read_nodes(kubectl, timeout))
            if not nodes:
                unmeasured["node-list"] = "no Ready node in the list"
        except NodeKubeletUnreadableError as exc:
            unmeasured["node-list"] = str(exc)
        for node in nodes:
            try:
                read = self._reader.read_kubelet_health(kubectl, node, timeout)
            except NodeKubeletUnreadableError as exc:
                unmeasured[node] = str(exc)
                continue
            if _unreached(read):
                breaches[node] = read.stderr.strip()[:_DETAIL_LIMIT]
            elif read.returncode == 0 and read.stdout.strip():
                reachable.append(node)
            else:
                unmeasured[node] = (
                    f"kubectl exited {read.returncode}: "
                    f"{read.stderr.strip()[:_DETAIL_LIMIT]}"
                )
        evidence = f"{len(reachable)} of {len(nodes)} Ready node kubelets answered"
        if breaches:
            evidence += "; UNREACHABLE: " + ", ".join(breaches)
        if unmeasured:
            evidence += "; not measured: " + "; ".join(
                f"{name} ({why})" for name, why in unmeasured.items()
            )
        if breaches:
            outcome = EnumNodeUnreachableOutcome.ALARM
            reasons = tuple(breaches)
            failure = f"alarm:{CONDITION}" + "".join(f";{r}" for r in reasons)
        elif unmeasured:
            outcome = EnumNodeUnreachableOutcome.INDETERMINATE
            reasons = tuple(f"unmeasured:{name}" for name in unmeasured)
            failure = "indeterminate:" + ";".join(reasons)
        else:
            outcome = EnumNodeUnreachableOutcome.OK
            reasons = ()
            failure = ""
        result = ModelNodeUnreachableResult(
            correlation_id=request.correlation_id,
            outcome=outcome,
            alarms=tuple(f"{node}: {detail}" for node, detail in breaches.items()),
            reasons=reasons,
            evidence=evidence,
            reachable=tuple(reachable),
            failure=failure,
        )
        return self._deliver(request, result)

    def _deliver(
        self,
        request: ModelNodeUnreachableCommand,
        result: ModelNodeUnreachableResult,
    ) -> ModelNodeUnreachableResult:
        """Hand the verdict to the alarm delivery; a probe never delivers. A read that succeeds ends an episode."""
        if self._delivery is None or not request.write:
            return result
        try:
            typed = []
            for line in result.alarms:
                subject, _, detail = line.partition(": ")
                typed.append(
                    ModelLabAlarm(condition=CONDITION, subject=subject, detail=detail)
                )
            reply = self._delivery.handle(
                ModelLabAlarmDeliveryRequest(
                    correlation_id=request.correlation_id,
                    condition=CONDITION,
                    outcome=EnumDeliveryCondition(result.outcome.value),
                    alarms=tuple(typed),
                    evidence=result.evidence,
                    cleared_subjects=result.reachable,
                )
            )
        except (ValueError, OSError) as exc:
            return self._with_delivery_failure(
                result, (), f"delivery-unavailable:{type(exc).__name__}"
            )
        entries = tuple(
            f"{d.key} channel={d.channel.value} ledger={d.ledger.value}"
            for d in reply.deliveries
        )
        if reply.outcome is EnumDeliveryOutcome.FAILED:
            return self._with_delivery_failure(
                result, entries, f"delivery-failed:{reply.failure}"
            )
        return result.model_copy(update={"delivery": entries})

    @staticmethod
    def _with_delivery_failure(
        result: ModelNodeUnreachableResult, entries: tuple[str, ...], failure: str
    ) -> ModelNodeUnreachableResult:
        return result.model_copy(
            update={
                "delivery": entries,
                "failure": f"{result.failure}; {failure}"
                if result.failure
                else failure,
            }
        )


def events_for(
    result: ModelNodeUnreachableResult, topics: Mapping[str, str]
) -> list[tuple[str, dict[str, object]]]:
    """The chain of one run: started, then the completed or the failed terminal."""
    cid = result.correlation_id
    final = topics[
        "node_unreachable_run_completed"
        if result.outcome is EnumNodeUnreachableOutcome.OK
        else "node_unreachable_run_failed"
    ]
    return [
        (topics["node_unreachable_run_started"], {"correlation_id": cid}),
        (
            final,
            {
                "correlation_id": cid,
                "outcome": result.outcome.value,
                "reasons": list(result.reasons),
                "failure": result.failure,
            },
        ),
    ]


__all__ = [
    "CONDITION",
    "HandlerNodeUnreachable",
    "events_for",
    "load_topics",
]
