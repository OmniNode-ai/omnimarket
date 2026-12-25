# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The producer of the stability lane refresh request: publish one dry request and print the typed answer.

    python -m omnimarket.nodes.node_stability_lane_refresh_effect.runtime_stability_refresh_request

Publishes one ``ModelStabilityRefreshCommand`` (``execute`` false, so the request cannot restart the lane,
and a fresh correlation id) on the command topic the contract names, through the bus publisher the serve
tick uses, then waits a bounded time for the typed answer carrying that correlation id on the four answer
topics and prints it as one JSON line. Exit codes: 0 the answer ended on completed or refused, or only the
pin-accepted event arrived; 1 the answer ended on failed; 2 no answer within the wait; 3 the overlay is
missing or declares no serve block, or the bus cannot be used. The publisher and the waiter are injectable
parameters of ``run_request`` so tests need no broker.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections.abc import Sequence
from typing import Protocol

from omnimarket.nodes.node_stability_lane_refresh_effect.adapters import (
    BusAnswerWaiter,
    BusEventPublisher,
)
from omnimarket.nodes.node_stability_lane_refresh_effect.handlers.handler_stability_lane_refresh import (
    load_topics,
)
from omnimarket.nodes.node_stability_lane_refresh_effect.models import (
    ModelStabilityRefreshCommand,
)
from omnimarket.nodes.node_stability_lane_refresh_effect.overlay import (
    ModelStabilityHostOverlay,
    load_declared_overlay,
)
from omnimarket.nodes.node_stability_lane_refresh_effect.protocols import (
    ProtocolBusEventPublisher,
)

DEFAULT_WAIT_SECONDS = 90.0
EXIT_OK = 0
EXIT_FAILED = 1
EXIT_NO_ANSWER = 2
EXIT_UNREAD = 3


class ProtocolBusAnswerWaiter(Protocol):
    """Waits for the answers carrying one correlation id: (topic, body) pairs, ending on a terminal topic."""

    def wait(
        self, topics: Sequence[str], correlation_id: str, timeout_seconds: float
    ) -> list[tuple[str, dict[str, object]]]: ...


def run_request(
    host: ModelStabilityHostOverlay,
    publisher: ProtocolBusEventPublisher,
    waiter: ProtocolBusAnswerWaiter,
    *,
    wait_seconds: float,
    correlation_id: str,
) -> tuple[int, dict[str, object]]:
    """Publish one dry request, wait for its answer, and return the exit code and the line to print."""
    del host  # the serve block reaches the adapters at construction; kept for the injectable shape
    topics = load_topics()
    command = ModelStabilityRefreshCommand(correlation_id=correlation_id, execute=False)
    publisher.publish(
        topics["stability_refresh_requested"],
        command.model_dump_json().encode(),
        correlation_id,
    )
    answer_topics = [
        topics["stability_refresh_pin_accepted"],
        topics["stability_refresh_refused"],
        topics["stability_refresh_completed"],
        topics["stability_refresh_failed"],
    ]
    answers = waiter.wait(answer_topics, correlation_id, wait_seconds)
    seen = {topic for topic, _ in answers}
    if topics["stability_refresh_failed"] in seen:
        status, code = "failed", EXIT_FAILED
    elif topics["stability_refresh_refused"] in seen:
        status, code = "refused", EXIT_OK
    elif topics["stability_refresh_completed"] in seen:
        status, code = "completed", EXIT_OK
    elif topics["stability_refresh_pin_accepted"] in seen:
        status, code = "pin_accepted", EXIT_OK
    else:
        status, code = "no_answer", EXIT_NO_ANSWER
    line: dict[str, object] = {
        "status": status,
        "correlation_id": correlation_id,
        "answers": [{"topic": topic, "body": body} for topic, body in answers],
    }
    return code, line


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_stability_lane_refresh_effect.runtime_stability_refresh_request",
        description="Publish one dry stability lane refresh request and print the typed answer",
    )
    parser.add_argument(
        "--wait-seconds",
        type=float,
        default=DEFAULT_WAIT_SECONDS,
        help="How long to wait for the typed answer before exiting non-zero",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Publish one request, print one JSON line, exit by the answer."""
    arguments = _parser().parse_args(argv)
    line: dict[str, object]
    try:
        host = load_declared_overlay()
    except Exception as error:  # an overlay that is missing or refused
        code, line = EXIT_UNREAD, {"status": "overlay_refused", "detail": str(error)}
    else:
        if host.serve is None:
            code, line = EXIT_UNREAD, {"status": "serve_not_declared"}
        else:
            try:
                code, line = run_request(
                    host,
                    BusEventPublisher(host.serve),
                    BusAnswerWaiter(host.serve),
                    wait_seconds=arguments.wait_seconds,
                    correlation_id=str(uuid.uuid4()),
                )
            except Exception as error:  # a bus that cannot be used
                code, line = (
                    EXIT_UNREAD,
                    {
                        "status": "bus_unavailable",
                        "detail": f"{type(error).__name__}: {error}",
                    },
                )
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    return code


__all__ = ["main", "run_request"]

if __name__ == "__main__":
    raise SystemExit(main())
