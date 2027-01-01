# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OpenCode's list is read the same by either field name (OMN-26688, AC16).

OpenCode's documentation (opencode.ai/docs/console/api/models, read 2026-12-30)
names the field ``api``. The real lists also carry ``recommended_api``, which the
page does not name, so it can go away.

Failure modes, each with a test:
  L1 the menu changes when an entry has only one of the two fields.
  L2 a model that cannot work is then offered: free, embedding, image, realtime.
  L3 another provider's ``api`` field is read as OpenCode's.
  L4 an entry with OpenAI's fields only disappears. The page says such entries
     are sent while the details are not available.
  L5 onex setup, which reads the list in another place, offers a model that
     cannot work, with either field or both.
  L6 onex setup hides a model of another provider or of an own address.
  L7 when nothing is left, the person reads that the provider listed nothing, or that
     free models cannot chat. Neither is true.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, NoReturn

import click
import pytest
from click.testing import CliRunner
from pydantic import SecretStr

from omnimarket.handlers.handler_endpoint_catalog import HandlerEndpointCatalog
from omnimarket.handlers.routing.byok_model_listing import (
    ModelByokListedModel,
    list_byok_models,
)
from omnimarket.nodes.node_model_setup_effect.handlers import handler_endpoint_models
from omnimarket.nodes.node_onex_setup_effect.cli_choices import ask_choices

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_LISTS = {
    "opencode": _ROOT / "evidence/OMN-26688/opencode_models_2026-11-26.json",
    "opencode-go": Path(__file__).parent
    / "fixtures/opencode_go_models_2026-11-26.json",
}
_FIELDS = {"api", "recommended_api"}


def _recorded(provider: str) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = json.loads(
        _LISTS[provider].read_text(encoding="utf-8")
    )["data"]
    assert all(entry.keys() >= _FIELDS for entry in entries)  # both, as recorded
    return entries


def _without(entries: list[dict[str, Any]], field: str | None) -> list[dict[str, Any]]:
    return [{k: v for k, v in entry.items() if k != field} for entry in entries]


def _paid_chat(entries: list[dict[str, Any]]) -> set[str]:
    ids = {
        entry["id"]
        for entry in entries
        if entry["type"] == "chat" and entry["cost"]["text"]["input"]["price"] > 0
    }
    assert len(ids) == 2  # in each of the two recorded lists
    return ids


def _menu(
    provider: str, entries: list[dict[str, Any]]
) -> tuple[ModelByokListedModel, ...]:
    listing = list_byok_models(
        provider, "unused-fixture", get=lambda **_: {"data": entries}
    )
    assert listing.outcome == "listed", listing.message
    return listing.models


@pytest.mark.parametrize("missing", ["recommended_api", "api"])
@pytest.mark.parametrize("provider", sorted(_LISTS))
def test_l1_l2_the_menu_is_the_same_without_one_of_the_fields(
    provider: str, missing: str
) -> None:
    recorded = _recorded(provider)
    menu = _menu(provider, _without(recorded, missing))
    assert menu == _menu(provider, recorded)
    assert {model.id for model in menu} == _paid_chat(recorded)
    assert all(m.context_tokens and m.input_usd_per_million for m in menu)


@pytest.mark.parametrize("api", [None, "", {}])
@pytest.mark.parametrize("provider", sorted(_LISTS))
def test_l2_an_empty_api_field_still_names_opencode(provider: str, api: object) -> None:
    recorded = _recorded(provider)
    entries = [{**entry, "api": api} for entry in _without(recorded, "recommended_api")]
    assert _menu(provider, entries) == _menu(provider, recorded)


@pytest.mark.parametrize("api", ["chat", {"chat-completions": {}}])
def test_l3_another_providers_api_field_is_not_opencodes(api: object) -> None:
    entry = {
        "id": "vendor/example",
        "owned_by": "vendor",
        "type": "model",
        "api": api,
        "context_length": 1000,
        "pricing": {"prompt": "0.000001", "completion": "0.000002"},
    }
    (model,) = _menu("openrouter", [entry])
    assert (model.context_tokens, model.input_usd_per_million) == (1000, 1.0)


@pytest.mark.parametrize("provider", sorted(_LISTS))
def test_l4_an_entry_with_openais_fields_only_stays(provider: str) -> None:
    entry = {"id": "example", "object": "model", "created": 1, "owned_by": "opencode"}
    assert [model.id for model in _menu(provider, [entry])] == ["example"]


def _ask(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    entries: list[dict[str, Any]],
    url: str | None = None,
) -> tuple[set[str], str]:
    """The models that ``onex setup`` goes on to test, and then to offer, and what it
    says: its own questions, with the real reader of the list."""
    monkeypatch.setattr(
        handler_endpoint_models, "get_models_json", lambda **_: {"data": entries}
    )
    tested: set[str] = set()

    def probe(*, models: tuple[str, ...], **_: object) -> NoReturn:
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

    said = CliRunner().invoke(setup, input="y\n").output
    return tested, said


def _setup(
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    entries: list[dict[str, Any]],
    url: str | None = None,
) -> set[str]:
    return _ask(monkeypatch, provider, entries, url)[0]


@pytest.mark.parametrize("side", ["input", "output"])
def test_l2_a_model_with_one_paid_side_is_not_free(
    monkeypatch: pytest.MonkeyPatch, side: str
) -> None:
    (entry,) = [
        {**e, "cost": {"text": {**e["cost"]["text"], side: {"price": 0}}}}
        for e in _recorded("opencode")
        if e["id"] == min(_paid_chat(_recorded("opencode")))
    ]
    assert [model.id for model in _menu("opencode", [entry])] == [entry["id"]]
    assert _setup(monkeypatch, "opencode", [entry]) == {entry["id"]}


@pytest.mark.parametrize("missing", [None, "recommended_api", "api"])
@pytest.mark.parametrize("provider", sorted(_LISTS))
def test_l5_setup_offers_the_same_models(
    monkeypatch: pytest.MonkeyPatch, provider: str, missing: str | None
) -> None:
    recorded = _recorded(provider)
    tested = _setup(monkeypatch, provider, _without(recorded, missing))
    assert tested == _paid_chat(recorded)


@pytest.mark.parametrize("provider", sorted(_LISTS))
def test_l5_setup_keeps_an_entry_with_openais_fields_only(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    entry = {"id": "example", "object": "model", "created": 1, "owned_by": "opencode"}
    assert _setup(monkeypatch, provider, [entry]) == {"example"}


@pytest.mark.parametrize(
    ("provider", "url"),
    [("openrouter", None), ("local", "http://192.0.2.1:8000")],
)
def test_l6_setup_hides_nothing_elsewhere(
    monkeypatch: pytest.MonkeyPatch, provider: str, url: str | None
) -> None:
    entry = {"id": "example", "owned_by": "vendor", "type": "model", "api": "chat"}
    assert _setup(monkeypatch, provider, [entry], url) == {"example"}


@pytest.mark.parametrize("provider", sorted(_LISTS))
def test_l6_setup_hides_nothing_of_opencodes_list_at_an_own_address(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    recorded = _recorded(provider)
    tested = _setup(monkeypatch, "local", recorded, "http://192.0.2.1:8000")
    assert tested == {entry["id"] for entry in recorded}


@pytest.mark.parametrize("provider", sorted(_LISTS))
def test_l7_a_list_with_no_usable_model_says_so(
    monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    recorded = _recorded(provider)
    paid = _paid_chat(recorded)
    unusable = [entry for entry in recorded if entry["id"] not in paid]
    assert unusable
    said = "This key lists no model that onex can use."
    listing = list_byok_models(
        provider, "unused-fixture", get=lambda **_: {"data": unusable}
    )
    assert (listing.outcome, listing.models, listing.message) == ("listed", (), said)
    tested, setup_said = _ask(monkeypatch, provider, unusable)
    assert tested == set()
    assert said in setup_said
