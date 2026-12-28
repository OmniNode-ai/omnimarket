# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every OpenAI-compatible provider in the models.dev catalogue, each under its own key (OMN-26688).

The operator asked on 2026-11-26 for every API-key provider and chose one key per
provider. A shipped, reviewed list (``byok_catalog_providers.yaml``, generated from
models.dev) names each provider whose SDK package is ``@ai-sdk/openai-compatible``
and whose base URL is a fixed ``https://`` URL. Each one is set up, routed, named
and priced under its own id. Coding and token plans are offered only with a ruling
row (``byok_catalog_plan_rulings.yaml``).

Failure modes, each a test below:
  C1  a key saved for a catalogue provider, such as deepseek, has no route.
      (OMN-27629 AC16: ``onex models add`` no longer offers them; keys saved
      earlier keep working, so these tests save them below the command.)
  C2  a second catalogue provider's key replaces the first (one shared slot).
  C3  the key is sent to a URL other than the list's (models list or chat).
  C4  an id not on the list resolves to a route (fail-open).
  C5  a coding or token plan resolves to a route, or is offered, without a ruling.
  C6  the list takes a templated, local or plain-http URL, a plan, a provider with
      its own SDK, or an id that duplicates a declared provider's endpoint.
  C7  metering or the TUI names the provider by its id or as OpenAI-compatible, or
      a call on it is left unpriced when models.dev prices the model.
  C8  the Config picker does not list the catalogue providers, or a declared
      provider stops being listed first.
  C9  the shipped list drifts from what the generator writes from the same input.
  C10 Z.AI is shown as GLM, or ``zai`` is refused, or the old name ``glm`` stops
      working for a key already stored under it (operator 2026-11-26).
  C11 a docs link that is one model's page, not the provider's, is kept.
  C12 verify pass 2026-11-26, 80 columns: ``onex models add --help`` broke
      "anthropic" across two lines, so the usage named no such provider.
  C13 ``onex models zai`` gave no hint, while ``onex models deepseek`` said
      "Did you mean 'onex models add deepseek'?".
  C14 an old environment re-enables Hopscotch or suggests adding it.
  C15 a row added by hand skips the list's rules (a templated or local URL, a
      plan, an id taken by a declared or listed provider) or carries no source.

Fakes only: the model list and the pinned delegation are stubs; no network.
  C16 operator 2026-11-26 ("are they all working?"): a listed provider whose
      address is gone (shut down, no DNS record, refused, the web site and
      not the API) is offered anyway, and fails only after the user pastes a
      key. Checked twice on 2026-11-26, read only and without a key.
  C17 a withheld row names no reason or check, or outlives its provider on
      the models.dev list, so nobody can tell why it is held or when to drop it.
  C18 a subscription pass is offered with no ruling because neither its id nor
      its name says "plan" or "coding": ClinePass (``cline-pass``) and DevPass
      (``llmgateway``), each by its id or by its brand name.
  C19 the pass check reaches too far: it drops LLM Gateway
      (``llmgateway-providers``), which shares DevPass's base URL, or a name
      that only contains the letters ("Compass", "Bypass").
  C20 the pass check ignores the ruling file, so a pass that gets a ruling row
      can never be offered.
"""

from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from typing import Any

import click
import pytest
import yaml
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group
from omnimarket.handlers import model_catalog
from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.handlers.routing.byok_provider_backends import (
    byok_backend_provider,
    byok_model_price_with_source,
    customer_provider_catalogue,
    resolve_byok_provider_backend,
)
from omnimarket.handlers.routing.provider_feature_flags import provider_turned_off
from omnimarket.inference.local_byok_credential_adapter import (
    LocalByokCredentialStore,
    registered_local_byok_providers,
)
from omnimarket.nodes.node_model_setup_effect.handlers import handler_model_setup
from tests.unit.nodes.node_onex_setup_effect import tui_parts

#: A name replaced in cli_tui is replaced in every file of the onex TUI (OMN-26620 AC203).
monkeypatch = tui_parts.monkeypatch

pytestmark = pytest.mark.unit

_ROOT = Path(__file__).resolve().parents[3]
_LIST = _ROOT / "src/omnimarket/handlers/routing/byok_catalog_providers.yaml"
_RULINGS = _ROOT / "src/omnimarket/handlers/routing/byok_catalog_plan_rulings.yaml"
_ADDED = _ROOT / "src/omnimarket/handlers/routing/byok_catalog_added_providers.yaml"
_WITHHELD = (
    _ROOT / "src/omnimarket/handlers/routing/byok_catalog_withheld_providers.yaml"
)
#: Checked 2026-11-26, twice: shut down (HTTP 410), origin down (521), no DNS
#: record, connection refused, the web site not the API (406), no route (404),
#: and a sign-in token where a key would go.
_DEAD = (
    "llmtech",
    "aigrow",
    "clarifai",
    "drun",
    "inference",
    "jad-ai",
    "github-copilot",
)

#: Two providers from the shipped list, read from models.dev on 2026-11-26: one base
#: URL with no path and one with a trailing slash, one id with a hyphen.
_DEEPSEEK = ("deepseek", "DeepSeek", "https://api.deepseek.com")
_FIREWORKS = ("fireworks-ai", "Fireworks AI", "https://api.fireworks.ai/inference/v1")
_KEYS = {
    "deepseek": "sk-synthetic-omn26688-deepseek-never-printed",
    "fireworks-ai": "fw-synthetic-omn26688-fireworks-never-printed",
}


@pytest.fixture(autouse=True)
def local_store_at_tmp(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    db_path = tmp_path / "delegation" / "delegation.sqlite"
    db_path.parent.mkdir()
    for module in (
        "omnimarket.inference.local_byok_credential_adapter",
        "omnimarket.nodes.node_model_setup_effect.handlers.handler_model_setup",
    ):
        monkeypatch.setattr(f"{module}.default_evidence_db_path", lambda: db_path)
    return db_path


class _Models:
    """A provider's list-models endpoint: records each URL and key it was sent."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(
        self,
        *,
        url: str,
        api_key: str | None = None,
        extra_headers: dict[str, str] | None = None,
        **_: Any,
    ) -> Any:
        sent = api_key or (extra_headers or {}).get("Authorization", "")
        self.calls.append((url, str(sent)))
        return {"data": [{"id": "fixture-model-1", "object": "model"}]}


class _Delegate:
    """Stands in for ``onex delegate --backend-id``; records each pin it got."""

    def __init__(self, tmp_path: Path) -> None:
        self.tmp_path = tmp_path
        self.pins: list[str] = []

    def __call__(self, backend_id: str) -> tuple[int, str, str]:
        import json

        self.pins.append(backend_id)
        receipt = self.tmp_path / f"run-{len(self.pins)}" / "receipt.json"
        receipt.parent.mkdir()
        receipt.write_text(
            json.dumps(
                {
                    "status": "success",
                    "backend_id": backend_id,
                    "model": "fixture-model-1",
                }
            ),
            encoding="utf-8",
        )
        return 0, '{"status": "success"}\n', f"delegate artifacts: {receipt}"


def _arrange(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[_Models, _Delegate]:
    models, delegate = _Models(), _Delegate(tmp_path)
    monkeypatch.setattr(byok_model_discovery, "get_models_json", models)
    monkeypatch.setattr(handler_model_setup, "run_pinned_delegation", delegate)
    return models, delegate


def _add(provider: str) -> Any:
    """Save a catalogue provider's key the way ``onex models add`` stored it.

    OMN-27629 AC16 (operator 2026-12-16): ``onex models add`` offers only the
    nine /config offers, so a catalogue key is one saved earlier. It is stored
    here by the same code the command runs after its provider check, so these
    tests still prove each saved key keeps its own slot and its own URL.
    """
    from omnimarket.cli import cli_secret

    key = _KEYS.get(provider, f"sk-synthetic-omn26688-{provider}-never-printed")

    @click.command()
    def seed() -> None:
        cli_secret.add_hosted_key(
            provider,
            key,
            ("fixture-model-1",),
            None,
            cli_secret._ask_model,
            False,
            False,
        )

    return CliRunner().invoke(seed, [])


# --------------------------------------------------------------------------- C1-C3


def test_onex_models_add_takes_a_catalogue_provider(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """AC1: every shipped OpenAI-compatible provider accepts its own key and URL."""
    _arrange(monkeypatch, tmp_path)
    from omnimarket.handlers.routing.byok_catalog_providers import (
        load_byok_catalog_providers,
    )

    providers = load_byok_catalog_providers()
    assert providers
    store = LocalByokCredentialStore()
    for provider, catalog_row in providers.items():
        key = _KEYS.get(provider, f"sk-synthetic-omn26688-{provider}-never-printed")
        result = _add(provider)
        assert result.exit_code == 0, (provider, result.output)
        assert provider in customer_provider_catalogue()
        route = resolve_byok_provider_backend(provider)
        assert route is not None, provider
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 15): OpenCode's declared
        # row reads its list at the documented URL, not "<api>/models".
        documented = {
            "opencode": "https://opencode.ai/inference/v1/models",
            "opencode-go": "https://opencode.ai/inference/go/v1/models",
        }
        assert route.models_url == documented.get(
            provider, f"{catalog_row.api}/models"
        ), provider
        assert route.endpoint_url == f"{catalog_row.api}/chat/completions", provider
        assert asyncio.run(store.get_secret(f"llm.{provider}.api_key")) == key


def test_two_catalogue_providers_keep_their_own_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C2: the second key is stored beside the first, never in its place."""
    _arrange(monkeypatch, tmp_path)
    for provider in ("deepseek", "fireworks-ai"):
        result = _add(provider)
        assert result.exit_code == 0, result.output
    store = LocalByokCredentialStore()
    for provider, key in _KEYS.items():
        assert asyncio.run(store.get_secret(f"llm.{provider}.api_key")) == key
    assert {"deepseek", "fireworks-ai"} <= set(registered_local_byok_providers())


def test_each_key_goes_only_to_its_own_listed_url(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C3: the model list is read at the list's URL with that provider's own key,
    and the test delegation is pinned to that provider's own backend."""
    models, delegate = _arrange(monkeypatch, tmp_path)
    for provider in ("deepseek", "fireworks-ai"):
        assert _add(provider).exit_code == 0
    by_url = dict(models.calls)
    assert set(by_url) == {f"{_DEEPSEEK[2]}/models", f"{_FIREWORKS[2]}/models"}
    assert _KEYS["deepseek"] in by_url[f"{_DEEPSEEK[2]}/models"]
    assert _KEYS["fireworks-ai"] in by_url[f"{_FIREWORKS[2]}/models"]
    assert delegate.pins == ["byok-deepseek", "byok-fireworks-ai"]
    for provider, (_, _, base) in (
        ("deepseek", _DEEPSEEK),
        ("fireworks-ai", _FIREWORKS),
    ):
        route = resolve_byok_provider_backend(provider)
        assert route is not None
        assert route.models_url == f"{base}/models"
        assert route.endpoint_url == f"{base}/chat/completions"


@pytest.mark.parametrize("provider", [_DEEPSEEK, _FIREWORKS], ids=lambda p: p[0])
def test_a_catalogue_provider_routes_to_its_listed_url(
    provider: tuple[str, str, str],
) -> None:
    """C3: the route posts to the list's base URL, as a customer-only surface."""
    pid, _, base = provider
    row = resolve_byok_provider_backend(pid)
    assert row is not None
    assert row.endpoint_url == f"{base}/chat/completions"
    assert row.models_url == f"{base}/models"
    assert row.backend_id == f"byok-{pid}"
    assert row.mirrors_house_rung is False  # the platform holds no key for it
    assert row.endpoint_from_registration is False  # the URL is never typed in
    assert row.customer_chooses_model is True


@pytest.mark.parametrize("provider", ["deepseek", "fireworks-ai"])
def test_delegation_posts_to_catalogue_provider_endpoint_with_its_own_key(
    provider: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC2: the delegation handler sends each key to its provider's listed URL."""
    from uuid import uuid4

    from pydantic import SecretStr

    from omnimarket.enums.enum_secret_source import EnumSecretSource
    from omnimarket.events.llm_delegation_call import ModelLlmDelegationCallRequest
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
        handler_llm_delegation_call as effect,
    )
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
        transport,
    )

    row = resolve_byok_provider_backend(provider)
    assert row is not None
    key = _KEYS[provider]
    calls: list[tuple[str, dict[str, str]]] = []

    def post_chat_completion(
        *,
        endpoint_url: str,
        payload: dict[str, Any],
        extra_headers: dict[str, str],
        **_: Any,
    ) -> Any:
        calls.append((endpoint_url, dict(extra_headers)))
        return transport.ModelTransportResponse(
            status_code=200,
            json_body={
                "model": payload["model"],
                "choices": [{"message": {"content": "hello"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            },
            latency_ms=1,
        )

    monkeypatch.setattr(transport, "post_chat_completion", post_chat_completion)
    monkeypatch.setattr(effect, "_is_endpoint_healthy", lambda _: True)
    monkeypatch.setattr(effect, "_get_served_model_ids", lambda _: None)
    monkeypatch.setattr(
        effect,
        "resolve_api_key_with_source_loop_safe",
        lambda *_args, **_kwargs: (SecretStr(key), EnumSecretSource.LOCAL_STORE),
    )
    result = effect.HandlerLlmDelegationCall().handle(
        ModelLlmDelegationCallRequest(
            request_id=str(uuid4()),
            correlation_id=str(uuid4()),
            causation_id=str(uuid4()),
            model_id="fixture-model-1",
            endpoint_ref=row.endpoint_url,
            prompt="say hello",
            prompt_hash="0" * 64,
            timeout_seconds=5,
            secret_ref=f"llm.{provider}.api_key",
            api_key_env=None,
        )
    )

    assert result.success, result.error_message
    assert calls == [(row.endpoint_url, {"Authorization": f"Bearer {key}"})]


# --------------------------------------------------------------------------- C4-C5


def test_an_id_not_on_the_list_still_has_no_route() -> None:
    """C4: positive control first, so a None below is not a broken lookup."""
    assert resolve_byok_provider_backend("deepseek") is not None
    assert resolve_byok_provider_backend("not-a-catalogue-provider") is None
    assert resolve_byok_provider_backend("deepseek", "coding_plan") is None


@pytest.mark.parametrize(
    "plan_id",
    [
        "zai-coding-plan",
        "kimi-code-plan-global",
        "alibaba-token-plan",
        "acme_token_plan",
    ],
)
def test_a_coding_or_token_plan_has_no_route_and_is_not_offered(plan_id: str) -> None:
    """C5: none of these has a ruling row, so none is offered."""
    from omnimarket.handlers.routing.byok_catalog_providers import (
        load_byok_catalog_providers,
    )

    assert resolve_byok_provider_backend(plan_id) is None
    assert plan_id not in load_byok_catalog_providers()
    assert plan_id not in customer_provider_catalogue()


def test_the_rulings_file_holds_only_the_approved_plan() -> None:
    """C5: each plan needs its own doc ruling and the operator's approval, so a row
    added here without one fails. OpenCode Go: YES OMN-26688, 2026-12-28."""
    document = yaml.safe_load(_RULINGS.read_text())
    assert [row["provider"] for row in document["rulings"]] == ["opencode-go"]


# --------------------------------------------------------------------------- C6, C9

_DOC = {
    # kept: fixed https URL, OpenAI-compatible package
    "keepme": {
        "id": "keepme",
        "name": "Keep Me",
        "npm": "@ai-sdk/openai-compatible",
        "api": "https://api.keepme.example/v1/",
        "doc": "https://keepme.example/docs",
        "models": {"m": {}},
    },
    # each of these is dropped, for the reason in its id
    "own-sdk": {
        "name": "Own SDK",
        "npm": "@ai-sdk/groq",
        "api": "https://api.own.example/v1",
        "doc": "https://own.example",
        "models": {"m": {}},
    },
    "no-url": {
        "name": "No URL",
        "npm": "@ai-sdk/openai-compatible",
        "doc": "https://nourl.example",
        "models": {"m": {}},
    },
    "templated": {
        "name": "Templated",
        "npm": "@ai-sdk/openai-compatible",
        "api": "https://${ACCOUNT}.templated.example/v1",
        "doc": "https://templated.example",
        "models": {"m": {}},
    },
    "plain-http": {
        "name": "Plain HTTP",
        "npm": "@ai-sdk/openai-compatible",
        "api": "http://127.0.0.1:1234/v1",
        "doc": "https://local.example",
        "models": {"m": {}},
    },
    "acme-coding-plan": {
        "name": "Acme Coding Plan",
        "npm": "@ai-sdk/openai-compatible",
        "api": "https://api.acme.example/coding/v1",
        "doc": "https://acme.example",
        "models": {"m": {}},
    },
    "acme-tokens": {
        "name": "Acme Token Plan",
        "npm": "@ai-sdk/openai-compatible",
        "api": "https://api.acme.example/tokens/v1",
        "doc": "https://acme.example",
        "models": {"m": {}},
    },
    "acme_token_plan": {
        "name": "Acme Special",
        "npm": "@ai-sdk/openai-compatible",
        "api": "https://api.acme.example/special/v1",
        "doc": "https://acme.example",
        "models": {"m": {}},
    },
    "dup-of-declared": {
        "name": "Duplicate",
        "npm": "@ai-sdk/openai-compatible",
        "api": "https://api.declared.example/v1",
        "doc": "https://declared.example",
        "models": {"m": {}},
    },
    "bad.id": {
        "name": "Bad Id",
        "npm": "@ai-sdk/openai-compatible",
        "api": "https://api.badid.example/v1",
        "doc": "https://badid.example",
        "models": {"m": {}},
    },
}


def test_the_generator_keeps_only_fixed_https_openai_compatible_providers() -> None:
    """C6: one fixture per rule; only the provider that passes every rule is kept."""
    from omnimarket.handlers.routing.byok_catalog_providers import (
        select_catalog_providers,
    )

    kept = select_catalog_providers(
        _DOC,
        declared_ids=frozenset({"openai"}),
        declared_hosts=frozenset({"api.declared.example"}),
        rulings=(),
    )
    assert [(p.id, p.name, p.api, p.doc) for p in kept] == [
        (
            "keepme",
            "Keep Me",
            "https://api.keepme.example/v1",
            "https://keepme.example/docs",
        )
    ]


def test_a_plan_is_kept_only_with_a_ruling_row() -> None:
    """AC4: plan ids, including underscore-separated ones, need a ruling."""
    from omnimarket.handlers.routing.byok_catalog_providers import (
        ModelByokCatalogPlanRuling,
        select_catalog_providers,
    )

    unrulled = select_catalog_providers(
        _DOC,
        declared_ids=frozenset(),
        declared_hosts=frozenset({"api.declared.example"}),
        rulings=(),
    )
    assert [p.id for p in unrulled] == ["keepme"]
    rulings = tuple(
        ModelByokCatalogPlanRuling(
            provider=provider,
            doc_url="https://acme.example/terms",
            quote="API keys may be used in third-party tools.",
            read_on="2026-11-26",
        )
        for provider in ("acme-coding-plan", "acme_token_plan")
    )
    kept = select_catalog_providers(
        _DOC,
        declared_ids=frozenset(),
        declared_hosts=frozenset({"api.declared.example"}),
        rulings=rulings,
    )
    assert [p.id for p in kept] == [
        "acme-coding-plan",
        "acme_token_plan",
        "keepme",
    ]


def test_underscore_token_plan_is_kept_only_with_a_ruling() -> None:
    """AC4: an underscore is a word separator in a provider id."""
    from omnimarket.handlers.routing.byok_catalog_providers import (
        ModelByokCatalogPlanRuling,
        select_catalog_providers,
    )

    row = {"acme_token_plan": _DOC["acme_token_plan"]}
    assert (
        select_catalog_providers(
            row,
            declared_ids=frozenset(),
            declared_hosts=frozenset(),
            rulings=(),
        )
        == ()
    )
    ruling = ModelByokCatalogPlanRuling(
        provider="acme_token_plan",
        doc_url="https://acme.example/terms",
        quote="API keys may be used in third-party tools.",
        read_on="2026-11-26",
    )
    kept = select_catalog_providers(
        row,
        declared_ids=frozenset(),
        declared_hosts=frozenset(),
        rulings=(ruling,),
    )
    assert [provider.id for provider in kept] == ["acme_token_plan"]


def test_the_shipped_list_follows_every_rule() -> None:
    """C6: read the shipped file itself, not the generator."""
    document = yaml.safe_load(_LIST.read_text())
    rows = document["providers"]
    assert len(rows) > 200  # 254 when read 2026-11-26
    ids = [row["id"] for row in rows]
    assert ids == sorted(ids)
    assert len(set(ids)) == len(ids)
    for row in rows:
        assert row["api"].startswith("https://"), row
        assert "$" not in row["api"], row
        assert "{" not in row["api"], row
        assert "plan" not in row["id"], row
        assert "coding" not in row["id"], row
    # an id whose endpoint a declared provider already serves (z.ai is "glm")
    assert "zai" not in ids
    assert "reflection" not in ids


def test_the_shipped_list_is_what_the_generator_writes() -> None:
    """C9: the list round-trips through the generator's own writer."""
    from omnimarket.handlers.routing.byok_catalog_providers import (
        load_generated_catalog_providers,
        render_catalog_providers,
    )

    shipped = _LIST.read_text()
    assert (
        render_catalog_providers(tuple(load_generated_catalog_providers().values()))
        == shipped
    )


# --------------------------------------------------------------------------- C7


def test_metering_names_and_prices_a_catalogue_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C7: one recorded call on DeepSeek is attributed to it and priced from models.dev."""
    from omnimarket.handlers.model_provider_labels import MODEL_LABELS
    from omnimarket.models.priced_spend import priced_spend
    from omnimarket.nodes.node_onex_setup_effect import cli_tui

    index = model_catalog.ModelsDevIndex(
        models={
            ("deepseek", "deepseek-chat"): {"cost": {"input": 0.27, "output": 1.1}}
        },
        fetched_at="2026-11-26T06:08:00Z",
        stale=False,
        error=None,
    )
    monkeypatch.setattr(model_catalog, "pricing_models_dev_index", lambda: index)
    assert byok_backend_provider("byok-deepseek") == "deepseek"
    assert MODEL_LABELS["deepseek"] == "DeepSeek"
    assert cli_tui._label("deepseek") == "DeepSeek"
    priced = byok_model_price_with_source(
        "byok-deepseek",
        f"{_DEEPSEEK[2]}/chat/completions",
        "deepseek-chat",
        models_dev_price=model_catalog.models_dev_price_with_read_time,
    )
    assert priced == (
        (Decimal("0.27"), Decimal("1.1")),
        "models.dev",
        "2026-11-26T06:08:00Z",
    )
    assert priced_spend(
        {
            "cost_usd": "0.00000227",
            "model_name": "deepseek-chat",
            "delegated_to": "byok-deepseek",
        }
    ) == Decimal("0.00000227")


def test_byok_free_model_with_positive_spend_is_unpriced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C7: the BYOK fallback preserves the free-model guard."""
    from omnimarket.models.priced_spend import priced_spend

    index = model_catalog.ModelsDevIndex(
        models={("deepseek", "deepseek-chat"): {"cost": {"input": 0, "output": 0}}},
        fetched_at="2026-11-26T06:08:00Z",
        stale=False,
        error=None,
    )
    monkeypatch.setattr(model_catalog, "pricing_models_dev_index", lambda: index)
    assert (
        priced_spend(
            {
                "cost_usd": "0.00000227",
                "model_name": "deepseek-chat",
                "delegated_to": "byok-deepseek",
            }
        )
        is None
    )


def test_the_models_dev_index_keeps_catalogue_providers() -> None:
    """C7: a refreshed models.dev copy keeps the prices of listed providers."""
    found = model_catalog._index(
        {"deepseek": {"models": {"deepseek-chat": {"cost": {"input": 1}}}}}
    )
    assert ("deepseek", "deepseek-chat") in found


# --------------------------------------------------------------------------- C8


def test_the_config_picker_lists_catalogue_providers_after_the_declared_ones(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C8: the Config tab's picker lists all declared providers before catalog."""
    from omnimarket.nodes.node_onex_setup_effect import cli_tui
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
        setup_provider_traits,
    )

    monkeypatch.setattr(cli_tui, "provider_turned_off", lambda _provider: None)
    traits = setup_provider_traits()
    picker = cli_tui._picker()
    names = [p.provider for p in picker]
    declared = [p.provider for p in traits.picker]
    catalog = [n for n in names if n not in declared]
    assert [names.index(n) for n in declared] == sorted(
        names.index(n) for n in declared
    )
    assert max(names.index(n) for n in declared) < min(names.index(n) for n in catalog)
    assert "local" in declared
    assert len(names) == len(declared) + len(set(names) - set(declared))
    by_id = {p.provider: p for p in picker}
    assert by_id["deepseek"].label == "DeepSeek"
    assert by_id["fireworks-ai"].label == "Fireworks AI"
    assert "zai-coding-plan" not in by_id


# --------------------------------------------------------------------------- C10, C11


def test_z_ai_is_named_as_its_own_docs_name_it() -> None:
    """C10: docs.z.ai (read 2026-11-26) calls the provider Z.AI ("Z.AI provides
    interfaces compatible with OpenAI API"); GLM names its model family and the
    separate GLM Coding Plan. Keys stay stored under the id ``glm``."""
    from omnimarket.handlers.model_provider_labels import (
        MODEL_LABELS,
        ModelProviderChoice,
    )

    assert MODEL_LABELS["glm"] == "Z.AI"
    choice = ModelProviderChoice()
    assert choice.convert("zai", None, None) == "glm"
    assert choice.convert("ZAI", None, None) == "glm"
    assert choice.convert("glm", None, None) == "glm"  # the old name still works


def test_a_docs_link_to_one_models_page_is_not_kept() -> None:
    """C11: the link a provider is shown with is its own page, not one model's."""
    from omnimarket.handlers.routing.byok_catalog_providers import (
        select_catalog_providers,
    )

    document = {
        "modelpage": {
            "name": "Model Page",
            "npm": "@ai-sdk/openai-compatible",
            "api": "https://api.modelpage.example/v1",
            "doc": "https://modelpage.example/models/some-model-7b",
            "models": {"some-model-7b": {}},
        }
    }
    kept = select_catalog_providers(
        document, declared_ids=frozenset(), declared_hosts=frozenset(), rulings=()
    )
    assert [(p.id, p.doc) for p in kept] == [("modelpage", None)]


def test_the_generator_withholds_a_flagged_doc_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A doc URL on the withheld-host list is stripped by the generator."""
    from omnimarket.handlers.routing.byok_catalog_providers import (
        select_catalog_providers,
    )

    monkeypatch.setattr(
        "omnimarket.handlers.routing.byok_catalog_providers._WITHHELD_DOC_HOSTS",
        frozenset({"docs.example-withheld.invalid"}),
    )
    document = {
        "sample-provider": {
            "name": "Sample Provider",
            "npm": "@ai-sdk/openai-compatible",
            "api": "https://api.example-withheld.invalid/v1",
            "doc": "https://docs.example-withheld.invalid/docs/inference",
            "models": {"ModelX-27B": {}},
        }
    }
    kept = select_catalog_providers(
        document, declared_ids=frozenset(), declared_hosts=frozenset(), rulings=()
    )
    assert len(kept) == 1
    assert kept[0].id == "sample-provider"
    assert kept[0].doc is None


# --------------------------------------------------------------------------- C12-C13

_SHOWN_NAMES = (
    "gemini",
    "openai",
    "openrouter",
    "reflection",
    "anthropic",
    "zai",
    "opencode",
    "opencode-go",
    "local",
    "openai_compatible",
)


def test_the_add_help_names_every_provider_whole_at_80_columns() -> None:
    """C12."""
    from omnimarket.handlers.model_provider_labels import SHOWN_DECLARED

    assert SHOWN_DECLARED == _SHOWN_NAMES, "name the new provider in the add help"
    result = CliRunner().invoke(models_group, ["add", "--help"], terminal_width=80)
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    usage = lines[: next(i for i, line in enumerate(lines) if not line.strip())]
    glued = "".join(line.strip() for line in usage)
    spaced = " ".join(line.strip() for line in usage)
    words = set(spaced.replace("|", " ").replace("{", " ").replace("}", " ").split())
    for name in _SHOWN_NAMES:
        if name in glued:
            assert name in words, (name, usage)
    import re

    said = " ".join(result.output.split())
    for name in _SHOWN_NAMES:
        if provider_turned_off(name) is not None:  # a feature flag keeps it off
            assert not re.search(rf"\b{name}\b", said), (name, result.output)
            continue
        assert re.search(rf"\b{name}\b", said), (name, result.output)
    assert not re.search(r"\bglm\b", said), result.output  # Z.AI is zai


def test_a_bare_zai_is_pointed_at_models_add() -> None:
    """C13."""
    result = CliRunner().invoke(models_group, ["zai"])
    assert result.exit_code == 2, result.output
    assert "onex models add zai" in result.output, result.output


# --------------------------------------------------------------------------- C14-C15


def test_retired_provider_is_neither_addable_nor_suggested(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C14: reject before asking for a key or sending a request."""
    monkeypatch.setenv("ONEX_ENABLE_HOPSCOTCH", "1")
    models, delegate = _arrange(monkeypatch, tmp_path)
    result = CliRunner().invoke(models_group, ["add", "hopscotch"])
    assert result.exit_code == 2
    assert "is not a provider onex can add" in result.output
    assert not models.calls
    assert not delegate.pins
    bare = CliRunner().invoke(models_group, ["hopscotch"])
    assert bare.exit_code == 2
    assert "models add hopscotch" not in bare.output


def test_every_added_row_keeps_the_lists_rules_and_names_its_source() -> None:
    """C15."""
    from omnimarket.handlers.routing import byok_catalog_providers as m

    raw = yaml.safe_load(_ADDED.read_text(encoding="utf-8"))
    assert raw["schema_version"] == "byok_catalog_added_providers.v1"
    listed = yaml.safe_load(_LIST.read_text(encoding="utf-8"))["providers"]
    listed_ids = {row["id"] for row in listed}
    declared = {
        "gemini",
        "openai",
        "openrouter",
        "reflection",
        "anthropic",
        "glm",
        "zai",
        "local",
        "openai_compatible",
    }
    rows = raw["providers"]
    assert "hopscotch" not in {row["id"] for row in rows}
    for row in rows:
        assert set(row) == {"id", "name", "api", "doc", "source", "read_on"}, row
        assert m._fixed_https_base(row["api"]) == row["api"], row
        assert row["id"] not in listed_ids | declared, row
        assert not m._is_plan(row["id"], row["name"]), row
        assert row["source"].startswith("https://"), row
    loaded = m.load_byok_catalog_providers()
    on = {row["id"] for row in rows if provider_turned_off(row["id"]) is None}
    assert on <= set(loaded)


def test_a_provider_whose_address_does_not_work_is_offered_nowhere(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C16."""
    from omnimarket.handlers.model_provider_labels import MODEL_LABELS
    from omnimarket.handlers.routing import byok_catalog_providers as m
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
        setup_provider_traits,
    )

    generated = m.load_generated_catalog_providers()
    offered = m.load_byok_catalog_providers()
    picked = {p.provider for p in setup_provider_traits().picker_providers()}
    for pid in _DEAD:
        assert pid in generated, pid  # models.dev still lists it
        assert pid not in offered, pid
        assert pid not in picked, pid
        assert pid not in MODEL_LABELS, pid
        assert resolve_byok_provider_backend(pid) is None, pid
    _arrange(monkeypatch, tmp_path)
    result = CliRunner().invoke(
        models_group, ["add", "llmtech", "--model", "m"], input="sk-test-0000\n"
    )
    assert result.exit_code != 0, result.output
    store = LocalByokCredentialStore()
    assert asyncio.run(store.get_secret("llm.llmtech.api_key")) is None


def test_every_withheld_row_says_why_and_is_still_listed() -> None:
    """C17."""
    from omnimarket.handlers.routing import byok_catalog_providers as m

    raw = yaml.safe_load(_WITHHELD.read_text(encoding="utf-8"))
    assert raw["schema_version"] == "byok_catalog_withheld_providers.v1"
    rows = raw["providers"]
    assert {row["provider"] for row in rows} == set(_DEAD)
    generated = m.load_generated_catalog_providers()
    for row in rows:
        assert set(row) == {"provider", "reason", "evidence", "checked_on"}, row
        assert row["provider"] in generated, row  # drop the row once it leaves
        assert len(row["reason"].split()) >= 2, row
        assert row["evidence"].strip(), row
    held = {w.provider for w in m.load_byok_catalog_withheld()}
    assert held == set(_DEAD)


# --------------------------------------------------------------------------- C18-C20

#: Read from the shipped list and models.dev (copy of 2026-12-02): DevPass and LLM
#: Gateway share one base URL, so only the name can tell the pass from the gateway.
_UNRULED_PASSES = {"cline-pass": "ClinePass", "llmgateway": "DevPass (LLM Gateway)"}
_GATEWAY = ("llmgateway-providers", "LLM Gateway", "https://api.llmgateway.io/v1")


def _row(name: str, api: str) -> dict[str, Any]:
    return {
        "name": name,
        "npm": "@ai-sdk/openai-compatible",
        "api": api,
        "doc": "https://docs.example.org",
        "models": {"m": {}},
    }


_PASS_DOC = {
    "cline-pass": _row("ClinePass", "https://api.cline.bot/api/v1"),
    "llmgateway": _row("DevPass (LLM Gateway)", _GATEWAY[2]),
    _GATEWAY[0]: _row(_GATEWAY[1], _GATEWAY[2]),
    "compass-ai": _row("Compass AI", "https://api.compass.example/v1"),
    "bypass-labs": _row("Bypass Labs", "https://api.bypass.example/v1"),
}


def test_the_generator_drops_an_unruled_pass_by_id_and_by_brand_name() -> None:
    """C18, C19: the pass is caught by its id (cline-pass) and by its brand name
    alone (DevPass on id llmgateway); the gateway on the same URL and names that
    only contain the letters stay."""
    from omnimarket.handlers.routing.byok_catalog_providers import (
        select_catalog_providers,
    )

    kept = select_catalog_providers(
        _PASS_DOC, declared_ids=frozenset(), declared_hosts=frozenset(), rulings=()
    )
    assert [p.id for p in kept] == ["bypass-labs", "compass-ai", _GATEWAY[0]]


@pytest.mark.parametrize(
    ("pid", "name"),
    [
        ("cline-pass", "Cline"),
        ("cline", "ClinePass"),
        ("llmgateway", "Some Other Label"),
        ("some-gateway", "DevPass (LLM Gateway)"),
    ],
)
def test_a_pass_is_caught_by_its_id_alone_and_by_its_name_alone(
    pid: str, name: str
) -> None:
    """C18: models.dev may relabel a pass or move it to another id."""
    from omnimarket.handlers.routing.byok_catalog_providers import (
        select_catalog_providers,
    )

    kept = select_catalog_providers(
        {pid: _row(name, "https://api.pass.example/v1")},
        declared_ids=frozenset(),
        declared_hosts=frozenset(),
        rulings=(),
    )
    assert kept == ()


def test_a_pass_with_a_ruling_row_is_kept() -> None:
    """C20: the ruling file still lets a pass through, one row at a time."""
    from omnimarket.handlers.routing.byok_catalog_providers import (
        ModelByokCatalogPlanRuling,
        select_catalog_providers,
    )

    ruling = ModelByokCatalogPlanRuling(
        provider="llmgateway",
        doc_url="https://docs.example.org/terms",
        quote="API keys may be used in third-party tools.",
        read_on="2026-12-12",
    )
    kept = select_catalog_providers(
        _PASS_DOC,
        declared_ids=frozenset(),
        declared_hosts=frozenset(),
        rulings=(ruling,),
    )
    assert [p.id for p in kept] == [
        "bypass-labs",
        "compass-ai",
        "llmgateway",
        _GATEWAY[0],
    ]


def test_the_shipped_passes_are_offered_nowhere_and_the_gateway_still_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """C18, C19 on the real path: the shipped list, the Config picker, the route,
    the customer catalogue and ``onex models add``. The gateway sharing DevPass's
    URL is the positive control, so a None below is not a broken lookup."""
    from omnimarket.handlers.routing import byok_catalog_providers as m
    from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
        setup_provider_traits,
    )

    generated = m.load_generated_catalog_providers()
    picked = {p.provider: p for p in setup_provider_traits().picker_providers()}
    catalogue = customer_provider_catalogue()
    gateway, label, base = _GATEWAY

    assert generated[gateway].api == base
    assert picked[gateway].label == label
    assert gateway in catalogue
    route = resolve_byok_provider_backend(gateway)
    assert route is not None
    assert route.endpoint_url == f"{base}/chat/completions"

    for pid, name in _UNRULED_PASSES.items():
        assert pid not in picked, pid
        assert resolve_byok_provider_backend(pid) is None, pid
        assert pid not in catalogue, pid
        assert pid not in generated, pid
        assert m._is_plan(pid, name), pid

    models, _ = _arrange(monkeypatch, tmp_path)
    store = LocalByokCredentialStore()
    for pid in _UNRULED_PASSES:
        result = _add(pid)
        assert result.exit_code != 0, (pid, result.output)
        assert asyncio.run(store.get_secret(f"llm.{pid}.api_key")) is None, pid
    assert models.calls == []  # no key left this machine for a pass
    assert _add(gateway).exit_code == 0
    assert {url for url, _ in models.calls} == {f"{base}/models"}
