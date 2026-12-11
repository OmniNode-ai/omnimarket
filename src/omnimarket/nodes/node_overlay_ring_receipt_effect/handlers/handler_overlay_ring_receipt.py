# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ring host's receipt writer (OMN-27316 AC3).

When the ring host's snapshot of a ringed overlay holds a digest no receipt names yet, run a placement probe over that
document, then a lab-run against that digest, and publish one receipt on the declared topic: a pass only when both passed,
else a refusal naming the first error. A host that is not the overlay's ring host writes nothing.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any, Protocol

import yaml
from pydantic import ValidationError

from omnimarket.handlers.overlay_store.snapshot_root import (
    FileOverlaySnapshot,
    OverlaySnapshotError,
)
from omnimarket.models.overlay_keys import ModelLabHostsTable
from omnimarket.models.overlay_store import (
    ModelOverlayRingProbeRequest,
    ModelOverlayRingProbeResult,
    ModelOverlayRingReceipt,
)

NODE = "node_overlay_ring_receipt_effect"


class RingProbeError(RuntimeError):
    """A probe or lab-run failed; its text is the refusal's error."""


class ProtocolRingPlacementProbe(Protocol):
    async def probe(self, document: Mapping[str, Any]) -> None: ...


class ProtocolRingLabRun(Protocol):
    async def run(
        self, overlay_id: str, digest: str, document: Mapping[str, Any]
    ) -> None: ...


class ProtocolRingReceiptLog(Protocol):
    async def recorded(self, overlay_id: str, digest: str) -> bool: ...


class ProtocolRingReceiptPublisher(Protocol):
    async def publish(self, topic: str, receipt: ModelOverlayRingReceipt) -> None: ...


def _contract() -> dict[str, Any]:
    text = (
        resources.files(f"omnimarket.nodes.{NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return dict(yaml.safe_load(text))


def ring_receipt_topic() -> str:
    """The one topic this node's contract declares for receipts."""
    topics: list[str] = _contract()["event_bus"]["publish_topics"]
    return topics[0]


class LabHostTablePlacementProbe:
    """The placement probe for the lab host table: the candidate must load the way the lab runner loads it.

    A row with no target (the 00:52Z stub rows) fails validation here, as it crashed the runner's loader."""

    async def probe(self, document: Mapping[str, Any]) -> None:
        try:
            table = ModelLabHostsTable.model_validate(dict(document))
        except ValidationError as exc:
            first = exc.errors()[0]
            where = ".".join(str(p) for p in first["loc"])
            raise RingProbeError(
                f"placement probe: the host table does not load: {where}: {first['msg']}"
            ) from None
        if not any(h.available and (h.cap or 0) > 0 for h in table.hosts):
            raise RingProbeError(
                "placement probe: no available host with a capacity above 0"
            )


class SubprocessRingLabRun:
    """Runs the contract's lab-run command with the candidate document as the host table it loads."""

    def __init__(
        self,
        argv: tuple[str, ...],
        timeout_s: float,
        *,
        repo: str,
        command: tuple[str, ...],
        sha: Callable[[], str],
    ) -> None:
        self._argv = argv
        self._timeout_s = timeout_s
        self._repo = repo
        self._command = command
        self._sha = sha

    async def run(
        self, overlay_id: str, digest: str, document: Mapping[str, Any]
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="ring-receipt-") as tmp:
            table = Path(tmp) / f"{overlay_id}.json"
            table.write_text(json.dumps(dict(document)), encoding="utf-8")
            env = {
                **os.environ,
                "ONEX_LAB_RUN_HOSTS": str(table),
                "ONEX_RING_DIGEST": digest,
            }
            proc = await asyncio.create_subprocess_exec(
                *self._argv,
                "--repo",
                self._repo,
                "--sha",
                self._sha(),
                "--",
                *self._command,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            try:
                out, _ = await asyncio.wait_for(proc.communicate(), self._timeout_s)
            except TimeoutError:
                proc.kill()
                await proc.wait()
                raise RingProbeError(
                    f"lab-run: no answer in {self._timeout_s:g} s"
                ) from None
        if proc.returncode != 0:
            tail = out.decode("utf-8", "replace").strip()[-400:]
            raise RingProbeError(f"lab-run: exit {proc.returncode}: {tail}")


def lab_run_from_contract(env: Mapping[str, str]) -> SubprocessRingLabRun:
    """The contract's lab-run command, run at the head of the contract's ref in this host's clone of the repository."""
    block = _contract()["ring_lab_run"]
    repo: str = block["repo"]
    clone = Path(env["OMNI_HOME"]) / repo.rsplit("/", 1)[-1]

    def head() -> str:
        found = subprocess.run(
            ["git", "-C", str(clone), "rev-parse", block["ref"]],
            capture_output=True,
            text=True,
            check=False,
        )
        if found.returncode != 0:
            raise RingProbeError(
                f"lab-run: no {block['ref']} in {clone}: {found.stderr.strip()}"
            )
        return found.stdout.strip()

    return SubprocessRingLabRun(
        tuple(block["argv"]),
        float(block["timeout_s"]),
        repo=repo,
        command=tuple(block["command"]),
        sha=head,
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


class HandlerOverlayRingReceiptWrite:
    """Probe, lab-run and publish one receipt for the ring host's current digest of an overlay."""

    def __init__(
        self,
        *,
        host: str,
        snapshot: FileOverlaySnapshot,
        ring_hosts: Mapping[str, str],
        placement_probe: ProtocolRingPlacementProbe,
        lab_run: ProtocolRingLabRun,
        receipt_log: ProtocolRingReceiptLog,
        publisher: ProtocolRingReceiptPublisher,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._host = host
        self._snapshot = snapshot
        self._ring_hosts = ring_hosts
        self._probe = placement_probe
        self._lab_run = lab_run
        self._log = receipt_log
        self._publisher = publisher
        self._clock = clock

    async def handle(
        self, request: ModelOverlayRingProbeRequest
    ) -> ModelOverlayRingProbeResult:
        overlay_id = request.overlay_id
        ring = self._ring_hosts.get(overlay_id)
        if ring is None or ring != self._host:
            return ModelOverlayRingProbeResult(
                overlay_id=overlay_id,
                skipped=f"{self._host} is not the ring host of {overlay_id}",
            )
        try:
            digest = self._snapshot.read_stamp(overlay_id).digest
            document = self._snapshot.read_document(overlay_id)
        except OverlaySnapshotError as exc:
            return ModelOverlayRingProbeResult(
                overlay_id=overlay_id, skipped=f"no snapshot to probe: {exc}"
            )
        if await self._log.recorded(overlay_id, digest):
            return ModelOverlayRingProbeResult(
                overlay_id=overlay_id,
                skipped=f"{digest[:12]} already has a receipt",
            )
        error: str | None = None
        try:
            await self._probe.probe(document)
            await self._lab_run.run(overlay_id, digest, document)
        except RingProbeError as exc:
            error = str(exc)
        except (
            Exception
        ) as exc:  # any failure to prove the digest is a refusal, never a pass
            error = f"{type(exc).__name__}: {exc}"
        receipt = ModelOverlayRingReceipt(
            overlay_id=overlay_id,
            digest=digest,
            ring_host=self._host,
            passed=error is None,
            error=error,
            probed_at=self._clock(),
        )
        await self._publisher.publish(ring_receipt_topic(), receipt)
        return ModelOverlayRingProbeResult(overlay_id=overlay_id, receipt=receipt)


__all__ = [
    "HandlerOverlayRingReceiptWrite",
    "LabHostTablePlacementProbe",
    "ProtocolRingLabRun",
    "ProtocolRingPlacementProbe",
    "ProtocolRingReceiptLog",
    "ProtocolRingReceiptPublisher",
    "RingProbeError",
    "SubprocessRingLabRun",
    "lab_run_from_contract",
    "ring_receipt_topic",
]
