# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The rows of delegation_events: from given rows (the in-memory default), the projection API or the dev postgres over ssh.

The projection API source (OMN-18925) walks the declared decisions exposure back over the window. It needs no host login, so
it keeps reading when the database moves. The exposure carries no shadow flag; its rows are read as not shadow.

The ssh backend runs one read only transaction in the postgres container of the overlay's compose project and prints one JSON
object per line: the database clock first, then one object per row of the window. Nothing but the eight columns the reading needs
leaves the database: no prompt and no answer. The one identifier is the run's correlation id, which names a failed run.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any

import httpx
from pydantic import ValidationError

from omnimarket.models.model_delegation_completion_rate import (
    ModelDelegationEventFact,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.handlers.projection_http_transport import (
    ProjectionHttpTransport,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.overlay import (
    ModelDelegationEventsSource,
)
from omnimarket.nodes.node_delegation_completion_rate_effect.protocols import (
    ModelEventsRead,
)

Runner = Callable[
    [Sequence[str], bytes | None, int], "subprocess.CompletedProcess[bytes]"
]


def run_process(
    argv: Sequence[str], stdin: bytes | None, timeout: int
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        list(argv), input=stdin, capture_output=True, timeout=timeout, check=False
    )


def psql_script(source: ModelDelegationEventsSource, sql: str) -> str:
    """The shell script that runs ``sql`` in the postgres container of the overlay's compose project."""
    return "\n".join(
        [
            "set -eu",
            "DB=$(docker ps --filter "
            f"label=com.docker.compose.project={source.compose_project} --filter "
            f"label=com.docker.compose.service={source.service} "
            "--filter status=running --format '{{.Names}}' | head -1)",
            '[ -n "$DB" ]',
            f"docker exec -i \"$DB\" psql -X -q -v ON_ERROR_STOP=1 -U {source.db_user} -d {source.database} -tA <<'SQL'",
            sql,
            "SQL",
        ]
    )


class InMemoryEventSource:
    """Reads given rows at a given time, or fails with a given reason."""

    def __init__(
        self,
        now: datetime | None = None,
        events: Sequence[ModelDelegationEventFact] = (),
        error: str | None = None,
    ) -> None:
        self._now = now
        self._events = tuple(events)
        self._error = error

    def read(self, window_seconds: int) -> ModelEventsRead:
        if self._error is not None:
            return ModelEventsRead(error=self._error)
        return ModelEventsRead(now=self._now, events=self._events)


def parse_rows(text: str) -> ModelEventsRead:
    """The clock line and the row lines of the ssh read, or the typed reason they were not usable."""
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return ModelEventsRead(error="rows-answer-empty")
    try:
        clock = json.loads(lines[0])
        now = datetime.fromisoformat(clock["now"])
        events = tuple(
            ModelDelegationEventFact(
                event_time=datetime.fromisoformat(item["t"]),
                data_source=item["src"],
                is_shadow=item["shadow"],
                terminal_ok=item["ok"],
                quality_gate_passed=item["gate"],
                answering_backend=item["backend"],
                correlation_id=item["id"],
                failure_cause=item["cause"],
            )
            for item in map(json.loads, lines[1:])
        )
    except (json.JSONDecodeError, KeyError, TypeError, ValueError, ValidationError):
        return ModelEventsRead(error="rows-answer-malformed")
    if now.utcoffset() is None:
        return ModelEventsRead(error="rows-clock-without-zone")
    return ModelEventsRead(now=now, events=events)


class _RowsUnreadError(Exception):
    """The typed reason the exposure did not give the window's rows."""


#: How far below the newest cursor the first step back asks; each further step doubles it.
_FIRST_STEP = 1000


class ProjectionApiEventSource:
    """Reads the window's rows from the decisions exposure: one row per run, its newest version."""

    def __init__(
        self,
        *,
        url_reader: Callable[[], str],
        exposure: str,
        tenant: str,
        timeout_seconds: float,
        max_pages: int,
        clock: Callable[[], datetime],
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url_reader = url_reader
        self._path = f"/projection/{exposure}"
        self._tenant = tenant
        self._timeout_seconds = timeout_seconds
        self._max_pages = max_pages
        self._pages_left = max_pages
        self._clock = clock
        self._transport = transport

    def read(self, window_seconds: int) -> ModelEventsRead:
        now = self._clock()
        self._pages_left = self._max_pages
        try:
            url = self._url_reader()
        except Exception as exc:  # any settings failure is one fact: no address
            return ModelEventsRead(
                error=f"projection-address-unread-{type(exc).__name__}"
            )
        start = now - timedelta(seconds=window_seconds)
        try:
            with ProjectionHttpTransport(
                url, self._timeout_seconds, self._transport
            ) as client:
                rows = self._window(client, start)
            newest = {
                row["correlation_id"]: row
                for row in sorted(rows, key=lambda row: row["projection_cursor"])
            }
            facts = (_projected_fact(row) for row in newest.values())
            events = sorted(
                (fact for fact in facts if fact.event_time > start),
                key=lambda fact: fact.event_time,
            )
        except _RowsUnreadError as exc:
            return ModelEventsRead(error=str(exc))
        except httpx.TimeoutException:
            return ModelEventsRead(error="rows-read-timeout")
        except httpx.HTTPError as exc:
            return ModelEventsRead(error=f"rows-read-unreachable-{type(exc).__name__}")
        except (KeyError, TypeError, ValueError):
            return ModelEventsRead(error="rows-answer-malformed")
        return ModelEventsRead(now=now, events=tuple(events))

    def _page(
        self, client: ProjectionHttpTransport, **since: int
    ) -> list[dict[str, Any]]:
        if self._pages_left < 1:
            raise _RowsUnreadError("projection-window-not-covered")
        self._pages_left -= 1
        answer = client.get(self._path, params={"tenant": self._tenant, **since})
        if answer.status_code != 200:
            raise _RowsUnreadError(f"rows-read-http-{answer.status_code}")
        rows: list[dict[str, Any]] = answer.json()["rows"]
        return rows

    def _window(
        self, client: ProjectionHttpTransport, start: datetime
    ) -> list[dict[str, Any]]:
        """Step back until a page begins before ``start``, then walk forward to the newest row.

        A page holds the rows next above its cursor, newest first.
        """
        newest = self._page(client)
        if not newest:
            return []
        top = _top_cursor(newest)
        step = _FIRST_STEP
        while True:
            since = max(0, top - step)
            page = self._page(client, since=since)
            if since == 0 or not page:
                break
            if min(datetime.fromisoformat(row["written_at"]) for row in page) < start:
                break
            step *= 2
        rows = [*newest, *page]
        while page and _top_cursor(page) < top:
            page = self._page(client, since=_top_cursor(page))
            rows += page
        return rows


def _top_cursor(page: Sequence[Mapping[str, Any]]) -> int:
    return max(int(row["projection_cursor"]) for row in page)


def _projected_fact(row: Mapping[str, Any]) -> ModelDelegationEventFact:
    return ModelDelegationEventFact(
        event_time=datetime.fromisoformat(row["created_at"]),
        data_source=row["data_source"],
        is_shadow=False,
        terminal_ok=row["terminal_ok"],
        quality_gate_passed=row["quality_gate_passed"],
        answering_backend=row["answering_backend"],
        correlation_id=row["correlation_id"],
        failure_cause=row["terminal_failure_cause"],
        says_why=bool(str(row["quality_gate_detail"] or "").strip()),
    )


class SshPostgresEventSource:
    """Reads the window's rows in a read only transaction inside the postgres container, over ssh."""

    def __init__(
        self,
        source: ModelDelegationEventsSource,
        environ: Mapping[str, str],
        run: Runner = run_process,
    ) -> None:
        self._source = source
        self._environ = environ
        self._run = run

    def script(self, window_seconds: int) -> str:
        s = self._source
        sql = "\n".join(
            [
                "BEGIN READ ONLY;",
                "SELECT json_build_object('now', to_char(now() AT TIME ZONE 'UTC', "
                + '\'YYYY-MM-DD"T"HH24:MI:SS.US"+00:00"\'))::text;',
                "SELECT json_build_object("
                "'t', to_char(\"timestamp\" AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"+00:00\"'), "
                "'src', data_source, 'shadow', is_shadow, 'ok', terminal_ok, "
                "'gate', quality_gate_passed, 'backend', answering_backend, "
                "'id', correlation_id, 'cause', terminal_failure_cause)::text "
                f"FROM delegation_events WHERE \"timestamp\" > now() - interval '{int(window_seconds)} seconds' "
                'ORDER BY "timestamp";',
                "COMMIT;",
            ]
        )
        return psql_script(s, sql)

    def read(self, window_seconds: int) -> ModelEventsRead:
        host = self._environ.get(self._source.ssh_host_env, "").strip()
        if not host:
            return ModelEventsRead(error="ssh-host-variable-unset")
        try:
            done = self._run(
                [
                    "ssh",
                    "-o",
                    "BatchMode=yes",
                    "-o",
                    "ConnectTimeout=10",
                    "--",
                    host,
                    "bash -s",
                ],
                self.script(window_seconds).encode(),
                self._source.read_timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            return ModelEventsRead(error="rows-read-timeout")
        except OSError as exc:
            return ModelEventsRead(error=f"rows-read-unstartable-{type(exc).__name__}")
        if done.returncode:
            return ModelEventsRead(error=f"rows-read-exit-{done.returncode}")
        return parse_rows(done.stdout.decode("utf-8", errors="replace"))


__all__ = [
    "InMemoryEventSource",
    "ProjectionApiEventSource",
    "SshPostgresEventSource",
    "parse_rows",
    "psql_script",
    "run_process",
]
