# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host's consumer of the evict command: each command is carried out and answered completed or failed (OMN-28939).

``handle`` carries out one command with the evict handler, this host's roots and job reading from the overlay, and
answers it; a crash is answered too. ``serve`` reads the command topic in a consumer group of the host's own, so every
host sees every command, and answers only those addressed to it. Commands are carried out one at a time, off the
consume callback, because a folder check can take minutes. Topics come from the node's ``contract.yaml``.

A host removes only when its overlay row has an ``evict`` block that names a records file and turns ``practice`` off;
otherwise nothing is removed whatever a command says. On the host:
``python -m <this node>.runtime_host_disk_evict``, which serves the one row whose name or ``machine_name`` is the
machine's own, or the row ``--host`` names; the bus lane is the one the overlay's reading declares.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import signal
import socket
import sys
import uuid
from collections.abc import Awaitable, Callable, Sequence
from importlib import resources
from pathlib import Path
from typing import Any, Protocol, cast

import yaml
from omnibase_core.event_bus.util_consumer_group import derive_service_group_id
from pydantic import BaseModel, ConfigDict, ValidationError

from omnimarket.delegated_test_loop.lab_run_bus import (
    ProtocolBusMessage,
    ProtocolLabRunBus,
    envelope_bytes_for,
)
from omnimarket.handlers.lab_bus_subscribe import subscribe_with_offset
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus
from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)
from omnimarket.models.model_host_disk_orchestrator import (
    EnumHostDiskFailureReason,
    ModelHostDiskEvictCompleted,
    ModelHostDiskEvictFailed,
    ModelHostDiskEvictRequested,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.models.model_lab_disk_watermark import (
    ModelHostDiskEvictInput,
    ModelLabDiskWatermarkOverlay,
    ModelWatermarkHost,
)
from omnimarket.nodes.node_lab_disk_watermark_effect.protocols.protocol_host_disk_folder_checks import (
    ProtocolHostDiskFolderChecks,
)
from omnimarket.topic_namespace import apply_topic_namespace

logger = logging.getLogger(__name__)

_NODE = "node_lab_disk_watermark_effect"
_PRACTICE_NOTE = "this host is on practice: nothing is removed"


class ProtocolHostDiskEvict(Protocol):
    def handle(
        self, request: ModelHostDiskEvictInput
    ) -> ModelHostDiskEvictCompleted | ModelHostDiskEvictFailed: ...


class HostDiskFolderChecksContainer:
    """The one service the evict handler asks its container for."""

    def __init__(self, checks: ProtocolHostDiskFolderChecks) -> None:
        self._checks = checks

    def get_service(self, protocol: type) -> ProtocolHostDiskFolderChecks | None:
        return self._checks if protocol is ProtocolHostDiskFolderChecks else None


class ModelHostDiskEvictTopics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    command: str
    completed: str
    failed: str


class HandlerHostDiskEvictCommand:
    """Carries out the evict commands of one host."""

    def __init__(
        self,
        *,
        host_name: str,
        evict: ProtocolHostDiskEvict,
        overlay_of: Callable[[str], ModelLabDiskWatermarkOverlay],
        row_of: Callable[[ModelLabDiskWatermarkOverlay, str], ModelWatermarkHost],
        overlay_file: str = "",
    ) -> None:
        self.host_name = host_name
        self._evict = evict
        self._overlay_of = overlay_of
        self._row_of = row_of
        self._overlay_file = overlay_file

    @staticmethod
    def topics() -> ModelHostDiskEvictTopics:
        """The command and its two terminal topics, as the node's contract declares them."""
        text = (
            resources.files(f"omnimarket.nodes.{_NODE}")
            .joinpath("contract.yaml")
            .read_text()
        )
        declared = yaml.safe_load(text)["runtime_dispatch"]
        return ModelHostDiskEvictTopics(
            command=declared["command_topic"],
            completed=declared["terminal_events"]["success"],
            failed=declared["terminal_events"]["failure"],
        )

    def handle(
        self, request: ModelHostDiskEvictRequested
    ) -> ModelHostDiskEvictCompleted | ModelHostDiskEvictFailed:
        try:
            return self._carry_out(request)
        except ValueError as exc:
            # An overlay or host row that cannot be used refuses the command.
            return self._failed(request, EnumHostDiskFailureReason.REFUSED, str(exc))
        except Exception as exc:
            # A crash is answered on the failure terminal, never left unanswered.
            return self._failed(
                request,
                EnumHostDiskFailureReason.EFFECT_ERROR,
                f"{type(exc).__name__}: {exc}",
            )

    def _carry_out(
        self, request: ModelHostDiskEvictRequested
    ) -> ModelHostDiskEvictCompleted | ModelHostDiskEvictFailed:
        overlay = self._overlay_of(self._overlay_file)
        row = self._row_of(overlay, self.host_name)
        job_reading = overlay.reading.job_reading if overlay.reading else None
        if job_reading is None:
            return self._failed(
                request,
                EnumHostDiskFailureReason.REFUSED,
                "no job reading is declared, so no folder can be checked",
            )
        on_practice = row.evict is None or row.evict.practice
        if on_practice:
            request = request.model_copy(update={"practice_mode": True})
        records_file = None
        if row.evict is not None:
            records_file = row.evict.records_file
            if not os.path.isabs(records_file):
                return self._failed(
                    request,
                    EnumHostDiskFailureReason.REFUSED,
                    "the records file is not an absolute path",
                )
        result = self._evict.handle(
            ModelHostDiskEvictInput(
                evict=request,
                host_name=row.name,
                roots={
                    root.name: str(Path(root.path) / (root.entries_subdir or ""))
                    for root in row.class_roots
                },
                job_reading=job_reading,
                records_file=records_file,
                reading_file=row.reading_file,
            )
        )
        if on_practice and isinstance(result, ModelHostDiskEvictCompleted):
            detail = "; ".join(part for part in (_PRACTICE_NOTE, result.detail) if part)
            return result.model_copy(update={"detail": detail[:1500]})
        return result

    @staticmethod
    def _failed(
        request: ModelHostDiskEvictRequested,
        reason: EnumHostDiskFailureReason,
        detail: str,
    ) -> ModelHostDiskEvictFailed:
        return ModelHostDiskEvictFailed(
            idempotency_key=request.idempotency_key,
            host_name=request.command.host_name,
            class_name=request.command.class_name,
            reason=reason,
            detail=detail[:1500],
        )

    async def answer(self, bus: ProtocolLabRunBus, message: bytes) -> None:
        """Answer one record of the command topic, when it is a command for this host."""
        try:
            raw = json.loads(message)
        except (UnicodeDecodeError, json.JSONDecodeError):
            logger.warning("host disk evict %s: unreadable command", self.host_name)
            return
        payload = raw.get("payload", raw) if isinstance(raw, dict) else None
        command = payload.get("command") if isinstance(payload, dict) else None
        if (
            not isinstance(payload, dict)
            or not isinstance(command, dict)
            or command.get("host_name") != self.host_name
        ):
            return  # another host's command
        try:
            correlation_id = uuid.UUID(str(raw.get("correlation_id")))
        except ValueError:
            correlation_id = uuid.uuid4()
        result: ModelHostDiskEvictCompleted | ModelHostDiskEvictFailed
        try:
            request = ModelHostDiskEvictRequested.model_validate(payload)
        except ValidationError as exc:
            # A command with no key or class cannot be answered: this model refuses it and the caller logs it.
            result = ModelHostDiskEvictFailed.model_validate(
                {
                    "idempotency_key": payload.get("idempotency_key"),
                    "host_name": self.host_name,
                    "class_name": command.get("class_name"),
                    "reason": EnumHostDiskFailureReason.REFUSED,
                    "detail": f"not an evict command: {exc}"[:1500],
                }
            )
        else:
            result = await asyncio.to_thread(self.handle, request)
        topics = self.topics()
        topic = (
            topics.completed
            if isinstance(result, ModelHostDiskEvictCompleted)
            else topics.failed
        )
        await bus.publish(
            apply_topic_namespace(topic),
            result.idempotency_key.encode("utf-8"),
            envelope_bytes_for(topic, result.model_dump(mode="json"), correlation_id),
        )

    async def serve(self, bus: ProtocolLabRunBus, stopped: asyncio.Event) -> None:
        """Consume this host's commands until ``stopped`` is set; commands already taken are answered first."""
        queue: asyncio.Queue[bytes] = asyncio.Queue()

        async def take(message: ProtocolBusMessage) -> None:
            queue.put_nowait(message.value)

        async def work() -> None:
            while True:
                message = await queue.get()
                try:
                    await self.answer(bus, message)
                except Exception:
                    # One bad message must not stop the host.
                    logger.exception(
                        "host disk evict %s: command not answered", self.host_name
                    )
                finally:
                    queue.task_done()

        worker = asyncio.create_task(work())
        unsubscribe: Callable[[], Awaitable[None]] = await subscribe_with_offset(
            bus,
            apply_topic_namespace(self.topics().command),
            take,
            f"{derive_service_group_id(_NODE, service='omnimarket')}.evict.{self.host_name}",
            # A command sent while a new group is still joining must be seen; an old one is past its deadline and
            # is answered failed.
            "earliest",
        )
        try:
            await stopped.wait()
            await queue.join()
        finally:
            await unsubscribe()
            worker.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await worker

    def run(self, workspace_root: Path | None) -> int:
        """Serve on the overlay's bus lane until SIGTERM or SIGINT. A host with no usable row is refused first."""
        try:
            overlay = self._overlay_of(self._overlay_file)
            self._row_of(overlay, self.host_name)
        except ValueError as exc:
            sys.stderr.write(f"REFUSED: {exc}\n")
            return 3
        if overlay.reading is None:
            sys.stderr.write("REFUSED: no reading is declared, so no bus lane\n")
            return 3
        lane = overlay.reading.bus_lane

        async def on_lane() -> None:
            stopped = asyncio.Event()
            loop = asyncio.get_running_loop()
            for number in (signal.SIGTERM, signal.SIGINT):
                loop.add_signal_handler(number, stopped.set)
            async with open_lane_bus(
                bus="kafka", lane=lane, kafka_bootstrap=None, root=workspace_root
            ) as bus:
                await self.serve(bus, stopped)

        asyncio.run(on_lane())
        return 0

    @staticmethod
    def own_row_name(overlay: ModelLabDiskWatermarkOverlay, machine: str) -> str:
        """The name of the one host row that is this machine; none or several are refused."""
        names = [
            row.name for row in overlay.hosts if machine in (row.name, row.machine_name)
        ]
        if len(names) != 1:
            raise ValueError(
                f"{len(names)} host rows are this machine; name one with --host"
            )
        return names[0]

    @staticmethod
    def arguments(argv: Sequence[str]) -> argparse.Namespace:
        parser = argparse.ArgumentParser(prog="host-disk-evict-serve")
        parser.add_argument("--host", default="")
        parser.add_argument("--overlay", default="")
        parser.add_argument("--workspace-root", type=Path)
        parser.add_argument("--probe", action="store_true")
        add_tick_arguments(parser)
        return parser.parse_args(list(argv))

    @classmethod
    def main(
        cls,
        argv: Sequence[str] | None = None,
        *,
        evict_of: Callable[[Any], ProtocolHostDiskEvict],
        checks_of: Callable[[], ProtocolHostDiskFolderChecks],
        overlay_of: Callable[[str], ModelLabDiskWatermarkOverlay],
        row_of: Callable[[ModelLabDiskWatermarkOverlay, str], ModelWatermarkHost],
    ) -> int:
        """The serve process. ``--probe`` is the installer's start check: it reads no overlay and no bus."""
        args = cls.arguments(sys.argv[1:] if argv is None else argv)
        if args.probe:
            return 0
        try:
            host_name = args.host or cls.own_row_name(
                overlay_of(args.overlay), socket.gethostname()
            )
        except ValueError as exc:
            sys.stderr.write(f"REFUSED: {exc}\n")
            return 3
        logging.basicConfig(level=logging.INFO)
        consumer = cls(
            host_name=host_name,
            evict=evict_of(cast("Any", HostDiskFolderChecksContainer(checks_of()))),
            overlay_of=overlay_of,
            row_of=row_of,
            overlay_file=args.overlay,
        )
        write_tick_heartbeat(args.state_dir, code=0, line={"serving": host_name})
        code = consumer.run(args.workspace_root)
        write_tick_heartbeat(args.state_dir, code=code, line={"stopped": host_name})
        return code


__all__: list[str] = [
    "HandlerHostDiskEvictCommand",
    "HostDiskFolderChecksContainer",
    "ModelHostDiskEvictTopics",
]
