# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The batch ingest door's overlay: every deployment fact, bound and exact topic is a value here, none a default.

Loaded at start; a registry, topic list or bound that breaks an inequality below is refused at load, so a door never
runs on an overlay it could not honour. The tenant registry holds ids and slugs only; the JWKS holds public keys only.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, Literal, Self

from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import BaseModel, ConfigDict, Field, model_validator

from omnimarket.handlers.overlay_store.customer_path_settings import (
    declared_store_from_inputs,
    load_store_setting,
)
from omnimarket.nodes.node_gateway_batch_ingest_effect.models.model_batch_ingest import (
    ModelTenantBinding,
)

NODE_NAME = "node_gateway_batch_ingest_effect"

ConfigRoot = Annotated[str, Field(pattern=r"^/[A-Za-z0-9._/-]*$")]

TENANT_PREFIX = "tenant-"
MAX_SLUG_CHARS = 32
KAFKA_MAX_TOPIC_CHARS = 249
CLIENT_HEADER_SET = frozenset(
    {
        "host",
        "content-type",
        "content-length",
        "transfer-encoding",
        "authorization",
        "user-agent",
        "accept",
        "accept-encoding",
        "connection",
        "idempotency-key",
    }
)
SLUG_PATTERN = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?", re.ASCII)
_TOPIC_PATTERN = re.compile(r"[A-Za-z0-9._-]+", re.ASCII)


class ModelOverlayTopic(BaseModel):
    """One exactly allowed canonical topic and the broker's limit for it, as read from an authorized source."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    topic: str = Field(min_length=1)
    topic_max_message_bytes: int = Field(gt=0)


class ModelProxyHeader(BaseModel):
    """A proxy-added request header the door admits, never copies into a record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(pattern=r"^[a-z0-9-]+$")
    max_value_bytes: int = Field(gt=0)


class ModelClaimsOverlay(BaseModel):
    """The lab JWKS verifier: issuer, the one audience, the public keys and the accepted algorithms."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    verifier: Literal["lab-jwks"]
    issuer: str = Field(min_length=1)
    audience: Literal["gateway-attach"]
    algorithms: tuple[str, ...] = Field(min_length=1)
    jwks_keys: tuple[dict[str, str], ...] = Field(min_length=1)
    max_lifetime_seconds: int = Field(gt=0)


class ModelIssuerClaimsOverlay(BaseModel):
    """The sign-in issuer's verifier: the same token the hosted API takes its tenant from names the tenant here.

    Nothing per tenant is declared: the issuer's published key set verifies the token and its tenant claims are the
    tenant, so a person who signed up reaches their own tenant topic with no settings write.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    verifier: Literal["issuer-jwks"]
    jwks_url: str = Field(pattern=r"^https?://")
    issuer: str = Field(min_length=1)
    audience: str = Field(min_length=1)
    algorithms: tuple[str, ...] = Field(min_length=1)
    tenant_id_claim: str = Field(min_length=1)
    tenant_slug_claim: str = Field(min_length=1)
    jwks_cache_seconds: int = Field(gt=0)
    leeway_seconds: int = Field(ge=0)
    max_lifetime_seconds: int = Field(gt=0)

    @model_validator(mode="after")
    def _asymmetric(self) -> Self:
        if any(
            name.lower() == "none" or name.upper().startswith("HS")
            for name in self.algorithms
        ):
            raise ValueError("algorithms must be asymmetric signature algorithms")
        return self


class ModelLimitsOverlay(BaseModel):
    """Ingress, in-flight, topic and per-record bounds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_batch_records: int = Field(ge=1)
    max_body_bytes: int = Field(gt=0)
    chunk_headroom_bytes: int = Field(gt=0)
    max_header_count: int = Field(gt=0)
    max_header_bytes: int = Field(gt=0)
    max_authorization_bytes: int = Field(gt=0)
    max_json_depth: int = Field(gt=0)
    read_idle_timeout_s: float = Field(gt=0)
    total_upload_deadline_s: float = Field(gt=0)
    max_inflight_requests: int = Field(gt=0)
    max_inflight_bytes: int = Field(gt=0)
    max_topic_chars: int = Field(gt=0)
    max_wire_topic_chars: int = Field(gt=0)
    max_key_chars: int = Field(gt=0)
    max_value_chars: int = Field(gt=0)
    max_record_headers: int = Field(ge=0)
    max_header_name_chars: int = Field(gt=0)
    max_header_value_chars: int = Field(gt=0)
    max_egress_value_bytes: int = Field(gt=0)


class ModelKafkaOverlay(BaseModel):
    """The producer's request limit, the declared per-record overheads and the delivery bound."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    lane: str = Field(min_length=1)
    # The directory holding config/lab/ci_bus_lanes.yaml in the runtime that serves the door. A runtime that
    # mounts it but exports no ONEX_WORKSPACE_CONFIG_ROOT cannot resolve the lane, and the door's lifespan then
    # fails. The overlay declares the mount; a root the environment already names wins.
    workspace_config_root: ConfigRoot | None = None
    producer_max_request_bytes: int = Field(gt=0)
    message_timeout_ms: int = Field(gt=0)
    record_overhead_bytes: int = Field(ge=0)
    header_overhead_bytes: int = Field(ge=0)


class ModelBatchIngestOverlay(BaseModel):
    """The whole overlay document."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    claims: Annotated[
        ModelClaimsOverlay | ModelIssuerClaimsOverlay, Field(discriminator="verifier")
    ]
    # A second verifier beside `claims`: the sign-in issuer whose attach token a customer's machine holds. Absent, the
    # door trusts `claims` alone. Which of the two checks a token is chosen by its issuer, so the two must differ.
    sign_in_claims: ModelIssuerClaimsOverlay | None = None
    # Retirements and held slugs only. A tenant the verified token names and this list does not hold is admitted on
    # its own tenant-<slug> topics, so a sign-up needs no row here.
    tenants: tuple[ModelTenantBinding, ...] = ()
    topics: tuple[ModelOverlayTopic, ...] = Field(min_length=1)
    proxy_headers: tuple[ModelProxyHeader, ...] = ()
    limits: ModelLimitsOverlay
    kafka: ModelKafkaOverlay

    @model_validator(mode="after")
    def _distinct_issuers(self) -> Self:
        if (
            self.sign_in_claims is not None
            and self.sign_in_claims.issuer == self.claims.issuer
        ):
            raise ValueError("sign_in_claims repeats the issuer of claims")
        return self

    @model_validator(mode="after")
    def _registry(self) -> Self:
        ids = [t.tenant_id for t in self.tenants]
        slugs = [t.tenant_slug for t in self.tenants]
        if len(set(ids)) != len(ids):
            raise ValueError("tenants repeat a tenant_id")
        if len(set(slugs)) != len(slugs):
            raise ValueError(
                "tenants repeat a tenant_slug (a retired slug is never reused)"
            )
        for tenant in self.tenants:
            if SLUG_PATTERN.fullmatch(tenant.tenant_slug) is None:
                raise ValueError("a tenant_slug breaks the slug grammar")
        return self

    @model_validator(mode="after")
    def _topics(self) -> Self:
        seen: set[str] = set()
        for entry in self.topics:
            if entry.topic.startswith(TENANT_PREFIX):
                raise ValueError(
                    "an overlay topic starts with 'tenant-'; the door adds the prefix itself"
                )
            if _TOPIC_PATTERN.fullmatch(entry.topic) is None:
                raise ValueError(
                    "an overlay topic carries characters outside [A-Za-z0-9._-]"
                )
            if len(entry.topic) > self.limits.max_topic_chars:
                raise ValueError("an overlay topic is longer than max_topic_chars")
            if entry.topic in seen:
                raise ValueError("overlay topics repeat a topic")
            seen.add(entry.topic)
        return self

    @model_validator(mode="after")
    def _inequalities(self) -> Self:
        lim = self.limits
        if lim.max_wire_topic_chars > KAFKA_MAX_TOPIC_CHARS:
            raise ValueError(
                "max_wire_topic_chars exceeds the Kafka topic limit of 249"
            )
        if (
            lim.max_topic_chars + len(TENANT_PREFIX) + MAX_SLUG_CHARS + 1
            > lim.max_wire_topic_chars
        ):
            raise ValueError(
                "max_topic_chars plus the longest tenant prefix exceeds max_wire_topic_chars"
            )
        if lim.max_inflight_bytes < lim.max_body_bytes + lim.chunk_headroom_bytes:
            raise ValueError(
                "max_inflight_bytes cannot hold one reservation (max_body_bytes + chunk_headroom_bytes)"
            )
        if lim.total_upload_deadline_s < lim.read_idle_timeout_s:
            raise ValueError(
                "total_upload_deadline_s is shorter than read_idle_timeout_s"
            )
        names = {p.name for p in self.proxy_headers}
        if len(names) != len(self.proxy_headers) or names & CLIENT_HEADER_SET:
            raise ValueError("proxy_headers repeat a name or one a client may send")
        if lim.max_header_count < len(CLIENT_HEADER_SET) + len(names):
            raise ValueError(
                "max_header_count is below the number of declared header names"
            )
        return self


def load_overlay(
    environ: Mapping[str, str] | None = None,
    *,
    explicit: object | None = None,
    store: ProtocolOverlayStore | None = None,
) -> ModelBatchIngestOverlay:
    """The settings document, from an explicit value or the settings store; the node has no contract default."""
    return load_store_setting(
        NODE_NAME,
        ModelBatchIngestOverlay,
        environ,
        explicit=explicit,
        store=store,
    )


def record_reader(
    environ: Mapping[str, str] | None = None,
) -> Callable[[], Awaitable[ModelBatchIngestOverlay | None]] | None:
    """A read of the record the declared store holds, or ``None`` when the process declares no store.

    The read answers ``None`` when the store holds no record, or the one it held at the read before, so a door may ask at
    every request and an unusable record is judged once. The store is this reader's own: its client belongs to the loop
    that first reads through it, the door's serving loop."""
    store = declared_store_from_inputs(NODE_NAME, environ)
    if store is None:
        return None
    seen: str | None = None

    async def read() -> ModelBatchIngestOverlay | None:
        nonlocal seen
        record = await store.read_current(NODE_NAME)
        if record is None or record["digest"] == seen:
            return None
        seen = str(record["digest"])
        return ModelBatchIngestOverlay.model_validate(record["document"])

    return read


__all__ = [
    "CLIENT_HEADER_SET",
    "KAFKA_MAX_TOPIC_CHARS",
    "MAX_SLUG_CHARS",
    "NODE_NAME",
    "SLUG_PATTERN",
    "TENANT_PREFIX",
    "ModelBatchIngestOverlay",
    "ModelClaimsOverlay",
    "ModelIssuerClaimsOverlay",
    "ModelKafkaOverlay",
    "ModelLimitsOverlay",
    "ModelOverlayTopic",
    "ModelProxyHeader",
    "load_overlay",
    "record_reader",
]
