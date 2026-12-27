# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One reading: copy the commit, index it with no network, return typed claims.

The result is evidence for a reader or another check. It is never a gate, and what
the graph could not settle is in ``unknowns`` with the reason.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from functools import partial
from itertools import starmap
from pathlib import Path
from typing import Any, Literal

from omnibase_core.container import ModelONEXContainer

from omnimarket.nodes.node_enola_graph_effect.adapters.enola_process import (
    EnolaFailedError,
    EnolaRefusedError,
    copy_commit,
    generate,
    lines_in_clone,
    read_text,
    resolve_commit,
    text_files,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.graph_facts import (
    CodeGraph,
    read_graph,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.graph_findings import (
    Mention,
    absent_uses,
    contract_handlers,
    dispatch_targets,
    index_mentions,
    lines_by_name,
    settle_against_users,
    untested_handlers,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.part_ranges import (
    part_reading,
)
from omnimarket.nodes.node_enola_graph_effect.handlers.signature_calls import (
    broken_callers,
)
from omnimarket.nodes.node_enola_graph_effect.models.model_enola_graph import (
    ModelEnolaCoverage,
    ModelEnolaFinding,
    ModelEnolaGraphRequest,
    ModelEnolaGraphResult,
    ModelEnolaRepo,
    ModelEnolaSettings,
)
from omnimarket.nodes.node_enola_graph_effect.protocols.protocol_enola_ports import (
    ProtocolEnolaPorts,
)

# The registry reads its key as a class, and a Protocol is one only to the interpreter.
PORTS_PROTOCOL: type[Any] = ProtocolEnolaPorts


def _mentions(
    tree: Path, output_dir: str, names: Collection[str]
) -> Mapping[str, tuple[Mention, ...]]:
    return index_mentions(text_files(tree, output_dir), names)


def _elsewhere(
    repos: tuple[ModelEnolaRepo, ...], timeout: int, names: Collection[str]
) -> Mapping[str, tuple[Mention, ...]]:
    found: dict[str, tuple[Mention, ...]] = {}
    for repo in repos:
        rows = lines_in_clone(repo, names, timeout)
        for name, places in lines_by_name(starmap(Mention, rows), names).items():
            found[name] = (*found.get(name, ()), *places)
    return found


def _limited(
    claims: Iterable[ModelEnolaFinding], limit: int
) -> tuple[tuple[ModelEnolaFinding, ...], dict[str, int]]:
    """At most ``limit`` of each type, and how many there were."""
    totals: dict[str, int] = defaultdict(int)
    kept = []
    for claim in sorted(claims, key=lambda c: (c.finding_type, c.file_path, c.line)):
        totals[claim.finding_type] += 1
        if totals[claim.finding_type] <= limit:
            kept.append(claim)
    return tuple(kept), dict(totals)


def _receipt(output: Path, settings: ModelEnolaSettings) -> dict[str, Any]:
    receipt: dict[str, Any] = json.loads(
        (output / "receipt.json").read_text(encoding="utf-8")
    )
    ran = (receipt.get("enola_version"), receipt.get("extractor_version"))
    pinned = (settings.release.version, settings.release.extractor_version)
    if ran != pinned:
        raise EnolaRefusedError(f"the graph was made by {ran}, the pin is {pinned}")
    return receipt


class HandlerEnolaGraph:
    """Reads one repository at one commit."""

    handler_type: Literal["node_handler"] = "node_handler"
    handler_category: Literal["effect"] = "effect"

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    @property
    def _ports(self) -> ProtocolEnolaPorts:
        ports: ProtocolEnolaPorts = self._container.get_service(PORTS_PROTOCOL)
        return ports

    def handle(self, request: ModelEnolaGraphRequest) -> ModelEnolaGraphResult:
        settings = self._ports.settings()
        started = time.monotonic()
        failure: Literal["refused", "failed"]
        try:
            repo = next((r for r in settings.repos if r.name == request.repo), None)
            if repo is None:
                raise EnolaRefusedError(f"{request.repo} is not a declared repository")
            Path(settings.work_dir).mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=settings.work_dir) as work:
                result = self._read(settings, repo, request, Path(work))
        except EnolaRefusedError as exc:
            failure, reason = "refused", str(exc)
        except (EnolaFailedError, OSError, ValueError, subprocess.SubprocessError) as e:
            failure, reason = "failed", f"{type(e).__name__}: {e}"
        else:
            return result.model_copy(
                update={"seconds": round(time.monotonic() - started, 1)}
            )
        return ModelEnolaGraphResult(
            correlation_id=request.correlation_id,
            status=failure,
            reason=reason,
            repo=request.repo,
            seconds=round(time.monotonic() - started, 1),
        )

    def _graph(
        self, settings: ModelEnolaSettings, repo: ModelEnolaRepo, sha: str, work: Path
    ) -> tuple[Path, CodeGraph, dict[str, Any]]:
        tree = work / sha / repo.name
        copy_commit(repo, sha, tree, settings.limits.timeout_seconds)
        output = generate(settings, tree, work / "home", self._ports.run)
        receipt = _receipt(output, settings)
        with (output / "facts.jsonl").open(encoding="utf-8") as lines:
            return tree, read_graph(lines), receipt

    def _read(
        self,
        settings: ModelEnolaSettings,
        repo: ModelEnolaRepo,
        request: ModelEnolaGraphRequest,
        work: Path,
    ) -> ModelEnolaGraphResult:
        limits = settings.limits
        sha = resolve_commit(repo, request.ref, limits.timeout_seconds)
        base_sha = None
        if request.base is not None:
            base_sha = resolve_commit(repo, request.base, limits.timeout_seconds)
        tree, graph, receipt = self._graph(settings, repo, sha, work)
        if not graph.symbols:
            raise EnolaFailedError("the graph holds no symbol")
        read = partial(read_text, tree)
        mentions = partial(_mentions, tree, settings.release.output_dir)
        claims = [
            *contract_handlers(graph, repo, read),
            *settle_against_users(
                absent_uses(graph, repo, mentions),
                partial(
                    _elsewhere,
                    tuple(r for r in settings.repos if r.name in repo.used_by),
                    limits.timeout_seconds,
                ),
            ),
            *untested_handlers(graph, repo, mentions),
            *dispatch_targets(graph, repo),
        ]
        if base_sha is not None:
            base_tree, base, _ = self._graph(settings, repo, base_sha, work)
            claims += broken_callers(
                base, graph, repo, partial(read_text, base_tree), read
            )
        findings, totals = _limited(
            (c for c in claims if c.unknown_reason is None), limits.max_findings
        )
        unknowns, unknown_totals = _limited(
            (c for c in claims if c.unknown_reason is not None), limits.max_unknowns
        )
        parts = None
        if request.part_files:
            parts = part_reading(
                graph,
                repo,
                sha,
                request.part_files,
                {r.root_package for r in settings.repos},
                read,
            )
        quality = receipt.get("quality") or {}
        return ModelEnolaGraphResult(
            correlation_id=request.correlation_id,
            status="completed",
            repo=repo.name,
            sha=sha,
            base_sha=base_sha,
            tool_version=settings.release.version,
            extractor_version=settings.release.extractor_version,
            binary_sha256=settings.release.binary_sha256,
            snapshot_id=str(receipt.get("snapshot_id") or ""),
            coverage=ModelEnolaCoverage(
                facts=graph.fact_count,
                symbols=len(graph.symbols),
                contracts_with_handlers=len({r.contract for r in graph.handler_refs}),
                handler_references=len(graph.handler_refs),
                handler_references_resolved=sum(
                    ref.target is not None for ref in graph.handler_refs
                ),
                dispatch_tables=graph.dispatch_tables,
                files_seen=int(quality.get("files_seen") or 0),
                files_parsed=int(quality.get("files_parsed") or 0),
            ),
            totals=totals,
            unknown_totals=unknown_totals,
            findings=findings,
            unknowns=unknowns,
            part_reading=parts,
        )
