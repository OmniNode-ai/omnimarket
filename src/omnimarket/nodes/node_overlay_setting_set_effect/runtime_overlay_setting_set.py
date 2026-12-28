# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_overlay_setting_set_effect``: set or remove one declared key of one overlay."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, asynccontextmanager, nullcontext
from importlib import resources
from pathlib import Path
from typing import Any

import yaml
from omnibase_infra.errors import EventTopicAuthorizationError
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_store.bus_opener import open_lane_bus, workspace_root
from omnimarket.handlers.overlay_store.store_bus_snapshot import BusSnapshotOverlayStore
from omnimarket.handlers.overlay_store.store_bus_to_end import (
    OverlayStoreEndNotReachedError,
)
from omnimarket.models.overlay_store import (
    ModelOverlayStoreLoadOverlay,
    ModelOverlayWriteReply,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    HandlerOverlaySettingSet,
    LiveRecordStaleError,
    OverlaySettingSetRefusedError,
    ProtocolPendingReply,
    SettingBaseRevisionStaleError,
    SettingReplyTimeoutError,
    SettingWriteConflictError,
    load_settable_settings,
    record_from_source_file,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_result import (
    ModelOverlaySettingSetResult,
)

NODE = "node_overlay_setting_set_effect"
# The setter writes the store the loader writes, so it takes the loader's bus declaration (its overlay).
LOADER_NODE = "node_overlay_store_load_effect"

# Why a set did not go through, by exit code (OMN-24028). The settings command says one sentence for each.
EXIT_REFUSED = 65
EXIT_STORE_UNREAD = 69
EXIT_NO_ANSWER = 70
EXIT_REVISION_MOVED = 75
EXIT_NO_GRANT = 77


def _contract() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


class _Pending:
    def __init__(self, future: asyncio.Future[ModelOverlayWriteReply]) -> None:
        self._future = future

    async def result(self, timeout_s: float) -> ModelOverlayWriteReply:
        # Shielded: a timeout leaves the future for the same write id published again.
        return await asyncio.wait_for(asyncio.shield(self._future), timeout_s)


class _Replies:
    """The store's replies by write id: the listener resolves the future the set registered before it published."""

    def __init__(self) -> None:
        self._waiting: dict[str, asyncio.Future[ModelOverlayWriteReply]] = {}
        self.malformed = 0

    @asynccontextmanager
    async def expect(self, write_id: str) -> AsyncIterator[ProtocolPendingReply]:
        future: asyncio.Future[ModelOverlayWriteReply] = (
            asyncio.get_running_loop().create_future()
        )
        self._waiting[write_id] = future
        try:
            yield _Pending(future)
        finally:
            self._waiting.pop(write_id, None)

    async def on_message(self, message: Any) -> None:
        try:
            reply = ModelOverlayWriteReply.model_validate_json(bytes(message.value))
        except ValueError:
            self.malformed += 1
            return
        waiting = self._waiting.get(str(reply.write_id))
        if waiting is not None and not waiting.done():
            waiting.set_result(reply)


class _WriteBus:
    """The bus the set publishes on and the store's reply comes back on, opened at the first publish.

    The handler reads the live record before it writes. A bus held open for the whole run made that read open a second
    lane bus beside it; opening at the first publish means the read has closed its own bus by then, so the command
    holds one lane bus at a time. The reply listener rides this bus and is subscribed before the first publish. A set
    that lost its revision reads the record again on this bus (``for_read``), because a process may bind one lane only.
    """

    def __init__(
        self,
        open_bus: Callable[[], Any],
        stack: AsyncExitStack,
        replies: _Replies,
        reply_topic: str,
    ) -> None:
        self._open_bus = open_bus
        self._stack = stack
        self._replies = replies
        self._reply_topic = reply_topic
        self._bus: Any = None

    def for_read(self) -> Any:
        """The bus the live record is read on: this one once it is open, else one the read opens and closes itself."""
        return self._open_bus() if self._bus is None else nullcontext(self._bus)

    async def _open(self) -> Any:
        bus = await self._stack.enter_async_context(self._open_bus())
        # No consumer group (OMN-27461, the pattern of OMN-21818): the reply is read from the log end, and the
        # listener is up before the first publish, so nothing is left on the broker by a set. One group per set
        # left thousands of Empty groups on the dev broker.
        if not hasattr(bus, "subscribe_ungrouped"):
            raise TypeError(
                f"{type(bus).__name__} has no subscribe_ungrouped: the reply is read with no consumer group"
            )
        stop = await bus.subscribe_ungrouped(
            self._reply_topic, self._replies.on_message
        )
        self._stack.push_async_callback(stop)
        return bus

    async def publish(
        self, topic: str, key: bytes | None, value: bytes, headers: Any = None
    ) -> object:
        if self._bus is None:
            self._bus = await self._open()
        if headers is None:
            return await self._bus.publish(topic, key, value)
        return await self._bus.publish(topic, key, value, headers)


async def _run(
    request: ModelOverlaySettingSetRequest,
    overlay: ModelOverlayStoreLoadOverlay,
    kafka_bootstrap: str | None,
    read_window_s: float | None,
    max_live_age_s: float | None = None,
) -> ModelOverlaySettingSetResult:
    contract = _contract()
    bootstrap = kafka_bootstrap or overlay.kafka_bootstrap

    def open_bus() -> Any:
        return open_lane_bus(
            bus=overlay.bus,
            lane=None if bootstrap or overlay.bus == "inmemory" else overlay.bus_lane,
            kafka_bootstrap=bootstrap,
            root=workspace_root(os.environ),
        )

    config = contract["config"]
    replies = _Replies()
    async with AsyncExitStack() as stack:
        write_bus = _WriteBus(open_bus, stack, replies, contract["reply_read"]["topic"])
        reader = BusSnapshotOverlayStore(
            open_bus=write_bus.for_read,
            topic=contract["snapshot_read"]["topic"],
            group_prefix=contract["config"]["group_prefix"],
            window_s=read_window_s or float(contract["config"]["read_window_s"]),
            idle_stop_s=float(contract["config"]["read_idle_stop_s"]),
            max_window_s=float(contract["config"]["read_max_window_s"]),
            tail_max_age_s=float(contract["config"]["read_tail_max_age_s"]),
        )
        handler = HandlerOverlaySettingSet(
            reader=reader,
            bus=write_bus,
            replies=replies,
            settings=load_settable_settings(contract),
            loaded_topic=contract["event_bus"]["publish_topics"][0],
            audit_topic=contract["externally_consumed_topics"][0],
            max_live_age_s=max_live_age_s
            if max_live_age_s is not None
            else float(config["max_live_age_s"]),
            reply_timeout_s=float(config["reply_timeout_s"]),
            max_attempts=int(config["max_attempts"]),
        )
        return await handler.handle(request)


def _failed(exc: Exception, code: int) -> int:
    sys.stderr.write(f"{NODE}: {type(exc).__name__}: {exc}\n")
    return code


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=NODE, description=__doc__)
    parser.add_argument("--overlay", required=True, help="the overlay id")
    parser.add_argument("--key", required=True, help="a key the contract declares")
    parser.add_argument(
        "--actor", required=True, help="who sets it: the audit row names it"
    )
    value = parser.add_mutually_exclusive_group(required=True)
    value.add_argument("--value-json", help="the new value, as JSON")
    value.add_argument(
        "--value-file", type=Path, help="a file holding the new value as JSON"
    )
    value.add_argument(
        "--value-from-source",
        type=Path,
        help="the source file of a setting the contract declares generated: its declared keys and its hash are written",
    )
    value.add_argument(
        "--remove", action="store_true", help="delete the key's stored value"
    )
    parser.add_argument("--kafka-bootstrap", default=None)
    parser.add_argument("--read-window-s", type=float, default=None)
    parser.add_argument(
        "--max-live-age-s",
        type=float,
        default=None,
        help="the oldest live record this set accepts as its base, in seconds; default is the contract's bound. "
        "A row set into the store alone is asserted by no loader, so it ages past the bound; naming the age "
        "re-asserts it, and the audit row still names who set it and the previous and new value",
    )
    parser.add_argument(
        "--expect-revision",
        type=int,
        default=None,
        help="the revision the value was read from; the set is refused when the store holds another one",
    )
    parser.add_argument(
        "--expect-digest",
        default=None,
        help="the digest of the record the value was read from, or its first 8 or more characters; the set is refused "
        "when the store holds another document",
    )
    args = parser.parse_args(argv)
    try:
        change: dict[str, Any] = {"remove": True}
        generated = next(
            (
                spec
                for spec in load_settable_settings(_contract())
                if spec.overlay_id == args.overlay
                and spec.source_file_keys
                and spec.resolve(args.key) is not None
            ),
            None,
        )
        if args.value_from_source is not None:
            if generated is None:
                raise OverlaySettingSetRefusedError(
                    f"{args.overlay}: {args.key!r} is not declared as generated from a source file; nothing was written"
                )
            change = {
                "value": record_from_source_file(generated, args.value_from_source)
            }
        elif not args.remove:
            if generated is not None:
                raise OverlaySettingSetRefusedError(
                    f"{args.overlay}: {args.key!r} is written only from its source file (--value-from-source), "
                    "never typed; nothing was written"
                )
            text = (
                args.value_json
                if args.value_json is not None
                else args.value_file.read_text(encoding="utf-8")
            )
            change = {"value": json.loads(text)}
        request = ModelOverlaySettingSetRequest(
            overlay_id=args.overlay,
            key=args.key,
            actor=args.actor,
            expected_revision=args.expect_revision,
            expected_digest=args.expect_digest,
            **change,
        )
        # The loader's overlay is the bootstrap pointer to the store's bus: read from the file only.
        overlay = load_structured_overlay(
            LOADER_NODE, ModelOverlayStoreLoadOverlay, os.environ, store=None
        )
        result = asyncio.run(
            _run(
                request,
                overlay,
                args.kafka_bootstrap,
                args.read_window_s,
                args.max_live_age_s,
            )
        )
    except EventTopicAuthorizationError as exc:
        return _failed(exc, EXIT_NO_GRANT)
    except SettingReplyTimeoutError as exc:
        return _failed(exc, EXIT_NO_ANSWER)
    except (SettingBaseRevisionStaleError, SettingWriteConflictError) as exc:
        return _failed(exc, EXIT_REVISION_MOVED)
    except (OverlayStoreEndNotReachedError, LiveRecordStaleError) as exc:
        return _failed(exc, EXIT_STORE_UNREAD)
    except (NodeOverlayError, ValidationError, ValueError, OSError) as exc:
        return _failed(exc, EXIT_REFUSED)
    sys.stdout.write(result.model_dump_json() + "\n")
    return 0


__all__ = [
    "EXIT_NO_ANSWER",
    "EXIT_NO_GRANT",
    "EXIT_REVISION_MOVED",
    "EXIT_STORE_UNREAD",
    "main",
]
