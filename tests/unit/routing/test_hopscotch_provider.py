# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Retired providers must not return through routes, hints or setup.

Keep parsing coverage for OpenAI-style model lists with uniblock metadata,
including missing prices, non-chat models and provider refusals.
"""

from __future__ import annotations

import os
import re
import subprocess

import pytest

from omnimarket.handlers.routing.byok_provider_backends import (
    customer_provider_catalogue,
    key_provider_hint,
    resolve_byok_provider_backend,
)
from tests.onex_cli import ONEX_ARGV

pytestmark = pytest.mark.unit

#: The list-models answer as api-reference/models/list-models shows it.
_LISTED = {
    "object": "list",
    "data": [
        {
            "id": "openai/gpt-4o-mini",
            "object": "model",
            "created": 1756080000,
            "owned_by": "openai",
            "uniblock": {
                "model_id": "openai/gpt-4o-mini",
                "display_name": "GPT-4o mini",
                "author": "openai",
                "context_window_tokens": 128000,
                "max_output_tokens": 16384,
                "currency_code": "USD",
                "endpoint_families": ["chat_completions"],
            },
        }
    ],
}


def test_hopscotch_is_absent_from_the_customer_catalogue() -> None:
    """H1."""
    assert "hopscotch" not in customer_provider_catalogue()


def test_onex_models_add_help_leaves_hopscotch_out() -> None:
    """The installed CLI ignores the former opt-in."""
    shown = subprocess.run(
        [*ONEX_ARGV, "models", "add", "--help"],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
        # core lists `models` behind its operator switch; the TUI sets it too.
        env={
            **os.environ,
            "ONEX_CLI_SHOW_ALL_COMMANDS": "1",
            "ONEX_ENABLE_HOPSCOTCH": "1",
        },
    )
    assert shown.returncode == 0, shown.stderr
    said = " ".join(shown.stdout.split())
    providers = re.search(r"PROVIDER is ([a-z_, -]+? or openai_compatible):", said)
    assert providers is not None, shown.stdout
    named = re.split(r",\s*|\s+or\s+", providers.group(1))
    assert "openai" in named  # the control: the list was read
    assert "hopscotch" not in named


def test_hopscotch_has_no_route_or_model_listing() -> None:
    from omnimarket.handlers.routing.byok_model_listing import list_byok_models

    assert resolve_byok_provider_backend("hopscotch") is None
    result = list_byok_models("hopscotch", "unused-fixture", get=lambda **_: _LISTED)
    assert result.outcome == "unsupported"


def test_the_docs_model_list_answer_is_read() -> None:
    """H3."""
    from omnimarket.handlers.routing.byok_model_listing import list_byok_models

    listing = list_byok_models("openai", "unused-fixture", get=lambda **_: _LISTED)
    assert listing.outcome == "listed"
    assert [m.id for m in listing.models] == ["openai/gpt-4o-mini"]


def _one(entry: dict) -> object:
    from omnimarket.handlers.routing.byok_model_listing import list_byok_models

    listing = list_byok_models(
        "openai",
        "unused-fixture",
        get=lambda **_: {"object": "list", "data": [entry]},
    )
    assert listing.outcome == "listed"
    assert len(listing.models) == 1
    return listing.models[0]


def _entry(**uniblock: object) -> dict:
    block = {
        "model_id": "openai/gpt-4o-mini",
        "display_name": "GPT-4o mini",
        "author": "openai",
        "context_window_tokens": 128000,
        "max_output_tokens": 16384,
        "input_rate_thousandths": 150,
        "output_rate_thousandths": 600,
        "currency_code": "USD",
        "endpoint_families": ["chat_completions"],
        "provider_display_names": ["OpenAI"],
        "capabilities": {
            "audio": "no",
            "json_mode": "yes",
            "streaming": "yes",
            "tools": "yes",
            "vision": "unknown",
        },
    }
    block.update(uniblock)
    block = {k: v for k, v in block.items() if v is not _GONE}
    return {"id": "openai/gpt-4o-mini", "object": "model", "uniblock": block}


_GONE = object()


def test_the_model_table_reads_uniblock_metadata() -> None:
    """H6: the docs' own example, read whole."""
    from omnimarket.handlers.model_catalog import EMPTY_INDEX, listed_catalog_entry

    model = _one(_entry())
    assert model.name == "GPT-4o mini"
    assert model.context_tokens == 128000
    assert model.max_output_tokens == 16384
    assert model.input_usd_per_million == 0.15
    assert model.output_usd_per_million == 0.6
    entry = listed_catalog_entry("openai", model, EMPTY_INDEX, provider_label="OpenAI")
    shown = {k for k, v in entry.capabilities.items() if v == "yes"}
    assert shown == {"Tools"}, entry.capabilities  # vision is 'unknown', not yes


@pytest.mark.parametrize(
    ("change", "expected_in", "expected_out"),
    [
        (
            {"input_rate_thousandths": _GONE, "output_rate_thousandths": _GONE},
            None,
            None,
        ),
        ({"output_rate_thousandths": _GONE}, 0.15, None),
        ({"currency_code": None}, None, None),
        ({"currency_code": "EUR"}, None, None),
        ({"currency_code": _GONE}, None, None),
        ({"input_rate_thousandths": 0, "output_rate_thousandths": 0}, 0.0, 0.0),
        ({"input_rate_thousandths": -1}, None, 0.6),
        ({"input_rate_thousandths": "150"}, None, 0.6),
        ({"input_rate_thousandths": True}, None, 0.6),
        ({"input_rate_thousandths": 1.5}, None, 0.6),
        ({"input_rate_thousandths": None}, None, 0.6),
        ({"input_rate_thousandths": 1}, 0.001, 0.6),
        ({"currency_code": "usd"}, 0.15, 0.6),
    ],
)
def test_a_price_is_shown_only_as_the_docs_define_it(
    change: dict, expected_in: float | None, expected_out: float | None
) -> None:
    """H7: dollars only for USD, never a missing rate as free."""
    model = _one(_entry(**change))
    assert model.input_usd_per_million == expected_in
    assert model.output_usd_per_million == expected_out


@pytest.mark.parametrize(
    "change",
    [
        {"context_window_tokens": None, "max_output_tokens": None},
        {"context_window_tokens": 0, "max_output_tokens": -5},
        {"context_window_tokens": "128000", "max_output_tokens": True},
        {"context_window_tokens": _GONE, "max_output_tokens": _GONE},
    ],
)
def test_an_unstated_limit_stays_unknown(change: dict) -> None:
    """H7."""
    model = _one(_entry(**change))
    assert model.context_tokens is None
    assert model.max_output_tokens is None


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ({"tools": "no", "json_mode": "no", "vision": "no", "audio": "no"}, set()),
        ({"tools": "unknown", "json_mode": "unknown", "vision": "unknown"}, set()),
        ({"tools": "yes", "vision": "yes"}, {"Tools", "Vision"}),
        ({"tools": True, "vision": 1}, set()),  # only the word yes counts
        ({"tools": "YES"}, set()),
    ],
)
def test_only_a_yes_is_a_capability(words: dict, expected: set) -> None:
    """H7: 'no' and 'unknown' are non-empty strings; neither is a yes."""
    from omnimarket.handlers.model_catalog import EMPTY_INDEX, listed_catalog_entry

    capabilities = {
        "audio": "unknown",
        "json_mode": "unknown",
        "streaming": "unknown",
        "tools": "unknown",
        "vision": "unknown",
    }
    capabilities.update(words)
    model = _one(_entry(capabilities=capabilities))
    entry = listed_catalog_entry("openai", model, EMPTY_INDEX, provider_label="OpenAI")
    assert {k for k, v in entry.capabilities.items() if v == "yes"} == expected


@pytest.mark.parametrize(
    "uniblock", [_GONE, None, "text", [], {"capabilities": "yes"}, {"display_name": 7}]
)
def test_a_missing_or_malformed_block_keeps_the_model(uniblock: object) -> None:
    """H7: the model is still listed by its id; nothing is invented."""
    entry: dict = {"id": "openai/gpt-4o-mini", "object": "model"}
    if uniblock is not _GONE:
        entry["uniblock"] = uniblock
    model = _one(entry)
    assert model.id == "openai/gpt-4o-mini"
    assert model.name == "openai/gpt-4o-mini"
    assert model.context_tokens is None
    assert model.input_usd_per_million is None
    assert model.supported_parameters == ()
    assert model.input_modalities == ()


def _refused(status: int, body: dict):
    import httpx

    def get(**_: object) -> None:
        request = httpx.Request("GET", "https://example.com/v1/models")
        response = httpx.Response(status, json=body, request=request)
        raise httpx.HTTPStatusError("refused", request=request, response=response)

    return get


@pytest.mark.parametrize(
    ("status", "code", "outcome"),
    [
        (401, "invalid_api_key", "rejected"),
        (401, "key_expired", "rejected"),
        (402, "insufficient_credit", "billing"),
        (429, "rate_limit_exceeded", "inconclusive"),
        (500, "server_error", "inconclusive"),
    ],
)
def test_each_refusal_is_told_apart(status: int, code: str, outcome: str) -> None:
    """H8: the docs' own error envelope; the key never comes back."""
    from omnimarket.handlers.routing.byok_model_listing import list_byok_models

    key = "ub_live_" + "k" * 43
    body = {"error": {"message": f"{code} for {key}", "type": code, "code": code}}
    listing = list_byok_models("openai", key, get=_refused(status, body))
    assert listing.outcome == outcome
    assert listing.models == ()
    assert key not in (listing.message or "")


def test_an_empty_list_says_so() -> None:
    """H8."""
    from omnimarket.handlers.routing.byok_model_listing import list_byok_models

    listing = list_byok_models(
        "openai", "unused-fixture", get=lambda **_: {"object": "list", "data": []}
    )
    assert listing.outcome == "listed"
    assert listing.models == ()
    assert listing.message


def test_config_excludes_hopscotch_and_keeps_url_providers() -> None:
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    names = [e.provider for e in cli_tui._offered()]
    assert "hopscotch" not in names
    assert names[-2:] == ["local", "openai_compatible"]
    assert cli_tui._key_host("hopscotch") is None


def test_a_key_hint_never_offers_a_retired_provider() -> None:
    key = "ub_live_" + "a" * 43
    assert key_provider_hint(key, for_provider="openai") is None
