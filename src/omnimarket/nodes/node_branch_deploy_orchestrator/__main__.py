# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deploy one open pull request head to the dev runtime through the branch deploy path, from a lane (OMN-24027).

Takes ``--repo``, ``--pr`` and ``--head-sha``. Reads the dev runtime row and its served build record from the route the
entry's settings record names (host, unit, runtime lane, rollback head and rollback image are never typed), publishes the
``ModelBranchDeployRequest`` on the topic the contract declares, waits on the terminal event of the same correlation id,
and prints the terminal state, the digests and the probe verdict as one JSON line. The actor is the lane principal named
by the variable the overlay's ``actor_env`` gives. The broker is never taken from an environment variable or a flag.

Exit 0 only when the deploy ended verified (outcome deployed and the served build names the head); 1 when it ended in
any other state or no terminal event came; 3 INDETERMINATE on stderr for a bad input, a runtime row that cannot be
read, a broker the overlay does not name, or an OSError.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Final, Never
from uuid import UUID

import yaml

if TYPE_CHECKING:
    from aiokafka import AIOKafkaConsumer

from omnimarket.handlers.bus_binding.node_broker import (
    NodeBrokerResolutionError,
    resolve_dialable_broker,
)
from omnimarket.models.bus_binding.model_node_broker import ModelNodeBroker
from omnimarket.nodes.node_branch_deploy_orchestrator.entry_overlay import (
    ModelDevRuntimeRowSettings,
    load_entry_overlay,
)
from omnimarket.nodes.node_branch_deploy_orchestrator.handlers.handler_branch_deploy_request_entry import (
    HandlerBranchDeployRequestEntry,
    ModelDevRuntimeRow,
    RuntimeRowUnreadableError,
    parse_runtime_row,
)
from omnimarket.nodes.node_branch_deploy_orchestrator.models import (
    ModelBranchDeployCompleted,
    ModelBranchDeployRequest,
)
from omnimarket.topic_namespace import apply_topic_namespace

NODE_DIR: Final[Path] = Path(__file__).parent
#: The node whose declared ``event_bus`` names the lane this entry dials: the command effect's own entry sends from outside
#: the lane's runtime to the same bus.
BROKER_NODE: Final[str] = "node_branch_deploy_command_effect"


def _topics() -> tuple[str, str]:
    """The request topic and the terminal topic, read from the contract."""
    contract = yaml.safe_load((NODE_DIR / "contract.yaml").read_text())
    return (
        contract["runtime_dispatch"]["command_topic"],
        contract["terminal_event"],
    )


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise ValueError(f"unknown argument: {message}")


def _client_kwargs(broker: ModelNodeBroker) -> dict[str, str]:
    kwargs: dict[str, str] = {}
    if broker.sasl_mechanism is not None:
        kwargs["sasl_mechanism"] = broker.sasl_mechanism
    if broker.sasl_username is not None:
        kwargs["sasl_plain_username"] = broker.sasl_username
    if broker.sasl_password is not None:
        kwargs["sasl_plain_password"] = broker.sasl_password.get_secret_value()
    return kwargs


class HttpRuntimeRowReader:
    """Reads the dev runtime row over HTTP, the route the entry overlay names."""

    def __init__(self, settings: ModelDevRuntimeRowSettings) -> None:
        self._settings = settings

    def read(self) -> ModelDevRuntimeRow:
        s = self._settings
        try:
            with (
                urllib.request.urlopen(  # no-contract-check: the entry's one declared network boundary; the dev runtime row read
                    s.url, timeout=s.timeout_seconds
                ) as response
            ):
                body = response.read()
        except OSError as exc:
            raise RuntimeRowUnreadableError(
                f"the runtime row is not reachable: {type(exc).__name__}"
            ) from exc
        return parse_runtime_row(
            body,
            host_path=s.host_path,
            unit_path=s.unit_path,
            runtime_lane_path=s.runtime_lane_path,
            sha_path=s.sha_path,
            image_path=s.image_path,
        )


def _terminal_for(
    raw: bytes, correlation_id: UUID
) -> ModelBranchDeployCompleted | None:
    document = json.loads(raw)
    if isinstance(document, dict) and isinstance(document.get("payload"), dict):
        document = document["payload"]
    done = ModelBranchDeployCompleted.model_validate(document)
    return done if done.correlation_id == correlation_id else None


class KafkaEntryBus:
    """Starts a consumer on the terminal topic, publishes the request, and waits for the event of its correlation id."""

    def __init__(self, broker: ModelNodeBroker) -> None:
        self._broker = broker

    async def publish_and_await(
        self, request: ModelBranchDeployRequest, wait_seconds: int
    ) -> ModelBranchDeployCompleted | None:
        from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

        request_topic, terminal_topic = _topics()
        protocol = self._broker.security_protocol or "PLAINTEXT"
        consumer = AIOKafkaConsumer(
            apply_topic_namespace(terminal_topic),
            bootstrap_servers=self._broker.bootstrap_servers,
            security_protocol=protocol,
            group_id=None,
            auto_offset_reset="latest",
            **_client_kwargs(self._broker),
        )
        await consumer.start()
        try:
            producer = AIOKafkaProducer(
                bootstrap_servers=self._broker.bootstrap_servers,
                security_protocol=protocol,
                **_client_kwargs(self._broker),
            )
            await producer.start()
            try:
                await producer.send_and_wait(
                    apply_topic_namespace(request_topic),
                    request.model_dump_json().encode(),
                    key=str(request.correlation_id).encode(),
                )
            finally:
                await producer.stop()
            return await asyncio.wait_for(
                self._next(consumer, request.correlation_id), timeout=wait_seconds
            )
        except TimeoutError:
            return None
        finally:
            await consumer.stop()

    @staticmethod
    async def _next(
        consumer: AIOKafkaConsumer, correlation_id: UUID
    ) -> ModelBranchDeployCompleted:
        async for message in consumer:
            try:
                done = _terminal_for(message.value, correlation_id)
            except ValueError:
                continue
            if done is not None:
                return done
        raise TimeoutError


def build_handler(
    *, environ: Mapping[str, str]
) -> tuple[HandlerBranchDeployRequestEntry, str]:
    """Keep the bus dial and the assembly overridable by hermetic callers; returns the handler and the actor."""
    overlay = load_entry_overlay()
    actor = environ.get(overlay.actor_env, "").strip()
    if not actor:
        raise ValueError(f"the variable {overlay.actor_env} names no lane principal")
    broker = resolve_dialable_broker(BROKER_NODE, environ=environ)
    handler = HandlerBranchDeployRequestEntry(
        reader=HttpRuntimeRowReader(overlay.runtime_row),
        bus=KafkaEntryBus(broker),
        wait_seconds=overlay.wait_seconds,
    )
    return handler, actor


def main(argv: list[str] | None = None) -> int:
    parser = _Parser(description=__doc__)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--pr", required=True, type=int)
    parser.add_argument("--head-sha", required=True)
    try:
        args = parser.parse_args(argv)
        handler, actor = build_handler(environ=os.environ)
        verdict = asyncio.run(
            handler.handle(
                actor=actor, repo=args.repo, pr_number=args.pr, head_sha=args.head_sha
            )
        )
    except (ValueError, NodeBrokerResolutionError, OSError) as exc:
        sys.stderr.write(f"INDETERMINATE: {exc}\n")
        return 3
    sys.stdout.write(verdict.model_dump_json() + "\n")
    if verdict.status == "refused":
        sys.stderr.write(f"INDETERMINATE: {verdict.detail}\n")
        return 3
    return 0 if verdict.verified else 1


if __name__ == "__main__":
    raise SystemExit(main())
