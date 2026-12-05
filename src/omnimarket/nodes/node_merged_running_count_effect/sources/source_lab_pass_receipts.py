# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Evidence kind deployed: the dev lane's lab-pass receipt for the delivered sha, read from the lane-health projection.

The receipt is written by the lab-pass emitter as an Actions artifact and as the event node_projection_lab_lane_health
folds onto the lane's row (``receipt_sha``, ``receipt_result``). The projection API serves that row; this reader asks
it and names a PASS receipt of the declared lane as evidence for the declared runtime-served repositories. The
address the projection is served at and the lane whose receipt counts are deployment facts, so they are the
overlay's (``lab_pass_receipts``), not this code's and not the environment's. A FAIL receipt, another lane's
receipt or a row with no sha is no evidence. A projection that cannot be read is unread, which the caller
reports as unread and not as no evidence.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.models.model_merged_running_count import (
    ModelMrcEvidence,
    ModelMrcEvidenceRead,
)
from omnimarket.nodes.node_merged_running_count_effect.models.model_lab_pass_receipts_overlay import (
    ModelLabPassReceiptsOverlay,
)


class ModelLabPassLabels(BaseModel):
    """The lane, repositories, evidence labels and result word of the receipt: the lane id is the overlay's."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1)
    repos: tuple[str, ...] = Field(min_length=1)
    kind: str = Field(min_length=1)
    source: str = Field(min_length=1)
    pass_result: str = Field(min_length=1)
    timeout_seconds: int = Field(default=10, gt=0)


def build_lab_pass_source(
    declared: dict[str, Any],
    environ: Mapping[str, str],
    fetch: Callable[[str], str] | None = None,
) -> tuple[SourceLabPassReceipts | None, str]:
    """The reader from the effect contract's ``lab_pass`` block and the overlay it names, or None and why it cannot be built."""
    try:
        overlay = load_structured_overlay(
            declared["overlay_id"],
            ModelLabPassReceiptsOverlay,
            environ,
            file_env=declared["overlay_file_env"],
        )
    except NodeOverlayError as exc:
        return None, str(exc)[:200]
    labels = dict(declared["labels"])
    labels["source"] = labels.pop("source_template").format(lane=overlay.lane)
    return SourceLabPassReceipts(
        url=overlay.receipts_url,
        labels=ModelLabPassLabels.model_validate({**labels, "lane": overlay.lane}),
        fetch=fetch,
    ), ""


async def _get(url: str, timeout_seconds: int) -> str:
    """Read through the infrastructure transport, which owns the HTTP client lifecycle."""
    # Imported here: the infrastructure package is heavy and a test with an injected fetch never needs it.
    from omnibase_infra.errors import InfraUnavailableError
    from omnibase_infra.gateway.client.gateway_transport_httpx import (
        GatewayTransportHttpx,
    )

    transport = GatewayTransportHttpx(timeout_seconds=timeout_seconds)
    try:
        response = await transport.get(url)
    except InfraUnavailableError as exc:
        raise OSError(str(exc)) from exc
    if not 200 <= response.status < 300:
        raise OSError(f"projection answered HTTP {response.status}")
    return await response.text()


def _http_get(url: str, timeout_seconds: int) -> str:
    # A worker thread owns the loop: the caller may already run inside one.
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(_get(url, timeout_seconds))).result()


class SourceLabPassReceipts:
    """Reads the lane-health projection and yields the declared lane's PASS receipt as deployed evidence."""

    def __init__(
        self,
        *,
        url: str,
        labels: ModelLabPassLabels,
        fetch: Callable[[str], str] | None = None,
    ) -> None:
        self._url = url
        self._labels = labels
        self._fetch = fetch or (lambda u: _http_get(u, labels.timeout_seconds))

    def read(self) -> ModelMrcEvidenceRead:
        try:
            document: dict[str, Any] = json.loads(self._fetch(self._url))
            rows: list[dict[str, Any]] = document["rows"]
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return ModelMrcEvidenceRead(
                unread_cause=f"lab-pass receipt projection unreadable: {exc}"
            )
        found: list[ModelMrcEvidence] = []
        for row in rows:
            sha = str(row.get("receipt_sha") or "")
            if (
                row.get("lane") != self._labels.lane
                or not sha
                or row.get("receipt_result") != self._labels.pass_result
            ):
                continue
            observed = datetime.fromisoformat(str(row["receipt_observed_at"]))
            found.extend(
                ModelMrcEvidence(
                    repo=repo,
                    kind=self._labels.kind,
                    source=self._labels.source,
                    merge_sha=sha,
                    observed_at=observed,
                )
                for repo in self._labels.repos
            )
        return ModelMrcEvidenceRead(evidence=tuple(found))
