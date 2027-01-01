# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one-pass serve tick of the nightly collector, run by a systemd timer on the host the overlay names.

    python -m omnimarket.nodes.node_test_selector_miss_collect_effect.runtime_collect_serve

The nightly sender publishes ``collect_nightly`` and then ``publish_attribution_record`` in event envelopes on the
contract's command topics and waits for the terminal event that names each. The node subscribes to nothing (its handlers
take ports as constructor parameters the runtime cannot build), so this process is the consumer: it wires the handlers
to real ports and hands one pass to ``HandlerServeCommands``. ``check_slot_result`` is not served here.

Exit codes: 0 a pass answered nothing or answered every record; 1 a record's handler failed; 3 the overlay is missing or
declares no serve block, or the bus cannot be read. ``--probe`` exits 0 before any overlay or bus read and writes nothing.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from functools import partial
from pathlib import Path
from typing import cast

import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer
from omnibase_core.utils.util_run_coro_sync import run_coro_sync

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus
from omnimarket.handlers.scm.handler_gateway_read_client import (
    HandlerGatewayReadClient,
)
from omnimarket.handlers.scm.handler_scm_dispatch import ScmBusCaller
from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.handlers.handler_collect_nightly import (
    HandlerCollectNightly,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.handlers.handler_publish_attribution_record import (
    HandlerPublishAttributionRecord,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.handlers.handler_record_check_run import (
    HandlerRecordCheckRun,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.handlers.handler_record_store import (
    HandlerFileRecordStore,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.handlers.handler_serve_commands import (
    EXIT_OK,
    HandlerServeCommands,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_collect_serve import (
    ModelCollectServeEvidence,
    ModelRecordWriteRoute,
    ModelServePassRequest,
    ModelServeRoute,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.models.model_miss_collect import (
    ModelCollectServeOverlay,
    ModelMissCollectSettings,
    load_policy,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.ports import (
    ProtocolGatewayRead,
)
from omnimarket.nodes.node_test_selector_miss_collect_effect.record_ports import (
    ProtocolAnswerPublisher,
    ProtocolCommandReader,
)

NODE_NAME = "node_test_selector_miss_collect_effect"
OVERLAY_ENV = "ONEX_TEST_SELECTOR_MISS_COLLECT_OVERLAY"
CONTRACT_PATH = Path(__file__).resolve().parent / "contract.yaml"
PROBE_FLAG = "--probe"
PROBE_STATUS = "probe_ok"
EXIT_UNREAD = 3


def load_routes(path: Path = CONTRACT_PATH) -> tuple[ModelServeRoute, ...]:
    """The collect route and the record publication route, from the node's contract."""
    contract = yaml.safe_load(path.read_text(encoding="utf-8"))
    return tuple(
        ModelServeRoute.model_validate(route) for route in contract["serve_routes"]
    )


def run_once(
    handler: HandlerCollectNightly,
    reader: ProtocolCommandReader,
    publisher: ProtocolAnswerPublisher,
    record_handler: HandlerPublishAttributionRecord | None = None,
) -> ModelCollectServeEvidence:
    """One pass: the collect commands, then the record publications when their handler is given."""
    server = HandlerServeCommands()
    return server.handle(
        ModelServePassRequest(
            routes=load_routes(),
            read=reader.read,
            publish=publisher.publish,
            collect=handler.handle,
            record=record_handler and record_handler.handle,
        )
    )


def _expand(value: str) -> Path:
    return Path(os.path.expanduser(os.path.expandvars(value)))


def build_handler(settings: ModelMissCollectSettings) -> HandlerCollectNightly:
    """The collect handler with real ports; the serve block is required."""
    if settings.serve is None:
        raise ValueError("the overlay declares no serve block")
    from omnimarket.nodes.node_lab_alarm_deliver_effect.handlers.handler_lab_alarm_deliver_route import (
        HandlerLabAlarmDeliverRoute,
    )
    from omnimarket.nodes.node_test_selector_miss_collect_effect.adapters.file_alarm_store import (
        FileAlarmStore,
    )
    from omnimarket.nodes.node_test_selector_miss_collect_effect.adapters.gateway_adapter import (
        GatewayNightlyGateway,
    )
    from omnimarket.nodes.node_test_selector_miss_collect_effect.adapters.git_commit_range import (
        GitCommitRange,
    )
    from omnimarket.nodes.node_test_selector_miss_collect_effect.adapters.routed_receiver import (
        RoutedAlarmReceiver,
    )

    policy = load_policy()
    return HandlerCollectNightly(
        settings=settings,
        policy=policy,
        gateway=GatewayNightlyGateway(
            reader=HandlerGatewayReadClient(),
            commits=GitCommitRange(_expand(settings.serve.commit_clone)),
            settings=settings,
            policy=policy,
        ),
        store=FileAlarmStore(_expand(settings.serve.state_dir)),
        receiver=RoutedAlarmReceiver(HandlerLabAlarmDeliverRoute()),
    )


def record_container(serve: ModelCollectServeOverlay) -> ModelONEXContainer:
    """The container the record store and check-run handlers resolve from."""
    container = ModelONEXContainer()
    route = ModelRecordWriteRoute(
        open_bus=partial(
            open_lane_bus,
            bus="kafka",
            lane=serve.bus_lane,
            kafka_bootstrap=None,
            root=_expand(serve.workspace_root),
        ),
        caller=ScmBusCaller,
        timeout_s=serve.read_timeout_s,
    )
    paths = serve.model_copy(update={"state_dir": str(_expand(serve.state_dir))})
    for interface, instance in (
        (ModelCollectServeOverlay, paths),
        (cast("type", ProtocolGatewayRead), HandlerGatewayReadClient()),
        (ModelRecordWriteRoute, route),
    ):
        run_coro_sync(container.service_registry.register_instance(interface, instance))
    return container


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"omnimarket.nodes.{NODE_NAME}.runtime_collect_serve",
        description="One pass of the nightly collector's serve tick: answer the collect_nightly commands on the bus",
    )
    parser.add_argument(
        PROBE_FLAG,
        action="store_true",
        help="Start check: exit 0 and print one status line without loading an overlay, reading the bus or writing a file",
    )
    add_tick_arguments(parser)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """One pass, or the probe: print one JSON line and write the unit heartbeat with the state dir."""
    arguments = _parser().parse_args(argv)
    if arguments.probe:
        sys.stdout.write(json.dumps({"status": PROBE_STATUS}, sort_keys=True) + "\n")
        return EXIT_OK
    line: dict[str, object]
    try:
        settings = load_structured_overlay(
            NODE_NAME, ModelMissCollectSettings, file_env=OVERLAY_ENV
        )
    except NodeOverlayError as error:
        code, line = EXIT_UNREAD, {"status": "overlay_refused", "detail": str(error)}
    else:
        if settings.serve is None:
            code, line = EXIT_UNREAD, {"status": "serve_not_declared"}
        else:
            from omnimarket.nodes.node_test_selector_miss_collect_effect.adapters.adapter_bus_serve import (
                BusAnswerPublisher,
                BusCommandReader,
            )

            try:
                from omnimarket.nodes.node_test_selector_miss_collect_effect.adapters.file_alarm_store import (
                    FileAlarmStore,
                )
                from omnimarket.nodes.node_test_selector_miss_collect_effect.adapters.gateway_adapter import (
                    GatewayNightlyGateway,
                )
                from omnimarket.nodes.node_test_selector_miss_collect_effect.adapters.git_commit_range import (
                    GitCommitRange,
                )

                serve, policy = settings.serve, load_policy()
                container = record_container(serve)
                night = GatewayNightlyGateway(
                    reader=HandlerGatewayReadClient(),
                    commits=GitCommitRange(_expand(serve.commit_clone)),
                    settings=settings,
                    policy=policy,
                )
                record = HandlerPublishAttributionRecord(
                    settings=settings,
                    policy=policy,
                    night=night,
                    alarms=FileAlarmStore(_expand(serve.state_dir)),
                    records=HandlerFileRecordStore(container),
                    gateway=HandlerRecordCheckRun(container),
                )
                evidence = run_once(
                    build_handler(settings),
                    BusCommandReader(settings.serve),
                    BusAnswerPublisher(settings.serve),
                    record,
                )
            except Exception as error:  # a bus that cannot be read
                code, line = (
                    EXIT_UNREAD,
                    {
                        "status": "source_unread",
                        "detail": f"{type(error).__name__}: {error}",
                    },
                )
            else:
                code = evidence.exit_code
                line = {
                    "status": "no_records" if evidence.records == 0 else "served",
                    **evidence.model_dump(),
                }
    write_tick_heartbeat(arguments.state_dir, code=code, line=line)
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    return code


__all__: list[str] = ["build_handler", "main", "record_container", "run_once"]

if __name__ == "__main__":
    raise SystemExit(main())
