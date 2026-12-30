# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The menu of an OpenAI key offers only models that can chat (OMN-26688, AC9).

onex sends every task to Chat Completions, and OpenAI's list gives ids only. What
OpenAI's own model pages say about each id is recorded in
``tests/fixtures/receipts/openai_chat_support_2026_12_30.json``.
"""

from __future__ import annotations

import json
from pathlib import Path

import click
import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from omnimarket.handlers.handler_endpoint_catalog import HandlerEndpointCatalog
from omnimarket.handlers.routing.byok_model_listing import list_byok_models
from omnimarket.handlers.routing.byok_provider_backends import (
    load_byok_provider_catalog,
)
from omnimarket.nodes.node_model_setup_effect.handlers import handler_endpoint_models
from omnimarket.nodes.node_onex_setup_effect.cli_choices import ask_choices

pytestmark = pytest.mark.unit

PAGES = json.loads(
    (
        Path(__file__).parents[2]
        / "fixtures/receipts/openai_chat_support_2026_12_30.json"
    ).read_text(encoding="utf-8")
)
SUPPORTED: list[str] = PAGES["supported"]
NOT_SUPPORTED: list[str] = PAGES["not_supported"]

OTHER_PROVIDERS = sorted(
    name
    for name, row in load_byok_provider_catalog().items()
    if name != "openai" and not row.endpoint_from_registration
)


def _menu(provider: str, ids: list[str]) -> set[str]:
    """The ids the menu of ``provider`` offers when its list names ``ids``."""
    body = {"data": [{"id": i, "object": "model", "created": 1} for i in ids]}
    listing = list_byok_models(provider, "unused-fixture", get=lambda **_: body)
    assert listing.outcome == "listed", listing.message
    return {model.id for model in listing.models}


def test_m1_no_model_that_cannot_chat_is_offered() -> None:
    offered = _menu("openai", SUPPORTED + NOT_SUPPORTED)
    assert sorted(offered & set(NOT_SUPPORTED)) == []


def test_m1_a_later_snapshot_of_a_model_that_cannot_chat_is_not_offered() -> None:
    assert _menu("openai", ["o3-pro-2027-01-31", "o1-pro-2027-01-31"]) == set()


def test_m1_the_family_that_the_record_cannot_name_is_not_offered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The repository allows the family's name in no file: an invented id stands in.
    ids = ["gpt-6-luna", "nova-oss-120b"]
    assert _menu("openai", ids) == {"gpt-6-luna"}
    assert _setup(monkeypatch, "openai", ids)[0] == {"gpt-6-luna"}


def test_m2_every_model_that_can_chat_is_offered() -> None:
    offered = _menu("openai", SUPPORTED + NOT_SUPPORTED)
    assert sorted(set(SUPPORTED) - offered) == []
    assert {"gpt-6-luna", "gpt-6.1-terra"} <= offered


@pytest.mark.parametrize(
    "model",
    [
        "gpt-7-nova",  # a new name
        "o1-pro-max",  # a longer name than a listed one, not its snapshot
        "o3-2025-06-10-pro",  # a date in the middle is not a snapshot of o3-pro
        "gpt-7-oliver",  # "live" inside a word is not the kind "live"
        "gpt-7-gloss",  # "oss" inside a word is not the kind "oss"
        "ft:gpt-6-luna:acme::a1b2c3d4",
        "ft:gpt-6-luna:acme:image-live-tts:a1b2c3d4",  # its owner's words
    ],
)
def test_m3_an_unknown_and_a_fine_tuned_model_stay(model: str) -> None:
    assert _menu("openai", [model]) == {model}


@pytest.mark.parametrize("provider", OTHER_PROVIDERS)
def test_m4_the_same_names_at_another_provider_stay(provider: str) -> None:
    assert _menu(provider, NOT_SUPPORTED) == set(NOT_SUPPORTED)


def _setup(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    ids: list[str],
    url: str | None = None,
) -> tuple[set[str], str]:
    """What ``onex setup`` does when the list names ``ids``: the models it goes on
    to test, and then to offer, and what it says. Its own questions, with the
    real reader of the list."""
    body = {"data": [{"id": i} for i in ids]}
    monkeypatch.setattr(handler_endpoint_models, "get_models_json", lambda **_: body)
    tested: set[str] = set()

    def probe(*, models: tuple[str, ...], **_: object) -> None:
        tested.update(models)
        raise click.Abort

    @click.command()
    def setup() -> None:
        ask_choices(
            provider,
            None,
            url,
            discover=HandlerEndpointCatalog().discover,
            probe=probe,
            read_key=lambda *_: SecretStr("unused-fixture"),
        )

    return tested, CliRunner().invoke(setup, input="y\n").output


def test_m5_setup_offers_no_model_that_cannot_chat(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tested, _ = _setup(monkeypatch, "openai", SUPPORTED + NOT_SUPPORTED)
    assert sorted(tested & set(NOT_SUPPORTED)) == []
    assert sorted(set(SUPPORTED) - tested) == []


@pytest.mark.parametrize(
    ("provider", "url"),
    [("openrouter", None), ("local", "http://192.0.2.1:8000")],
)
def test_m5_setup_keeps_the_same_names_elsewhere(
    monkeypatch: pytest.MonkeyPatch, provider: str, url: str | None
) -> None:
    tested, _ = _setup(monkeypatch, provider, SUPPORTED + NOT_SUPPORTED, url)
    assert tested == {*SUPPORTED, *NOT_SUPPORTED}


def test_m6_a_list_of_only_hidden_models_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = {"data": [{"id": i} for i in NOT_SUPPORTED]}
    listing = list_byok_models("openai", "unused-fixture", get=lambda **_: body)
    assert (listing.outcome, listing.models) == ("listed", ())
    assert "only models that cannot chat" in str(listing.message)
    tested, said = _setup(monkeypatch, "openai", NOT_SUPPORTED)
    assert tested == set()
    assert "only models that cannot chat" in said
    assert "your server" not in said


def test_m6_an_empty_list_keeps_its_words(monkeypatch: pytest.MonkeyPatch) -> None:
    listing = list_byok_models("openai", "unused-fixture", get=lambda **_: {"data": []})
    assert listing.message == "the provider listed no models for this key"
    _, said = _setup(monkeypatch, "openai", [])
    assert "The endpoint exposes no models." in said
