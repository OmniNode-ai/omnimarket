# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The reader run: every listed reader command, started with no ledger file (OMN-27896, AC14).

``handle(ModelReaderRunRequest) -> ModelReaderRunResult``. The census counts files that name or open the ledger
file; it never runs one. This run starts every reader command the overlay lists for a repository with each path
variable naming a file that does not exist, and is red when a command ends with a file or attribute error, exits
outside its accepted codes, runs past its time or cannot start, answers no row, answers none newer than the
overlay's age bound, or when a counted runtime opener has no listed command. A run lists at least one lane placement
up to its brief check. Each run is one chain under the emission contract.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.emission_sink import (
    ChainEmitter,
    InMemoryEmissionSink,
    ProtocolEmissionSink,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.handlers.classify import (
    executable_hits,
    is_runtime,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.models import (
    EnumReaderState,
    ModelCensusOverlay,
    ModelReaderCommand,
    ModelReaderCommandResult,
    ModelReaderProcessOutcome,
    ModelReaderRunRequest,
    ModelReaderRunResult,
    ModelReaderRunSettings,
)
from omnimarket.nodes.node_work_ledger_file_census_effect.protocols import (
    ProtocolReaderClock,
    ProtocolReaderProcess,
    ProtocolRepositorySource,
)

NODE_NAME = "node_work_ledger_file_census_effect"
PIECE = 6
_STATE_CODES = (
    (EnumReaderState.FILE_ERROR, "reader-file-error"),
    (EnumReaderState.ATTRIBUTE_ERROR, "reader-attribute-error"),
    (EnumReaderState.FAILED_EXIT, "reader-failed"),
    (EnumReaderState.TIMED_OUT, "reader-timeout"),
    (EnumReaderState.NOT_STARTED, "reader-not-started"),
    (EnumReaderState.NO_ROW, "reader-no-row"),
    (EnumReaderState.STALE_ROW, "reader-stale-row"),
)
_DETAIL = 200


def _matching_line(patterns: tuple[str, ...], text: str) -> str | None:
    for line in text.splitlines():
        if any(re.search(pattern, line) for pattern in patterns):
            return line.strip()[:_DETAIL]
    return None


class HandlerReaderRun:
    def __init__(self, container: ModelONEXContainer) -> None:
        # the ports are resolved when a run is handled, so the runtime can construct the handler from the container alone
        self._container = container

    def _port(self, protocol: type[Any]) -> Any:
        return self._container.get_service(protocol)

    def handle(self, request: ModelReaderRunRequest) -> ModelReaderRunResult:
        overlay: ModelCensusOverlay = self._port(ModelCensusOverlay)
        source: ProtocolRepositorySource = self._port(ProtocolRepositorySource)
        process: ProtocolReaderProcess = self._port(ProtocolReaderProcess)
        sink: ProtocolEmissionSink = self._port(ProtocolEmissionSink)
        clock: ProtocolReaderClock = self._port(ProtocolReaderClock)
        chain = ChainEmitter(
            sink,
            node=NODE_NAME,
            piece=PIECE,
            origin="probe",
            clock=clock.now,
            correlation_id=request.correlation_id,
            backend="in_memory" if isinstance(sink, InMemoryEmissionSink) else "real",
        )
        chain.start()
        registered = {r.name: r for r in overlay.repositories}
        wanted = request.repositories or tuple(registered)
        commands: list[ModelReaderCommandResult] = []
        uncovered: list[str] = []
        absent: list[str] = []
        unreadable: list[str] = []
        failure: tuple[str, str] | None = None
        unknown = [name for name in wanted if name not in registered]
        settings = overlay.reader_run
        if unknown:
            failure = ("repository-not-registered", ",".join(unknown))
        elif settings is None:
            failure = ("reader-run-not-configured", "the overlay has no reader_run")
        else:
            placement = False
            for name in wanted:
                listed = registered[name].reader_commands
                try:
                    if not source.present(name):
                        absent.append(name)
                        continue
                    openers = self._openers(overlay, source, name)
                except OSError:
                    unreadable.append(name)
                    continue
                covered = {path for command in listed for path in command.covers}
                uncovered.extend(f"{name}:{p}" for p in openers if p not in covered)
                for command in listed:
                    placement = placement or command.placement
                    outcome = process.run(
                        name,
                        command.argv,
                        overlay.path_variables,
                        command.timeout_seconds,
                    )
                    commands.append(
                        self._result(name, command, settings, outcome, clock.now())
                    )
            # an absent repository passes the census, but its listed readers were never started
            unstarted = [n for n in absent if registered[n].reader_commands]
            failure = self._verdict(
                commands, uncovered, unstarted, unreadable, placement
            )
        if failure is None:
            chain.success({"commands": len(commands)})
        else:
            chain.failure(*failure)
        return ModelReaderRunResult(
            correlation_id=request.correlation_id,
            passed=failure is None,
            commands=tuple(commands),
            uncovered=tuple(uncovered),
            absent_repositories=tuple(absent),
            failure_code=None if failure is None else failure[0],
            failure_detail="" if failure is None else failure[1][:300],
        )

    def _openers(
        self,
        overlay: ModelCensusOverlay,
        source: ProtocolRepositorySource,
        repository: str,
    ) -> list[str]:
        """The runtime files the census counts as readers or writers, in path order."""
        tokens = (*overlay.names, *overlay.path_variables)
        found: list[str] = []
        for path in sorted(source.candidates(repository, tokens)):
            if not is_runtime(path, overlay):
                continue
            text = source.read(repository, path)
            if text is not None and executable_hits(path, text, overlay):
                found.append(path)
        return found

    def _result(
        self,
        repository: str,
        command: ModelReaderCommand,
        settings: ModelReaderRunSettings,
        outcome: ModelReaderProcessOutcome,
        now: datetime,
    ) -> ModelReaderCommandResult:
        state, detail, rows, newest = self._judge(outcome, command, settings, now)
        return ModelReaderCommandResult(
            repository=repository,
            name=command.name,
            state=state,
            exit_code=outcome.exit_code,
            rows=rows,
            newest_row=newest,
            detail=detail,
        )

    def _judge(
        self,
        outcome: ModelReaderProcessOutcome,
        command: ModelReaderCommand,
        settings: ModelReaderRunSettings,
        now: datetime,
    ) -> tuple[EnumReaderState, str, int, str | None]:
        if not outcome.started:
            return EnumReaderState.NOT_STARTED, outcome.stderr[:_DETAIL], 0, None
        if outcome.timed_out:
            return EnumReaderState.TIMED_OUT, "", 0, None
        failed = outcome.exit_code not in command.ok_exit_codes
        # an answered row may quote an error, so stdout is judged only when the command failed
        said = outcome.stderr + ("\n" + outcome.stdout if failed else "")
        for state, patterns in (
            (EnumReaderState.ATTRIBUTE_ERROR, settings.attribute_error_patterns),
            (EnumReaderState.FILE_ERROR, settings.file_error_patterns),
        ):
            line = _matching_line(patterns, said)
            if line is not None:
                return state, line, 0, None
        if failed:
            tail = outcome.stderr.strip().splitlines()
            detail = tail[-1][:_DETAIL] if tail else ""
            return EnumReaderState.FAILED_EXIT, detail, 0, None
        stamps: list[tuple[datetime, str]] = []
        for match in re.finditer(
            settings.row_stamp_pattern, outcome.stdout, re.MULTILINE
        ):
            try:
                stamp = datetime.fromisoformat(match.group(1))
            except ValueError:
                continue
            if stamp.tzinfo is not None:
                stamps.append((stamp, match.group(1)))
        if not stamps:
            return EnumReaderState.NO_ROW, "", 0, None
        newest, text = max(stamps)
        if now - newest > timedelta(hours=settings.max_row_age_hours):
            return EnumReaderState.STALE_ROW, "", len(stamps), text
        return EnumReaderState.OK, "", len(stamps), text

    def _verdict(
        self,
        commands: list[ModelReaderCommandResult],
        uncovered: list[str],
        unstarted: list[str],
        unreadable: list[str],
        placement: bool,
    ) -> tuple[str, str] | None:
        if unstarted:
            return "repo-absent", ",".join(unstarted)
        if unreadable:
            return "repo-unreadable", ",".join(unreadable)
        if not commands:
            return "no-reader-command", "no reader command is listed"
        if not placement:
            return "placement-missing", "no listed command is a lane placement"
        for state, code in _STATE_CODES:
            red = [f"{c.repository}:{c.name}" for c in commands if c.state is state]
            if red:
                return code, ",".join(red)
        if uncovered:
            return "uncovered-opener", ",".join(uncovered)
        return None
