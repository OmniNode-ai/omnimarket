# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the files the request's settings name, decide, and put the verdict on the emission chain (OMN-24558).

A violation is a result the caller reads and a ``one_copy_violation`` failure on the chain. A source that cannot be read
is a ``referrers_unreadable`` failure and a raised :class:`OneCopyCheckError`, never a clean check. The decision and the
emission sink are resolved from the container.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import yaml
from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.handlers.emission_sink import ChainEmitter, ProtocolEmissionSink
from omnimarket.models.model_one_copy_check import (
    ModelOneCopyCheckRequest,
    ModelOneCopyCheckResult,
    ModelOneCopyCheckRunRequest,
    ModelReferrer,
    ModelReferrerSource,
)
from omnimarket.nodes.node_one_copy_check_effect.protocols.protocol_one_copy_decision import (
    ProtocolOneCopyDecision,
)

NODE_NAME = "node_one_copy_check_effect"
FAILURE_VIOLATION = "one_copy_violation"
FAILURE_UNREADABLE = "referrers_unreadable"
#: The container's keys for the two services, typed as Any because a protocol is not a concrete class.
DECISION_SERVICE: type[Any] = ProtocolOneCopyDecision
SINK_SERVICE: type[Any] = ProtocolEmissionSink


class OneCopyCheckError(RuntimeError):
    """The check could not read its referrers; ``code`` is the typed failure code emitted on the chain."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code


class HandlerOneCopyCheckEffect:
    """``handle(request) -> result`` over the real files."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container

    def handle(self, request: ModelOneCopyCheckRunRequest) -> ModelOneCopyCheckResult:
        decision: ProtocolOneCopyDecision = self._container.get_service(
            DECISION_SERVICE
        )
        sink: ProtocolEmissionSink = self._container.get_service(SINK_SERVICE)
        settings = request.settings
        as_of = request.as_of or datetime.now(UTC)
        chain = ChainEmitter(
            sink,
            node=NODE_NAME,
            piece=settings.emission_piece,
            backend="real",
            origin="probe",
        )
        chain.start()
        try:
            referrers = self.read(
                Path(request.registry_root), settings.referrer_sources
            )
        except OneCopyCheckError as exc:
            chain.failure(exc.code, str(exc))
            raise
        result = decision.handle(
            ModelOneCopyCheckRequest(
                as_of=as_of,
                behaviours=settings.behaviours,
                resources=settings.resources,
                referrers=referrers,
            )
        )
        if result.ok:
            chain.success(
                {
                    "behaviours": len(result.behaviours),
                    "resources": len(result.resources),
                }
            )
        else:
            codes = ",".join(sorted({finding.code for finding in result.findings}))
            chain.failure(
                FAILURE_VIOLATION, f"{len(result.findings)} findings: {codes}"
            )
        return result

    def read(
        self, root: Path, sources: Sequence[ModelReferrerSource]
    ) -> tuple[ModelReferrer, ...]:
        """Each source's file under ``root``; one that is missing or empty raises, never reads as clean."""
        return tuple(self._read_one(root, source) for source in sources)

    def _read_one(self, root: Path, source: ModelReferrerSource) -> ModelReferrer:
        try:
            text = (root / source.path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise self._unreadable(source, str(exc)) from None
        if source.yaml_key is not None:
            text = self._subtree(source, source.yaml_key, text)
        if not text.strip():
            raise self._unreadable(source, "the file is empty")
        return ModelReferrer(
            id=source.id,
            kind=source.kind,
            text=text,
            comment_prefixes=source.comment_prefixes,
        )

    def _subtree(self, source: ModelReferrerSource, yaml_key: str, text: str) -> str:
        """The subtree of a YAML file that the dotted ``yaml_key`` names, as YAML text."""
        try:
            node: object = yaml.safe_load(text)
        except yaml.YAMLError as exc:
            raise self._unreadable(source, f"not YAML: {exc}") from None
        for part in yaml_key.split("."):
            if not isinstance(node, dict) or part not in node:
                raise self._unreadable(source, f"key {yaml_key!r} is missing")
            node = node[part]
        # No line folding: a folded long value would split a marker across two lines.
        return yaml.safe_dump(node, width=1_000_000)

    def _unreadable(self, source: ModelReferrerSource, why: str) -> OneCopyCheckError:
        return OneCopyCheckError(
            FAILURE_UNREADABLE, f"source {source.id}: {source.path}: {why}"
        )
