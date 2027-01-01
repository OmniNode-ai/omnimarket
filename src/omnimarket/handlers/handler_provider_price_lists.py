# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The model lists of the providers, kept on this computer, and the prices in them.

A provider's own list says which models it has, how large they are and, for some
providers, what they cost. onex keeps the last list that a command or the model menu
read (OMN-23413 AC34), and a task prices from that copy: it never reads a list itself.
``live_model_price`` is the one place that decides which price of a model counts
(OMN-26688 AC20). The settings are ``provider_listing`` in configs/model_catalog.yaml.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import stat
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from pydantic import SecretStr
from pydantic_core import PydanticSerializationError

from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.handlers.routing.byok_model_discovery import (
    GetJson,
    ModelByokModelDiscovery,
    discover_byok_model_sync,
)
from omnimarket.handlers.routing.byok_model_listing import (
    ModelByokModelListing,
    list_byok_models,
)
from omnimarket.handlers.routing.byok_provider_backends import (
    ModelByokProviderBackend,
    ModelsDevPriceLookup,
    byok_backend_provider,
    byok_model_price_with_source,
    resolve_byok_backend_by_endpoint,
    resolve_byok_backend_by_id,
    resolve_byok_provider_backend,
)
from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.models.provider_price_lists import (
    ModelPriceListLine,
    ModelPriceTable,
    ModelProviderPriceListsRequest,
    ModelProviderPriceListsResult,
    ModelRenewedPriceList,
    ModelTablePrice,
)

logger = logging.getLogger(__name__)

#: The rows for the asked pairs of provider and model. There is always one row at least,
#: so that an empty table is told apart from a model that no list names.
_TABLE_PRICES = """
    SELECT kept.newest, price.provider, price.model_id, price.input_usd_per_million,
           price.output_usd_per_million, price.read_at
    FROM (SELECT max(read_at) AS newest FROM omninode_internal.provider_price_lists) kept
    LEFT JOIN omninode_internal.provider_price_lists price
      ON (price.provider, price.model_id) IN (SELECT * FROM unnest($1::text[], $2::text[]))
"""

#: Stands where a key would stand while a public list is read; it is never sent.
_NO_KEY = "no-key-is-sent"


def _catalogue() -> Any:
    """The model catalogue, loaded on use: it imports this handler's container."""
    from omnimarket.handlers import model_catalog

    return model_catalog


def _settings() -> Mapping[str, Any]:
    settings: Mapping[str, Any] = _catalogue().catalog_config()["provider_listing"]
    return settings


def _plain(read_at: str | None) -> str:
    """A stored time as a person reads it."""
    if read_at is None:
        return "an unknown time"
    return f"{datetime.fromisoformat(read_at).astimezone(UTC):%Y-%m-%d, %H:%M} UTC"


def _get_without_key(
    *, url: str, extra_headers: Mapping[str, str] | None = None, **call: Any
) -> Any:
    """Read a public list: the header that would carry a key is left out."""
    headers = {k: v for k, v in (extra_headers or {}).items() if _NO_KEY not in v}
    return byok_model_discovery.get_models_json(url=url, extra_headers=headers, **call)


def read_public_list(provider: str) -> ModelByokModelListing:
    """``provider``'s own model list, read now and without a key."""
    return list_byok_models(provider, _NO_KEY, get=_get_without_key)


class HandlerProviderPriceLists:
    """Keeps the providers' own model lists, renews them, and prices a model from them."""

    def handle(
        self, request: ModelProviderPriceListsRequest
    ) -> ModelProviderPriceListsResult:
        """Read every list once, and say of each what became of it.

        ``onex models refresh-prices`` calls it, never a task. Read are the public model
        lists, without a key, and models.dev. A list that is refused, cannot be read or
        names no model leaves the earlier one in place.
        """
        lists = {name: self._renewed(name) for name in _settings()["public"]}
        index = _catalogue().refresh_models_dev()
        text = (
            f"Kept {len(index.models)} model prices read at {_plain(index.fetched_at)}."
            if index.error is None
            else f"{index.error}; delegation calls keep pricing from the earlier copy"
            " or the price list shipped with this install."
            f" {_settings()['next_steps']['models_dev']}"
        )
        lines = (
            ModelPriceListLine(text=text, failed=index.error is not None),
            *(self._line(name, row) for name, row in lists.items()),
        )
        return ModelProviderPriceListsResult(
            models=len(index.models),
            read_at=index.fetched_at,
            error=index.error,
            provider_lists=lists,
            lines=lines,
            failed=any(line.failed for line in lines),
        )

    def _renewed(self, provider: str) -> ModelRenewedPriceList:
        listing = read_public_list(provider)
        refused = listing.outcome if listing.outcome != "listed" else "empty"
        error = (
            None
            if listing.outcome == "listed" and listing.models
            else str(_settings()["refused_words"].get(refused, refused))
        )
        reason: str = refused
        if error is None:
            try:
                self.remember_provider_listing(listing)
            except OSError as exc:
                error = f"not kept: {exc.strerror or type(exc).__name__}"
                own = {errno.EFBIG: "too_large", errno.EILSEQ: "other"}
                reason = own.get(exc.errno or 0, "not_kept")
        kept = self.recalled_provider_listing(provider)
        steps = _settings()["next_steps"]
        step = str(steps.get(reason, steps["other"])).format(provider=provider)
        return ModelRenewedPriceList(
            error=error,
            read_at=kept[1].isoformat() if kept else None,
            next_step=None if error is None else step,
        )

    def _line(self, provider: str, row: ModelRenewedPriceList) -> ModelPriceListLine:
        from omnimarket.handlers.model_provider_labels import MODEL_LABELS

        label = MODEL_LABELS.get(provider, provider)
        if row.error is None:
            return ModelPriceListLine(
                text=f"Kept the model list of {label} read at {_plain(row.read_at)}.",
                failed=False,
            )
        kept = (
            f"the list read at {_plain(row.read_at)}, stays in use."
            if row.read_at
            else "no earlier list is kept, so a run without a charge from the"
            " provider counts at the price that onex holds, or its cost stays unknown."
        )
        return ModelPriceListLine(
            text=f"The model list of {label} could not be renewed ({row.error}); {kept}"
            f" {row.next_step}",
            failed=True,
        )

    def listing_path(self, provider: str, onex_home: Path) -> Path:
        return onex_home / str(_settings()["cache_file"]).format(provider=provider)

    def remember_provider_listing(
        self, listing: ModelByokModelListing, onex_home: Path | None = None
    ) -> None:
        """Keep a provider list that was read, for later calls to price from (AC34).

        Only a list that was actually read and names a model is kept; a refused,
        failed or empty read leaves the earlier copy as it was. So does a list larger
        than what is read back, or with a name that cannot be stored: both raise
        OSError, as a full disk does.
        """
        if listing.outcome != "listed" or not listing.models:
            return
        try:
            body = listing.model_dump_json().encode("utf-8")
        except PydanticSerializationError as exc:  # Half a character in a name.
            raise OSError(errno.EILSEQ, "a name in it cannot be stored") from exc
        if len(body) > int(_settings()["max_bytes"]):
            raise OSError(errno.EFBIG, "the list is too large")
        path = self.listing_path(
            listing.provider, onex_home or _catalogue().onex_home()
        )
        _catalogue().write_atomic(path, body)

    def recalled_provider_listing(
        self, provider: str, onex_home: Path | None = None
    ) -> tuple[ModelByokModelListing, datetime] | None:
        """The kept list for ``provider`` whatever its age, with its kept time.

        Returns the listing and the UTC time it was kept (file mtime). A list older
        than its age is still used, and is named with its date (OMN-26688 AC20). A
        missing or unreadable copy, or the list of another provider, yields None.
        """
        path = self.listing_path(provider, onex_home or _catalogue().onex_home())
        max_bytes = int(_settings()["max_bytes"])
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
                raw = source.read(max_bytes + 1)
            if len(raw) > max_bytes:
                return None
            listing = ModelByokModelListing.model_validate_json(raw.decode("utf-8"))
        except (OSError, ValueError):
            return None
        if listing.provider != provider or listing.outcome != "listed":
            return None
        return listing, kept_at

    def provider_listing_expired(
        self,
        provider: str,
        onex_home: Path | None = None,
        *,
        now: datetime | None = None,
    ) -> bool:
        """True when a kept list for ``provider`` exists and is older than its age.

        No kept list, or one that is not a regular file, is not an expired list.
        """
        path = self.listing_path(provider, onex_home or _catalogue().onex_home())
        try:
            info = os.stat(path)
        except OSError:
            return False
        if not stat.S_ISREG(info.st_mode):
            return False
        return self._is_old(datetime.fromtimestamp(info.st_mtime, UTC), now)

    def _is_old(self, kept_at: datetime, now: datetime | None = None) -> bool:
        """Whether a list kept at ``kept_at`` has passed its configured age."""
        max_age = timedelta(hours=float(_settings()["max_age_hours"]))
        return (now or datetime.now(UTC)) - kept_at >= max_age

    def dated_source(self, source: str, fact: str, kept_at: datetime | None) -> str:
        """``source``, with the date of its list once that list is old (AC20)."""
        if kept_at is None or not self._is_old(kept_at):
            return source
        words = str(_settings()["old_words"][fact])
        return words.format(source=source, date=kept_at.date().isoformat())

    def expired_words(self, gap: str, words: str, entry: ModelCatalogEntry) -> str:
        """What a model's row says once its provider's list is old: ``gap``, then ``words``
        with the date that the list was read. Nothing before that."""
        if not entry.provider_list_expired:
            return ""
        if entry.provider_listed_at is None:  # the old list cannot be read
            return gap + words
        read_on = datetime.fromisoformat(entry.provider_listed_at).date().isoformat()
        said = str(_settings()["old_words"]["row"])
        return gap + said.format(words=words, date=read_on)

    def _listed_sides(
        self, provider: str, model_id: str
    ) -> tuple[Decimal | None, Decimal | None, datetime] | None:
        """What ``provider``'s own kept list states as the model's two prices, and when it
        was kept. None when no list is kept or it does not name the model."""
        try:
            kept = self.recalled_provider_listing(provider)
        except Exception:  # Any failure reading optional metadata: price unknown.
            return None
        if kept is None:
            return None
        for model in kept[0].models:
            if model.id == model_id:
                return (
                    _catalogue().stated_number(model.input_usd_per_million),
                    _catalogue().stated_number(model.output_usd_per_million),
                    kept[1],
                )
        return None

    def _listed_price(
        self, provider: str, model_id: str
    ) -> tuple[tuple[Decimal, Decimal], str, str] | None:
        """The price in the provider's own kept list, its source and when the list was read.

        A list that states only one of the two prices states no price. Read from disk, never
        from the provider. An old list's date is part of the source.
        """
        return self._stated_price(provider, self._listed_sides(provider, model_id))

    def _table_price(
        self, provider: str, model_id: str, table: ModelPriceTable | None
    ) -> tuple[tuple[Decimal, Decimal], str, str] | None:
        """The same from the rows of the cloud's table."""
        for row in table.prices if table is not None else ():
            if (row.provider, row.model_id) == (provider, model_id):
                return self._stated_price(
                    provider,
                    (
                        row.input_usd_per_million,
                        row.output_usd_per_million,
                        row.read_at,
                    ),
                )
        return None

    def _stated_price(
        self,
        provider: str,
        sides: tuple[Decimal | None, Decimal | None, datetime] | None,
    ) -> tuple[tuple[Decimal, Decimal], str, str] | None:
        if sides is None:
            return None
        price_in, price_out, kept_at = sides
        if price_in is None or price_out is None:
            return None
        return (
            (price_in, price_out),
            self.dated_source(provider, "price", kept_at),
            kept_at.isoformat(),
        )

    def live_model_price(
        self,
        backend_id: str | None,
        endpoint_url: str | None,
        model_name: str,
        *,
        models_dev_price: ModelsDevPriceLookup | None = None,
        table: ModelPriceTable | None = None,
    ) -> tuple[tuple[Decimal, Decimal], str, str | None] | None:
        """The price that a run is counted at now: ``((input, output), source, read_at)``.

        USD per 1M tokens. The one place that decides which source wins (OMN-26688 AC20):
        the price in ``table``, the rows that a cloud writer read, else the one in the
        provider's own kept list, else the fixed one or models.dev's, in the order of
        ``byok_model_price_with_source``. None: no price is known, and the call
        is unpriced. A run that is already stored is not priced here, because today's list
        says nothing about it (``byok_model_price_per_1m``).
        """
        provider = byok_backend_provider(backend_id)
        listed = None
        if provider is not None:
            listed = self._table_price(
                provider, model_name, table
            ) or self._listed_price(provider, model_name)
        return listed or byok_model_price_with_source(
            backend_id, endpoint_url, model_name, models_dev_price=models_dev_price
        )

    async def prices_in_table(
        self, count: Callable[[Callable[..., float | None]], object], db: Any
    ) -> ModelPriceTable | None:
        """The rows of the cloud's price table that a run needs, or None.

        ``count`` counts the run with the price function that it is given. The one given
        here only notes which prices are asked for, so a run without a call to a provider
        with a public list costs no read. A table that is missing, empty or refused is told
        in one warning, by its kind only: the text of a refusal can name the address.
        """
        asked: set[tuple[str, str]] = set()

        def note(
            *,
            backend_id: str | None,
            model_name: str,
            endpoint_url: str | None = None,
            **_tokens: int,
        ) -> None:
            backend = None
            if backend_id:
                backend = resolve_byok_backend_by_id(backend_id)
            elif endpoint_url:
                backend = resolve_byok_backend_by_endpoint(endpoint_url)
            provider = byok_backend_provider(backend.backend_id) if backend else None
            if provider in _settings()["public"]:
                asked.add((str(provider), model_name))

        count(note)
        if not asked:
            return None
        providers, models = zip(*sorted(asked), strict=True)
        try:
            rows = await self._read_table(db, list(providers), list(models))
            if rows[0]["newest"] is not None:
                return ModelPriceTable(
                    prices=tuple(
                        ModelTablePrice(
                            **{k: v for k, v in dict(row).items() if k != "newest"}
                        )
                        for row in rows
                        if row["provider"] is not None
                    )
                )
            why = "it is empty"
        except Exception as exc:  # A run is recorded whatever the table does.
            why = type(exc).__name__
        logger.warning(
            "The table provider_price_lists gives no price (%s); the run is counted "
            "without it.",
            why,
        )
        return None

    @staticmethod
    async def _read_table(db: Any, providers: list[str], models: list[str]) -> Any:
        """The rows of the table, or ``TimeoutError`` after ``table_seconds``.

        A read that is given up cuts its connection at once. Without that the connection
        waits until the server confirms the end, which a silent server never does, and the
        writer waits for every connection when it closes its pools. The server then hears
        nothing of the end, so it has a time limit of its own for the query.
        """
        seconds = float(_settings()["table_seconds"])
        async with (
            asyncio.timeout(seconds),
            db.pool.acquire(timeout=seconds) as connection,
        ):
            try:
                await connection.execute(
                    f"SET statement_timeout = {int(seconds * 2000)}"
                )
                return await connection.fetch(_TABLE_PRICES, providers, models)
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):  # it may be lost already
                    connection.terminate()
                raise

    def listed_as_paid(self, provider: str, model_id: str) -> bool:
        """True when the provider's own kept list states a price above zero, on either side."""
        sides = self._listed_sides(provider, model_id)
        return sides is not None and any(sides[:2])

    def list_and_remember_models(
        self, provider: str, api_key: str | SecretStr
    ) -> ModelByokModelListing:
        """Read ``provider``'s model list for the table and keep it for later calls."""
        listing = list_byok_models(provider, api_key)
        # A list that cannot be kept is still shown; calls fall back to models.dev.
        with contextlib.suppress(OSError):
            self.remember_provider_listing(listing)
        return listing

    def _kept_get(self, provider: str, api_key: str | SecretStr) -> GetJson:
        """Read as ``get_models_json`` does, and keep ``provider``'s list on the way.

        Only a further page, when the provider says that there is one, is asked for here.
        """
        read: Callable[..., Any] = byok_model_discovery.get_models_json

        def get(*, url: str, **call: Any) -> Any:
            body = read(url=url, **call)
            with contextlib.suppress(Exception):
                backend = resolve_byok_provider_backend(provider)
                if backend is not None and backend.models_url == url:
                    listing = list_byok_models(
                        provider,
                        api_key,
                        get=lambda **page: body if page["url"] == url else read(**page),
                    )
                    self.remember_provider_listing(listing)
            return body

        return get

    def discover_model_and_keep_list(
        self,
        backend: ModelByokProviderBackend,
        api_key: str,
        *,
        chosen: str | None = None,
    ) -> ModelByokModelDiscovery:
        """``discover_byok_model_sync`` for a command, which also keeps the list (AC20).

        The answer that says which models a key can use states their prices too, so the list
        is not read a second time. The command goes on when the list cannot be kept: a run
        then has the prices it had before.
        """
        return discover_byok_model_sync(
            backend,
            api_key,
            chosen=chosen,
            get=self._kept_get(backend.provider, api_key),
        )
