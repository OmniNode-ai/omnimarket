# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Start the declared outbox senders with no supervisor job, and write a ledger row for an old backlog.

Every outbox row is one ``<time_ns>_<id>.json`` file, so the oldest age is read from the names and no row is
opened. Senders are started before any ledger append, so a slow ledger never delays a start. Nothing here
deletes, moves or rewrites an outbox row.
"""

from __future__ import annotations

import asyncio
import fcntl
import importlib.util
import json
import os
import re
import socket
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from pydantic import SecretStr

from omnimarket.handlers.ledger_append_via_node import (
    HOST_BUS_APPEND_COMMAND_ENV,
    append_row_via_bus,
    request_id_for,
)
from omnimarket.nodes.node_outbox_sender_ensure_effect.models.model_outbox_sender_ensure import (
    ModelOutbox,
    ModelOutboxReport,
    ModelOutboxSenderEnsureCommand,
    ModelOutboxSenderEnsureConfig,
    ModelOutboxSenderEnsureOverlay,
    ModelOutboxSenderEnsureResult,
)

NODE_NAME = "node_outbox_sender_ensure_effect"
_ROW_NAME = re.compile(r"^(\d{19,20})_.*\.json$")
_VARIABLE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_PARENT = re.compile(r"\{parent:([a-z0-9_]+)\}")
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, NODE_NAME)

Appender = Callable[[str, uuid.UUID], tuple[bool, str]]


class ProtocolOutboxSettingStore(Protocol):
    """The settings store seam: one value by folder and name."""

    async def read(self, folder: str, name: str) -> SecretStr | None:
        """The value under ``folder`` and ``name``, or None when the store holds none."""


def _expand(
    template: str, environ: Mapping[str, str], directories: Mapping[str, Path]
) -> str | None:
    """The template with its variables filled, or None when one of them is unset."""
    names = _VARIABLE.findall(template)
    parents = _PARENT.findall(template)
    if any(not environ.get(n) for n in names) or any(
        p not in directories for p in parents
    ):
        return None
    out = _VARIABLE.sub(lambda m: environ[m.group(1)], template)
    return _PARENT.sub(lambda m: str(directories[m.group(1)].parent), out)


def _row_names(directory: Path) -> Iterator[os.DirEntry[str]]:
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                if entry.name.endswith(".json") and not entry.name.startswith("."):
                    yield entry
    except FileNotFoundError:
        return


def _has_rows(directory: Path) -> bool:
    return next(_row_names(directory), None) is not None


def _count_and_oldest(directory: Path) -> tuple[int, float | None]:
    """Row count and the oldest row's epoch seconds, from the names alone (stat only for a foreign name)."""
    count = 0
    oldest_ns: int | None = None
    for entry in _row_names(directory):
        match = _ROW_NAME.match(entry.name)
        if match:
            at = int(match.group(1))
        else:
            try:
                at = entry.stat().st_mtime_ns
            except FileNotFoundError:
                continue
        count += 1
        if oldest_ns is None or at < oldest_ns:
            oldest_ns = at
    return count, None if oldest_ns is None else oldest_ns / 1e9


@contextmanager
def _flock(path: Path) -> Iterator[bool]:
    """Yields whether the exclusive lock on ``path`` was free; holds it for the block."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
        else:
            yield True
    finally:
        os.close(fd)


def _read_stamp(path: Path) -> dict[str, object]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _write_stamp(path: Path, value: Mapping[str, object]) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(dict(value)), encoding="utf-8")
    tmp.replace(path)


def _alive(pid: object) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class HandlerOutboxSenderEnsure:
    """EFFECT: one ensure pass over the declared outboxes."""

    def __init__(
        self,
        *,
        config: ModelOutboxSenderEnsureConfig,
        settings: ProtocolOutboxSettingStore,
        environ: Mapping[str, str],
        appender: Appender | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._config = config
        self._environ = environ
        self._settings = settings
        self._appender = appender
        self._clock = clock or (lambda: datetime.now(UTC))
        self._children: list[subprocess.Popen[bytes]] = []

    def handle(
        self, request: ModelOutboxSenderEnsureCommand
    ) -> ModelOutboxSenderEnsureResult:
        environ = dict(self._environ)
        config = self._config
        warnings: list[str] = []
        overlay = self._store_overlay(warnings)
        state = self._first(config.state_directory, environ, {})
        if state is None:
            return ModelOutboxSenderEnsureResult(
                ok=False, outboxes=(), warnings=("no state directory resolves",)
            )
        state.mkdir(parents=True, exist_ok=True)

        directories: dict[str, Path] = {}
        outboxes: list[tuple[ModelOutbox, Path | None]] = []
        for declared in config.outboxes:
            outbox, candidates = self._overridden(declared, overlay)
            resolved: Path | None = None
            for template in candidates:
                value = _expand(template, environ, directories)
                if value:
                    resolved = Path(value)
                    break
            if resolved is not None:
                directories[outbox.name] = resolved
            outboxes.append((outbox, resolved))

        reports = [
            self._ensure_sender(outbox, directory, directories, environ, state, config)
            for outbox, directory in outboxes
        ]
        reports = [
            self._alarm(report, outbox, state, config, environ)
            for report, (outbox, _) in zip(reports, outboxes, strict=True)
        ]
        ok = all(r.alarm != "failed" and r.sender != "unavailable" for r in reports)
        return ModelOutboxSenderEnsureResult(
            ok=ok, outboxes=tuple(reports), warnings=tuple(warnings)
        )

    def _store_overlay(self, warnings: list[str]) -> ModelOutboxSenderEnsureOverlay:
        """The store's override of the contract values; none when the store holds none."""
        layout, store = self._config.settings_store, self._settings

        async def read() -> SecretStr | None:
            return await asyncio.wait_for(
                store.read(layout.folder, layout.name), layout.timeout_seconds
            )

        try:
            raw = asyncio.run(read())
            if raw is not None:
                return ModelOutboxSenderEnsureOverlay.model_validate_json(
                    raw.get_secret_value()
                )
        except Exception as exc:
            # A store that does not answer, or an unreadable row, must not stop the sender from starting.
            warnings.append(
                f"override unread, contract values used: {type(exc).__name__}"
            )
        return ModelOutboxSenderEnsureOverlay()

    @staticmethod
    def _overridden(
        outbox: ModelOutbox, overlay: ModelOutboxSenderEnsureOverlay
    ) -> tuple[ModelOutbox, tuple[str, ...]]:
        override = overlay.outboxes.get(outbox.name)
        if override is None:
            return outbox, outbox.directory
        update = {
            key: getattr(override, key)
            for key in ("age_limit_seconds", "lock_file", "sender")
            if getattr(override, key) is not None
        }
        candidates = (override.directory,) if override.directory else outbox.directory
        return outbox.model_copy(update=update), candidates

    @staticmethod
    def _first(
        templates: tuple[str, ...],
        environ: Mapping[str, str],
        directories: Mapping[str, Path],
    ) -> Path | None:
        for template in templates:
            value = _expand(template, environ, directories)
            if value:
                return Path(value)
        return None

    def _ensure_sender(
        self,
        outbox: ModelOutbox,
        directory: Path | None,
        directories: Mapping[str, Path],
        environ: Mapping[str, str],
        state: Path,
        config: ModelOutboxSenderEnsureConfig,
    ) -> ModelOutboxReport:
        if directory is None:
            return ModelOutboxReport(name=outbox.name, directory=None)
        report = ModelOutboxReport(
            name=outbox.name, directory=str(directory), has_rows=_has_rows(directory)
        )
        if outbox.sender is None:
            return report
        if not report.has_rows:
            return report.model_copy(update={"sender": "not_needed"})
        lock = _expand(outbox.lock_file or "", environ, directories)
        script = next(
            (
                Path(value)
                for template in outbox.sender.script
                if (value := _expand(template, environ, directories))
                and Path(value).is_file()
            ),
            None,
        )
        if not lock or script is None:
            return report.model_copy(
                update={
                    "sender": "unavailable",
                    "detail": "no sender script or lock file resolves",
                }
            )
        python = sys.executable
        needed = outbox.sender.requires_module
        if needed and importlib.util.find_spec(needed) is None:
            python = next(
                (
                    value
                    for template in outbox.sender.python
                    if (value := _expand(template, environ, directories))
                    and Path(value).is_file()
                ),
                sys.executable,
            )
        argv = [python, str(script)] + [
            arg.replace("{directory}", str(directory)).replace("{lock}", lock)
            for arg in outbox.sender.args
        ]
        outcome, detail = self._start(
            outbox.name, argv, Path(lock), environ, state, config
        )
        return report.model_copy(update={"sender": outcome, "detail": detail})

    def _start(
        self,
        name: str,
        argv: list[str],
        lock: Path,
        environ: Mapping[str, str],
        state: Path,
        config: ModelOutboxSenderEnsureConfig,
    ) -> tuple[str, str]:
        with _flock(state / f"{name}.start.lock") as mine:
            if not mine:
                return "starting", "another pass is starting it"
            with _flock(lock) as free:
                if not free:
                    return "running", ""
            # A sender just started may not hold its lock yet.
            stamp_path = state / f"{name}.start.json"
            stamp = _read_stamp(stamp_path)
            now = self._clock().timestamp()
            at = stamp.get("at")
            if (
                isinstance(at, float)
                and 0 <= now - at < config.start_grace_seconds
                and _alive(stamp.get("pid"))
            ):
                return "starting", "started less than the grace period ago"
            try:
                with (state / f"{name}.sender.log").open("ab") as log:
                    child = subprocess.Popen(
                        argv,
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=log,
                        cwd=state,
                        env=dict(environ),
                        start_new_session=True,
                    )
            except OSError as exc:
                return "unavailable", f"start failed: {type(exc).__name__}"
            self._children.append(child)
            _write_stamp(stamp_path, {"pid": child.pid, "at": now})
            return "started", f"pid {child.pid}"

    def _alarm(
        self,
        report: ModelOutboxReport,
        outbox: ModelOutbox,
        state: Path,
        config: ModelOutboxSenderEnsureConfig,
        environ: Mapping[str, str],
    ) -> ModelOutboxReport:
        if report.directory is None or not report.has_rows:
            return report
        now = self._clock()
        count, oldest = _count_and_oldest(Path(report.directory))
        if oldest is None:
            return report
        age = max(0, round(now.timestamp() - oldest))
        report = report.model_copy(update={"rows": count, "oldest_age_seconds": age})
        if age <= outbox.age_limit_seconds:
            return report
        ledger = config.ledger
        stamp_path = state / f"{outbox.name}.alarm.json"
        with _flock(state / f"{outbox.name}.alarm.lock") as mine:
            if not mine:
                return report.model_copy(update={"alarm": "already_written"})
            stamp = _read_stamp(stamp_path)
            tried, landed = stamp.get("tried"), stamp.get("landed")
            seconds = now.timestamp()
            if isinstance(landed, float) and seconds - landed < ledger.repeat_seconds:
                return report.model_copy(update={"alarm": "already_written"})
            pending = stamp.get("request_id")
            if (
                isinstance(tried, float)
                and pending
                and seconds - tried < ledger.retry_seconds
            ):
                return report.model_copy(update={"alarm": "failed"})
            # An unanswered attempt keeps its request id, so the ledger host lands the row once.
            request_id = (
                uuid.UUID(str(pending))
                if pending
                else request_id_for(
                    _NAMESPACE, f"{socket.gethostname()}|{outbox.name}|{seconds}"
                )
            )
            claim = {"tried": seconds, "request_id": str(request_id)}
            _write_stamp(stamp_path, claim)
            row = (
                f"{now.strftime('%Y-%m-%dT%H:%M:%SZ')} | STATUS | lane={ledger.lane} | "
                f"ticket={ledger.ticket} | outbox={outbox.name} | rows={count} | "
                f"oldest_age_s={age} | sender={report.sender} | Outbox {outbox.name} has unsent rows "
                f"whose oldest has waited more than {outbox.age_limit_seconds} seconds."
            )
            append = self._appender or self._bus_appender(config, environ)
            ok, detail = append(row, request_id)
            if not ok:
                return report.model_copy(update={"alarm": "failed", "detail": detail})
            _write_stamp(stamp_path, {"landed": seconds})
            return report.model_copy(update={"alarm": "written"})

    @staticmethod
    def _bus_appender(
        config: ModelOutboxSenderEnsureConfig, environ: Mapping[str, str]
    ) -> Appender:
        ledger = config.ledger
        values = dict(environ)
        # A hook's PATH need not hold the venv's scripts, so name the CLI beside this interpreter,
        # unless the host declares its own bus append command (which binds the lane and root).
        beside = Path(sys.executable).parent / "onex"
        if beside.is_file() and not values.get(HOST_BUS_APPEND_COMMAND_ENV, "").strip():
            values.setdefault(ledger.command_env, f"{beside} work-ledger")

        def append(row: str, request_id: uuid.UUID) -> tuple[bool, str]:
            return append_row_via_bus(
                row,
                lane=ledger.lane,
                request_id=request_id,
                command_env=ledger.command_env,
                environ=values,
                timeout_s=ledger.timeout_seconds,
            )

        return append
