# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer's runtime receipts from the dev build that is running (OMN-28273).

The running build says which omnimarket commit it holds: the one ready runtime pod's image tag ends in it, and the
rollout node records whether that tag's roll passed. Both are read at each call, and the commit must be held by the
omnimarket clone; then one ``deploy_agent_instance`` receipt names the full commit. No receipt is made for any other
repository, because none is read. The settings are the ``deploy_agent`` block of the settings store's record the
node's contract names, from the declared store, else from the host's copy refreshed within its keep-list bound.

A source that was read and proves nothing gives ``()``; one that could not be read gives ``None``. Both say why in
``unread_cause``.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env
from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.image_tag_commit import commit_of_tag
from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError
from omnimarket.handlers.ledger_rows_via_node import read_ledger_rows_range_via_node
from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    load_store_setting,
)
from omnimarket.handlers.overlay_store.overlay_errors import NodeOverlayError
from omnimarket.handlers.overlay_store.snapshot_document import (
    StoreSnapshotUnusableError,
    read_fresh_snapshot_overlay,
)
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.runtime_proof.model_runtime_proof_close import (
    EnumRuntimeReceiptKind,
    ModelRuntimeReceipt,
)

if TYPE_CHECKING:
    from omnibase_spi.protocols.storage import ProtocolOverlayStore

logger = logging.getLogger(__name__)

_POD_TAG_BUILD_TIME = re.compile(r"^(\d{8}T\d{6}Z)-")
_ROLL_VERDICTS = frozenset({"rolled", "rolled_back", "failed"})

Runner = Callable[[Sequence[str], float], "subprocess.CompletedProcess[str]"]


def run_command(
    argv: Sequence[str], timeout_s: float
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), capture_output=True, text=True, timeout=timeout_s, check=False
    )


class ModelRunningBuildSettings(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    kubectl_command: tuple[str, ...] = Field(min_length=1)
    namespace: str
    deployment: str
    timeout_seconds: int = Field(gt=0)


class ModelRunningBuildRecord(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    deploy_agent: ModelRunningBuildSettings


class RunningBuildUnreadError(Exception):
    """A part of the running-build reading could not be read; the message says which."""


def read_running_build_settings(
    overlay_id: str,
    store: ProtocolOverlayStore | None,
    *,
    now: datetime,
    environ: Mapping[str, str] | None,
    snapshot_root: str,
) -> ModelRunningBuildSettings:
    """The declared store's record when there is a store, else the host's fresh copy; unread otherwise."""
    try:
        chosen = store
        if chosen is None:
            chosen = declared_store_from_inputs(overlay_id, environ)
        if chosen is not None:
            return load_store_setting(
                overlay_id, ModelRunningBuildRecord, store=chosen
            ).deploy_agent
        held = read_fresh_snapshot_overlay(
            overlay_id, ModelRunningBuildRecord, snapshot_root, now=now
        )
    except (NodeOverlayError, StoreSnapshotUnusableError) as exc:
        raise RunningBuildUnreadError(str(exc)) from exc
    if held is None:
        raise RunningBuildUnreadError(
            f"{overlay_id}: no declared settings store and no copy on this host"
        )
    return held.deploy_agent


def _newest_roll(
    rows: Sequence[str], rows_lane: str, namespace: str
) -> Mapping[str, str] | None:
    """The cells of the newest STATUS row that records a roll of ``namespace``; a later row wins a tie."""
    newest: tuple[str, Mapping[str, str]] | None = None
    for row in rows:
        cells = [cell.strip() for cell in row.split("|")]
        if len(cells) < 2 or cells[1] != "STATUS":
            continue
        fields = dict(cell.split("=", 1) for cell in cells[2:] if "=" in cell)
        if (
            fields.get("lane") != rows_lane
            or fields.get("namespace") != namespace
            or fields.get("verdict") not in _ROLL_VERDICTS
        ):
            continue
        # The stamps are fixed-width UTC, so text order is time order.
        if newest is None or cells[0] >= newest[0]:
            newest = (cells[0], fields)
    return None if newest is None else newest[1]


def _is_ready(pod: Mapping[str, object]) -> bool:
    metadata = pod.get("metadata")
    status = pod.get("status")
    if not isinstance(metadata, dict) or not isinstance(status, dict):
        return False
    if metadata.get("deletionTimestamp"):
        return False
    conditions = status.get("conditions")
    return isinstance(conditions, list) and any(
        isinstance(c, dict) and c.get("type") == "Ready" and c.get("status") == "True"
        for c in conditions
    )


def _image_tag(pod: Mapping[str, object], container_name: str) -> str | None:
    spec = pod.get("spec")
    containers = spec.get("containers") if isinstance(spec, dict) else None
    if not isinstance(containers, list):
        return None
    for container in containers:
        if isinstance(container, dict) and container.get("name") == container_name:
            image = str(container.get("image") or "")
            name = image.rsplit("/", 1)[-1]
            return name.rsplit(":", 1)[1] if ":" in name else None
    return None


class RunningBuildReceipts:
    """The running-build receipt for the configured deployment, when it is proven."""

    def __init__(
        self,
        *,
        settings: Callable[[], ModelRunningBuildSettings],
        rows: Callable[[datetime], Sequence[str]],
        clone: Path,
        rows_lane: str,
        run: Runner = run_command,
    ) -> None:
        self._settings = settings
        self._rows = rows
        self._clone = clone
        self._rows_lane = rows_lane
        self._run = run
        self.unread_cause = ""

    def read(self) -> tuple[ModelRuntimeReceipt, ...] | None:
        try:
            receipt, reason = self._read()
        except (
            RunningBuildUnreadError,
            LedgerRowsUnreadableError,
            OSError,
            subprocess.TimeoutExpired,
            ValueError,
        ) as exc:
            self.unread_cause = f"running build unread: {exc}"
            logger.warning("%s", self.unread_cause)
            return None
        self.unread_cause = reason
        if receipt is None:
            logger.warning("running build gives no receipt: %s", reason)
            return ()
        return (receipt,)

    def _read(self) -> tuple[ModelRuntimeReceipt | None, str]:
        """The receipt, or none with the reason; raises for a source that could not be read."""
        settings = self._settings()
        done = self._run(
            (
                *settings.kubectl_command,
                "get",
                "pods",
                "-n",
                settings.namespace,
                "-l",
                f"app.kubernetes.io/name={settings.deployment}",
                "-o",
                "json",
            ),
            float(settings.timeout_seconds),
        )
        if done.returncode != 0:
            tail = done.stderr.strip()[-300:]
            raise RunningBuildUnreadError(
                f"the pod read exited {done.returncode}: {tail}"
            )
        document = json.loads(done.stdout)
        items = document.get("items") if isinstance(document, dict) else None
        if not isinstance(items, list):
            raise RunningBuildUnreadError("the pod read answered no list")
        if len(items) != 1 or not isinstance(items[0], dict):
            return None, f"{len(items)} runtime pods, not one; a roll may be under way"
        if not _is_ready(items[0]):
            return None, "the runtime pod is not ready; a roll may be under way"
        tag = _image_tag(items[0], settings.deployment)
        if tag is None:
            return None, "the runtime container's image has no tag"
        commit = commit_of_tag(tag)
        built = _POD_TAG_BUILD_TIME.match(tag)
        if commit is None or built is None:
            return None, f"the image tag {tag} names no build time and commit"
        since = datetime.strptime(built.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)

        roll = _newest_roll(self._rows(since), self._rows_lane, settings.namespace)
        if roll is None:
            return None, f"no roll row records the running tag {tag}"
        if roll.get("to_tag") != tag or roll.get("verdict") != "rolled":
            return None, (
                f"the newest roll row says to_tag={roll.get('to_tag')} "
                f"verdict={roll.get('verdict')}, not {tag} rolled"
            )

        if not self._clone.is_dir():
            raise RunningBuildUnreadError("the omnimarket clone is not there")
        held = subprocess.run(
            [
                "git",
                "-C",
                str(self._clone),
                "rev-parse",
                "--verify",
                "--quiet",
                f"{commit}^{{commit}}",
            ],
            capture_output=True,
            text=True,
            env=scrub_git_location_env(process_environment()),
            timeout=settings.timeout_seconds,
            check=False,
        )
        if held.returncode != 0:
            return None, f"the clone does not hold the running commit {commit}"
        receipt = ModelRuntimeReceipt(
            kind=EnumRuntimeReceiptKind.DEPLOY_AGENT_INSTANCE,
            passed=True,
            revision=held.stdout.strip(),
            host=f"{settings.namespace}/{settings.deployment}",
        )
        return receipt, ""


class ProtocolRuntimeReceiptSource(Protocol):
    unread_cause: str

    def read(self) -> tuple[ModelRuntimeReceipt, ...] | None: ...


class JoinedRuntimeReceipts:
    """All receipts from any source, or ``None`` when a source could not be read."""

    def __init__(self, *sources: ProtocolRuntimeReceiptSource) -> None:
        self._sources: tuple[ProtocolRuntimeReceiptSource, ...] = sources
        self.unread_cause: str = ""

    def read(self) -> tuple[ModelRuntimeReceipt, ...] | None:
        receipts: list[ModelRuntimeReceipt] = []
        causes: list[str] = []
        any_none = False
        for source in self._sources:
            result = source.read()
            if result is None:
                any_none = True
            else:
                receipts.extend(result)
            cause = getattr(source, "unread_cause", "")
            if isinstance(cause, str) and cause:
                causes.append(cause)
        self.unread_cause = "; ".join(causes)
        if receipts:
            return tuple(receipts)
        if any_none:
            return None
        return ()


def build_running_build_receipts(
    declared: Mapping[str, str],
    *,
    clone: Path,
    environ: Mapping[str, str],
    snapshot_root: str,
    store: ProtocolOverlayStore | None = None,
) -> RunningBuildReceipts:
    """The live reader from the node contract's ``sprint_closer.running_build`` block."""
    overlay_id = declared["settings_overlay_id"]
    reader, rows_lane = declared["ledger_reader"], declared["rows_lane"]
    return RunningBuildReceipts(
        settings=lambda: read_running_build_settings(
            overlay_id,
            store,
            now=datetime.now(UTC),
            environ=environ,
            snapshot_root=snapshot_root,
        ),
        rows=lambda since: read_ledger_rows_range_via_node(
            reader, since, lanes=(rows_lane,)
        ),
        clone=clone,
        rows_lane=rows_lane,
    )
