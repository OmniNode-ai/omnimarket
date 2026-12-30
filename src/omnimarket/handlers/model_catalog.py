# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The model catalogue every onex screen shows (OMN-23413).

One merge, used by /config, /model, /delegation and `onex models`: the
provider's own list decides which models exist, their ids and the provider's
published context and price; models.dev fills only what the provider did not
state, matched exactly by provider and model id; real pinned tests decide
status. What no source states stays unknown. The rules (which models.dev
provider an ONEX provider is, which capabilities are shown and how each is
read, the cache) are data in configs/model_catalog.yaml.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import stat
import tempfile
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import cache
from pathlib import Path
from typing import Any, NamedTuple

import yaml
from pydantic import SecretStr

from omnimarket.config.service_endpoints import service_endpoint_url
from omnimarket.handlers.routing.byok_catalog_providers import (
    load_byok_catalog_providers,
)
from omnimarket.handlers.routing.byok_model_listing import (
    ModelByokListedModel,
    ModelByokModelListing,
    list_byok_models,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.models.model_catalog_entry import (
    CapabilityState,
    Deployment,
    ModelCatalogEntry,
    ModelStatus,
)
from omnimarket.models.model_local_server_details import ModelLocalServerDetails

_CONFIG_PATH = Path(__file__).resolve().parents[1] / "configs" / "model_catalog.yaml"
_PRICE_LIST_DIR = Path(__file__).resolve().parents[1] / "data" / "model_prices"

#: Reads a URL within a timeout and returns its body; raises on any failure.
FetchBytes = Callable[[str, float], bytes]

_MODEL_SETUP = "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup"


class ModelsDevIndex(NamedTuple):
    """models.dev, keyed by (models.dev provider id, model id)."""

    models: Mapping[tuple[str, str], Mapping[str, Any]]
    fetched_at: str | None
    stale: bool
    error: str | None
    #: Where these entries came from: models.dev as read and kept under the ONEX
    #: home, or the price list that ships inside the install.
    source: str = "models.dev"


EMPTY_INDEX = ModelsDevIndex(models={}, fetched_at=None, stale=False, error=None)

#: The ``source`` of the index built from the price list shipped in the install.
SHIPPED_PRICE_SOURCE = "shipped price list"


@cache
def catalog_config() -> Mapping[str, Any]:
    document = yaml.safe_load(_CONFIG_PATH.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError("model_catalog.yaml must be a mapping")
    return document


def models_dev_provider_id(provider: str) -> str | None:
    """models.dev's id for an ONEX provider: the configured ``provider_ids``, else the
    provider's own id when it is on the shipped models.dev list (OMN-26688)."""
    mapped = catalog_config()["provider_ids"].get(provider)
    if mapped:
        return str(mapped)
    return provider if provider in load_byok_catalog_providers() else None


def _fetch(url: str, timeout: float) -> bytes:
    """models.dev through the delegation effect's contract transport."""
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport

    document = transport.get_provider_json(
        url=url,
        timeout_seconds=timeout,
        max_bytes=int(catalog_config()["models_dev"]["max_bytes"]),
        follow_redirects=True,
    )
    return json.dumps(document).encode("utf-8")


def _index(document: Any) -> dict[tuple[str, str], Mapping[str, Any]]:
    wanted = {
        *catalog_config()["provider_ids"].values(),
        *load_byok_catalog_providers(),
    }
    found: dict[tuple[str, str], Mapping[str, Any]] = {}
    if not isinstance(document, dict):
        return found
    for provider_id, provider in document.items():
        if provider_id not in wanted or not isinstance(provider, dict):
            continue
        models = provider.get("models")
        if isinstance(models, dict):
            for model_id, model in models.items():
                if isinstance(model, dict):
                    found[(str(provider_id), str(model_id))] = model
    return found


def _write_atomic(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".models_dev_")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(body)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load_models_dev(
    onex_home: Path,
    *,
    fetch: FetchBytes | None = None,
    now: datetime | None = None,
    force: bool = False,
) -> ModelsDevIndex:
    """models.dev from the cache, refetched when older than its configured age.

    ``force`` reads models.dev whatever the copy's age: ``onex setup`` and the
    price refresh command use it, because they are where the copy is renewed.
    A failed refetch keeps the cache and marks it stale; with no cache at all
    the index is empty and every supplemental field stays unknown.
    """
    settings = catalog_config()["models_dev"]
    path = onex_home / str(settings["cache_file"])
    moment = now or datetime.now(UTC)
    cached_at: datetime | None = None
    if path.is_file():
        cached_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    fresh = not force and (
        cached_at is not None
        and moment - cached_at < timedelta(hours=float(settings["max_age_hours"]))
    )
    error: str | None = None
    if not fresh:
        try:
            body = (fetch or _fetch)(
                service_endpoint_url(str(settings["endpoint"])),
                float(settings["timeout_seconds"]),
            )
            json.loads(body)  # never cache a body that is not JSON
            _write_atomic(path, body)
            cached_at = moment
        except Exception as exc:  # any failure: keep what is cached, say so
            error = f"models.dev could not be read ({type(exc).__name__})"
    if not path.is_file():
        return ModelsDevIndex(models={}, fetched_at=None, stale=False, error=error)
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return ModelsDevIndex(models={}, fetched_at=None, stale=True, error=error)
    return ModelsDevIndex(
        models=_index(document),
        fetched_at=cached_at.isoformat() if cached_at else None,
        stale=error is not None,
        error=error,
    )


def kept_models_dev_index(onex_home: Path | None = None) -> ModelsDevIndex:
    """The models.dev copy as kept, without any fetch.

    A session cannot renew the copy, so its age never refuses it: ``fetched_at``
    says how old it is, and ``onex setup`` and the price refresh command renew
    it. A missing or unreadable copy yields the empty index; this function never
    contacts models.dev.
    """
    settings = catalog_config()["models_dev"]
    path = (onex_home or _onex_home()) / str(settings["cache_file"])
    try:
        cached_at = datetime.fromtimestamp(path.stat().st_mtime, UTC)
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return EMPTY_INDEX
    return ModelsDevIndex(
        models=_index(document),
        fetched_at=cached_at.isoformat(),
        stale=False,
        error=None,
    )


def _decimal(value: Any) -> Decimal | None:
    """A non-negative number as Decimal through its text, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number >= 0 else None


def _onex_home() -> Path:
    """The ONEX home folder the model table and the delegation call share."""
    from omnibase_core.cli.cli_user_config import user_config_path

    return user_config_path().parent


def onex_home() -> Path:
    """The ONEX home folder; looks up ``_onex_home`` at call time."""
    return _onex_home()


def fetch_models_dev(url: str, timeout: float) -> bytes:
    """models.dev bytes; looks up ``_fetch`` at call time."""
    return _fetch(url, timeout)


@cache
def _shipped_price_list() -> Mapping[str, Any]:
    """The price list that ships inside the install (``model_price_list.v1.json``)."""
    name = str(catalog_config()["shipped_price_list"]["file"])
    document = json.loads((_PRICE_LIST_DIR / name).read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(
        document.get("providers"), dict
    ):
        raise ValueError(f"{name} must hold a providers mapping")
    return document


def shipped_pricing_index() -> ModelsDevIndex:
    """The shipped price list as an index of ``cost`` entries, read from disk only.

    It is data in the install. A session prices from it only when no models.dev
    copy is kept under the ONEX home (``pricing_models_dev_index``).
    """
    document = _shipped_price_list()
    found: dict[tuple[str, str], Mapping[str, Any]] = {}
    for provider_id, models in document["providers"].items():
        if not isinstance(models, dict):
            continue
        for model_id, price in models.items():
            if isinstance(price, list) and len(price) == 2:
                found[(str(provider_id), str(model_id))] = {
                    "cost": {"input": price[0], "output": price[1]}
                }
    return ModelsDevIndex(
        models=found,
        fetched_at=str(document.get("read_on")),
        stale=False,
        error=None,
        source=SHIPPED_PRICE_SOURCE,
    )


def pricing_models_dev_index() -> ModelsDevIndex:
    """The prices a delegation call reads to price a model: no network, ever.

    The models.dev copy kept under the ONEX home when there is one, whatever its
    age (a session cannot renew it; ``onex setup`` and ``onex models
    refresh-prices`` do), else the price list shipped in the install. A customer
    session on its own key connects only to the provider it chose.
    """
    try:
        kept = kept_models_dev_index(_onex_home())
        if kept.fetched_at is not None:
            return kept
        return shipped_pricing_index()
    except Exception:  # Any failure reading optional metadata: price unknown.
        return EMPTY_INDEX


def refresh_models_dev(onex_home: Path | None = None) -> ModelsDevIndex:
    """Read models.dev now and keep it under the ONEX home, for sessions to price from.

    The one explicit read of the price list: ``onex setup`` and ``onex models
    refresh-prices`` call it. A failed read keeps the earlier copy and says so
    in ``error``.
    """
    return load_models_dev(onex_home or _onex_home(), force=True)


def _listing_path(provider: str, onex_home: Path) -> Path:
    pattern = str(catalog_config()["provider_listing"]["cache_file"])
    return onex_home / pattern.format(provider=provider)


def remember_provider_listing(
    listing: ModelByokModelListing, onex_home: Path | None = None
) -> None:
    """Keep a provider list that was read, for later calls to price from (AC34).

    Only a list that was actually read is kept; a refused or failed read leaves
    the earlier copy as it was.
    """
    if listing.outcome != "listed":
        return
    path = _listing_path(listing.provider, onex_home or _onex_home())
    _write_atomic(path, listing.model_dump_json().encode("utf-8"))


def _recalled_listing(
    provider: str,
    onex_home: Path | None = None,
    *,
    now: datetime | None = None,
) -> tuple[ModelByokModelListing, datetime] | None:
    """The kept list for ``provider`` while younger than its age, with its kept time.

    Returns the listing and the UTC time it was kept (file mtime). A missing,
    expired, or unreadable copy yields None.
    """
    path = _listing_path(provider, onex_home or _onex_home())
    settings = catalog_config()["provider_listing"]
    max_bytes = int(settings["max_bytes"])
    # Nonblocking, regular files only: the TUI reads this on its event loop.
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
                return None
            kept_at = datetime.fromtimestamp(info.st_mtime, UTC)
            max_age = timedelta(hours=float(settings["max_age_hours"]))
            if (now or datetime.now(UTC)) - kept_at >= max_age:
                return None
            raw = source.read(max_bytes + 1)
        if len(raw) > max_bytes:
            return None
        listing = ModelByokModelListing.model_validate_json(raw.decode("utf-8"))
    except (OSError, ValueError):
        return None
    return listing, kept_at


def provider_listing_expired(
    provider: str, onex_home: Path | None = None, *, now: datetime | None = None
) -> bool:
    """True when a kept list for ``provider`` exists and is older than its age.

    No kept list, or one that is not a regular file, is not an expired list.
    """
    path = _listing_path(provider, onex_home or _onex_home())
    try:
        info = os.stat(path)
    except OSError:
        return False
    if not stat.S_ISREG(info.st_mode):
        return False
    max_age = timedelta(
        hours=float(catalog_config()["provider_listing"]["max_age_hours"])
    )
    kept_at = datetime.fromtimestamp(info.st_mtime, UTC)
    return (now or datetime.now(UTC)) - kept_at >= max_age


def recalled_provider_listing(
    provider: str, onex_home: Path | None = None, *, now: datetime | None = None
) -> ModelByokModelListing | None:
    """The kept list for ``provider`` while younger than its age, else None."""
    result = _recalled_listing(provider, onex_home, now=now)
    if result is None:
        return None
    return result[0]


def list_and_remember_models(
    provider: str, api_key: str | SecretStr
) -> ModelByokModelListing:
    """Read ``provider``'s model list for the table and keep it for later calls."""
    listing = list_byok_models(provider, api_key)
    # A list that cannot be kept is still shown; calls fall back to models.dev.
    with contextlib.suppress(OSError):
        remember_provider_listing(listing)
    return listing


def _part(metadata: Mapping[str, Any] | None, field: str) -> Mapping[str, Any]:
    """The object a models.dev entry states under ``field``, or an empty one."""
    part = metadata.get(field) if metadata else None
    return part if isinstance(part, dict) else {}


def _models_dev_cost(
    provider: str, metadata: Mapping[str, Any] | None
) -> Mapping[str, Any]:
    """What a models.dev entry states as cost. Its zeros are left out when the provider's
    row says that they mean "not known" (OMN-26688 AC17)."""
    cost = _part(metadata, "cost")
    row = resolve_byok_provider_backend(provider)
    if row and row.models_dev_zero_is_unknown:
        return {field: stated for field, stated in cost.items() if stated}
    return cost


def models_dev_price_with_read_time(
    provider: str, model_id: str, index: ModelsDevIndex | None = None
) -> tuple[tuple[Decimal, Decimal], str | None] | None:
    """A model's models.dev ``(input, output)`` USD per 1M and when it was read, or None.

    The provider's own catalogue and the model registry come first; this is read
    only for a model neither prices, from the kept copy or the shipped list
    (``pricing_models_dev_index``), never from the network. The read time is the
    ``fetched_at`` of the same index the price came from. ``provider`` is the ONEX provider id,
    mapped to models.dev's through ``provider_ids``. None when the provider has
    no models.dev id, models.dev does not list the model, or the entry states
    no input or output price, or a zero that means "not known". A caller pricing many
    models passes one ``index``, since each read of the kept copy parses the whole file.
    """
    md_provider = models_dev_provider_id(provider)
    if not md_provider:
        return None
    index = index or pricing_models_dev_index()
    cost = _models_dev_cost(provider, index.models.get((md_provider, model_id)))
    price_in, price_out = _decimal(cost.get("input")), _decimal(cost.get("output"))
    if price_in is None or price_out is None:
        return None
    return (price_in, price_out), index.fetched_at


def models_dev_price_per_1m(
    provider: str, model_id: str
) -> tuple[Decimal, Decimal] | None:
    """A model's ``(input, output)`` USD per 1M tokens as models.dev lists it, or None."""
    found = models_dev_price_with_read_time(provider, model_id)
    return found[0] if found else None


def _positive(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def _capabilities(
    metadata: Mapping[str, Any] | None, deployment: Deployment
) -> dict[str, CapabilityState]:
    found: dict[str, CapabilityState] = {}
    for spec in catalog_config()["capabilities"]:
        label = str(spec["label"])
        state: CapabilityState = "unknown"
        if metadata is not None:
            if "field" in spec:
                value = metadata.get(str(spec["field"]))
                if isinstance(value, bool):
                    state = "yes" if value else "no"
            elif "input" in spec:
                inputs = _part(metadata, "modalities").get("input")
                if isinstance(inputs, list):
                    state = "yes" if str(spec["input"]) in inputs else "no"
            elif "cost" in spec and deployment == "cloud":
                cost = _part(metadata, "cost")
                if _decimal(cost.get(str(spec["cost"]))) is not None:
                    state = "yes"
        found[label] = state
    return found


def catalog_entry(
    provider: str,
    model_id: str,
    *,
    deployment: Deployment,
    index: ModelsDevIndex,
    provider_label: str,
    name: str | None = None,
    context_tokens: int | None = None,
    max_output_tokens: int | None = None,
    input_usd_per_million: Any = None,
    output_usd_per_million: Any = None,
    status: ModelStatus = "listed",
    status_reason: str | None = None,
    capabilities: Mapping[str, CapabilityState] | None = None,
    server_url: str | None = None,
) -> ModelCatalogEntry:
    """One model: the provider's own values first, models.dev only for the rest.

    ``capabilities`` are what the provider or the user's own server stated;
    each one it states wins, and models.dev fills only the ones it left out.
    """
    md_provider = models_dev_provider_id(provider)
    metadata = index.models.get((md_provider, model_id)) if md_provider else None
    limit = _part(metadata, "limit")
    cost = _models_dev_cost(provider, metadata) if deployment == "cloud" else {}
    sources: dict[str, str] = {"model": provider_label}

    def prefer[T](field: str, stated: T | None, supplemental: T | None) -> T | None:
        if stated is not None:
            sources[field] = provider_label
            return stated
        if supplemental is not None:
            sources[field] = index.source
        return supplemental

    context = prefer(
        "context", _positive(context_tokens), _positive(limit.get("context"))
    )
    max_output = prefer(
        "max_output", _positive(max_output_tokens), _positive(limit.get("output"))
    )
    catalog_name = metadata.get("name") if metadata else None
    display_name = prefer(
        "name", name or None, str(catalog_name) if catalog_name else None
    )
    price_in = prefer(
        "input", _decimal(input_usd_per_million), _decimal(cost.get("input"))
    )
    price_out = prefer(
        "output", _decimal(output_usd_per_million), _decimal(cost.get("output"))
    )
    price_sources = {sources[k] for k in ("input", "output") if k in sources}
    if price_sources:
        sources["price"] = (
            f"{provider_label} + models.dev"
            if len(price_sources) > 1
            else next(iter(price_sources))
        )
    cache_read = prefer("cache_read", None, _decimal(cost.get("cache_read")))
    cache_write = prefer("cache_write", None, _decimal(cost.get("cache_write")))
    tiered = bool(cost.get("tiers") or cost.get("context_over_200k"))
    if tiered:
        sources["pricing"] = "models.dev"
    merged = _capabilities(metadata, deployment)
    if metadata is not None:
        sources["capabilities"] = "models.dev"
        sources.update(
            {
                f"capability.{label}": "models.dev"
                for label, state in merged.items()
                if state != "unknown"
            }
        )
    stated = {k: v for k, v in (capabilities or {}).items() if v != "unknown"}
    if stated:
        merged.update(stated)
        sources["capabilities"] = provider_label
        sources.update({f"capability.{label}": provider_label for label in stated})
    return ModelCatalogEntry(
        provider=provider,
        provider_label=provider_label,
        model_id=model_id,
        server_url=server_url,
        display_name=display_name or model_id,
        deployment=deployment,
        context_tokens=context,
        max_output_tokens=max_output,
        input_usd_per_million=price_in,
        output_usd_per_million=price_out,
        cache_read_usd_per_million=cache_read,
        cache_write_usd_per_million=cache_write,
        tiered_price=tiered,
        capabilities=merged,
        status=status,
        status_reason=status_reason,
        sources=sources,
        metadata_fetched_at=index.fetched_at if metadata is not None else None,
        metadata_stale=index.stale and metadata is not None,
    )


def _provider_capabilities(model: ModelByokListedModel) -> dict[str, CapabilityState]:
    """What the provider's own row lists. Not listing a capability is not a "no"."""
    stated: dict[str, CapabilityState] = {}
    for spec in catalog_config()["capabilities"]:
        if (
            spec.get("provider_parameter") in model.supported_parameters
            or spec.get("provider_input") in model.input_modalities
        ):
            stated[str(spec["label"])] = "yes"
    return stated


def listed_catalog_entry(
    provider: str,
    model: ModelByokListedModel,
    index: ModelsDevIndex,
    *,
    provider_label: str,
) -> ModelCatalogEntry:
    """Merge a provider-listed model once for both the table and the call."""
    return catalog_entry(
        provider,
        model.id,
        deployment="cloud",
        index=index,
        provider_label=provider_label,
        name=model.name if model.name != model.id else None,
        context_tokens=model.context_tokens,
        max_output_tokens=model.max_output_tokens,
        input_usd_per_million=model.input_usd_per_million,
        output_usd_per_million=model.output_usd_per_million,
        capabilities=_provider_capabilities(model),
    )


def runtime_catalog_entry(provider: str, model_id: str) -> ModelCatalogEntry:
    """One combined entry: the provider list the explorer kept, then the price list.

    It never lists models itself and never reads models.dev, so a delegation call
    makes no request beyond the call to its provider (``pricing_models_dev_index``
    says which price list it reads).
    """
    index = pricing_models_dev_index()
    result = _recalled_listing(provider)
    if result:
        listing, kept_at = result
        for model in listing.models:
            if model.id == model_id:
                return listed_catalog_entry(
                    provider, model, index, provider_label=provider
                ).model_copy(update={"provider_listed_at": kept_at.isoformat()})
    return catalog_entry(
        provider,
        model_id,
        deployment="cloud",
        index=index,
        provider_label=provider,
    )


def stored_status(
    model_id: str, last_test: Mapping[str, Any] | None
) -> tuple[ModelStatus, str | None]:
    """A stored model's status from its provider's last pinned test."""
    if not last_test or last_test.get("model") != model_id:
        return "untested", None
    if last_test.get("status") == "passed":
        return "ready", None
    return "failed", str(last_test.get("reason") or last_test.get("status") or "")


def stored_status_by_model(
    row: Mapping[str, Any], model_id: str
) -> tuple[ModelStatus, str | None]:
    """``model_id``'s status from its own last test, else from the provider's."""
    own = next(
        (
            test
            for test in row.get("model_tests") or ()
            if isinstance(test, Mapping) and test.get("model") == model_id
        ),
        None,
    )
    last = row.get("last_test")
    return stored_status(model_id, own or (last if isinstance(last, Mapping) else None))


def stored_answered_by(row: Mapping[str, Any], model_id: str) -> str | None:
    """The model that answered ``model_id``'s last passing test, when that was
    another model: one of OpenRouter's routers (OMN-26620 AC111)."""
    own = next(
        (
            test
            for test in row.get("model_tests") or ()
            if isinstance(test, Mapping) and test.get("model") == model_id
        ),
        None,
    )
    if own is None or own.get("status") != "passed":
        return None
    answered = own.get("answered_by")
    return str(answered) if answered else None


def stored_entries(
    rows: Iterable[Mapping[str, Any]],
    *,
    index: ModelsDevIndex,
    deployment_of: Callable[[str], Deployment],
    label_of: Callable[[str, str | None], str],
    servers: Mapping[tuple[str, str, str], ModelLocalServerDetails] | None = None,
) -> tuple[ModelCatalogEntry, ...]:
    """Every model the user selected, in their order, from `onex models list --json` rows.

    ``servers`` holds what each model's own server said, by (provider, model,
    server URL): it names who serves the model and states its context and
    capabilities. OMN-23413: a model added by URL is one entry per server (the
    row's ``local_models``), each with its own server's last test.
    """
    # Imported here: the routing module reads this catalogue's own modules.
    from omnimarket.handlers.routing.local_byok_route import local_model_test_failed

    entries: list[ModelCatalogEntry] = []
    for row in rows:
        if not row.get("set_up"):
            continue
        provider = str(row.get("provider"))
        last = row.get("last_test")
        on_servers = row.get("local_models")
        deployment = deployment_of(provider)
        provider_models: dict[str, ModelByokListedModel] = {}
        expired = False
        if (
            deployment == "cloud"
            and not on_servers
            and models_dev_provider_id(provider) is not None
        ):
            listing = recalled_provider_listing(provider)
            if listing and listing.provider == provider and listing.outcome == "listed":
                provider_models = {model.id: model for model in listing.models}
            elif listing is None:
                # AC4: models.dev fills the facts, and the table says why.
                expired = provider_listing_expired(provider)
        stored: list[tuple[str, str | None, Any, str | None, bool]] = (
            [
                (
                    str(m["model"]),
                    str(m["base_url"]),
                    m.get("last_test"),
                    m.get("kept_in"),
                    bool(m.get("not_used")),
                )
                for m in on_servers
                if isinstance(m, dict) and m.get("model") and m.get("base_url")
            ]
            if isinstance(on_servers, list) and on_servers
            else [
                (str(model), None, last, None, False)
                for model in row.get("models") or ()
            ]
        )
        for model_id, url, tested, kept_in, not_used in stored:
            if url is None:
                status, reason = stored_status_by_model(row, model_id)
            else:
                record = tested if isinstance(tested, dict) else None
                status, reason = stored_status(model_id, record)
                # OMN-26620 AC97: "Not working" is what routing skips, by the
                # same check.
                # Loaded on use: the setup module imports this catalogue.
                local = importlib.import_module(_MODEL_SETUP).LOCAL_URL_PROVIDER
                if provider == local:
                    if local_model_test_failed(url, model_id, last_test=record or {}):
                        status = "failed"
                    elif status == "failed":
                        status, reason = "untested", None
            answered_by = stored_answered_by(row, model_id) if url is None else None
            if answered_by in provider_models:
                answered_by = provider_models[answered_by].name or answered_by
            if model_id in provider_models:
                entry = listed_catalog_entry(
                    provider,
                    provider_models[model_id],
                    index,
                    provider_label=label_of(provider, None),
                )
                entries.append(
                    entry.model_copy(
                        update={
                            "status": status,
                            "status_reason": reason,
                            "router_answered_by": answered_by,
                        }
                    )
                )
                continue
            said = (servers or {}).get((provider, model_id, url or ""))
            entries.append(
                catalog_entry(
                    provider,
                    model_id,
                    deployment=deployment,
                    index=index,
                    provider_label=label_of(provider, said.server if said else None),
                    context_tokens=said.context_tokens if said else None,
                    capabilities=said.capabilities if said else None,
                    status=status,
                    status_reason=reason,
                    server_url=url,
                ).model_copy(
                    update={
                        "provider_list_expired": expired,
                        "router_answered_by": answered_by,
                        "kept_in": kept_in,
                        "not_used": not_used,
                    }
                )
            )
    return tuple(entries)
