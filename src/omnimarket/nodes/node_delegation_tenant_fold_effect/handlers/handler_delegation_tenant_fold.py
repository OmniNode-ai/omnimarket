# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cloud delegation tenant fold (OMN-27910): a tenant's delegation terminal, from its wire topic into the projection.

The batch ingest door writes a runtime's delegation terminal on ``tenant-<slug>.<canonical topic>`` and stamps the
record with the ``onex-tenant-id`` and ``onex-tenant-slug`` of the token that carried it; a client cannot send those
headers itself (the door refuses a record that does, ``egress-client-stamp-header``). The cloud delegation
projection writer reads the canonical topic and attributes each row to the ``tenant_id`` the terminal declares. This
handler is the one step between: it takes the tenant from the door's stamp, never from the record, checks the stamp
against the wire topic, refuses a record whose own envelope or payload names a different tenant, writes the stamped
tenant into the envelope and the payload, and hands the record to the canonical topic.

Every refusal is named and fail-closed: there is no branch that guesses a tenant. Two tenants' runs therefore stay on
two tenants: a record can only ever be folded under the tenant whose token the door verified.
"""

from __future__ import annotations

import json
import re
from collections.abc import Collection
from typing import Any
from uuid import UUID

from omnibase_infra.nodes.node_bus_forwarder_effect.services.service_gateway_topic_transform import (
    resolve_tenant_from_wire_topic,
)

from omnimarket.nodes.node_delegation_tenant_fold_effect.models.model_delegation_tenant_fold import (
    ModelTenantFoldOutcome,
    ModelTenantFoldRequest,
    ModelTenantWireRecord,
)

STAMP_TENANT_ID = "onex-tenant-id"
STAMP_TENANT_SLUG = "onex-tenant-slug"
FOLDED_FROM = "onex-folded-from"


def _refused(reason: str, slug: str | None = None) -> ModelTenantFoldOutcome:
    return ModelTenantFoldOutcome(decision="refused", reason=reason, tenant_slug=slug)


def _header(headers: tuple[tuple[str, bytes], ...], name: str) -> str | None:
    values = [value for key, value in headers if key.lower() == name]
    if len(values) != 1:
        return None
    try:
        return values[0].decode("utf-8")
    except UnicodeDecodeError:
        return None


def _claims_other_tenant(value: object, tenant_id: str) -> bool:
    """True when a producer stamp is present and names a tenant other than ``tenant_id``."""
    if value is None:
        return False
    if not isinstance(value, str):
        return True
    try:
        return str(UUID(value.strip())) != tenant_id
    except ValueError:
        return True


def fold_terminal(
    record: ModelTenantWireRecord, canonical_topics: Collection[str]
) -> ModelTenantFoldOutcome:
    """Fold one tenant wire record onto its canonical topic under the door-verified tenant, or refuse it."""
    try:
        slug, canonical = resolve_tenant_from_wire_topic(record.wire_topic)
    except ValueError:
        return _refused("wire-topic-malformed")
    if slug is None:
        return _refused("wire-topic-has-no-tenant")
    if canonical not in canonical_topics:
        return _refused("topic-not-declared", slug)
    stamped_slug = _header(record.headers, STAMP_TENANT_SLUG)
    stamped_id = _header(record.headers, STAMP_TENANT_ID)
    if stamped_slug is None or stamped_id is None:
        return _refused("door-stamp-missing", slug)
    if stamped_slug != slug:
        return _refused("door-stamp-slug-mismatch", slug)
    try:
        tenant_id = str(UUID(stamped_id))
    except ValueError:
        return _refused("door-stamp-tenant-invalid", slug)
    try:
        document: Any = json.loads(record.value)
    except ValueError:
        return _refused("value-not-json", slug)
    if not isinstance(document, dict):
        return _refused("value-not-object", slug)
    payload = document.get("payload")
    if _claims_other_tenant(document.get("tenant_id"), tenant_id) or (
        isinstance(payload, dict)
        and _claims_other_tenant(payload.get("tenant_id"), tenant_id)
    ):
        return _refused("tenant-claim-mismatch", slug)
    document["tenant_id"] = tenant_id
    if isinstance(payload, dict):
        payload["tenant_id"] = tenant_id
    headers = (
        *(
            (name, value)
            for name, value in record.headers
            if name.lower() != FOLDED_FROM
        ),
        (FOLDED_FROM, record.wire_topic.encode("utf-8")),
    )
    return ModelTenantFoldOutcome(
        decision="folded",
        tenant_slug=slug,
        tenant_id=tenant_id,
        topic=canonical,
        key=record.key,
        value=json.dumps(document, separators=(",", ":")).encode("utf-8"),
        headers=headers,
    )


def wire_topic_pattern(canonical_topics: Collection[str]) -> str:
    """Anchored regex over every tenant's wire topic of the declared canonical topics (the hook ledger's shape)."""
    topics = sorted(canonical_topics)
    if not topics:
        raise ValueError(
            "the fold declares no canonical topics; refusing to consume nothing"
        )
    alternatives = "|".join(re.escape(topic) for topic in topics)
    return rf"^tenant-[a-z0-9][a-z0-9-]*\.(?:{alternatives})$"


class HandlerDelegationTenantFold:
    """Canonical entrypoint: one tenant wire record and the declared topics in, one fold outcome out."""

    def handle(self, request: ModelTenantFoldRequest) -> ModelTenantFoldOutcome:
        return fold_terminal(request.record, request.canonical_topics)


__all__ = [
    "FOLDED_FROM",
    "STAMP_TENANT_ID",
    "STAMP_TENANT_SLUG",
    "HandlerDelegationTenantFold",
    "fold_terminal",
    "wire_topic_pattern",
]
