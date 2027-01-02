# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Inventory every node contract and host unit, and what last ran each (OMN-24916)."""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml

from omnimarket.models.model_code_graph_inventory import (
    NO_EVIDENCE,
    EnumEvidenceSource,
    EnumInventoryKind,
    ModelCodeGraphInventoryCommand,
    ModelCodeGraphInventoryResult,
    ModelInventoryEvidenceText,
    ModelInventoryRow,
)
from omnimarket.nodes.node_code_graph_effect.adapters.repo_sources import GitRepoSource
from omnimarket.nodes.node_code_graph_effect.protocols import RepoSourceError

# A contract nested under a node's directory counts too, as a plain file listing does.
_CONTRACT_RE = re.compile(r"^src/(?:.*/)?nodes/(node_[^/]+)/(?:.*/)?contract\.yaml$")
_METADATA_RE = re.compile(r"^src/(?:.*/)?nodes/(node_[^/]+)/metadata\.yaml$")
_TIMESTAMP_RE = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z)")
# "dispatcher" is a wiring line, not a run.
_DISPATCH_RE = re.compile(r"\bdispatch(?:ed|ing)?\b", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[A-Za-z0-9_@-]+(?:\.[A-Za-z0-9_@-]+)*")
_TEMPLATE_SUFFIXES = (".j2", ".template", ".tmpl")
_UNIT_SUFFIXES = (
    (".timer", "host-timer"),
    (".service", "host-service"),
    (".plist", "launchd"),
)


class InventoryRootError(ValueError):
    """The repositories root holds no repository to list."""


@dataclass
class _Row:
    """One row before its evidence is read."""

    kind: EnumInventoryKind
    name: str
    repo: str
    path: str
    layer: str | None
    should_run: str
    topics: tuple[str, ...] = ()
    schedule_units: tuple[str, ...] = ()


class HandlerCodeGraphInventory:
    def handle(
        self, request: ModelCodeGraphInventoryCommand
    ) -> ModelCodeGraphInventoryResult:
        root = Path(request.repos_root)
        if not root.is_dir():
            raise InventoryRootError(f"repos root {root} is not a directory")
        repos = sorted(p.name for p in root.iterdir() if (p / ".git").exists())
        if not repos:
            raise InventoryRootError(f"no repositories with .git under {root}")
        repo_source = GitRepoSource(root, max_file_bytes=request.max_file_bytes)
        now = (request.now or datetime.now(UTC)).astimezone(UTC)
        cutoff = now - timedelta(days=request.window_days)
        rows: list[_Row] = []
        for repo in repos:
            snapshot = repo_source.snapshot(
                repo, request.ref, HandlerCodeGraphInventory._wanted
            )
            rows.extend(self._rows_for_repo(repo, snapshot.files))
        evidence_by_source: dict[
            EnumEvidenceSource, list[ModelInventoryEvidenceText]
        ] = {}
        for origin, paths in (
            (EnumEvidenceSource.DISPATCH, request.dispatch_logs),
            (EnumEvidenceSource.LOADED_UNIT, request.loaded_units),
            (EnumEvidenceSource.JOB_RECORD, request.job_records),
            (EnumEvidenceSource.LEDGER, request.ledgers),
        ):
            for path in paths:
                evidence_by_source.setdefault(origin, []).append(
                    ModelInventoryEvidenceText(
                        source=origin,
                        text=Path(path).read_text(encoding="utf-8"),
                        read_at=now,
                    )
                )
        unread = tuple(
            source for source in EnumEvidenceSource if source not in evidence_by_source
        )
        index = {
            source: HandlerCodeGraphInventory._index(
                source, evidence_by_source.get(source, []), now, cutoff
            )
            for source in EnumEvidenceSource
        }
        result_rows: list[ModelInventoryRow] = []
        for row in sorted(rows, key=lambda r: (r.kind.value, r.repo, r.path)):
            best: tuple[datetime, EnumEvidenceSource] | None = None
            for source, seen in index.items():
                for name in HandlerCodeGraphInventory._row_names(source, row):
                    moment = seen.get(name)
                    if moment is not None and (best is None or moment > best[0]):
                        best = (moment, source)
            if best is not None:
                last = f"{best[1].value}@{HandlerCodeGraphInventory._fmt(best[0])}"
            elif not unread:
                last = NO_EVIDENCE
            else:
                last = "unread:" + ",".join(source.value for source in unread)
            result_rows.append(
                ModelInventoryRow(
                    kind=row.kind,
                    name=row.name,
                    repo=row.repo,
                    path=row.path,
                    layer=row.layer,
                    should_run=row.should_run,
                    last_evidence=last,
                )
            )
        return ModelCodeGraphInventoryResult(
            rows=tuple(result_rows), unread_sources=unread
        )

    def _rows_for_repo(self, repo: str, files: dict[str, str]) -> list[_Row]:
        rows: list[_Row] = []
        metadata: dict[str, dict[str, object] | None] = {}
        for path, text in files.items():
            match = _METADATA_RE.match(path)
            if match:
                metadata[match.group(1)] = HandlerCodeGraphInventory._parse_yaml(text)
        for path, text in files.items():
            match = _CONTRACT_RE.match(path)
            if match:
                rows.append(
                    self._node_row(
                        repo, match.group(1), path, text, metadata.get(match.group(1))
                    )
                )
            elif HandlerCodeGraphInventory._unit_kind(path) is not None:
                rows.append(
                    _Row(
                        EnumInventoryKind.UNIT,
                        HandlerCodeGraphInventory._unit_name_from_path(path),
                        repo,
                        path,
                        None,
                        HandlerCodeGraphInventory._unit_kind(path)
                        or "nothing-declared",
                    )
                )
        return rows

    def _node_row(
        self, repo: str, name: str, path: str, text: str, meta: dict[str, object] | None
    ) -> _Row:
        data = HandlerCodeGraphInventory._parse_yaml(text)
        if data is None:
            return _Row(
                EnumInventoryKind.NODE,
                name,
                repo,
                path,
                HandlerCodeGraphInventory._layer(meta),
                "unreadable-contract",
            )
        layer = HandlerCodeGraphInventory._layer(
            data
        ) or HandlerCodeGraphInventory._layer(meta)
        units: list[str] = []
        for key, value in data.items():
            if isinstance(key, str) and key.endswith("schedule"):
                unit = HandlerCodeGraphInventory._unit_name(value)
                if unit and unit not in units:
                    units.append(unit)
        if units:
            row = _Row(
                EnumInventoryKind.NODE,
                name,
                repo,
                path,
                layer,
                "unit:" + ",".join(units),
            )
            row.schedule_units = tuple(units)
            return row
        topics: list[str] = []
        bus = data.get("event_bus")
        if isinstance(bus, dict):
            raw = bus.get("subscribe_topics")
            if isinstance(raw, list):
                topics = [item for item in raw if isinstance(item, str) and item]
        if topics:
            row = _Row(
                EnumInventoryKind.NODE,
                name,
                repo,
                path,
                layer,
                "dispatch:" + ",".join(topics),
            )
            row.topics = tuple(topics)
            return row
        return _Row(EnumInventoryKind.NODE, name, repo, path, layer, "nothing-declared")

    @staticmethod
    def _parse_yaml(text: str) -> dict[str, object] | None:
        try:
            data = yaml.safe_load(text)
        except yaml.YAMLError:
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _layer(data: dict[str, object] | None) -> str | None:
        if data is not None:
            value = data.get("layer")
            if isinstance(value, str) and value:
                return value
        return None

    @staticmethod
    def _unit_name(value: object) -> str | None:
        if isinstance(value, dict):
            name = value.get("unit_name")
            if isinstance(name, str) and name:
                return name
        return None

    @staticmethod
    def _wanted(path: str) -> bool:
        if _CONTRACT_RE.match(path) or _METADATA_RE.match(path):
            return True
        return HandlerCodeGraphInventory._unit_kind(path) is not None

    @staticmethod
    def _unit_kind(path: str) -> str | None:
        parts = path.split("/")
        if "tests" in parts[:-1]:
            return None
        name = parts[-1]
        for suffix in _TEMPLATE_SUFFIXES:
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
        for ext, kind in _UNIT_SUFFIXES:
            if name.endswith(ext):
                return kind
        return None

    @staticmethod
    def _unit_name_from_path(path: str) -> str:
        name = path.rsplit("/", 1)[-1]
        for suffix in _TEMPLATE_SUFFIXES:
            if name.endswith(suffix):
                return name[: -len(suffix)]
        return name

    @staticmethod
    def _names_in(line: str) -> set[str]:
        """Every whole name a line carries: each dotted token and each of its segments."""
        names: set[str] = set()
        for token in _TOKEN_RE.findall(line):
            names.add(token)
            names.update(token.split("."))
        return names

    @staticmethod
    def _ledger_names(line: str) -> set[str]:
        """The names a ledger row is from; a row that only mentions a name is not from it."""
        names: set[str] = set()
        if _TIMESTAMP_RE.match(line.strip()):
            for cell in line.split("|"):
                key, separator, value = cell.strip().partition("=")
                if separator and key in ("actor", "lane", "source"):
                    names |= HandlerCodeGraphInventory._names_in(value)
        return names

    @staticmethod
    def _index(
        source: EnumEvidenceSource,
        items: list[ModelInventoryEvidenceText],
        now: datetime,
        cutoff: datetime,
    ) -> dict[str, datetime]:
        """Each name one source's texts carry, with the newest time inside the window.

        Built once per source, so the cost does not grow with rows times lines.
        """
        seen: dict[str, datetime] = {}
        for item in items:
            for line in item.text.splitlines():
                if source is EnumEvidenceSource.LOADED_UNIT:
                    moment: datetime | None = item.read_at.astimezone(UTC)
                else:
                    moment = HandlerCodeGraphInventory._timestamp(line)
                if moment is None or not cutoff <= moment <= now:
                    continue
                if source is EnumEvidenceSource.DISPATCH and not _DISPATCH_RE.search(
                    line
                ):
                    continue
                is_ledger = source is EnumEvidenceSource.LEDGER
                for name in (
                    HandlerCodeGraphInventory._ledger_names(line)
                    if is_ledger
                    else HandlerCodeGraphInventory._names_in(line)
                ):
                    if name not in seen or moment > seen[name]:
                        seen[name] = moment
        return seen

    @staticmethod
    def _row_names(source: EnumEvidenceSource, row: _Row) -> tuple[str, ...]:
        """The names under which one source could show that this row ran."""
        is_node = row.kind is EnumInventoryKind.NODE
        if source is EnumEvidenceSource.DISPATCH:
            return (row.name, *row.topics) if is_node else ()
        if source is EnumEvidenceSource.LOADED_UNIT and is_node:
            return row.schedule_units
        return (row.name,)

    @staticmethod
    def _timestamp(text: str) -> datetime | None:
        match = _TIMESTAMP_RE.search(text)
        if not match:
            return None
        try:
            return datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=UTC
            )
        except ValueError:
            return None

    @staticmethod
    def _fmt(moment: datetime) -> str:
        return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def cli(self, argv: Sequence[str] | None = None) -> int:
        """Exit 0 on an answer, 1 on a failed one, 3 when there are no repositories."""
        parser = argparse.ArgumentParser(prog="code-graph-inventory")
        parser.add_argument("--repos-root", required=True)
        parser.add_argument("--ref", default="origin/HEAD")
        parser.add_argument("--now", type=datetime.fromisoformat)
        parser.add_argument("--window-days", type=int, required=True)
        parser.add_argument("--max-file-bytes", type=int, required=True)
        for option in ("--dispatch-log", "--loaded-units", "--job-records", "--ledger"):
            parser.add_argument(option, action="append", default=[])
        parser.add_argument("--count", choices=["nodes", "none"])
        parser.add_argument("--row")
        args = parser.parse_args(argv)
        request = ModelCodeGraphInventoryCommand(
            repos_root=args.repos_root,
            ref=args.ref,
            now=args.now,
            window_days=args.window_days,
            max_file_bytes=args.max_file_bytes,
            dispatch_logs=tuple(args.dispatch_log),
            loaded_units=tuple(args.loaded_units),
            job_records=tuple(args.job_records),
            ledgers=tuple(args.ledger),
        )
        try:
            result = self.handle(request)
        except InventoryRootError as exc:
            sys.stderr.write(f"inventory: {exc}\n")
            return 3
        except (RepoSourceError, OSError) as exc:
            sys.stderr.write(f"inventory: {exc}\n")
            return 1
        rows = result.rows
        nodes = sum(1 for r in rows if r.kind is EnumInventoryKind.NODE)
        unread = ",".join(s.value for s in result.unread_sources)
        if args.count == "nodes":
            sys.stdout.write(f"{nodes}\n")
            return 0
        if args.count == "none":
            if unread:
                sys.stderr.write(f"inventory: unread sources: {unread}\n")
                return 1
            sys.stdout.write(
                f"{sum(1 for r in rows if r.last_evidence == NO_EVIDENCE)}\n"
            )
            return 0
        selected = [r for r in rows if args.row in (None, r.name)]
        if args.row is not None and not selected:
            sys.stderr.write(f"inventory: no row named {args.row}\n")
            return 1
        for r in selected:
            sys.stdout.write(
                f"ROW kind={r.kind.value} name={r.name} repo={r.repo} "
                f"layer={r.layer or '-'} should_run={r.should_run} path={r.path} "
                f"last_evidence={r.last_evidence}\n"
            )
        if args.row is None:
            sys.stdout.write(
                f"INVENTORY rows={len(rows)} nodes={nodes} "
                f"units={len(rows) - nodes} unread={unread or '-'}\n"
            )
        return 0


if __name__ == "__main__":
    raise SystemExit(HandlerCodeGraphInventory().cli())
