# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host installer's scheduled CI job record collection tick."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.models.lab_alarm_delivery import (
    ModelLabAlarmDeliveryRequest,
    ModelLabAlarmDeliveryResult,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.adapters.declared_limit_clone import (
    CloneDeclaredLimits,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.adapters.worker_log_docker import (
    DockerWorkerLogs,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.handlers.handler_ci_job_record_collect import (
    HandlerCiJobRecordCollect,
)
from omnimarket.nodes.node_ci_job_record_collect_effect.models import (
    ModelCiJobCollectRequest,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver_route import (
    HandlerLabAlarmDeliverRoute,
)

_NODE = "node_ci_job_record_collect_effect"


def build_deliver() -> Callable[
    [ModelLabAlarmDeliveryRequest], ModelLabAlarmDeliveryResult
]:
    """The alarm delivery node's handler: it holds the channel's credentials, never this node."""
    return HandlerLabAlarmDeliverRoute().handle


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=_NODE, description=__doc__)
    parser.add_argument("--omni-home", dest="registry_root", required=True, type=Path)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--container-filter", default="ci-runner")
    parser.add_argument(
        "--probe", action="store_true", help="Read without writing or sending"
    )
    args = parser.parse_args(argv)

    handler = HandlerCiJobRecordCollect(
        logs=DockerWorkerLogs(args.container_filter),
        limits=CloneDeclaredLimits(args.registry_root),
        state_dir=args.state_dir,
        deliver=build_deliver(),
    )
    try:
        result = handler.handle(
            ModelCiJobCollectRequest(now=datetime.now(UTC), probe=args.probe)
        )
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"{_NODE}: {type(exc).__name__}: {exc}\n")
        return 3

    sys.stdout.write(result.model_dump_json() + "\n")
    if result.alarms_failed:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
