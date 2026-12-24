# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The delivery probe's entry point, what a lab roll step runs after a roll (OMN-26619).

``python -m omnimarket.nodes.node_lab_alarm_deliver_effect --image-tag <tag>`` sends one test alarm through the
running delivery member and prints the typed result. Exit 0 when it arrived, 1 when the probe is refused.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections.abc import Sequence
from uuid import uuid4

from omnimarket.models.lab_alarm_delivery_probe import (
    EnumDeliveryProbeVerdict,
    ModelDeliveryProbeRequest,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.probe_adapters import (
    BusProbeSender,
    load_probe_settings,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.adapters.runtime_adapters import (
    ChannelFromSlackApi,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_delivery_probe import (
    HandlerDeliveryProbe,
)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="node_lab_alarm_deliver_effect")
    parser.add_argument("--image-tag", required=True, help="the rolled image tag")
    args = parser.parse_args(argv)
    settings = load_probe_settings()
    probe = HandlerDeliveryProbe(
        settings=settings,
        sender=BusProbeSender(settings.bus_lane),
        channel=ChannelFromSlackApi(settings.channel_timeout_seconds),
    )
    request = ModelDeliveryProbeRequest(
        correlation_id=uuid4(), image_tag=args.image_tag
    )
    result = asyncio.run(probe.handle(request))
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0 if result.verdict is EnumDeliveryProbeVerdict.PASSED else 1


if __name__ == "__main__":
    sys.exit(main())
