# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_merged_running_count_effect``: print the merged-and-running count as JSON.

A thin entry: it binds the local-file sources the contract's ``runtime`` block declares into a container
and calls the handler. Nothing is written.
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.models.host_table import (
    ModelHostTableRequest,
    ModelHostTableResult,
)
from omnimarket.models.model_merged_running_count import (
    ModelMergedRunningCountResult,
    ModelMrcConfig,
    ModelMrcEvidenceRead,
)
from omnimarket.models.model_runtime_host_reads import ModelRuntimeHostReadOverlay
from omnimarket.nodes.node_host_table_compute.handlers.handler_host_table import (
    HandlerHostTable,
)
from omnimarket.nodes.node_merged_running_count_effect.handlers.handler_merged_running_count_effect import (
    HandlerMergedRunningCountEffect,
)
from omnimarket.nodes.node_merged_running_count_effect.models.model_merged_running_count_run import (
    ModelMergedRunningCountRunRequest,
)
from omnimarket.nodes.node_merged_running_count_effect.sources.source_deployed_provenance import (
    ModelProvenanceLabels,
    SourceDeployedProvenance,
)
from omnimarket.nodes.node_merged_running_count_effect.sources.source_lab_pass_receipts import (
    build_lab_pass_source,
)
from omnimarket.nodes.node_merged_running_count_effect.sources.source_local_files import (
    ModelSourceLabels,
    SourceLocalFiles,
)
from omnimarket.nodes.node_work_ledger_reader_effect.adapters.rows_read import (
    LedgerRowsUnreadableError,
    read_window_rows,
)
from omnimarket.protocols.protocol_merged_running_sources import (
    ProtocolMergedRunningSources,
)

OWN_CONTRACT = Path(__file__).resolve().parent / "contract.yaml"
# The reader the work ledger reader node's overlay names in moved_readers for this count.
LEDGER_READER = "merged-running-count"


class _LocalContainer:
    """The one service this entry binds: the local-file sources, keyed by their protocol."""

    def __init__(self, sources: SourceLocalFiles) -> None:
        self._sources = sources

    def get_service(self, key: Any) -> Any:
        if key is not ProtocolMergedRunningSources:
            raise LookupError(f"no service bound for {key!r}")
        return self._sources


def _required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SystemExit(f"REFUSED merged-running-count: {name} is not set")
    return value


def build_provenance_source(
    declared: dict[str, Any], environ: Any, home: Path, now: datetime
) -> tuple[SourceDeployedProvenance | None, str]:
    """The build-provenance reader from the contract's block and the overlay it names, or None and why not."""
    try:
        overlay = load_structured_overlay(
            declared["overlay_id"],
            ModelRuntimeHostReadOverlay,
            environ,
            file_env=declared["overlay_file_env"],
        )
    except NodeOverlayError as exc:
        return None, str(exc)[:200]
    return (
        SourceDeployedProvenance(
            overlay=overlay,
            labels=ModelProvenanceLabels(
                kind=declared["kind"],
                source_template=declared["source_template"],
                git_timeout_seconds=declared["git_timeout_seconds"],
            ),
            environ=environ,
            home=home,
            now=now,
        ),
        "",
    )


def read_host_table() -> ModelHostTableResult:
    return HandlerHostTable().handle(
        ModelHostTableRequest(table=resolve_lab_hosts_table(os.environ))
    )


def build_sources(
    now: datetime,
) -> SourceLocalFiles:
    rt = yaml.safe_load(OWN_CONTRACT.read_text(encoding="utf-8"))["runtime"]
    home = Path(_required_env(rt["home_env"]))
    labels = ModelSourceLabels.model_validate(rt["labels"])
    lab_pass, lab_pass_cause = build_lab_pass_source(rt["lab_pass"], os.environ)
    provenance, provenance_cause = build_provenance_source(
        rt["deployed_provenance"], os.environ, home, now
    )
    return SourceLocalFiles(
        lab_pass=lab_pass,
        lab_pass_cause=lab_pass_cause,
        provenance=provenance,
        provenance_cause=provenance_cause,
        watcher_state=Path(
            os.environ.get(rt["watcher_state_env"]) or home / rt["watcher_relpath"]
        ),
        ledger_rows=lambda: read_window_rows(
            LEDGER_READER, labels.ledger_archive_days * 24
        ),
        labels=labels,
        hosts=read_host_table,
        placement_read=home / rt["placement_read_relpath"],
        now=now,
    )


class MergedRunningCountReader:
    """The count as the floor reads it (``ProtocolMergedRunningCountReader``): the local-file sources, the handler, the count."""

    def read(
        self,
        now: datetime,
    ) -> ModelMergedRunningCountResult:
        try:
            sources = build_sources(now)
        except SystemExit as exc:
            raise RuntimeError(str(exc)) from exc
        container: Any = _LocalContainer(sources)
        run = HandlerMergedRunningCountEffect(container).handle(
            ModelMergedRunningCountRunRequest(now=now)
        )
        return run.count

    def read_evidence(
        self,
        now: datetime,
    ) -> ModelMrcEvidenceRead:
        """The evidence the count is computed from (``ProtocolMergedRunningEvidenceReader``): adoption rows and deploy receipts."""
        try:
            sources = build_sources(now)
        except SystemExit as exc:
            raise RuntimeError(str(exc)) from exc
        deployed = sources.read_deployed_evidence()
        return ModelMrcEvidenceRead(
            evidence=(*sources.read_evidence(), *deployed.evidence),
            unread_cause=deployed.unread_cause,
        )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="merged_running_count")
    ap.add_argument("--now", help="override the clock, UTC ISO (tests and replays)")
    ap.add_argument("--overlay", help="a YAML file holding a full ModelMrcConfig")
    ap.add_argument(
        "--snapshot",
        action="store_true",
        help="emit the count and its per-merge evidence from one source read",
    )
    args = ap.parse_args(argv)
    config = (
        ModelMrcConfig.model_validate(yaml.safe_load(Path(args.overlay).read_text()))
        if args.overlay
        else None
    )
    now = (
        datetime.fromisoformat(args.now.replace("Z", "+00:00")).astimezone(UTC)
        if args.now
        else None
    )
    now = now or datetime.now(UTC)
    container: Any = _LocalContainer(build_sources(now))
    handler = HandlerMergedRunningCountEffect(container)
    request = ModelMergedRunningCountRunRequest(now=now, config=config)
    try:
        result = handler.snapshot(request) if args.snapshot else handler.handle(request)
    except LedgerRowsUnreadableError as exc:
        raise SystemExit(f"REFUSED merged-running-count: {exc}") from exc
    sys.stdout.write(result.model_dump_json(indent=2) + "\n")
    return 0
