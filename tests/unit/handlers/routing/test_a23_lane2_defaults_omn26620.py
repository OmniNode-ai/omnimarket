# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23, items 12-15 and 18: provider defaults match each provider's docs.

Failure modes this file catches:
* item 12 (AC124): OpenAI defaults name models OpenAI has shut down or will shut
  down (gpt-4.1-nano 23 Oct 2026; gpt-4.1-mini, gpt-4o-mini 14 Jan 2027,
  https://developers.openai.com/api/docs/deprecations);
* item 13 (AC125): a new Anthropic key is routed through the OpenAI-compat layer
  (https://platform.claude.com/docs/en/cli-sdks-libraries/libraries/openai-sdk:
  "not ... production-ready"), a deprecated or retired model is offered
  (https://platform.claude.com/docs/en/api/models-list, `lifecycle`), or
  `temperature` is sent to a claude-* model that rejects it
  (https://platform.claude.com/docs/en/build-with-claude/working-with-messages);
* item 14 (AC126): Hopscotch's default is a hard-coded id the docs no longer use
  (https://docs.hopscotchlabs.ai/get-started/quickstart.md names
  `openai-main/gpt-4o-mini`; the row said `openai/gpt-4o-mini`);
* item 15 (AC127): OpenCode's list URLs are not the documented ones
  (https://opencode.ai/docs/console/models, https://opencode.ai/docs/go);
* item 18 (AC130): a Gemini "AQ." key is not recognised as a Gemini key.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.handlers.bus_binding.node_event_bus_overlay import (
    NODE_OVERLAYS_RELATIVE_PATH,
)
from omnimarket.handlers.routing import byok_provider_backends as backends
from omnimarket.handlers.routing.byok_provider_backends import (
    byok_automatic_plans,
    key_provider_hint,
    resolve_byok_provider_backend,
    select_byok_model,
)

pytestmark = pytest.mark.unit

_YAML = Path(backends.CATALOG_PATH)
# The model names this file quotes sit in the contract overlay tree (OMN-26651).
_NAMES = yaml.safe_load(
    (
        Path(__file__).resolve().parents[3].parent
        / NODE_OVERLAYS_RELATIVE_PATH
        / "provider_default_names"
        / "overlay.yaml"
    ).read_text(encoding="utf-8")
)
_OPENAI = _NAMES["openai"]
_ANTHROPIC = _NAMES["anthropic"]
_HOPSCOTCH = _NAMES["hopscotch"]
_SHUT_DOWN_OR_DEPRECATED = tuple(_OPENAI["deprecated"])


def _row(provider: str, plan: str | None = None):
    if plan is None:
        row = resolve_byok_provider_backend(provider, plan)
        if row is None:  # a catalogue-listed row the default catalogue omits
            row = backends._read_plan_catalog(backends.CATALOG_PATH).get(
                (provider, "api")
            )
    else:
        row = resolve_byok_provider_backend(provider, plan)
    assert row is not None, (provider, plan)
    return row


# ------------------------------------------------------------------ item 12


def test_openai_defaults_name_no_deprecated_model() -> None:
    row = _row("openai")
    assert not [
        m for m in row.default_models if m.startswith(_OPENAI["deprecated_prefix"])
    ]
    for pref in row.model_preference:
        for old in _SHUT_DOWN_OR_DEPRECATED:
            assert pref.generation_of(old) is None, (pref.pattern, old)


def test_openai_default_is_the_cheapest_chat_model_the_key_lists() -> None:
    row = _row("openai")
    listed = list(_OPENAI["listed"])
    assert select_byok_model(row, listed) == _OPENAI["expected_default"]
    # A key whose list names only retired models is offered no default at all,
    # rather than a model OpenAI has shut down.
    assert select_byok_model(row, list(_OPENAI["listed_only_retired"])) is None
    # The documented fallback is the deprecations page's replacement.
    assert _OPENAI["expected_default"] in row.default_models


# ------------------------------------------------------------------ item 13


def test_a_new_anthropic_key_uses_the_native_messages_route() -> None:
    assert _row("anthropic").plan == "api_native"
    assert _row("anthropic").endpoint_url == "https://api.anthropic.com/v1/messages"
    assert byok_automatic_plans("anthropic") == ("api_native",)
    # The OpenAI-compat route stays reachable when it is named.
    assert _row("anthropic", "api").endpoint_url.endswith("/v1/chat/completions")


def test_models_that_are_not_active_are_not_offered() -> None:
    from omnimarket.handlers.routing.byok_model_discovery import _model_ids
    from omnimarket.handlers.routing.byok_model_listing import _entries, _listed

    # The last listed entry has no lifecycle field; the docs' default for it is active.
    body = {"data": list(_ANTHROPIC["models_list"])}
    assert _model_ids(body) == tuple(_ANTHROPIC["shown"])
    shown = [m.id for e in _entries(body) if (m := _listed(e)) is not None]
    assert shown == _ANTHROPIC["shown"]


def test_the_default_model_is_never_a_deprecated_one() -> None:
    row = _row("anthropic")
    from omnimarket.handlers.routing.byok_model_discovery import _model_ids

    body = {"data": list(_ANTHROPIC["deprecated_newest_list"])}
    assert select_byok_model(row, _model_ids(body)) == _ANTHROPIC["default_pick"]


def test_temperature_is_not_sent_to_a_claude_model_on_the_native_route() -> None:
    from omnimarket.nodes.node_llm_delegation_call_effect.handlers.anthropic_messages import (
        build_messages_payload,
    )
    from tests.unit.nodes.node_llm_delegation_call_effect.test_handler_llm_delegation_call import (
        _make_request,
    )

    claude = build_messages_payload(
        _make_request(model_id=_ANTHROPIC["temperature_rejecting"], temperature=0.2)
    )
    assert "temperature" not in claude
    # Control: the field is still built for a model that is not a claude one.
    other = build_messages_payload(
        _make_request(model_id="some-other", temperature=0.2)
    )
    assert other["temperature"] == 0.2


# ------------------------------------------------------------------ item 14


def test_hopscotch_default_is_not_a_stale_hard_coded_id() -> None:
    row = _row("hopscotch")
    assert _HOPSCOTCH["stale_default"] not in row.default_models
    assert row.default_models == ()
    # The suggestion is built from what the key's own list returned.
    from omnimarket.nodes.node_onex_setup_effect.cli_choices import _suggested_order

    listed = tuple(_HOPSCOTCH["listed"])
    assert set(_suggested_order(row, listed)) == set(listed)


# ------------------------------------------------------------------ item 15


def test_opencode_list_urls_are_the_documented_ones() -> None:
    assert _row("opencode").models_url == "https://opencode.ai/inference/v1/models"
    assert (
        _row("opencode-go").models_url == "https://opencode.ai/inference/go/v1/models"
    )
    # Chat keeps the documented /openai/ path.
    assert _row("opencode").endpoint_url == (
        "https://opencode.ai/inference/openai/v1/chat/completions"
    )
    assert "opencode.ai/docs/console/models" in _YAML.read_text(encoding="utf-8")


# ------------------------------------------------------------------ item 18


def test_a_gemini_aq_key_is_recognised_as_gemini() -> None:
    assert "AQ." in _row("gemini").key_prefixes
    assert "AIza" in _row("gemini").key_prefixes
    assert key_provider_hint("AQ." + "x" * 30) == "gemini"
    assert key_provider_hint("AIza" + "x" * 30) == "gemini"


def test_the_aq_key_route_is_marked_not_measured_in_the_catalogue() -> None:
    text = _YAML.read_text(encoding="utf-8")
    start = text.index("- provider: gemini")
    block = text[text.rindex("\n\n", 0, start) : start]
    assert "AQ." in block
    assert "Not measured" in block
