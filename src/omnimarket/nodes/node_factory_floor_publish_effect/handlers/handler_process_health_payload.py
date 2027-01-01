# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Keep range observations off every floor refresh without discarding them.

Small series retain their existing wire format. A large series is represented by
its daily values and summaries, plus a separate gzip file containing the entire
original document. Only the detailed Process page downloads that file. The source
and summary bounds are declared in the publishing node's contract.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Mapping
from datetime import datetime
from functools import cache
from pathlib import Path

import yaml

from omnimarket.handlers.floor_projection import load_bundle, projection_payload
from omnimarket.nodes.node_factory_floor_publish_effect.models.model_process_health_payload import (
    ModelProcessHealthPayloadPolicy,
    ModelProcessHealthPayloadRequest,
    ModelProcessHealthPayloadResult,
)


@cache
def load_payload_policy() -> ModelProcessHealthPayloadPolicy:
    path = Path(__file__).resolve().parents[1] / "contract.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    return ModelProcessHealthPayloadPolicy.model_validate(
        document["runtime"]["process_health_payload"]
    )


def process_health_path(home: Path, env: Mapping[str, str]) -> Path:
    """Follow the writer's configured destination even if a registry copy still exists."""
    policy = load_payload_policy()
    if output := env.get(policy.output_env):
        return Path(output)
    if state := env.get(policy.state_dir_env):
        return Path(state) / policy.state_relpath
    return home / policy.registry_relpath


def unread_document(reason: str) -> bytes:
    """What is served in place of a series that cannot be read, so the served copy never stays as the last value."""
    return json.dumps(
        {"schema_version": 1, "unread": reason}, separators=(",", ":")
    ).encode()


class HandlerProcessHealthPayload:
    """Read once, cap allocation, and produce the two representations together.

    With a ``bundle_path`` the series is the process_health bus projection (OMN-23391); without one it is the writer's
    file, which the writer's own freshness gate reads.
    """

    def handle(
        self, request: ModelProcessHealthPayloadRequest
    ) -> ModelProcessHealthPayloadResult:
        if request.bundle_path:
            return self._from_projection(request)
        return self._from_file(request)

    def _from_projection(
        self, request: ModelProcessHealthPayloadRequest
    ) -> ModelProcessHealthPayloadResult:
        policy = load_payload_policy()

        def unread(reason: str) -> ModelProcessHealthPayloadResult:
            return ModelProcessHealthPayloadResult(reason=reason, source="projection")

        if request.now is None:
            return unread("the reading has no time to age the projection against")
        bundle = load_bundle(Path(request.bundle_path))
        read = projection_payload(bundle, policy.projection, request.now)
        if read.payload is None or read.as_of is None or bundle is None:
            return unread(read.reason)
        record = read.payload
        if (
            not isinstance(record.get("generated_at"), str)
            or not isinstance(record.get("days"), list)
            or not isinstance(record.get("summary"), dict)
        ):
            return unread("not a process-health series")
        document = {
            **record,
            "max_age_s": bundle.entries[policy.projection].max_age_s,
        }
        # The range observations are over a broker record, so the projection does not carry them. The writer's file adds
        # them only when it is the same build as the publication; it never stands in for the summary.
        detail = None
        if Path(request.source_path).is_file():
            local = self._from_file(request)
            if local.detail is not None and local.generated_at == read.as_of:
                detail = local.detail
                document["detail_file"] = policy.detail_file
        summary = json.dumps(document, separators=(",", ":")).encode()
        if len(summary) > policy.max_summary_bytes:
            return unread("process-health summary exceeds its byte limit")
        return ModelProcessHealthPayloadResult(
            summary=summary,
            generated_at=read.as_of,
            detail=detail,
            detail_file=policy.detail_file if detail is not None else "",
            source="projection",
        )

    def _from_file(
        self, request: ModelProcessHealthPayloadRequest
    ) -> ModelProcessHealthPayloadResult:
        policy = load_payload_policy()
        path = Path(request.source_path)
        try:
            if path.stat().st_size > policy.max_source_bytes:
                return ModelProcessHealthPayloadResult(
                    reason="process-health source exceeds its byte limit"
                )
            with path.open("rb") as source:
                raw = source.read(policy.max_source_bytes + 1)
            if len(raw) > policy.max_source_bytes:
                return ModelProcessHealthPayloadResult(
                    reason="process-health source exceeds its byte limit"
                )
            record = json.loads(raw)
        except OSError as exc:
            return ModelProcessHealthPayloadResult(
                reason=f"not readable ({type(exc).__name__})"
            )
        except ValueError:
            return ModelProcessHealthPayloadResult(reason="not JSON")
        if (
            not isinstance(record, dict)
            or not isinstance(record.get("generated_at"), str)
            or not isinstance(record.get("days"), list)
            or not isinstance(record.get("summary"), dict)
        ):
            return ModelProcessHealthPayloadResult(reason="not a process-health series")
        try:
            generated_at = datetime.fromisoformat(record["generated_at"])
            if generated_at.tzinfo is None:
                raise ValueError("missing time zone")
        except ValueError:
            return ModelProcessHealthPayloadResult(
                reason="invalid process-health generated_at"
            )
        if len(raw) <= policy.max_summary_bytes:
            return ModelProcessHealthPayloadResult(
                summary=raw, generated_at=generated_at
            )
        if not isinstance(record.get("range_overlay"), dict):
            return ModelProcessHealthPayloadResult(
                reason="large process-health series has no range overlay"
            )
        summary = {
            key: value for key, value in record.items() if key != "range_overlay"
        }
        summary["detail_file"] = policy.detail_file
        summary_bytes = json.dumps(summary, separators=(",", ":")).encode()
        if len(summary_bytes) > policy.max_summary_bytes:
            return ModelProcessHealthPayloadResult(
                reason="process-health summary exceeds its byte limit"
            )
        detail = gzip.compress(
            json.dumps(record, separators=(",", ":")).encode(), compresslevel=6, mtime=0
        )
        return ModelProcessHealthPayloadResult(
            summary=summary_bytes,
            generated_at=generated_at,
            detail=detail,
            detail_file=policy.detail_file,
        )
