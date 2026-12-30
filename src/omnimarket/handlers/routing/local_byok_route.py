# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local path's BYOK route: a customer's own key replaces the house rung (OMN-18694).

On the hosted path a customer's registered key becomes a
``delegation_routing_tenant_overlay`` row, and
``_decision_from_tenant_overlay`` selects it. The local path
(``LocalDelegationDispatchPort``) never reaches that reducer: it has no broker
and no Postgres, and resolves its backend straight out of
``bifrost_delegation.yaml`` through ``resolve_delegation_backend``. Every cloud
rung in that file carries a HOUSE ``secret_ref`` (``llm.<provider>.<field>``).

So on a customer machine, before this module, the only cloud route that existed
was one authenticated with OUR credential. That is what OMN-17082 forbids and
what OMN-18694 AC3 falsifies.

What this module does
---------------------
:func:`substitute_local_byok_route` is a single transform applied to an
already-resolved backend:

* the backend carries no ``secret_ref`` -- a free local rung on owned hardware
  -- and is returned UNCHANGED. Cheapest-first is unaffected: a customer with a
  local model still uses it, and pays nobody;
* the backend carries a HOUSE ``secret_ref`` and the customer has registered a
  key for that provider -- it is REPLACED by the declared BYOK backend, carrying
  the customer's own minted reference;
* the backend carries a HOUSE ``secret_ref`` and the customer has registered
  nothing -- it is returned unchanged, and fails closed one frame later when the
  house reference does not resolve on their machine. This module does not
  manufacture a refusal the secret boundary already owns.

A deployment overlay can place registered keys in an in-process escalation tier. This
makes a key reachable even when the platform has no unpinned rung for its
provider. Same-provider substitution remains available for existing routes.

Nothing here reads a secret VALUE. The catalogue supplies the endpoint and
budgets; the local credential adapter supplies the REFERENCE and the model the
key resolved at registration (OMN-20157); the value is resolved at the effect
boundary and nowhere else.

Related:
    - OMN-18694: gap A, a customer's OpenRouter key routes a local delegation
    - OMN-17372 / OMN-17353: the declared BYOK provider catalogue
    - OMN-17082: no house credential may answer customer work
    - OMN-16944: a tenant-shaped ref never sees an env fallback
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import NamedTuple

from omnibase_infra.errors import ProtocolConfigurationError

from omnimarket.handlers.model_catalog import catalog_config, runtime_catalog_entry
from omnimarket.handlers.openai_compatible_endpoint import registered_endpoint_url
from omnimarket.handlers.routing.byok_model_discovery import get_models_json
from omnimarket.handlers.routing.byok_provider_backends import (
    BYOK_MODEL_UNRESOLVED,
    ByokPlanNotPermittedError,
    ModelByokProviderBackend,
    customer_provider_catalogue,
    resolve_byok_backend_by_id,
    resolve_byok_provider_backend,
)
from omnimarket.handlers.routing.delegation_backend_resolution import (
    ModelResolvedDelegationBackend,
    load_bifrost_backends,
    resolve_delegation_backend,
)
from omnimarket.handlers.routing.delegation_limits import output_timeout_ms
from omnimarket.handlers.routing.routing_tiers_path import (
    load_delegation_routing_overlay,
)
from omnimarket.inference.local_byok_credential_adapter import (
    LOCAL_INSTALL_TENANT_ID,
    MODEL_CHOSEN_BY_CATALOGUE,
    local_byok_key_test_failed,
    local_model_tests_path,
    local_table_credential_ref,
    registered_local_byok_providers,
    resolve_local_byok_credential_model,
    resolve_local_byok_credential_models,
    resolve_local_byok_credential_plan,
    resolve_local_byok_credential_ref,
    resolve_local_byok_model_chooser,
)
from omnimarket.inference.provider_quota_state import (
    ModelProviderQuotaSnapshot,
    quota_block_for_backend,
)
from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.nodes.node_model_setup_effect.connection_storage import (
    read_named_connections,
)
from omnimarket.nodes.node_model_setup_effect.models.model_endpoint_connection import (
    ModelEndpointConnection,
)
from omnimarket.nodes.node_model_setup_effect.models.model_model_setup_result import (
    ModelModelTestResult,
)
from omnimarket.nodes.node_secret_store_effect.handlers.delegation_key_store import (
    machine_store_declared,
)


def is_registered_named_connection_route(
    backend: ModelResolvedDelegationBackend,
) -> bool:
    """Require the actual canonical connection binding, never an id prefix alone."""
    for row in read_named_connections():
        connection = ModelEndpointConnection.model_validate(row)
        if backend.model_id not in connection.models:
            continue
        if (
            backend.backend_id == connection.backend_id(backend.model_id)
            and backend.endpoint_ref == connection.url + "/v1/chat/completions"
            and backend.secret_ref == connection.secret_ref
        ):
            return True
    return False


logger = logging.getLogger(__name__)

#: The shape of a HOUSE credential reference on a platform rung. Identical to
#: ``byok_provider_backends._HOUSE_SECRET_REF_PATTERN`` by intent: the middle
#: segment of ``llm.<provider>.<field>`` is the provider slug a customer
#: registers a key under, which is what makes the substitution addressable.
HOUSE_SECRET_REF_PATTERN: re.Pattern[str] = re.compile(
    r"^llm\.(?P<slug>[a-z0-9_-]+)\.[a-z0-9_]+$"
)


def house_provider_slug(secret_ref: str | None) -> str | None:
    """Return the provider slug a house ``secret_ref`` names, or ``None``.

    ``None`` for an absent ref (a keyless local rung) and for any ref that is
    not house-shaped -- notably a tenant-minted ``cred_...`` ref, which is
    already a customer's and must never be substituted a second time.
    """
    if not secret_ref:
        return None
    match = HOUSE_SECRET_REF_PATTERN.fullmatch(secret_ref)
    return match.group("slug") if match is not None else None


def substitute_local_byok_route(
    backend: ModelResolvedDelegationBackend,
    *,
    db_path: Path | None = None,
) -> ModelResolvedDelegationBackend:
    """Replace a house-keyed rung with the customer's own BYOK route, if any.

    Pure with respect to routing inputs: the only external read is the local
    credential adapter's REFERENCE lookup, which returns no secret material.

    Args:
        backend: the backend the tier ladder resolved.
        db_path: the local credential database; defaults to the existing
            ``~/.omninode/delegation/delegation.sqlite``.

    Returns:
        The BYOK-substituted backend, or ``backend`` unchanged when no
        substitution applies. Never returns ``None`` -- a caller always has a
        route to attempt or a refusal to surface.
    """
    slug = house_provider_slug(backend.secret_ref)
    if slug is None:
        return backend

    # OMN-20157: the plan the customer's key was registered under selects the
    # product endpoint. A registration that recorded none resolves the
    # provider's default plan, which is what every earlier route meant. A
    # recorded plan the catalogue no longer declares resolves to nothing and
    # fails closed rather than falling back to another product's endpoint.
    plan = resolve_local_byok_credential_plan(slug, db_path=db_path)
    byok = resolve_byok_provider_backend(slug, plan=plan)
    if byok is None:
        # The provider is house-keyed but the catalogue does not offer it to
        # customers (``not_offered``, e.g. vertex), or the recorded plan is not
        # declared. Nothing to substitute; the house ref fails closed at the
        # secret boundary on a customer machine.
        return backend

    route = _registered_byok_route(
        byok, replaced=backend, tier=backend.tier, db_path=db_path
    )
    if route is None:
        return backend
    return _keep_eval_arm_model(route, replaced=backend)


def local_install_ref(secret_ref: str | None) -> bool:
    """Whether ``secret_ref`` is a ``cred_localinstall_`` row of this machine's delegation database."""
    return bool(secret_ref) and str(secret_ref).startswith(
        f"cred_{LOCAL_INSTALL_TENANT_ID}_"
    )


def _note_ignored_local_row(provider: str, *, db_path: Path | None) -> None:
    """Log a host-local ``cred_localinstall_`` row a store machine ignores (OMN-21148).

    On a customer laptop the machine's database is its store. On a machine whose overlay names a
    store, every key lives in that store and is read by reference (the adapter lists the store,
    never the table): a host-local row is a copy, so it is ignored, named in the log (never a
    value), and the rung keeps its own store reference, which the store answers or refuses by name.
    """
    if not machine_store_declared():
        return
    local = local_table_credential_ref(provider, db_path=db_path)
    if not local_install_ref(local):
        return
    logger.warning(
        "LocalByokRoute: this machine reads keys from its declared secret store; "
        "a host-local credential row is not a source and is ignored (OMN-21148)"
    )


def _keep_eval_arm_model(
    route: ModelResolvedDelegationBackend,
    *,
    replaced: ModelResolvedDelegationBackend,
) -> ModelResolvedDelegationBackend:
    """Keep an eval arm's own model when the registered key stands in for it.

    OMN-23751. An eval arm exists to measure one named model, and only a run
    that pins its backend id reaches it. The registered key still authenticates
    the call (the team is its own customer), but the model the key resolved at
    registration is not the one under test: running it would score a different
    model under the arm's name. Any other substituted rung keeps the key's model.
    """
    overlay = load_delegation_routing_overlay()
    if overlay.eval_arms is None:
        return route
    arm = overlay.eval_arms.arm_by_backend_id().get(replaced.backend_id)
    if arm is None:
        return route
    return with_byok_model(route, arm.slug).model_copy(
        update={
            "model_id_source": (
                f"eval arm {replaced.backend_id} slug, from the delegation routing "
                "overlay eval_arms (OMN-23751)"
            ),
        }
    )


def model_output_budget(
    row: ModelByokProviderBackend, model_id: str
) -> tuple[int, ModelCatalogEntry]:
    """The request ceiling and the same entry used to price the call.

    Route resolution and the call both read only the models.dev copy kept under
    the ONEX home, else the price list shipped in the install, never the network.
    """
    limit, entry = catalog_output_budget(row.provider, model_id)
    if row.max_tokens is not None:
        # A backend row that declares its own ceiling is a deliberate override
        # in the settings store; the packaged catalogue declares none.
        limit = min(row.max_tokens, limit)
    return limit, entry


def catalog_output_budget(
    provider: str, model_id: str
) -> tuple[int, ModelCatalogEntry]:
    """The model's own documented maximum output, and the entry it came from.

    OMN-27504: the model is the only cap. A model whose limit no source states
    gets the declared ``output_budget.fallback_tokens`` from model_catalog.yaml.
    """
    entry = runtime_catalog_entry(provider, model_id)
    limit = entry.max_output_tokens
    if limit is None:
        limit = int(catalog_config()["output_budget"]["fallback_tokens"])
    return limit, entry


def model_budget_backend(backend_id: str) -> ModelByokProviderBackend | None:
    return resolve_byok_backend_by_id(backend_id)


def with_byok_model(
    route: ModelResolvedDelegationBackend, model_id: str
) -> ModelResolvedDelegationBackend:
    """Carry the selected model's own budget through a pin, choice or retry."""
    if route.model_id == model_id:
        return route
    row = model_budget_backend(route.backend_id)
    budget = route.max_tokens
    if row is not None:
        budget, _ = model_output_budget(row, model_id)
    return route.model_copy(update={"model_id": model_id, "max_tokens": budget})


def _registered_byok_route(
    byok: ModelByokProviderBackend,
    *,
    replaced: ModelResolvedDelegationBackend | None,
    tier: str,
    db_path: Path | None,
    pinned: bool = False,
) -> ModelResolvedDelegationBackend | None:
    """Build the route for ``byok`` on the customer's registered key, if there is one.

    ``None`` when the customer has registered no key for the provider: no route
    is minted, and no house credential answers in its place. ``replaced`` is the
    house rung this route stands in for, or ``None`` when the customer pinned the
    catalogue backend or the provider has no house rung at all.

    OMN-21259: ``None`` too when the key failed its last pinned test, unless the
    caller ``pinned`` this backend: ``onex models test`` pins it to prove the key
    again, and only a pass makes it routable.
    """
    slug = byok.provider
    customer_ref = resolve_local_byok_credential_ref(slug, db_path=db_path)
    if customer_ref is None:
        _note_ignored_local_row(slug, db_path=db_path)
        return None
    if not pinned and local_byok_key_test_failed(slug, db_path=db_path):
        logger.info(
            "LocalByokRoute: skipping provider=%s; its key failed its last test",
            byok.provider,
        )
        return None

    # OMN-20157: the model is the one the customer's KEY resolved from the
    # provider's own model list at registration, not an id pinned in the
    # catalogue and not the house rung's (which only says what OUR key can
    # use). A registration that could not resolve one carries the unresolved
    # marker, and the effect resolves it with the key before the call.
    model_id = (
        resolve_local_byok_credential_model(slug, db_path=db_path)
        or BYOK_MODEL_UNRESOLVED
    )

    # Logged values are taken from the CATALOGUE row, never from anything
    # derived from a ``secret_ref``. ``slug`` and ``customer_ref`` are both
    # safe to print by construction -- a provider slug is a public string and a
    # minted reference carries no secret material -- but both are taint-derived
    # from a field named ``secret_ref``, and a log line that a scanner cannot
    # prove clean is a log line that gets argued about on every future PR.
    # ``byok.provider`` and ``byok.backend_id`` are read out of
    # ``byok_provider_backends.v1.yaml`` and carry the same information.
    logger.info(
        "LocalByokRoute: routing provider=%s on the locally registered BYOK route %s",
        byok.provider,
        byok.backend_id,
    )
    # OMN-27504: the output budget is the selected model's own maximum, and the
    # timeout follows from it unless the row declares one; neither is inherited
    # from the house rung this route replaces.
    max_tokens, _ = model_output_budget(byok, model_id)
    timeout_ms = byok.timeout_ms or output_timeout_ms(max_tokens)
    return ModelResolvedDelegationBackend(
        backend_id=byok.backend_id,
        model_id=model_id,
        # OMN-21263: a generic OpenAI-compatible key's endpoint is its registered URL.
        endpoint_ref=registered_endpoint_url(byok, db_path=db_path),
        tier=tier,
        inference_protocol=byok.inference_protocol,
        # The catalogue's budgets are the customer's, not the house rung's.
        max_tokens=max_tokens,
        timeout_ms=timeout_ms,
        extra_headers=dict(replaced.extra_headers) if replaced else {},
        # The whole point: the customer's minted reference, never the house one.
        secret_ref=customer_ref,
        # OMN-19765: name WHICH backend this substitution replaced, so a
        # caller who pinned that backend's id (e.g. ``cloud-glm``) can be told
        # their pin was honoured by this BYOK rung rather than escalated off.
        substituted_from_backend_id=replaced.backend_id if replaced else None,
        # OMN-16944 belt and braces. ``resolve_api_key_async`` drops this
        # unconditionally for a tenant-shaped ref, so the guarantee does not
        # rest on this line -- but declaring no env fallback means there is
        # nothing for a future call site to thread through either.
        api_key_env=None,
        model_id_source=(
            "provider model list via byok_provider_backends.v1.yaml "
            "model_preference (local BYOK credential registered for provider "
            f"{slug!r} plan {byok.plan!r})"
        ),
    )


class ByokKeyNotRegisteredError(RuntimeError):
    """The customer named a BYOK backend and has registered no key for it (OMN-17373).

    Names the provider and the one command that fixes it. Never a fallback: a
    customer's work is never answered on a house or lab model.
    """


class ByokPinNotPermittedError(RuntimeError):
    """OMN-20157: a pin names a row declared customer_routable false; never a fallback."""

    def __init__(self, row: ModelByokProviderBackend) -> None:
        refusal = ByokPlanNotPermittedError(row)
        self.code = refusal.code
        self.provider = refusal.provider
        self.plan = refusal.plan
        super().__init__(
            f"{self.code}: {refusal.message} The pinned backend {row.backend_id!r} "
            "is never routed."
        )


def resolve_pinned_byok_route(
    backend_id: str,
    *,
    db_path: Path | None = None,
) -> ModelResolvedDelegationBackend | None:
    """Resolve a customer's ``--backend-id byok-<provider>`` pin from the catalogue.

    OMN-17373 defect 1. The bifrost config declares only platform rungs, so a
    catalogue backend id never resolved there. Returns ``None`` when
    ``backend_id`` is not a catalogue backend (the caller resolves it as a
    platform rung, exactly as before).

    Raises:
        ByokPinNotPermittedError: ``backend_id`` names a catalogue row declared
            ``customer_routable: false``; the pin never falls back.
        ByokKeyNotRegisteredError: ``backend_id`` is a catalogue backend and the
            customer has registered no key, or one registered under a different
            plan of the provider, for it.
    """
    row = resolve_byok_backend_by_id(backend_id)
    if row is None:
        return None
    if not row.customer_routable:
        raise ByokPinNotPermittedError(row)
    plan = resolve_local_byok_credential_plan(row.provider, db_path=db_path)
    registered = resolve_byok_provider_backend(row.provider, plan=plan)
    route = (
        _registered_byok_route(
            row, replaced=None, tier=_BYOK_TIER, db_path=db_path, pinned=True
        )
        if registered is not None and registered.backend_id == row.backend_id
        else None
    )
    if route is None:
        raise ByokKeyNotRegisteredError(_missing_key_message(row.provider, backend_id))
    return route


def substitute_any_registered_byok_route(
    backend: ModelResolvedDelegationBackend,
    *,
    db_path: Path | None = None,
) -> ModelResolvedDelegationBackend:
    """Route a customer's work on a key for ANY catalogue provider (OMN-17373 defect 2).

    :func:`substitute_local_byok_route` only fires for a provider the platform
    holds a rung on. A provider declared ``mirrors_house_rung: false`` has none,
    so its customer's key could never route. This is the unpinned counterpart:
    when ``backend`` still carries a HOUSE ``secret_ref`` after that
    substitution (a platform credential the customer does not hold), the first
    provider in the catalogue the customer has a key for answers instead.

    A keyless local rung, and a rung already carrying a customer's own
    reference, are returned unchanged. With no registered key the rung is
    returned unchanged too and the caller's refusal names the missing key.
    """
    if house_provider_slug(backend.secret_ref) is None:
        return backend
    registered = registered_local_byok_providers(db_path=db_path)
    unchosen: ModelResolvedDelegationBackend | None = None
    for provider in customer_provider_catalogue():
        if provider not in registered:
            continue
        plan = resolve_local_byok_credential_plan(provider, db_path=db_path)
        byok = resolve_byok_provider_backend(provider, plan=plan)
        if byok is None:
            continue
        route = _registered_byok_route(
            byok, replaced=backend, tier=backend.tier, db_path=db_path
        )
        if route is None:
            continue
        if not has_no_chosen_model(route, db_path=db_path):
            return route
        unchosen = unchosen or route
    # OMN-21365: with no chosen model anywhere the route is still named, so the
    # dispatch can tell the customer to choose one instead of sending it.
    return unchosen or backend


#: The backend a local model server declared by ``onex models add local`` gets
#: (OMN-21162); the n-th local model is ``local-url-<n>`` (OMN-21211).
LOCAL_URL_BACKEND = "local-url"

_LOCAL_URL_ID = re.compile(rf"{re.escape(LOCAL_URL_BACKEND)}(-[2-9]|-[1-9][0-9]+)?")


def local_url_backend_id(position: int) -> str:
    """The backend id of the local model at ``position``, counting from 1.

    The id only has to be unique: the order a run tries the local models in is
    their order in the overlay, which ``onex models reorder local`` sets.
    """
    return LOCAL_URL_BACKEND if position == 1 else f"{LOCAL_URL_BACKEND}-{position}"


def is_local_url_backend(backend_id: object) -> bool:
    """Whether ``backend_id`` names a local model ``onex models add local`` declared."""
    return (
        isinstance(backend_id, str) and _LOCAL_URL_ID.fullmatch(backend_id) is not None
    )


def server_of(endpoint_url: str) -> str:
    """The base URL that a complete chat endpoint was made from."""
    return endpoint_url.removesuffix("/v1/chat/completions")


def _server_base(url: str) -> str:
    """A server's base URL, from its base or its complete chat endpoint."""
    return server_of(url.rstrip("/")).removesuffix("/v1")


def own_local_test(
    recorded: object, endpoint_url: str, model_id: str
) -> ModelModelTestResult | None:
    """``recorded`` when it is a test of ``model_id`` on the server at ``endpoint_url``.

    The one rule routing, ``onex models list`` and the pages share. A record is kept
    under a backend id, which the model or server that takes its place takes over,
    so it counts only for its own (OMN-26620 AC182, AC185). A record that cannot be
    read is none; one that names no server counts for its model.
    """
    if not isinstance(recorded, Mapping):
        return None
    try:
        test = ModelModelTestResult.model_validate(dict(recorded))
    except ValueError:
        return None
    if test.model != model_id:
        return None
    elsewhere = test.endpoint and _server_base(test.endpoint) != _server_base(
        endpoint_url
    )
    return None if elsewhere else test


def local_model_test_failed(
    endpoint_url: str,
    model_id: str,
    *,
    last_test: object = None,
    db_path: Path | None = None,
) -> bool:
    """True when ``model_id``'s own last test on the server at ``endpoint_url``
    failed (OMN-26620 AC97).

    The one rule routing and the Models page share, as
    ``local_byok_key_test_failed`` is for a key. ``last_test`` is the record
    ``onex models list --json`` gives for that server (``local_models[].last_test``);
    without it the same record is read from disk. A model never tested, a
    record that cannot be read as the listing reads it, one that names no
    server, or one of another model or server, is no failure.
    """
    base = _server_base(endpoint_url)
    if last_test is None:
        try:
            recorded = json.loads(
                local_model_tests_path(db_path).read_text(encoding="utf-8")
            )
            last_test = next(
                (
                    recorded.get(f"local:{backend.get('backend_id')}")
                    for backend in load_bifrost_backends()
                    if is_local_url_backend(backend.get("backend_id"))
                    and _server_base(str(backend.get("endpoint_url") or "")) == base
                    and backend.get("model_name") == model_id
                ),
                None,
            )
        except (OSError, ValueError, AttributeError, ProtocolConfigurationError):
            return False
    # The listing's own reading: what Models shows as Not tested skips nothing.
    test = own_local_test(last_test, endpoint_url, model_id)
    # A failure that names no server cannot be tied to this one.
    return test is not None and test.status == "failed" and test.endpoint is not None


#: How old a failure must be before its server is asked again, and how long the
#: question may take (OMN-26620 AC97 point 7).
_RECHECK_AFTER = timedelta(minutes=5)
_RECHECK_TIMEOUT_S = 3


class LocalModelRecheck(NamedTuple):
    """One failed local model asked about again, and whether it is back."""

    model_id: str
    base_url: str
    back: bool


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _test_records(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_record(path: Path, key: str, record: dict[str, object]) -> None:
    """Replace one local model's record, and the provider's when it is the same."""
    data = _test_records(path)
    data[key] = record
    provider = data.get("local")
    if isinstance(provider, dict) and provider.get("backend_id") == record.get(
        "backend_id"
    ):
        data["local"] = record
    temporary = path.with_suffix(".recheck.tmp")
    temporary.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    temporary.replace(path)


def _due(record: Mapping[str, object], now: datetime) -> bool:
    """More than five minutes since the failure, or its time cannot be read."""
    try:
        return now - datetime.fromisoformat(str(record["tested_at"])) > _RECHECK_AFTER
    except (KeyError, ValueError, TypeError):
        return True


def _listed_models(base: str) -> frozenset[str]:
    """The models the server at ``base`` lists; none when it does not answer.

    The limit is for the whole answer. The transport's own timeout starts again
    at every read, so the question is asked on a thread left behind when late.
    """
    answers: list[object] = []

    def ask() -> None:
        # Any failure is the answer: it is not answering.
        with contextlib.suppress(Exception):
            answers.append(
                get_models_json(
                    url=f"{base}/v1/models", timeout_seconds=_RECHECK_TIMEOUT_S
                )
            )

    asking = threading.Thread(target=ask, name="local-model-recheck", daemon=True)
    asking.start()
    asking.join(_RECHECK_TIMEOUT_S)
    listed = answers[0] if answers and not asking.is_alive() else None
    data = listed.get("data") if isinstance(listed, dict) else None
    if not isinstance(data, list):
        return frozenset()
    return frozenset(
        str(item["id"]) for item in data if isinstance(item, dict) and item.get("id")
    )


@contextlib.contextmanager
def _records_locked(path: Path) -> Iterator[None]:
    """One caller at a time reads and rewrites the records, across processes."""
    import fcntl

    descriptor = os.open(path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield
    finally:
        os.close(descriptor)


#: A failed record claimed for one re-check: its key, model and claimed record.
type _Claim = tuple[str, str, dict[str, object]]


def _claim_due(
    path: Path,
    backends: Sequence[Mapping[str, object]],
    asked_at: datetime,
    *,
    at_once: bool = False,
) -> dict[str, list[_Claim]]:
    """The failed models due to be asked about, by server, claimed by this caller.

    With ``at_once`` every failed model is due.

    Their time is moved to now before anyone is asked, so another caller finds
    nothing due. The five minutes are each model's own: one that failed since
    stays as it is, though its server is asked for another.
    """
    records = _test_records(path)
    claimed: dict[str, list[_Claim]] = {}
    for backend in backends:
        backend_id = backend.get("backend_id")
        endpoint = str(backend.get("endpoint_url") or "")
        model_id = str(backend.get("model_name") or "")
        if not is_local_url_backend(backend_id) or not endpoint:
            continue
        key = f"local:{backend_id}"
        record = records.get(key)
        if (
            isinstance(record, dict)
            and local_model_test_failed(endpoint, model_id, last_test=record)
            and (at_once or _due(record, asked_at))
        ):
            claim = {**record, "tested_at": asked_at.isoformat()}
            _write_record(path, key, claim)
            claimed.setdefault(_server_base(endpoint), []).append(
                (key, model_id, claim)
            )
    return claimed


def recheck_failed_local_models(
    *,
    db_path: Path | None = None,
    now: Callable[[], datetime] | None = None,
    at_once: bool = False,
) -> tuple[LocalModelRecheck, ...]:
    """Ask again about each local model that failed over five minutes ago
    (OMN-26620 AC97 point 7), so a server that came back is used by itself.

    Each server is asked once, with one limit for its whole answer, for all of
    its models that are due. A listed
    model is recorded as passed; otherwise the new failure time stands, so a
    dead server is asked at most once every five minutes. A test recorded while
    the server was being asked is never overwritten.

    ``at_once`` asks without the five minutes, for a run that no other model can
    answer (AC211). The servers are asked side by side: several that are off, on a
    computer away from its network, hold the run no longer than one.
    """
    path = local_model_tests_path(db_path)
    if not path.is_file():
        return ()
    try:
        backends = load_bifrost_backends()
        with _records_locked(path):
            claimed = _claim_due(path, backends, (now or _utc_now)(), at_once=at_once)
    except (OSError, ValueError, ProtocolConfigurationError):
        return ()  # an unreadable or unwritable record leaves the models as they were
    if not claimed:
        return ()
    checked: list[LocalModelRecheck] = []
    with ThreadPoolExecutor(max_workers=len(claimed)) as asking:
        answers = tuple(asking.map(_listed_models, claimed))
    for (base, claims), listed in zip(claimed.items(), answers, strict=True):
        for key, model_id, claim in claims:
            back = model_id in listed
            if back:
                passed = {
                    **claim,
                    "status": "passed",
                    "reason": None,
                    "duration_ms": None,
                }
                with contextlib.suppress(OSError), _records_locked(path):
                    if _test_records(path).get(key) == claim:
                        _write_record(path, key, passed)
            checked.append(LocalModelRecheck(model_id, base, back))
    return tuple(checked)


def local_model_tests_recorded() -> bool:
    """True when any local model test was ever recorded on this machine.

    Amended 2026-12-07 (OMN-26620, Tests Split 7/20 on #7450): with none
    recorded no local model failed a test, so a run neither re-asks a server
    nor re-reads the overlay for failed models.
    """
    return local_model_tests_path().is_file()


def skipped_local_model_routes(
    task_type: str,
) -> tuple[ModelResolvedDelegationBackend, ...]:
    """The declared local models routing leaves out: each failed its last test."""
    # Amended 2026-12-07 (OMN-26620, Tests Split 7/20 on #7450): with no test
    # recorded no model failed one, so the overlay is not read and parsed again
    # on every unpinned run.
    if not local_model_tests_recorded():
        return ()
    return tuple(
        route
        for route in _declared_local_model_routes(task_type)
        if local_model_test_failed(route.endpoint_ref, route.model_id)
    )


def registered_local_model_routes(
    task_type: str,
) -> tuple[ModelResolvedDelegationBackend, ...]:
    """The customer's own local models, first tried first (OMN-21211).

    One whose own last test failed is left out until a test passes
    (OMN-26620 AC97). Read from the same bifrost overlay the dispatch resolves every backend
    through, in overlay order. A run on this machine tries them, in this order,
    before its ladder, and so before any key. Empty when none is declared or
    the overlay cannot be read; a run then starts on its ladder as before.
    """
    return tuple(
        route
        for route in _declared_local_model_routes(task_type)
        if not local_model_test_failed(route.endpoint_ref, route.model_id)
    )


def _declared_local_model_routes(
    task_type: str,
) -> tuple[ModelResolvedDelegationBackend, ...]:
    """Every declared local model's route, tested or not, in overlay order."""
    try:
        backends = load_bifrost_backends()
    except (OSError, ValueError, ProtocolConfigurationError):
        return ()
    routes: list[ModelResolvedDelegationBackend] = []
    for backend in backends:
        backend_id = backend.get("backend_id")
        if not is_local_url_backend(backend_id) or not backend.get("endpoint_url"):
            continue
        try:
            routes.append(
                resolve_delegation_backend(task_type, backend_id=str(backend_id))
            )
        except (ValueError, ProtocolConfigurationError):
            continue
    return tuple(routes)


def has_no_chosen_model(
    route: ModelResolvedDelegationBackend, *, db_path: Path | None = None
) -> bool:
    """True when ``route`` is a customer key route with no model the customer chose.

    OMN-21365. On a provider where the customer chooses, a route carrying the
    unresolved marker, or a model the catalogue picked, is refused by the effect
    with ``BYOK_MODEL_NOT_CHOSEN``. No ladder sends a request to it.
    """
    row = resolve_byok_backend_by_id(route.backend_id)
    if row is None or not row.customer_chooses_model:
        return False
    return route.model_id == BYOK_MODEL_UNRESOLVED or (
        resolve_local_byok_model_chooser(route.secret_ref, db_path=db_path)
        == MODEL_CHOSEN_BY_CATALOGUE
    )


def registered_byok_tier_name() -> str | None:
    """The customer-key tier named by this deployment's overlay, if declared."""
    policy = load_delegation_routing_overlay().registered_byok_tier
    return policy.name if policy is not None else None


def registered_byok_routes(
    *,
    db_path: Path | None = None,
    quota_state: ModelProviderQuotaSnapshot | None = None,
) -> tuple[ModelResolvedDelegationBackend, ...]:
    """Resolve the registered responders in insertion order, without key values.

    Only routable catalogue plans with a local registration can join the tier.
    A snapshot is passed into the routing authority by the local composition;
    the deployed reducer never reads this machine's credential store.
    """
    policy = load_delegation_routing_overlay().registered_byok_tier
    if policy is None:
        return ()
    routes: list[ModelResolvedDelegationBackend] = []
    for provider in registered_local_byok_providers(
        db_path=db_path, registration_order=True
    ):
        plan = resolve_local_byok_credential_plan(provider, db_path=db_path)
        byok = resolve_byok_provider_backend(provider, plan=plan)
        if byok is None or not byok.customer_routable:
            continue
        route = _registered_byok_route(
            byok, replaced=None, tier=policy.name, db_path=db_path
        )
        if (
            route is not None
            and not has_no_chosen_model(route, db_path=db_path)
            and quota_block_for_backend(
                quota_state,
                endpoint_url=route.endpoint_ref,
                api_key_ref=route.secret_ref,
                model_name=route.model_id,
            )
            is None
        ):
            routes.append(route)
    return tuple(routes)


def next_chosen_model_byok_route(
    failed: ModelResolvedDelegationBackend,
    *,
    tried_models: frozenset[tuple[str, str]],
    db_path: Path | None = None,
    quota_state: ModelProviderQuotaSnapshot | None = None,
) -> ModelResolvedDelegationBackend | None:
    """The next model the customer chose for the key behind ``failed``, or ``None`` (OMN-21059).

    ``onex models`` keeps an ordered list of models per key. The route a key
    resolves to carries the first; when that model fails, the run stays on the
    same key and moves to the next entry of the list that this dispatch has not
    tried, in the order the customer set. ``tried_models`` holds the
    ``(backend_id, model_id)`` pairs already attempted, and ``failed`` itself
    counts as tried, so the walk ends with the list.

    ``None`` when ``failed`` is not a customer key route, when the key stores no
    list, or when every listed model was tried. The caller then moves on to the
    customer's next key exactly as before. Never a house key: the route is
    rebuilt from the customer's own registration.
    """
    row = resolve_byok_backend_by_id(failed.backend_id)
    if row is None:
        return None
    attempted = tried_models | {(failed.backend_id, failed.model_id)}
    for model_id in resolve_local_byok_credential_models(row.provider, db_path=db_path):
        if (row.backend_id, model_id) in attempted:
            continue
        route = _registered_byok_route(
            row, replaced=None, tier=failed.tier, db_path=db_path
        )
        if route is None:
            return None
        selected = with_byok_model(failed, model_id)
        candidate = route.model_copy(
            update={
                "model_id": selected.model_id,
                "max_tokens": selected.max_tokens,
                "timeout_ms": failed.timeout_ms,
                "extra_headers": dict(failed.extra_headers),
                "substituted_from_backend_id": failed.substituted_from_backend_id,
            }
        )
        if (
            quota_block_for_backend(
                quota_state,
                endpoint_url=candidate.endpoint_ref,
                api_key_ref=candidate.secret_ref,
                model_name=candidate.model_id,
            )
            is None
        ):
            return candidate
    return None


def next_registered_byok_route(
    failed: ModelResolvedDelegationBackend,
    *,
    tried_backend_ids: frozenset[str],
    db_path: Path | None = None,
    quota_state: ModelProviderQuotaSnapshot | None = None,
) -> ModelResolvedDelegationBackend | None:
    """The customer's next registered key after ``failed``, or ``None`` (OMN-20844).

    A customer's responders are their own keys. When the ladder has no new
    responder left after ``failed`` (the platform rungs that carry another of
    their providers can be ``explicit_pin_only``, so neither a sibling nor the
    next tier offers it), the next key they registered answers instead, in the
    catalogue order :func:`substitute_any_registered_byok_route` already uses.
    Never a house key: only a provider the customer holds a key for is named,
    and every key already tried in this dispatch is skipped, so the walk ends.
    """
    registered = registered_local_byok_providers(db_path=db_path)
    for provider in customer_provider_catalogue():
        if provider not in registered:
            continue
        plan = resolve_local_byok_credential_plan(provider, db_path=db_path)
        byok = resolve_byok_provider_backend(provider, plan=plan)
        if byok is None or byok.backend_id in tried_backend_ids:
            continue
        route = _registered_byok_route(
            byok, replaced=failed, tier=failed.tier, db_path=db_path
        )
        if (
            route is not None
            and not has_no_chosen_model(route, db_path=db_path)
            and quota_block_for_backend(
                quota_state,
                endpoint_url=route.endpoint_ref,
                api_key_ref=route.secret_ref,
                model_name=route.model_id,
            )
            is None
        ):
            # The failed route's headers belong to its own provider.
            return route.model_copy(update={"extra_headers": {}})
    return None


#: The ladder tier a pinned BYOK route reports. A customer's provider model is
#: a metered cloud model, which is what the ``cheap_cloud`` tier prices.
_BYOK_TIER = "cheap_cloud"


def _missing_key_message(provider: str, backend_id: str) -> str:
    return (
        f"Backend {backend_id!r} runs on your own {provider} key and this machine "
        f"has no key registered for {provider}. Register one with "
        f"`onex secret set llm.{provider}.api_key`, then retry. Nothing else will "
        "answer for it: a customer's work never runs on a platform credential."
    )


__all__: list[str] = [
    "HOUSE_SECRET_REF_PATTERN",
    "LOCAL_URL_BACKEND",
    "ByokKeyNotRegisteredError",
    "ByokPinNotPermittedError",
    "LocalModelRecheck",
    "has_no_chosen_model",
    "house_provider_slug",
    "is_local_url_backend",
    "local_model_test_failed",
    "local_url_backend_id",
    "model_budget_backend",
    "model_output_budget",
    "next_chosen_model_byok_route",
    "next_registered_byok_route",
    "recheck_failed_local_models",
    "registered_local_model_routes",
    "resolve_pinned_byok_route",
    "skipped_local_model_routes",
    "substitute_any_registered_byok_route",
    "substitute_local_byok_route",
    "with_byok_model",
]
