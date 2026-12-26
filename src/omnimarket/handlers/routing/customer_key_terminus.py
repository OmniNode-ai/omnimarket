# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The customer-path delegation terminus — a typed refusal, never a house key.

OMN-17082, reshaped by the operator ruling of 2026-08-31: **there are no
keyless customers, and no house credential ever executes customer work.**

Two surfaces, two honest termini
--------------------------------

``EnumDelegationSurface`` names WHICH entry point is running, because the
correct terminus differs:

* ``CLOUD`` — the deployed multi-tenant runtime. A customer with no
  registered provider key gets a typed refusal
  (:class:`CustomerKeyRefusedError`) naming what to do about it. Not the
  house key, and not OmniNode's own GPUs either: we do not offer inference,
  so "free local" is not a customer-facing fallback here.
* ``CUSTOMER_LOCAL`` — the customer's own machine, via the CLI. An
  uncredentialed local backend IS the honest terminus there: no OmniNode
  credential and no OmniNode compute is involved, so there is nothing to
  pool. A house-credentialed backend is refused on this surface too — running
  on the customer's laptop does not make OmniNode's provider account theirs.

The surface is a property of the code path, not of configuration. It is
threaded in as a pure input (mirroring ``roi_overlay`` / ``tenant_overlay``)
by the entry point that knows the answer, and it defaults to ``CLOUD``
everywhere so an unmigrated call site inherits the STRICT posture. Fail-closed
is the whole point: the failure mode this module exists to prevent is a path
that quietly treats a customer as house.

Why this is not already covered by OMN-16944
--------------------------------------------

OMN-16944 made a *tenant-minted* ``secret_ref``
(``cred_<tenant>_<provider>_<uuid4hex>``) fail closed at the resolver choke
point, dropping ``env_var_fallback`` so a missing tenant value can never be
satisfied by ``LLM_GLM_API_KEY``. That guard is keyed on the ref's SHAPE.

A customer with **no key at all** never produces a ref of that shape, so the
guard is structurally unreachable on precisely the path that matters. The
routing authority resolved the platform ladder for them and the effect
boundary authenticated with the house key — silently, successfully, on
OmniNode's provider account. OMN-16944 closed the narrow half; this module
closes the terminus.

What counts as a house credential
---------------------------------

Not a guessed prefix and not an allowlist: the set is DERIVED from the
shipped bifrost contract via :func:`house_credential_refs` — every
``api_key_ref`` and every ``api_key_env`` any platform backend declares. A
new house-credentialed backend is covered the day it lands, with nothing to
remember to update. Both fields matter: ``api_key_env`` is a genuine
additional fallback the effect boundary resolves (OMN-13943), so a decision
carrying only ``api_key_env`` still executes on a house key.

A customer-owned credential is anything else that is not in that set — the
minted ``cred_…`` shape (:mod:`omnimarket.tenant_credential_ref`) and the
per-tenant dotted refs an overlay row may carry. The dangerous direction is
under-claiming the house set, which is why it is derived rather than typed
out.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable, Mapping
from enum import StrEnum
from typing import Final, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from omnimarket.handlers.network_bindings import network_host
from omnimarket.nodes.node_model_setup_effect.connection_storage import (
    read_named_connections,
)
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_SLUG, HOUSE_TENANT_UUID
from omnimarket.tenant_credential_ref import is_tenant_credential_ref

# The customer-facing error code. A stable, machine-readable contract: gateway
# and CLI surfaces route on this string, so changing it is a breaking API
# change and ``tests/test_omn17082_customer_key_terminus.py`` pins it.
CUSTOMER_PROVIDER_KEY_ABSENT_ERROR_CODE: Final[
    Literal["delegation.customer_provider_key.absent"]
] = "delegation.customer_provider_key.absent"

# Actionable remediation carried on every refusal. A terminus that refuses
# without saying what would fix it is the dishonest terminus in a different
# costume — the customer cannot tell "you have no key" from "we are broken".
CUSTOMER_KEY_REMEDIATION: Final[str] = (
    "Register a provider key for this tenant (POST "
    "/v1/tenants/me/inference-credentials) and retry. OmniNode does not offer "
    "inference and never runs customer work on a platform credential."
)

# The same refusal in the ONEX code shape the consume boundary recovers
# (OMN-17930, OMN-17372 AC2). ``omnibase_infra``'s
# ``boundary_failure_terminal._first_onex_code`` attributes a failed record by
# reading an ``error_code`` attribute, or a message token, that fullmatches
# ``ONEX_[A-Z0-9_]+`` — the dotted public code above can never match it, and the
# public code is a pinned customer contract that must not bend to an infra
# regex. So the refusal carries BOTH: the dotted code for gateway/CLI surfaces,
# and this alias for the boundary, so the delegation terminal says
# ``CustomerKeyRefusedError: ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT`` instead
# of a bare class name. Pinned by
# ``tests/test_omn17372_refusal_code_survives_boundary.py``.
CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE: Final[
    Literal["ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT"]
] = "ONEX_MARKET_CUSTOMER_PROVIDER_KEY_ABSENT"

# The remediation as it may cross the consume boundary. On the live path the
# exception OBJECT does not survive ``MessageDispatchEngine.dispatch``: only
# ``sanitize_error_message(exc)`` text does, and that helper collapses the
# whole message to ``[REDACTED - potentially sensitive data]`` on any of its
# ``SENSITIVE_PATTERNS`` substrings. ``CUSTOMER_KEY_REMEDIATION`` above carries
# ``inference-credentials`` and ``platform credential`` — both match
# ``credential`` — so it is right for the typed payload and wrong for the
# boundary. This phrasing says the same thing with no such token, and the
# boundary test runs the REAL sanitizer over it for every refusal reason.
_BOUNDARY_REMEDIATION: Final[str] = "Register a provider key for this tenant and retry."

# OMN-19205 AC2. The remediation above names the CLOUD intake endpoint, which is
# no fix at all for a customer delegating from their own machine: they have no
# account there and need none. On the CUSTOMER_LOCAL surface the two things
# that fix the refusal are both local, so the typed payload names them exactly.
CUSTOMER_LOCAL_KEY_REMEDIATION: Final[str] = (
    "Register your own provider key on this computer with "
    "`onex secret set llm.<provider>.api_key` (the key is read from stdin), or "
    "declare a local model in ~/.omninode/delegation/bifrost_overrides.yaml, "
    "and retry. The call then goes from this computer to your provider, on your "
    "account."
)

# The same fix in words that survive ``sanitize_error_message``: the command
# itself carries ``secret`` and ``api_key``, either of which collapses the whole
# line, so the boundary says what to do and the typed payload says how.
_BOUNDARY_REMEDIATION_CUSTOMER_LOCAL: Final[str] = (
    "Register your own provider key on this computer, or declare a local model, "
    "and retry."
)


class EnumDelegationSurface(StrEnum):
    """Which entry point is resolving this delegation.

    ``CLOUD`` is the default everywhere it is threaded, so an unmigrated or
    future call site gets the strict posture rather than the lax one.
    """

    CLOUD = "cloud"
    CUSTOMER_LOCAL = "customer_local"


class EnumCustomerKeyRefusalReason(StrEnum):
    """Why a customer's delegation terminated in a refusal."""

    # The customer has registered no provider key and the surface offers no
    # credential-free terminus. Actionable: register a key.
    NO_PROVIDER_KEY_REGISTERED = "no_provider_key_registered"
    # A route was resolved, but executing it would authenticate the customer's
    # work with an OmniNode platform credential. Not actionable by the
    # customer — this is a routing/overlay misconfiguration on our side.
    HOUSE_CREDENTIAL_ON_CUSTOMER_PATH = "house_credential_on_customer_path"
    # INV-068: a route was resolved whose destination is OmniNode's own lab
    # hardware (or any non-public address in our network). We do not sell
    # inference and a customer's own credential does not make our GPU theirs.
    # Not actionable by the customer: a routing/overlay misconfiguration.
    LAB_BACKEND_ON_CUSTOMER_PATH = "lab_backend_on_customer_path"
    # OMN-25506: the customer's registered key was accepted at register time but
    # the provider refused it at run time (HTTP 401 or 403). Actionable: replace
    # the key. Never escalated to another tier or a house key.
    PROVIDER_KEY_REJECTED = "provider_key_rejected"


# Per-reason phrasing for the message that crosses the consume boundary. The
# enum VALUES themselves are not safe there: ``house_credential_on_customer_path``
# carries ``credential`` and would collapse the whole message under
# ``sanitize_error_message`` (see ``_BOUNDARY_REMEDIATION``). Every member must
# be mapped — an unmapped reason is a KeyError at raise time, never a silent
# fallback to a phrase the sanitizer would redact.
_BOUNDARY_REASON_PHRASES: Final[Mapping[EnumCustomerKeyRefusalReason, str]] = {
    EnumCustomerKeyRefusalReason.NO_PROVIDER_KEY_REGISTERED: (
        "no provider key is registered for this tenant"
    ),
    EnumCustomerKeyRefusalReason.HOUSE_CREDENTIAL_ON_CUSTOMER_PATH: (
        "the resolved route would run on a platform-owned key, which customer "
        "work may never use"
    ),
    EnumCustomerKeyRefusalReason.LAB_BACKEND_ON_CUSTOMER_PATH: (
        "the resolved route points at OmniNode's own lab hardware, which "
        "customer work may never use"
    ),
    EnumCustomerKeyRefusalReason.PROVIDER_KEY_REJECTED: (
        "the provider refused the key registered for this tenant"
    ),
}


# OMN-24562. Two refusal reasons are not fixed by registering a key: the route
# itself is wrong. Telling the customer to register a key sends them to a step
# that cannot clear the refusal, so each of these names its own reason. Phrased
# with no ``SENSITIVE_PATTERNS`` token so it also survives the boundary.
_REASON_REMEDIATION: Final[Mapping[EnumCustomerKeyRefusalReason, str]] = {
    EnumCustomerKeyRefusalReason.HOUSE_CREDENTIAL_ON_CUSTOMER_PATH: (
        "Refused because the resolved route would run on a platform-owned key. "
        "Registering a provider key does not clear this; the route is a "
        "routing misconfiguration on the platform side."
    ),
    EnumCustomerKeyRefusalReason.LAB_BACKEND_ON_CUSTOMER_PATH: (
        "Refused because the resolved route points at OmniNode's own lab "
        "hardware, which customer work may never use. Registering a provider "
        "key does not clear this; the route is a routing misconfiguration on "
        "the platform side."
    ),
    EnumCustomerKeyRefusalReason.PROVIDER_KEY_REJECTED: (
        "Refused because the provider rejected the key registered for this "
        "tenant. Registering the same key again does not clear this; replace "
        "it with a valid provider key and retry."
    ),
}


# OMN-25506: what a customer reads when the provider refused their own key. It
# names no provider text, URL or identifier: the provider's sentence can carry all
# three. Phrased to survive ``sanitize_error_message`` like the boundary phrases.
CUSTOMER_PROVIDER_KEY_REJECTED_MESSAGE: Final[str] = (
    f"{EnumCustomerKeyRefusalReason.PROVIDER_KEY_REJECTED.value}: the provider "
    "refused the key registered for this tenant. Replace it with a valid "
    "provider key and retry."
)


class ModelCustomerKeyRefusal(BaseModel):
    """The typed, customer-facing refusal payload.

    Carries only reference NAMES, never secret values — ``api_key_ref`` /
    ``api_key_env`` are safe to log, publish and display by construction (see
    :mod:`omnimarket.tenant_credential_ref`).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    error_code: Literal["delegation.customer_provider_key.absent"] = Field(
        default=CUSTOMER_PROVIDER_KEY_ABSENT_ERROR_CODE,
        description="Stable machine-readable code customer surfaces route on.",
    )
    reason: EnumCustomerKeyRefusalReason = Field(
        description="Which of the two refusal conditions fired."
    )
    tenant_id: str = Field(
        description="The customer this delegation was attributed to."
    )
    task_type: str = Field(description="Task class that was being routed.")
    surface: EnumDelegationSurface = Field(
        description="Entry point whose terminus rules were applied."
    )
    correlation_id: UUID = Field(description="Correlation id of the refused request.")
    attempted_api_key_ref: str | None = Field(
        default=None,
        description=(
            "The credential REFERENCE the refused route would have used, when "
            "a route was resolved at all. Never a secret value."
        ),
    )
    attempted_api_key_env: str | None = Field(
        default=None,
        description="The env-var NAME the refused route would have fallen back to.",
    )
    attempted_backend_ref: str | None = Field(
        default=None, description="Backend the refused route had selected."
    )
    remediation: str = Field(
        default=CUSTOMER_KEY_REMEDIATION,
        description="What the customer must do to make this delegation routable.",
    )

    @model_validator(mode="before")
    @classmethod
    def _remediation_for_the_surface(cls, data: object) -> object:
        """Default the remediation to the one that fixes THIS surface (OMN-19205).

        An explicitly supplied remediation is kept as given. Only the default
        moves: the customer-local surface gets the local fix, and every other
        surface keeps :data:`CUSTOMER_KEY_REMEDIATION` unchanged.
        """
        if isinstance(data, dict) and "remediation" not in data:
            surface = data.get("surface")
            reason = data.get("reason")
            named = None
            if isinstance(reason, str):
                try:
                    named = _REASON_REMEDIATION.get(
                        EnumCustomerKeyRefusalReason(reason)
                    )
                except ValueError:
                    named = None
            local = surface == EnumDelegationSurface.CUSTOMER_LOCAL or surface == (
                EnumDelegationSurface.CUSTOMER_LOCAL.value
            )
            if named is not None and not local:
                return {**data, "remediation": named}
            if surface == EnumDelegationSurface.CUSTOMER_LOCAL or surface == (
                EnumDelegationSurface.CUSTOMER_LOCAL.value
            ):
                return {**data, "remediation": CUSTOMER_LOCAL_KEY_REMEDIATION}
        return data

    @property
    def message(self) -> str:
        """A single human-readable line, safe to surface verbatim."""
        return (
            f"Delegation refused for tenant {self.tenant_id!r} "
            f"(task_type={self.task_type!r}, surface={self.surface.value}): "
            f"{self.reason.value}. {self.remediation}"
        )

    @property
    def boundary_message(self) -> str:
        """The line that survives the consume boundary (OMN-17930).

        Leads with the ONEX-shaped alias in the ``[CODE]`` position the infra
        classifier's token scan reads (the same position
        ``ProtocolConfigurationError`` renders ``[ONEX_CORE_041_…]`` in), then
        the public dotted code, then a reason and remediation phrased so the
        engine's ``sanitize_error_message`` passes it through intact. Carries
        reference NAMES nowhere: ``attempted_api_key_ref`` is a safe name in
        the typed payload, but the literal ``api_key`` inside it is itself a
        sanitizer trigger, so it stays off this line.
        """
        return (
            f"[{CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE}] {self.error_code}: "
            f"delegation refused for tenant {self.tenant_id!r} "
            f"(task_type={self.task_type!r}, surface={self.surface.value}): "
            f"{_BOUNDARY_REASON_PHRASES[self.reason]}. {self._boundary_remediation()}"
        )

    def _boundary_remediation(self) -> str:
        """The sanitizer-safe remediation for this refusal's reason and surface."""
        if self.surface is EnumDelegationSurface.CUSTOMER_LOCAL:
            return _BOUNDARY_REMEDIATION_CUSTOMER_LOCAL
        named = _REASON_REMEDIATION.get(self.reason)
        if named is not None:
            return named
        return _BOUNDARY_REMEDIATION


class CustomerKeyRefusedError(Exception):
    """Raised instead of returning a route a customer must not execute.

    Raising rather than returning a sentinel is deliberate: every existing
    caller of the routing authority treats a returned decision as executable,
    so a sentinel would need every one of them to remember to check it. An
    exception cannot be ignored into a house-key call.
    """

    # Read by ``omnibase_infra``'s ``boundary_failure_terminal._first_onex_code``
    # when the exception object reaches the boundary intact; the same alias
    # leads the message for the engine-flattened path (OMN-17930).
    error_code: str

    def __init__(self, refusal: ModelCustomerKeyRefusal) -> None:
        self.refusal = refusal
        self.error_code = CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE
        super().__init__(refusal.boundary_message)

    @classmethod
    def for_missing_key(
        cls,
        *,
        tenant_id: str,
        task_type: str,
        correlation_id: UUID,
        surface: EnumDelegationSurface,
    ) -> CustomerKeyRefusedError:
        """Build the no-registered-key refusal."""
        return cls(
            ModelCustomerKeyRefusal(
                reason=EnumCustomerKeyRefusalReason.NO_PROVIDER_KEY_REGISTERED,
                tenant_id=tenant_id,
                task_type=task_type,
                surface=surface,
                correlation_id=correlation_id,
            )
        )


class SettingsLaneChain(BaseSettings):
    """The settings store's lane-chain tenants, read here rather than in the shared
    Settings model, which the canonical-file-shape ratchet keeps from growing."""

    model_config = SettingsConfigDict(case_sensitive=False, extra="ignore", frozen=True)

    onex_lane_chain_tenant_ids: str = Field(
        default="",
        description=(
            "Comma-separated tenant ids whose delegation chain the settings store "
            "declares for their lane (local, then OpenRouter, then Claude). Such a "
            "tenant is a lane of ours, not a customer: its route is one rung of the "
            "chain and a refused answer climbs to the next live tier. A customer's "
            "own-key session is never listed here and never leaves its chosen provider. "
            "Empty means no lane tenant."
        ),
    )


def lane_chain_tenant_ids() -> frozenset[str]:
    """Tenants the settings store gives a lane chain: ours, never a customer's (OMN-19998).

    A lane tenant (the stability tenant, for one) runs on a route declared for its lane,
    and that route is one rung of the responder chain. Listing it here is what lets a
    refused answer climb to the chain's next live tier. A customer's own-key session is
    not listed and keeps talking only to the provider it chose.
    """
    raw = SettingsLaneChain().onex_lane_chain_tenant_ids
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def declared_lane_tenant() -> str:
    """The tenant declared for this lane: the runtime's own, else its one lane-chain tenant."""
    from omnimarket.config.settings import get_settings

    configured = get_settings().onex_tenant_id.strip()
    if configured:
        return configured
    declared = lane_chain_tenant_ids()
    if len(declared) == 1:
        return next(iter(declared))
    raise ValueError(
        "delegation request not published: ONEX_TENANT_ID is unset and "
        f"ONEX_LANE_CHAIN_TENANT_IDS declares {len(declared)} tenants, not one; "
        "the delegation projection refuses a terminal with no tenant"
    )


def is_customer_attributed(tenant_id: str | None) -> bool:
    """Return whether this delegation belongs to a CUSTOMER rather than to us.

    Reuses the existing house-tenant authority
    (:mod:`omnimarket.projection.tenant_isolation`) rather than minting a
    second notion of "is this ours" — the same predicate
    ``resolve_tenant_overlay`` already short-circuits on. Both representations
    of the one house identity are recognised (ADR-0027: slug on the wire, UUID
    canonically), because a request that arrives carrying the UUID form is
    still OmniNode's own work.

    Blank/whitespace is NOT customer-attributed: it is the untenanted platform
    path, which legitimately runs on the house key.
    """
    if tenant_id is None:
        return False
    normalized = tenant_id.strip()
    if not normalized:
        return False
    if normalized in lane_chain_tenant_ids():
        return False
    return normalized not in {HOUSE_TENANT_SLUG, str(HOUSE_TENANT_UUID)}


def house_credential_refs(backends: Mapping[str, object]) -> frozenset[str]:
    """Derive the set of platform credential names from resolved backends.

    Every ``api_key_ref`` and every ``api_key_env`` a platform backend
    declares.

    OMN-17372 DELETED ``api_key_env`` from every backend in the shipped
    ``bifrost_delegation.yaml``, so in practice this now returns the dotted
    ``secret_ref``/``api_key_ref`` names only. The ``api_key_env`` scan is
    deliberately KEPT as defence-in-depth rather than removed with the field:
    if one is ever re-added, it must still read as a house credential here.
    Dropping the scan would mean a re-added field made a backend look
    uncredentialed — which is precisely the defect this function exists to
    catch. (A re-added field also fails
    ``scripts/ci/check_backend_secret_discipline.py`` outright; this is the
    second layer, not the first.)

    Derived, never hardcoded: a house-credentialed backend added to the
    bifrost contract is covered the day it lands.
    """
    names: set[str] = set()
    for backend in backends.values():
        for attribute in ("api_key_ref", "api_key_env"):
            value = getattr(backend, attribute, None)
            if isinstance(value, str) and value.strip():
                names.add(value.strip())
    # OMN-20173: a backend disabled by a null endpoint is not in ``backends`` as a
    # route, but its credential is still ours. The loader carries every declared
    # backend's credential name so disabling a rung never shrinks this set.
    declared = getattr(backends, "declared_secret_refs", ())
    names.update(str(name) for name in declared if str(name).strip())
    # Named endpoint overlays carry customer-minted references. Only an actual
    # canonical registration can establish ownership; a cred_* spelling alone
    # never removes a reference from the platform set.
    customer_refs = {
        str(row["secret_ref"])
        for row in read_named_connections()
        if row["secret_ref"] and is_tenant_credential_ref(str(row["secret_ref"]))
    }
    return frozenset(names - customer_refs)


def _endpoint_host(endpoint_url: str | None) -> str | None:
    """The lowercased host of ``endpoint_url``, or ``None`` when it has none."""
    if not isinstance(endpoint_url, str) or not endpoint_url.strip():
        return None
    try:
        host = urlsplit(endpoint_url.strip()).hostname
    except ValueError:
        return None
    return host.lower() if host else None


def lab_backend_hosts(backends: Mapping[str, object]) -> frozenset[str]:
    """Derive the lab hosts from the resolved backends (INV-068).

    A lab host is the host of any backend whose ``provider`` is ``local``: the
    contract's local rungs ARE OmniNode's own GPUs, and the loader only returns
    a backend whose endpoint is complete, so a rung the lane has not bound yet
    contributes nothing (and there is nothing to reach).

    Derived, never hardcoded, for the same reason :func:`house_credential_refs`
    is: a lab rung added to the contract is covered the day it lands. The
    dangerous direction is under-claiming, so the address-class check in
    :func:`is_non_public_host` covers a lab host the contract does not name
    (for instance one registered as a house overlay row, OMN-19186).
    """
    hosts = (
        _endpoint_host(getattr(backend, "endpoint_url", None))
        for backend in backends.values()
        if getattr(backend, "provider", None) == "local"
    )
    return frozenset(host for host in hosts if host is not None)


def is_non_public_host(host: str) -> bool:
    """Whether ``host`` names something inside OmniNode's network, not the internet.

    An IP literal is non-public when it is private, loopback, link-local,
    unspecified or otherwise reserved. A name is non-public when it is
    ``localhost``, ends in a cluster/LAN suffix, or is a single label (an
    in-cluster service name). A public DNS name that RESOLVES to a private
    address is not detected here: this is a check on what the row says, not a
    resolver, and the derived lab-host set above still catches every lab host
    the contract names.
    """
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return (
            host == network_host("loopback.name")
            or host.endswith((".localhost", ".local", ".internal", ".lan", ".svc"))
            or "." not in host
        )
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_unspecified
        or address.is_reserved
    )


def routing_surface_for_runtime(
    *, tenant_id: str | None, runtime_tenant_id: str | None
) -> EnumDelegationSurface:
    """The surface a bus routing consumer serves this request on (OMN-20203).

    A runtime whose own lane tenant IS the request's customer tenant is that
    customer's deployment: the laptop profile (``make tenant-local`` then
    ``make up-local``) names the developer as the runtime's tenant, and the
    backends its overlay binds are the developer's own hardware. That is the
    CUSTOMER_LOCAL terminus, the same one the CLI applies on the same machine.
    Declaring CLOUD there refused every delegation before routing, whatever
    the overlay declared, because the pre-ladder refusal never reads it.

    Every other request is CLOUD: a runtime with no lane tenant (the default
    state of every lab and hosted lane), a request for a different tenant, and
    house or untenanted work. The house-credential check applies on both
    surfaces, so this never lets a platform credential execute customer work.
    """
    if not is_customer_attributed(tenant_id):
        return EnumDelegationSurface.CLOUD
    assert tenant_id is not None  # narrowed by is_customer_attributed
    runtime = (runtime_tenant_id or "").strip()
    if runtime and runtime == tenant_id.strip():
        return EnumDelegationSurface.CUSTOMER_LOCAL
    return EnumDelegationSurface.CLOUD


def refuse_keyless_customer_on_cloud(
    *,
    tenant_id: str | None,
    task_type: str,
    correlation_id: UUID,
    surface: EnumDelegationSurface,
    has_customer_credential: bool,
) -> None:
    """Refuse BEFORE the platform ladder runs, when there is nothing to route.

    A customer on the cloud with no registered credential has no routable
    backend at all — the platform ladder's rungs are OmniNode's own keys and
    OmniNode's own GPUs. Refusing here rather than after tier iteration is
    what makes the terminus honest: the customer is told "register a provider
    key", not "no tier has a configured endpoint for this task type", which
    is true of our config and false of their problem.
    """
    if surface is not EnumDelegationSurface.CLOUD:
        return
    if has_customer_credential:
        return
    if not is_customer_attributed(tenant_id):
        return
    assert tenant_id is not None  # narrowed by is_customer_attributed
    raise CustomerKeyRefusedError.for_missing_key(
        tenant_id=tenant_id.strip(),
        task_type=task_type,
        correlation_id=correlation_id,
        surface=surface,
    )


def enforce_customer_key_terminus(
    *,
    tenant_id: str | None,
    task_type: str,
    correlation_id: UUID,
    surface: EnumDelegationSurface,
    api_key_ref: str | None,
    api_key_env: str | None,
    backend_ref: str | None,
    house_refs: Iterable[str],
    customer_declared_backend: bool = False,
    endpoint_url: str | None = None,
    lab_hosts: Iterable[str] = (),
) -> None:
    """Refuse a resolved route that a customer must not execute.

    Applied to every route the routing authority is about to hand back, on
    both the platform-ladder and tenant-overlay paths. The overlay path needs
    it just as much: the overlay table is writable DATA, and a row whose
    ``secret_ref`` names a platform credential is house pooling by
    configuration — and it slips past the OMN-16944 minted-ref guard precisely
    because that ref is not tenant-shaped.

    Non-customer (house/untenanted) work is returned untouched: OmniNode's own
    workloads running on OmniNode's own key is not pooling.

    ``customer_declared_backend`` says the route came from the customer's OWN
    overlay row rather than from the platform ladder. It changes exactly one
    thing: what an ABSENT credential means. On the platform ladder, no
    credential means an OmniNode GPU, which we do not sell — refused on the
    cloud. On a customer-declared backend it means the customer pointed us at
    an endpoint of theirs that needs no auth, which is their infrastructure
    and their cost, so it is routable on every surface. It never softens the
    house-credential check: an overlay row naming a platform credential is
    refused either way.

    ``endpoint_url`` and ``lab_hosts`` carry INV-068's second half: OmniNode
    never provides inference to customers, so on the CLOUD surface a route
    whose endpoint host is a lab host (:func:`lab_backend_hosts`) or a
    non-public address (:func:`is_non_public_host`) is refused, whatever
    credential it carries. A customer's own credential does not make our GPU
    theirs. Omitted (``None``) the check is skipped, which is the state of
    every caller that predates it. The CUSTOMER_LOCAL surface is exempt: on the
    customer's own machine a local endpoint is the customer's own hardware.

    Raises:
        CustomerKeyRefusedError: When the route would authenticate customer
            work with a platform credential, when it points at OmniNode's own
            lab hardware, or when the surface offers no credential-free
            terminus and the customer registered no key.
    """
    if not is_customer_attributed(tenant_id):
        return
    assert tenant_id is not None  # narrowed by is_customer_attributed
    normalized_tenant = tenant_id.strip()
    house = frozenset(house_refs)

    ref = api_key_ref.strip() if isinstance(api_key_ref, str) and api_key_ref else None
    env = api_key_env.strip() if isinstance(api_key_env, str) and api_key_env else None

    if (ref is not None and ref in house) or (env is not None and env in house):
        raise CustomerKeyRefusedError(
            ModelCustomerKeyRefusal(
                reason=(EnumCustomerKeyRefusalReason.HOUSE_CREDENTIAL_ON_CUSTOMER_PATH),
                tenant_id=normalized_tenant,
                task_type=task_type,
                surface=surface,
                correlation_id=correlation_id,
                attempted_api_key_ref=ref,
                attempted_api_key_env=env,
                attempted_backend_ref=backend_ref,
            )
        )

    if surface is EnumDelegationSurface.CLOUD:
        host = _endpoint_host(endpoint_url)
        if host is not None and (
            host in {h.strip().lower() for h in lab_hosts} or is_non_public_host(host)
        ):
            raise CustomerKeyRefusedError(
                ModelCustomerKeyRefusal(
                    reason=EnumCustomerKeyRefusalReason.LAB_BACKEND_ON_CUSTOMER_PATH,
                    tenant_id=normalized_tenant,
                    task_type=task_type,
                    surface=surface,
                    correlation_id=correlation_id,
                    attempted_api_key_ref=ref,
                    attempted_api_key_env=env,
                    attempted_backend_ref=backend_ref,
                )
            )

    if ref is None and env is None:
        # No credential at all. Three different facts wear this same shape:
        #   * the customer's own auth-free endpoint (overlay row, no
        #     secret_ref) — their infrastructure, their cost, routable
        #     anywhere;
        #   * a free local backend on the customer's own machine — nothing of
        #     ours is involved, so this is the honest CLI terminus;
        #   * a free local backend in OUR cloud — that is an OmniNode GPU, and
        #     we do not sell inference, so it is a refusal.
        if customer_declared_backend:
            return
        if surface is EnumDelegationSurface.CUSTOMER_LOCAL:
            return
        raise CustomerKeyRefusedError(
            ModelCustomerKeyRefusal(
                reason=EnumCustomerKeyRefusalReason.NO_PROVIDER_KEY_REGISTERED,
                tenant_id=normalized_tenant,
                task_type=task_type,
                surface=surface,
                correlation_id=correlation_id,
                attempted_backend_ref=backend_ref,
            )
        )

    # A credential that is neither a platform credential nor absent is the
    # customer's own — the minted ``cred_…`` shape or a per-tenant overlay
    # ref. Routable on every surface.
    return


__all__: list[str] = [
    "CUSTOMER_KEY_REMEDIATION",
    "CUSTOMER_LOCAL_KEY_REMEDIATION",
    "CUSTOMER_PROVIDER_KEY_ABSENT_ERROR_CODE",
    "CUSTOMER_PROVIDER_KEY_ABSENT_ONEX_CODE",
    "CUSTOMER_PROVIDER_KEY_REJECTED_MESSAGE",
    "CustomerKeyRefusedError",
    "EnumCustomerKeyRefusalReason",
    "EnumDelegationSurface",
    "ModelCustomerKeyRefusal",
    "enforce_customer_key_terminus",
    "house_credential_refs",
    "is_customer_attributed",
    "is_non_public_host",
    "lab_backend_hosts",
    "refuse_keyless_customer_on_cloud",
    "routing_surface_for_runtime",
]
