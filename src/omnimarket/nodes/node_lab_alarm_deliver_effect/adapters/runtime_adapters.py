# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The runtime backend: the alert-channel library, the ledger host's bus append and a state file."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from omnimarket.models.alarm_send_receipt import ModelAlarmSendReceipt
from omnimarket.models.model_work_ledger_reader import (
    EnumReaderQuery,
    EnumReaderStatus,
    ModelReaderRequest,
)
from omnimarket.models.work_ledger_append import (
    EnumWorkLedgerAppendStatus,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.nodes.node_automation_liveness_watchdog_effect.handlers.alert_channel_sender import (
    AlertChannelAlarmSender,
)
from omnimarket.nodes.node_lab_alarm_deliver_effect.protocols import (
    FiveWhysStartError,
    LedgerAppendError,
    LedgerReadError,
)
from omnimarket.nodes.node_lab_state_alarm_effect.handlers.channels import (
    AlarmSendRefusedError,
)
from omnimarket.nodes.node_lab_state_alarm_effect.handlers.slack_api import (
    Http,
    build_slack_api,
    urllib_http,
)
from omnimarket.nodes.node_receipt_gate_pin_friction_ledger_effect.adapters import (
    BusLaneLedgerAppender,
)
from omnimarket.nodes.node_work_ledger_reader_effect.handlers import (
    HandlerWorkLedgerReader,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_MAX_WINDOW_HOURS = 24 * 30


class ChannelFromLibrary:
    """Posts through the alert-channel library's ``alert_channel_alarm``, the path the liveness watchdog sends over."""

    def __init__(self, library: Path, timeout_seconds: float) -> None:
        self._sender = AlertChannelAlarmSender(library, timeout_seconds=timeout_seconds)

    def send(self, *, category: str, text: str) -> ModelAlarmSendReceipt:
        return self._sender.send(episode_id=uuid4(), category=category, text=text)


class ChannelFromSlackApi:
    """Posts with ``chat.postMessage`` and returns the Slack timestamp the API answers with.

    The alert-channel library's ``alert_channel_alarm`` returns 0 on a delivered post and prints no timestamp, so the
    library sender can only answer with the constant exit-0 reference, never the Slack timestamp the digest records. The credentials resolve the way the library's
    alarm class resolves them: the environment first, then the named keys of ``OMNIBASE_OPERATOR_ENV_FILE`` (default
    ``~/.omnibase/.env``), read and never sourced, then the settings store by reference.
    """

    def __init__(
        self,
        timeout_seconds: float,
        *,
        environ: Mapping[str, str] | None = None,
        http: Http = urllib_http,
    ) -> None:
        env = dict(os.environ if environ is None else environ)
        env.setdefault(
            "OMNIBASE_OPERATOR_ENV_FILE",
            str(Path(env.get("HOME", "~")).expanduser() / ".omnibase" / ".env"),
        )
        self._api = build_slack_api(
            environ=env,
            token_ref="SLACK_BOT_TOKEN",
            channel_ref="SLACK_CHANNEL_ID",
            env_file_env="OMNIBASE_OPERATOR_ENV_FILE",
            timeout_s=max(1, int(timeout_seconds)),
            http=http,
        )

    def send(self, *, category: str, text: str) -> ModelAlarmSendReceipt:
        try:
            stamp = self._api.post(text)
        except AlarmSendRefusedError as exc:
            return ModelAlarmSendReceipt(
                delivered=False, failure=f"{category}: {exc}"[:200]
            )
        return ModelAlarmSendReceipt(delivered=True, message_ref=stamp)

    def exists(self, message_ts: str) -> bool | None:
        """Whether the channel returns the post; None when it cannot be read."""
        return self._api.exists(message_ts)

    def delete(self, message_ts: str) -> str:
        """Remove the post; empty when removed, else why it was not."""
        try:
            self._api.delete(message_ts)
        except AlarmSendRefusedError as exc:
            return str(exc)[:200]
        return ""


class CommandFiveWhysStarter:
    """Writes the brief beside the delivery state and runs the overlay's argv, without a shell."""

    def __init__(
        self, command: tuple[str, ...], brief_dir: Path, timeout_seconds: float
    ) -> None:
        self._command = command
        self._brief_dir = brief_dir
        self._timeout = timeout_seconds

    def start(self, *, lane: str, ticket: str, brief: str) -> None:
        try:
            self._brief_dir.mkdir(parents=True, exist_ok=True)
            path = self._brief_dir / f"{lane}.brief.md"
            path.write_text(brief, encoding="utf-8")
            argv = [
                part.format(lane=lane, ticket=ticket, brief_path=path)
                for part in self._command
            ]
            done = subprocess.run(
                argv, capture_output=True, text=True, timeout=self._timeout, check=False
            )
        except (OSError, subprocess.SubprocessError, KeyError, IndexError) as exc:
            raise FiveWhysStartError(f"{type(exc).__name__}: {exc}") from exc
        if done.returncode != 0:
            raise FiveWhysStartError(
                f"exit {done.returncode}: {done.stderr.strip()[-200:]}"
            )


class BusLedger:
    """Appends over the ledger host's bus on the declared lane, the path the pin-friction effect writes over."""

    def __init__(
        self,
        bus_lane: str,
        workspace_root: Path,
        lane_name: str,
        timeout_seconds: float,
        host: str,
    ) -> None:
        self._appender = BusLaneLedgerAppender(bus_lane, workspace_root)
        self._lane_name = lane_name
        self._timeout = timeout_seconds
        self._host = host

    def append(self, *, request_id: str, row: str) -> str:
        request = ModelWorkLedgerAppendRequest(
            request_id=UUID(request_id),
            rows=row + "\n",
            requested_by_lane=self._lane_name,
            requesting_host=self._host,
            requested_at=datetime.now(UTC),
        )
        try:
            receipt = asyncio.run(
                self._appender.append(request, timeout_s=self._timeout)
            )
        except (OSError, RuntimeError, ValueError) as exc:
            raise LedgerAppendError(f"{type(exc).__name__}: {exc}") from exc
        if receipt is None:
            raise LedgerAppendError(
                f"no receipt within {self._timeout:g}s; the next request resends under the same id"
            )
        if receipt.request_id != request.request_id:
            raise LedgerAppendError(
                f"the ledger answered for request {receipt.request_id}"
            )
        if receipt.status is EnumWorkLedgerAppendStatus.ACCEPTED:
            return "accepted"
        if receipt.status in (
            EnumWorkLedgerAppendStatus.DUPLICATE,
            EnumWorkLedgerAppendStatus.ALREADY_PRESENT,
        ):
            return "duplicate"
        raise LedgerAppendError(f"ledger {receipt.status.value}: {receipt.message}")


class BusLedgerReader:
    """Reads the window's FRICTION rows through the work ledger reader node, the bus read path, never the file."""

    def __init__(self, reader: HandlerWorkLedgerReader, reader_name: str) -> None:
        self._reader = reader
        self._name = reader_name

    def has_friction_since(
        self, *, friction_class: str, condition: str, subject: str, since: datetime
    ) -> bool:
        age = datetime.now(UTC) - since
        hours = max(1, min(_MAX_WINDOW_HOURS, -(-int(age.total_seconds()) // 3600) + 1))
        result = self._reader.handle(
            ModelReaderRequest(
                reader=self._name,
                query=EnumReaderQuery.ROWS,
                window_hours=hours,
                kinds=("FRICTION",),
                term=f"condition={condition}",
            )
        )
        if result.status is not EnumReaderStatus.OK:
            raise LedgerReadError(f"{result.status.value}: {result.reason}")
        return any(
            _row_matches(line, friction_class, condition, subject, since)
            for line in result.lines
        )


def _row_matches(
    line: str, friction_class: str, condition: str, subject: str, since: datetime
) -> bool:
    cells = [cell.strip() for cell in line.split(" | ")]
    if len(cells) < 3 or cells[1] != "FRICTION":
        return False
    try:
        stamp = datetime.strptime(cells[0], _STAMP).replace(tzinfo=UTC)
    except ValueError:
        return False
    return (
        stamp >= since
        and f"class={friction_class}" in cells
        and f"condition={condition}" in cells
        and f"subject={subject}" in cells
    )


class FileDeliveryState:
    """The episode state in one JSON file; a corrupt file is refused, never read as empty."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def load(self) -> dict[str, Any]:
        if not self._path.exists():
            return {}
        try:
            loaded = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise ValueError(
                f"delivery state {self._path} is unreadable: {type(exc).__name__}"
            ) from exc
        if not isinstance(loaded, dict):
            raise ValueError(f"delivery state {self._path} is not an object")
        return loaded

    def save(self, state: Mapping[str, Any]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temp = self._path.with_name(self._path.name + ".tmp")
        temp.write_text(json.dumps(dict(state), sort_keys=True), encoding="utf-8")
        os.replace(temp, self._path)


__all__ = [
    "BusLedger",
    "BusLedgerReader",
    "ChannelFromLibrary",
    "ChannelFromSlackApi",
    "FileDeliveryState",
]
