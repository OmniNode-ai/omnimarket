# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read-only projection boundary: each host's newest hook event from claude_hook_events (OMN-27826).

The alarm read this table by shelling into a database container; a lab host no longer runs one. The read is the one the hook
install silence alert makes: a read-only connection, the address from the contract-named ``OMNINODE_INTERNAL_DB_URL``, which the
unit's ``store_environment`` takes from the settings store and the host store reader puts in the process, nothing guessed.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from omnimarket.handlers.host_store_environment import host_store_environment
from omnimarket.nodes.node_silent_failure_alarm_compute import (
    host_id,
)

from .alarm_io import one_line

if TYPE_CHECKING:
    from ..models import ModelSilentFailureAlarmOptions
    from ..protocols import ProtocolHookEventsReader

DSN_ENV = "OMNINODE_INTERNAL_DB_URL"
SOURCE_NAME = "claude_hook_events projection"
WINDOW = timedelta(days=1)
_QUERY = (
    "SELECT host, max(emitted_at) FROM omninode_internal.claude_hook_events "
    "WHERE emitted_at >= %s AND host IS NOT NULL GROUP BY host"
)


class HookEventsUnreadableError(RuntimeError):
    """The hook-event projection is not configured or cannot be read; the message names the source."""


class PostgresHookEventsReader:
    """One read-only connection per read, closed after it."""

    def __init__(self, *, environ: Mapping[str, str] | None = None) -> None:
        self._environ = host_store_environment() if environ is None else environ

    def read(self, since: datetime | None = None) -> Mapping[str, datetime]:
        """Host label -> newest event time over the last day (or since ``since``); raises when unreadable."""
        dsn = self._environ.get(DSN_ENV, "").strip()
        if not dsn:
            raise HookEventsUnreadableError(
                f"{SOURCE_NAME} unreadable: {DSN_ENV} is unset or empty"
            )
        floor = since or datetime.now(UTC) - WINDOW
        connection: Any | None = None
        try:
            from omnimarket.projection.postgres_read_database import connect_read_only

            connection = connect_read_only(dsn)
            with connection.cursor() as cursor:
                cursor.execute(_QUERY, (floor,))
                fetched = cursor.fetchall()
        except Exception as exc:
            raise HookEventsUnreadableError(
                f"{SOURCE_NAME} unreadable: {type(exc).__name__}"
            ) from exc
        finally:
            if connection is not None:
                connection.close()
        return {
            str(host): at if at.tzinfo else at.replace(tzinfo=UTC)
            for host, at in fetched
        }


def read_hook_events(
    options: ModelSilentFailureAlarmOptions, reader: ProtocolHookEventsReader | None
) -> tuple[dict[str, datetime], str]:
    """The newest hook event of each pool host, and why they could not be read ('' when read).

    The projection ``reader`` answers when the options name one; otherwise the configured command prints
    ``<hostname>|<UTC stamp>`` for each host the table holds. A hostname nobody declared is left out, and a line that
    does not parse is a failed read.
    """
    if options.host_table_error:
        return (
            {},
            f"host table unreadable, hook-event hosts cannot be attributed: {options.host_table_error}",
        )
    if not options.host_aliases:
        return (
            {},
            "host aliases are not configured; hook-event hosts cannot be attributed",
        )
    if reader is not None:
        try:
            read = reader.read(datetime.now(UTC) - WINDOW)
        except HookEventsUnreadableError as exc:
            return {}, str(exc)
        return _attributed(read, options), ""
    command = options.hook_events_command
    if command is None:
        return (
            {},
            "ONEX_HOOK_EVENTS_COMMAND is not set; the host timer has no way to read the table",
        )
    try:
        done = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            check=False,
            timeout=options.hook_events_timeout_seconds,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {}, one_line(exc, "the command could not run")
    if done.returncode != 0:
        tail = one_line(done.stderr.strip()[-200:], "no stderr")
        return {}, f"the command exited {done.returncode}: {tail}"
    read = {}
    for line in done.stdout.splitlines():
        if not line.strip():
            continue
        name, _, text = line.partition("|")
        try:
            at = datetime.fromisoformat(text.strip())
        except ValueError:
            return {}, f"unparseable line {one_line(line, 'empty')[:80]!r}"
        if at.tzinfo is None:
            return (
                {},
                f"stamp without a zone in line {one_line(line, 'empty')[:80]!r}",
            )
        read[name] = max(read.get(name, at), at)
    return _attributed(read, options), ""


def _attributed(
    read: Mapping[str, datetime], options: ModelSilentFailureAlarmOptions
) -> dict[str, datetime]:
    newest: dict[str, datetime] = {}
    for name, at in read.items():
        host = host_id(name, options.host_aliases)
        if host is not None:
            newest[host] = max(newest.get(host, at), at)
    return newest
