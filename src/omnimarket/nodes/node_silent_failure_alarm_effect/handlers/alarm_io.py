# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Host I/O retained by the migrated alarm, without importing another effect's internals."""

from __future__ import annotations

import json
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from omnimarket.handlers.ledger_append_via_node import (
    append_row_via_bus,
    request_id_for,
)
from omnimarket.handlers.ledger_rows_via_node import (
    read_ledger_rows_range_via_node,
    read_ledger_rows_via_node,
)
from omnimarket.models.silent_failure_alarm import (
    ModelJobExitEpisode,
    ModelJobExitStreak,
)
from omnimarket.nodes.node_silent_failure_alarm_compute import host_id

CONTROLLER_STALE = timedelta(minutes=20)
#: The reader name the rows loader answers this alarm's window under (the reader overlay lists it).
READER = "silent-failure-alarm"
ALARM_LANE = "silent-failure-alarm"
LEDGER_COMMAND_ENV = "ONEX_WORK_LEDGER_COMMAND"
_LOG_TAIL_LINES = 60
APPEND_NAMESPACE = uuid.UUID("3b0f5a52-6a53-4d3b-9d0e-5f7f4a0c9e21")


def one_line(value: object, fallback: str) -> str:
    return (
        " ".join(str(value).replace("\r", " ").replace("\n", " ").split()) or fallback
    )


def log_tails(episode: ModelJobExitEpisode, uid: int) -> str:
    """The last lines of the job's stdout and stderr logs, quoted for a lane on another host."""
    parts: list[str] = []
    for name, raw in (("stdout", episode.stdout_path), ("stderr", episode.stderr_path)):
        if not raw:
            continue
        path = Path(raw)
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            parts.append(
                f"{name} ({path}) could not be read: {one_line(exc, 'unreadable')}\n"
            )
            continue
        tail = "\n".join(lines[-_LOG_TAIL_LINES:])
        parts.append(
            f"{name} ({path}), last {_LOG_TAIL_LINES} lines:\n\n```text\n{tail}\n```\n"
        )
    if not parts:
        return (
            f"launchd names no stdout or stderr path; read `launchctl print "
            f"gui/{uid}/{episode.label}` for the job's paths.\n"
        )
    return "\n".join(parts)


@dataclass(frozen=True)
class TickActivity:
    at: datetime

    def last_activity(self) -> datetime:
        return self.at


def read_controller(state_dir: Path) -> TickActivity | None:
    """Keep the receipt, completion and in-flight heartbeat liveness semantics."""
    try:
        receipts = state_dir / "ticks.jsonl"
        payload = json.loads(receipts.read_text(encoding="utf-8").splitlines()[-1])
        stamp = datetime.fromisoformat(payload["ts"].replace("Z", "+00:00"))
        if stamp.tzinfo is None or not all(
            isinstance(payload.get(k), str) for k in ("mode", "status")
        ):
            return None
        if payload.get("refusal") is not None and not isinstance(
            payload["refusal"], str
        ):
            return None
        if not isinstance(payload.get("detail", ""), str):
            return None
        latest = max(stamp, datetime.fromtimestamp(receipts.stat().st_mtime, UTC))
        try:
            heartbeat = datetime.fromisoformat(
                (state_dir / "heartbeat").read_text().strip().replace("Z", "+00:00")
            )
            if heartbeat.tzinfo is not None:
                latest = max(latest, heartbeat)
        except (OSError, ValueError):
            pass
        return TickActivity(latest)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
        return None


class BusAlarmLedger:
    """The alarm's ledger over the bus: rows come from the rows loader node, appends from the append node.

    No ledger file is named or opened. A window the loader cannot answer is ``LedgerRowsUnreadableError``,
    never an empty window, and an append that gets no answer is retried under the same request id, so the
    ledger host answers a duplicate and the row lands once.
    """

    def read_rows(self, window_hours: int) -> str:
        return "\n".join(read_ledger_rows_via_node(READER, window_hours))

    def read_range(self, since: datetime, until: datetime, kind: str) -> str:
        return "\n".join(
            read_ledger_rows_range_via_node(READER, since, until, kinds=(kind,))
        )

    def append(self, row: str) -> tuple[bool, str]:
        ok, detail = append_row_via_bus(
            row,
            lane=ALARM_LANE,
            request_id=request_id_for(APPEND_NAMESPACE, row),
            command_env=LEDGER_COMMAND_ENV,
        )
        return ok, one_line(detail, "appended" if ok else "append failed")


STAMP_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
#: A condition that ended is resolved only after its decision reads healthy on this many ticks in a row.
HEALTHY_TICKS_TO_RESOLVE = 3


def parse_stamp(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, STAMP_FORMAT).replace(tzinfo=UTC)
    except ValueError:
        return None


def open_minutes(now: datetime, entry: dict[str, object]) -> int:
    started = parse_stamp(str(entry.get("started") or ""))
    return 0 if started is None else max(0, int((now - started).total_seconds() // 60))


def entry_hosts(entry: dict[str, object] | None) -> set[str]:
    raw = None if entry is None else entry.get("hosts")
    return {str(item) for item in raw} if isinstance(raw, list) else set()


def covered_hosts(
    entry: dict[str, object] | None, newest_row: set[str] | None
) -> set[str]:
    """The hosts an open alarm already raised on: its recorded hosts that the newest row names.

    The recorded set alone is not the record: it only ever grew over an episode that never ended, so
    a host that recovered, or one the alarm could not attribute before, stayed "raised" for days
    with no row naming it (OMN-22777). The newest row on the ledger is what was raised last; when
    the ledger holds none (it rolled), the recorded set stands.
    """
    recorded = entry_hosts(entry)
    return recorded if newest_row is None else recorded & newest_row


def episode_id(name: str, entry: dict[str, object]) -> str:
    started = parse_stamp(str(entry.get("started") or ""))
    return f"al-{started.strftime('%Y%m%dT%H%MZ') if started else 'unknown'}-{name}"


def escalation_cells(cells: str) -> str:
    """The FRICTION cells with an escalation cell ahead of the closing text cell."""
    parts = cells.split(" | ")
    parts.insert(len(parts) - 1, "escalation=held-past-2h")
    return " | ".join(parts)


def count_healthy_tick(entry: dict[str, object], healthy: bool) -> int:
    """Count one healthy tick on an open alarm's entry; an unhealthy or unknown read starts the count over."""
    raw = entry.get("healthy_ticks")
    seen = (raw if isinstance(raw, int) else 0) + 1 if healthy else 0
    entry["healthy_ticks"] = seen
    return seen


def _table_row(name: str, hosts: Mapping[str, str | Sequence[str]]) -> str | None:
    """The table row id a unit's own name stands for: a row id as is, else the row listing it as an alias."""
    return name if name in hosts else host_id(name, hosts)


def lab_wide_sends(
    host: str | None,
    declared: str | None,
    hosts: Mapping[str, str | Sequence[str]],
    unavailable: frozenset[str],
) -> bool:
    """Whether this host records and sends a lab-wide alarm.

    A declared sender decides. With none declared and more than one available host in the host table, the
    first sorted host id sends and the rest, a named host the table does not list included, report
    not-sender; a unit's own name resolves through the table's aliases first; a lone host, a table with fewer than two available hosts, or a tick with no host id sends
    (OMN-27751).
    """
    if host is not None:
        # A name the table does not list stays a name no row matches, so it is never the sender.
        host = _table_row(host, hosts) or f"unlisted:{host}"
    if declared is not None:
        return host == declared
    available = sorted(set(hosts) - unavailable)
    if host is None or len(available) < 2:
        return True
    return host == available[0]


def read_deliveries(
    path: Path,
) -> tuple[
    dict[str, dict[str, object]],
    dict[str, dict[str, object]],
    dict[str, dict[str, object]],
    str,
]:
    """(pending alerts, delivery receipts, open alarms, why the file could not be read)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        pending, delivered = data["pending"], data["delivered"]
        opened = data.get("open", {})
        if not all(isinstance(item, dict) for item in (pending, delivered, opened)):
            raise ValueError("pending, delivered and open must be objects")
        return dict(pending), dict(delivered), dict(opened), ""
    except FileNotFoundError:
        return {}, {}, {}, ""
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return {}, {}, {}, one_line(exc, "invalid delivery state")


def write_deliveries(
    path: Path,
    pending: dict[str, dict[str, object]],
    delivered: dict[str, dict[str, object]],
    opened: dict[str, dict[str, object]],
) -> str:
    """Replace the delivery state file whole; '' when written, else why not."""
    return _replace_json(
        path,
        {"pending": pending, "delivered": delivered, "open": opened},
        "delivery state write failed",
        sort_keys=True,
    )


def read_job_state(path: Path) -> tuple[tuple[ModelJobExitStreak, ...], str]:
    """(job-exit streaks, why the file could not be read)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("streaks"), list):
            raise ValueError("expected an object with a streaks list")
        return tuple(
            ModelJobExitStreak.model_validate(item) for item in data["streaks"]
        ), ""
    except FileNotFoundError:
        return (), ""
    except (OSError, ValueError) as exc:
        return (), one_line(exc, "invalid job-exit state")


def write_job_state(path: Path, streaks: tuple[ModelJobExitStreak, ...]) -> str:
    """Replace the job-exit state file whole; '' when written, else why not."""
    return _replace_json(
        path,
        {"streaks": [item.model_dump(mode="json") for item in streaks]},
        "job-exit state write failed",
    )


def _replace_json(
    path: Path, payload: object, failure: str, *, sort_keys: bool = False
) -> str:
    temporary: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(payload, handle, sort_keys=sort_keys)
            handle.write("\n")
        temporary.replace(path)
    except OSError as exc:
        return one_line(exc, failure)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return ""
