# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the silent required hosts from the checker's fleet record and the host drift manifest (OMN-27878)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from omnimarket.nodes.node_host_drift_owner_dispatch_effect.models import (
    ModelSilentHost,
    ModelSilentHostRead,
)

_STAMP = "%Y-%m-%dT%H:%M:%SZ"
_UNREADABLE = (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError)


class FileSilentHosts:
    """Judges each required host's newest heartbeat against the manifest's bound.

    A host is required when the manifest names it and its role is neither read-only nor one whose own drift job
    is switched off. A host only the record still names has left the fleet and is not required.
    """

    def __init__(
        self, fleet_path: Path, manifest_path: Path, drift_units: tuple[str, ...]
    ) -> None:
        self._fleet_path = fleet_path
        self._manifest_path = manifest_path
        self._drift_units = frozenset(drift_units)

    def read(self, own_host: str, now: datetime) -> ModelSilentHostRead:
        source = self._manifest_path
        try:
            manifest = yaml.safe_load(source.read_text(encoding="utf-8"))
            bound = int(manifest["heartbeat_stale_seconds"])
            required = self._required(manifest)
            source = self._fleet_path
            beats = self._beats(json.loads(source.read_text(encoding="utf-8")))
        except _UNREADABLE as exc:
            return ModelSilentHostRead(unread=f"{source}: {type(exc).__name__}")
        limit = timedelta(seconds=bound)
        heard = {
            host
            for host, beat in beats.items()
            if beat is not None and now - beat <= limit
        }
        # The reader's own heartbeat is folded locally, so it is fresh even when the record hears nothing.
        if not heard - {own_host}:
            return ModelSilentHostRead(
                unread=f"{self._fleet_path}: the record hears no other host, so it is no evidence of silence"
            )
        silent: list[ModelSilentHost] = []
        for host, role in required:
            if host == own_host or host in heard:
                continue
            beat = beats.get(host)
            silent.append(
                ModelSilentHost(
                    host=host,
                    role=role,
                    last_heartbeat_at="" if beat is None else beat.strftime(_STAMP),
                    stale_after_seconds=bound,
                )
            )
        return ModelSilentHostRead(silent=tuple(silent))

    def _required(self, manifest: dict[str, Any]) -> list[tuple[str, str]]:
        required: list[tuple[str, str]] = []
        for host, declared in sorted(manifest["hosts"].items()):
            name = declared["role"]
            role = manifest["roles"][name]
            if role.get("read_only") or self._drift_units.intersection(
                role.get("launchd_disabled") or ()
            ):
                continue
            required.append((host, name))
        return required

    def _beats(self, record: dict[str, Any]) -> dict[str, datetime | None]:
        beats: dict[str, datetime | None] = {}
        for row in record["hosts"]:
            stamp = row["last_heartbeat_at"]
            beats[row["host"]] = (
                None
                if stamp is None
                else datetime.strptime(stamp, _STAMP).replace(tzinfo=UTC)
            )
        return beats


__all__ = ["FileSilentHosts"]
