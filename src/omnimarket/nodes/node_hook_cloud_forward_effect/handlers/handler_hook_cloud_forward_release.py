# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Release the forwarder's held records, each by the route of the host that sent it (OMN-28969).

A host's route is its ``machines`` entry in ``hook_cloud_capture``, else the top-level route. ``via-lab``
releases the host's held records into the outbox. Otherwise a held record is released when it was emitted no
later than ``grace_seconds`` after the host's route was last read ``via-lab``, pruned when it is older than
the grace, and kept for now. When the route was last read ``via-lab`` is kept per host in the spool's state.
"""

from __future__ import annotations

import json

from pydantic import ValidationError

from omnimarket.models.hook_cloud_send.model_hook_cloud_machine import (
    ModelHeldRecordStamp,
    ModelHookCloudReleaseRequest,
    ModelHookCloudReleaseResult,
)
from omnimarket.models.overlay_documents.model_hook_cloud_capture_overlay import (
    EnumHookCloudRoute,
)
from omnimarket.nodes.node_hook_cloud_forward_effect.adapters.adapter_forward_spool import (
    STATE_FILENAME,
    ForwardSpool,
)


class HandlerHookCloudForwardRelease:
    """Moves what each host's route sends from ``held/`` into the outbox."""

    def handle(
        self, request: ModelHookCloudReleaseRequest
    ) -> ModelHookCloudReleaseResult:
        capture, now = request.capture, request.now
        grace = request.forward.grace_seconds or 0.0
        spool = ForwardSpool(request.spool_dir)
        routes = {host: own.route for host, own in capture.machines.items() if host}
        hosts = request.forward.source_hosts
        try:
            state = json.loads(
                (spool.directory / STATE_FILENAME).read_text(encoding="utf-8")
            )
        except FileNotFoundError:
            state = {}
        # ``shared`` is the one mark a state written before this kept for all hosts.
        shared = state.get("via_lab_until")
        marks: dict[str, float] = dict(state.get("hosts", {}))
        via_lab = {
            host: now
            for host in hosts
            if routes.get(host, capture.route) is EnumHookCloudRoute.VIA_LAB
        }
        if via_lab:
            marks.update(via_lab)
            spool.write_state({**state, "hosts": marks})
        released = pruned = held = 0
        for record in spool.held():
            try:
                raw = record.read_bytes()
            except FileNotFoundError:
                continue
            try:
                stamp = ModelHeldRecordStamp.model_validate_json(raw)
            except ValidationError:
                stamp = ModelHeldRecordStamp()
            at = (
                record.stat().st_mtime
                if stamp.emitted_at is None
                else stamp.emitted_at.timestamp()
            )
            until = marks.get(stamp.host, shared)
            route = routes.get(stamp.host, capture.route)
            if route is EnumHookCloudRoute.VIA_LAB or (
                until is not None and at <= until + grace
            ):
                spool.release(record)
                released += 1
            elif at < now - grace:
                spool.prune(record)
                pruned += 1
            else:
                held += 1
        spool.sync()
        return ModelHookCloudReleaseResult(
            released=released,
            pruned=pruned,
            held=held,
            sending=any(
                routes.get(host, capture.route) is not EnumHookCloudRoute.OFF
                for host in hosts
            ),
        )


__all__ = ["HandlerHookCloudForwardRelease"]
