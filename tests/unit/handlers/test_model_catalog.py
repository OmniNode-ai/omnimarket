# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The model catalogue every onex screen shows (OMN-23413 AC21, AC27).

Failure modes:
  C1. models.dev overrides what the provider itself published (price, context).
  C2. A price no source states is shown as free ($0.00), or a capability no
      source states is shown as "no".
  C3. A failed refresh empties the table, or a body that is not JSON is cached.
  C4. A hosted price is applied to a model the user runs locally.
  C5. A provider, capability, column or status word is written into the code
      instead of read from configs/model_catalog.yaml or tui_design.yaml.
  C6. Prices lose precision through float arithmetic.
"""

from __future__ import annotations

import ast
import json
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

import pytest

from omnimarket.handlers import model_catalog
from omnimarket.handlers.model_catalog import (
    EMPTY_INDEX,
    ModelsDevIndex,
    catalog_config,
    catalog_entry,
    load_models_dev,
    stored_entries,
)
from omnimarket.handlers.routing.byok_model_listing import (
    ModelByokListedModel,
    ModelByokModelListing,
)

pytestmark = pytest.mark.unit

_NOW = datetime(2026, 11, 12, 12, 0, tzinfo=UTC)
_DOC = {
    "openrouter": {
        "models": {
            "vendor/big": {
                "name": "Big",
                "tool_call": True,
                "reasoning": False,
                "modalities": {"input": ["text", "image"]},
                "limit": {"context": 1_000_000, "output": 64_000},
                "cost": {"input": 5, "output": 25, "cache_read": 0.5, "tiers": [{}]},
            }
        }
    },
    "not-an-onex-provider": {"models": {"x": {"name": "X"}}},
}


ListingOutcome = Literal["listed", "rejected", "billing", "unsupported", "inconclusive"]


def _index() -> ModelsDevIndex:
    return ModelsDevIndex(
        models=model_catalog._index(_DOC),
        fetched_at=_NOW.isoformat(),
        stale=False,
        error=None,
    )


def test_provider_values_win_and_models_dev_fills_only_the_gaps() -> None:
    """C1."""
    entry = catalog_entry(
        "openrouter",
        "vendor/big",
        deployment="cloud",
        index=_index(),
        provider_label="OpenRouter",
        context_tokens=200_000,
        input_usd_per_million=3,
        output_usd_per_million=15,
    )
    assert entry.context_tokens == 200_000
    assert entry.input_usd_per_million == Decimal(3)
    assert {
        key: entry.sources[key] for key in ("model", "context", "price", "capabilities")
    } == {
        "model": "OpenRouter",
        "context": "OpenRouter",
        "price": "OpenRouter",
        "capabilities": "models.dev",
    }
    assert entry.max_output_tokens == 64_000  # not stated by the provider
    assert entry.tiered_price is True


@pytest.mark.parametrize("provider_field", ["input", "output"])
def test_details_attribute_each_model_fact_to_its_source(provider_field: str) -> None:
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import _detail_rows
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    entry = catalog_entry(
        "openrouter",
        "vendor/big",
        deployment="cloud",
        index=_index(),
        provider_label="OpenRouter",
        context_tokens=200_000,
        input_usd_per_million=0 if provider_field == "input" else None,
        output_usd_per_million=0 if provider_field == "output" else None,
        capabilities={"Tools": "no"},
    )
    words = tui_design().model_table
    labels = words.details
    rows = dict(_detail_rows(entry, "OpenRouter"))
    assert (
        rows[labels[provider_field]] == f"$0.00 {labels['per_million']}  (OpenRouter)"
    )
    other, amount = (
        ("output", "$25.00") if provider_field == "input" else ("input", "$5.00")
    )
    assert rows[labels[other]] == f"{amount} {labels['per_million']}  (models.dev)"
    assert rows[labels["context"]] == "200K  (OpenRouter)"
    assert rows[labels["max_output"]] == "64K  (models.dev)"
    assert rows[labels["name"]] == "Big  (models.dev)"
    assert rows[labels["cache_read"]] == "$0.50  (models.dev)"
    assert rows[labels["cache_write"]] == words.unknown_mark
    assert rows[labels["pricing"]] == f"{labels['tiered']}  (models.dev)"
    assert rows["Tools"] == f"{labels['no']}  (OpenRouter)"
    assert rows["Reason"] == f"{labels['no']}  (models.dev)"
    assert entry.sources["price"] == "OpenRouter + models.dev"


def test_capabilities_a_provider_lists_reach_the_details_from_its_own_list() -> None:
    """The real listing path: a captured OpenRouter body, no models.dev entry."""
    from omnimarket.handlers.routing.byok_model_listing import list_byok_models
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import _detail_rows
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    capture = Path(__file__).parents[2] / "fixtures/openrouter_models_2026_11_20.json"
    body = json.loads(capture.read_text(encoding="utf-8"))
    listing = list_byok_models("openrouter", "key", get=lambda **_: body)
    model = next(
        m for m in listing.models if m.id == "nvidia/nemotron-3.5-super-vl:free"
    )
    entry = model_catalog.listed_catalog_entry(
        "openrouter", model, EMPTY_INDEX, provider_label="OpenRouter"
    )
    words = tui_design().model_table
    rows = dict(_detail_rows(entry, "OpenRouter"))
    # The row lists "tools" and an "image" input; it states nothing about files.
    assert rows["Tools"] == f"{words.details['yes']}  (OpenRouter)"
    assert rows["Vision"] == f"{words.details['yes']}  (OpenRouter)"
    assert rows["Files"] == words.unknown_mark


async def test_every_detail_row_can_be_reached_on_an_80_by_24_terminal() -> None:
    """The details overflow a small terminal; the last rows must scroll into view."""
    from textual.app import App
    from textual.widgets import Static

    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import (
        ModelDetailsScreen,
        _detail_rows,
    )

    entry = catalog_entry(
        "openrouter",
        "vendor/big",
        deployment="cloud",
        index=_index(),
        provider_label="OpenRouter",
        context_tokens=200_000,
    )
    last = str(_detail_rows(entry, "OpenRouter")[-1][1])
    app: App[None] = App()
    async with app.run_test(size=(80, 24)) as pilot:
        details = ModelDetailsScreen(entry, "OpenRouter")
        await app.push_screen(details)
        await pilot.pause()
        row = next(w for w in details.query(Static) if str(w.render()) == last)
        view = details.query_one("#md").content_region

        def shown() -> bool:
            return view.y <= row.region.y and row.region.bottom <= view.bottom

        assert not shown()  # the rows do overflow this terminal
        await pilot.press("end")
        await pilot.pause()
        assert shown()


@pytest.mark.parametrize("legacy_source", ["models.dev", "OpenRouter + models.dev"])
def test_details_use_legacy_prices_only_when_the_source_is_unambiguous(
    legacy_source: str,
) -> None:
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import _detail_rows
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    entry = catalog_entry(
        "openrouter",
        "vendor/big",
        deployment="cloud",
        index=_index(),
        provider_label="OpenRouter",
    ).model_copy(update={"sources": {"price": legacy_source}})
    labels = tui_design().model_table.details
    rows = dict(_detail_rows(entry, "OpenRouter"))
    for field, value in (("input", "$5.00"), ("output", "$25.00")):
        source_note = "  (models.dev)" if legacy_source == "models.dev" else ""
        assert rows[labels[field]] == f"{value} {labels['per_million']}{source_note}"


def test_models_dev_supplies_what_the_provider_did_not_state() -> None:
    entry = catalog_entry(
        "openrouter",
        "vendor/big",
        deployment="cloud",
        index=_index(),
        provider_label="OpenRouter",
    )
    assert entry.context_tokens == 1_000_000
    assert (entry.input_usd_per_million, entry.output_usd_per_million) == (
        Decimal(5),
        Decimal(25),
    )
    assert entry.sources["price"] == "models.dev"
    assert entry.capabilities["Tools"] == "yes"
    assert entry.capabilities["Reason"] == "no"
    assert entry.capabilities["Vision"] == "yes"
    assert entry.capabilities["Cache"] == "yes"


@pytest.mark.parametrize("provider_output", [32_000, 48_000])
def test_provider_output_limit_reaches_the_combined_entry(provider_output: int) -> None:
    """AC34: provider output limits must win over supplemental metadata."""
    from omnimarket.handlers.routing.byok_model_listing import list_byok_models
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import _listed_entry

    listing = list_byok_models(
        "openrouter",
        "synthetic-key",
        get=lambda **_: {
            "data": [
                {
                    "id": "vendor/big",
                    "context_length": 200_000,
                    "top_provider": {"max_completion_tokens": provider_output},
                }
            ]
        },
    )
    entry = _listed_entry("openrouter", listing.models[0], _index())
    assert entry.context_tokens == 200_000
    assert entry.max_output_tokens == provider_output


def test_provider_partial_price_fills_only_missing_side_from_models_dev() -> None:
    """AC34: a provider's input quote must not hide supplemental output pricing."""
    entry = catalog_entry(
        "openrouter",
        "vendor/big",
        deployment="cloud",
        index=_index(),
        provider_label="OpenRouter",
        input_usd_per_million=3,
    )
    assert entry.input_usd_per_million == Decimal(3)
    assert entry.output_usd_per_million == Decimal(25)


def test_nothing_stated_stays_unknown_never_free_or_no() -> None:
    """C2."""
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import price_text
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    entry = catalog_entry(
        "openrouter",
        "vendor/unlisted",
        deployment="cloud",
        index=_index(),
        provider_label="OpenRouter",
    )
    assert entry.input_usd_per_million is None
    assert set(entry.capabilities.values()) == {"unknown"}
    assert price_text(entry) == tui_design().model_table.price_unknown
    assert "$0" not in price_text(entry)


def test_a_local_model_never_gets_a_hosted_price() -> None:
    """C4."""
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import price_text
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    entry = catalog_entry(
        "openrouter",
        "vendor/big",
        deployment="local",
        index=_index(),
        provider_label="Server",
    )
    assert entry.input_usd_per_million is None
    assert price_text(entry) == tui_design().model_table.price_local
    assert entry.cache_read_usd_per_million is None
    assert entry.cache_write_usd_per_million is None
    assert not entry.tiered_price
    assert entry.capabilities["Cache"] == "unknown"


def test_prices_are_exact_decimals_and_print_in_dollars() -> None:
    """C6: 0.1 + 0.2 style drift cannot reach the table."""
    from omnimarket.nodes.node_onex_setup_effect.cli_model_table import price_text

    entry = catalog_entry(
        "openai",
        "m",
        deployment="cloud",
        index=EMPTY_INDEX,
        provider_label="OpenAI",
        input_usd_per_million=0.1,
        output_usd_per_million=0.0375,
    )
    assert entry.input_usd_per_million == Decimal("0.1")
    assert price_text(entry) == "$0.10 / $0.0375"


def _fetch_ok(url: str, timeout: float) -> bytes:
    return json.dumps(_DOC).encode()


def _fetch_down(url: str, timeout: float) -> bytes:
    raise OSError("network down")


def test_cache_is_used_while_fresh_and_a_failed_refresh_keeps_it_marked_stale(
    tmp_path: Path,
) -> None:
    """C3."""
    first = load_models_dev(tmp_path, fetch=_fetch_ok, now=_NOW)
    assert ("openrouter", "vendor/big") in first.models
    assert ("not-an-onex-provider", "x") not in first.models
    assert not first.stale

    def must_not_fetch(url: str, timeout: float) -> bytes:
        raise AssertionError("fresh cache was refetched")

    cache = tmp_path / str(catalog_config()["models_dev"]["cache_file"])
    os.utime(cache, (_NOW.timestamp(), _NOW.timestamp()))
    assert load_models_dev(tmp_path, fetch=must_not_fetch, now=_NOW).models

    later = _NOW + timedelta(
        hours=float(catalog_config()["models_dev"]["max_age_hours"]) + 1
    )
    stale = load_models_dev(tmp_path, fetch=_fetch_down, now=later)
    assert ("openrouter", "vendor/big") in stale.models
    assert stale.stale
    assert stale.error is not None


def test_no_cache_and_no_network_is_an_empty_index_not_an_error(tmp_path: Path) -> None:
    index = load_models_dev(tmp_path, fetch=_fetch_down, now=_NOW)
    assert index.models == {}
    assert index.error is not None


def test_a_body_that_is_not_json_is_never_cached(tmp_path: Path) -> None:
    load_models_dev(tmp_path, fetch=lambda _url, _timeout: b"<html>", now=_NOW)
    assert not (tmp_path / str(catalog_config()["models_dev"]["cache_file"])).exists()


def test_stored_entries_keep_the_users_order_and_test_status() -> None:
    rows = [
        {"provider": "gemini", "set_up": False, "models": ["ignored"]},
        {
            "provider": "openrouter",
            "set_up": True,
            "models": ["vendor/big", "vendor/other"],
            "last_test": {
                "model": "vendor/other",
                "status": "failed",
                "reason": "timeout",
            },
        },
    ]
    entries = stored_entries(
        rows,
        index=_index(),
        deployment_of=lambda _provider: "cloud",
        label_of=lambda provider, _server: provider.title(),
    )
    assert [(e.model_id, e.status, e.status_reason) for e in entries] == [
        ("vendor/big", "untested", None),
        ("vendor/other", "failed", "timeout"),
    ]


@pytest.mark.parametrize("fresh", [True, False])
def test_saved_model_facts_follow_the_kept_provider_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fresh: bool
) -> None:
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import selected_models

    monkeypatch.setattr(model_catalog, "_onex_home", lambda: tmp_path)
    model = ModelByokListedModel(
        id="vendor/big",
        name="Provider display",
        context_tokens=16_000,
        input_usd_per_million=0,
        output_usd_per_million=23,
    )
    model_catalog.remember_provider_listing(
        ModelByokModelListing(
            provider="openrouter",
            outcome="listed",
            models=(model, ModelByokListedModel(id="unsaved", name="Unsaved")),
        )
    )
    if not fresh:
        path = tmp_path / str(
            catalog_config()["provider_listing"]["cache_file"]
        ).format(provider="openrouter")
        os.utime(path, (0, 0))
    entries = selected_models(
        [
            {
                "provider": "openrouter",
                "set_up": True,
                "models": ["other", model.id],
                "last_test": {
                    "model": model.id,
                    "status": "failed",
                    "reason": "timeout",
                },
            }
        ],
        [],
        _index(),
    ).entries
    assert [entry.model_id for entry in entries] == ["other", model.id]
    saved = entries[1]
    assert (saved.status, saved.status_reason) == ("failed", "timeout")
    assert (saved.display_name, saved.context_tokens) == ("Provider display", 16_000)
    assert (saved.input_usd_per_million, saved.output_usd_per_million) == (0, 23)
    # OMN-26688 AC20: an old list still counts, and each of its facts has its date.
    price, size = (
        ("OpenRouter", "OpenRouter")
        if fresh
        else ("OpenRouter, price of 1970-01-01", "OpenRouter, list of 1970-01-01")
    )
    assert saved.sources["input"] == saved.sources["output"] == price
    assert saved.sources["context"] == size
    assert saved.provider_list_expired is not fresh


def _string_literals(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docstrings = {
        id(node.body[0].value)
        for node in ast.walk(tree)
        if isinstance(
            node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        )
        and node.body
        and isinstance(node.body[0], ast.Expr)
        and isinstance(node.body[0].value, ast.Constant)
    }
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    }


def test_no_provider_capability_column_or_status_word_is_written_into_the_code() -> (
    None
):
    """C5: the lists live in data; the code that shows them names none of them."""
    from omnimarket.nodes.node_onex_setup_effect import cli_model_table
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    table = tui_design().model_table
    config = catalog_config()
    data_words = {
        *config["provider_ids"],
        *config["provider_ids"].values(),
        *(str(spec["label"]) for spec in config["capabilities"]),
        *(column.title for column in table.columns),
        *(word.text for word in table.status.values()),
        *(word.text for word in table.deployment.values()),
        table.price_local,
        table.price_unknown,
        table.price_variable,
        table.search_placeholder,
        table.auto_label,
    }
    # A mark with no letter or digit (the unknown mark '-') is punctuation, not a word.
    data_words = {w for w in data_words if any(ch.isalnum() for ch in w)}
    data_words |= set(table.details.values())
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    words = tui_design().words
    data_words |= {text for text in words.values() if "{" not in text}
    data_words |= {spec.label for spec in tui_design().tabs}
    for module in (model_catalog, cli_model_table, cli_tui):
        literals = _string_literals(Path(str(module.__file__)))
        assert "mt-search" in literals or module is not cli_model_table  # reader works
        assert literals & data_words == set(), module.__name__


def test_the_literal_scan_catches_a_planted_word(tmp_path: Path) -> None:
    """Positive control for the scan above: a hard-coded word is found."""
    planted = tmp_path / "planted.py"
    planted.write_text('"""doc."""\nCOLUMNS = ["Tools", "Ready"]\n', encoding="utf-8")
    assert {"Tools", "Ready"} <= _string_literals(planted)
    assert "doc." not in _string_literals(planted)


def test_every_hosted_provider_config_offers_and_only_those_get_models_dev() -> None:
    """One provider list: /config's hand-written providers (setup_provider_traits.yaml)
    decide the map; a listed models.dev provider (OMN-26688) is found by its own
    id, so it needs no map row."""
    from omnimarket.handlers.model_catalog import models_dev_provider_id
    from omnimarket.handlers.routing.byok_catalog_providers import (
        load_byok_catalog_providers,
    )
    from omnimarket.nodes.node_onex_setup_effect.cli_tui import _hosted, _picker
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
        setup_provider_traits,
    )

    written = {entry.provider for entry in setup_provider_traits().picker}
    hosted = {provider for provider in written if _hosted(provider)}
    assert set(catalog_config()["provider_ids"]) == hosted
    listed = load_byok_catalog_providers()
    offered = {entry.provider for entry in _picker()}
    assert offered - written <= set(listed)
    for provider in offered - written:
        assert models_dev_provider_id(provider) == provider, provider


def _listing(outcome: ListingOutcome = "listed") -> ModelByokModelListing:
    return ModelByokModelListing(
        provider="openrouter",
        outcome=outcome,
        models=(
            [
                ModelByokListedModel(
                    id="vendor/big", name="Big", max_output_tokens=32_000
                )
            ]
            if outcome == "listed"
            else []
        ),
        message="",
    )


@pytest.mark.unit
def test_a_read_provider_list_is_recalled_whatever_its_age(tmp_path: Path) -> None:
    """AC34: the list the explorer read reaches a later call. OMN-26688 AC20: an old
    one too, with the time it was kept, so that its date can be named."""
    assert model_catalog.recalled_provider_listing("openrouter", tmp_path) is None
    model_catalog.remember_provider_listing(_listing(), tmp_path)
    recalled = model_catalog.recalled_provider_listing("openrouter", tmp_path)
    assert recalled is not None
    assert [m.id for m in recalled[0].models] == ["vendor/big"]
    os.utime(model_catalog._listing_path("openrouter", tmp_path), (0, 0))
    old = model_catalog.recalled_provider_listing("openrouter", tmp_path)
    assert old == (recalled[0], datetime.fromtimestamp(0, UTC))


@pytest.mark.unit
@pytest.mark.skipif(os.name != "posix", reason="mkfifo is POSIX only")
def test_a_cache_path_that_is_not_a_regular_file_never_blocks(tmp_path: Path) -> None:
    """The TUI reads this cache on its event loop: a FIFO there must not hang it."""
    import threading

    path = model_catalog._listing_path("openrouter", tmp_path)
    path.parent.mkdir(parents=True)
    os.mkfifo(path)
    result: list[tuple[ModelByokModelListing, datetime] | None] = []
    reader = threading.Thread(
        target=lambda: result.append(
            model_catalog.recalled_provider_listing("openrouter", tmp_path)
        ),
        daemon=True,
    )
    reader.start()
    reader.join(timeout=5)
    assert not reader.is_alive(), "reading the provider-listing cache blocked"
    assert result == [None]


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["regular-file", "directory", "fifo"])
def test_only_an_aged_regular_file_is_an_expired_provider_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """OMN-23413 AC4: a directory or a FIFO at the listing path is no kept list,
    so the table says nothing expired; an aged regular file is an expired one."""
    if kind == "fifo" and os.name != "posix":
        pytest.skip("mkfifo is POSIX only")
    monkeypatch.setattr(model_catalog, "_onex_home", lambda: tmp_path)
    path = model_catalog._listing_path("openrouter", tmp_path)
    path.parent.mkdir(parents=True)
    if kind == "regular-file":
        path.write_bytes(b"kept list\n")
    elif kind == "directory":
        path.mkdir()
    else:
        os.mkfifo(path)
    os.utime(path, (0, 0))

    entries = stored_entries(
        [{"provider": "openrouter", "set_up": True, "models": ["vendor/big"]}],
        index=_index(),
        deployment_of=lambda _provider: "cloud",
        label_of=lambda provider, _server: provider,
    )

    assert [entry.provider_list_expired for entry in entries] == [
        kind == "regular-file"
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    "outcome", ["rejected", "billing", "unsupported", "inconclusive"]
)
def test_a_list_that_was_not_read_is_never_kept(
    tmp_path: Path, outcome: ListingOutcome
) -> None:
    model_catalog.remember_provider_listing(_listing(outcome), tmp_path)
    assert model_catalog.recalled_provider_listing("openrouter", tmp_path) is None


@pytest.mark.unit
def test_a_delegation_call_never_lists_models_itself(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """OMN-20157: no discovery GET on a call; only a kept list is read."""
    from omnimarket.handlers.routing import byok_model_discovery

    def refuse(**_: object) -> object:
        raise AssertionError("a delegation call read the provider's model list")

    monkeypatch.setattr(byok_model_discovery, "get_models_json", refuse)
    monkeypatch.setattr(model_catalog, "_onex_home", lambda: tmp_path)
    monkeypatch.setattr(
        model_catalog, "pricing_models_dev_index", lambda: model_catalog.EMPTY_INDEX
    )
    assert (
        model_catalog.runtime_catalog_entry(
            "openrouter", "vendor/big"
        ).max_output_tokens
        is None
    )
    model_catalog.remember_provider_listing(_listing(), tmp_path)
    assert (
        model_catalog.runtime_catalog_entry(
            "openrouter", "vendor/big"
        ).max_output_tokens
        == 32_000
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "module",
    [
        "src/omnimarket/handlers/model_catalog.py",
        "src/omnimarket/handlers/local_model_details.py",
    ],
)
def test_model_facts_reach_the_network_only_through_the_contract_transport(
    module: str,
) -> None:
    """Imperative guard and compliance sweep: no raw HTTP library here."""
    root = Path(__file__).resolve().parents[3]
    tree = ast.parse((root / module).read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        (node.module or "").split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
    }
    assert imported.isdisjoint({"httpx", "requests", "aiohttp", "urllib3"})


@pytest.mark.unit
def test_models_dev_is_read_through_the_transport_with_its_own_size_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport

    seen: dict[str, object] = {}

    def fake_get(**kwargs: object) -> object:
        seen.update(kwargs)
        return {"openrouter": {"models": {}}}

    monkeypatch.setattr(transport, "get_provider_json", fake_get)
    body = model_catalog._fetch("https://models.example/api.json", 7.0)
    assert json.loads(body) == {"openrouter": {"models": {}}}
    settings = model_catalog.catalog_config()["models_dev"]
    assert seen["max_bytes"] == int(settings["max_bytes"])
    assert seen["follow_redirects"] is True
    assert seen["timeout_seconds"] == 7.0
