# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 fixer f17, item 1: a key check never shows a code or the provider.

Operator ruling (2026-12-06): onex shows only its own plain line, never the provider's
text, and customer-visible lines use plain words, never internal codes. Fixer f13 made
``describe_discovery_refusal`` return the coded form for machine channels
("PROVIDER_BILLING (HTTP 402): ..."); these tests catch it reaching a person.

Failure modes each test catches:

F1. ``onex models default-model`` (the default-model picker) prints the coded form
    (``PROVIDER_*``, ``HTTP 4xx``) or the raw provider id for a refused key.
F2. ``onex models add`` and the onex TUI's add (it runs that command and shows its line)
    print the coded form for an outcome outside the plain-words table (not_listed,
    no_match) or the provider's own sentence.
F4. ``onex models test``, the test ``onex models add`` runs and the onex TUI pass the
    coded refusal a failed test delegation carries through unchanged.
F3. A discovery outcome added later is not covered: the outcomes driven here must be
    every refusal outcome ``ModelByokModelDiscovery`` declares.

The provider is a stub of ``get_models_json`` (no network); HOME is a temp folder.
"""

from __future__ import annotations

import typing
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner

from omnimarket.cli.cli_secret import models_group
from omnimarket.enums.enum_delegation_failure_class import (
    EnumDelegationFailureClass,
)
from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers.model_failure_words import plain_failure
from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.handlers.routing.byok_model_discovery import ModelByokModelDiscovery
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.inference.provider_response_error import (
    describe_provider_refusal,
)
from tests.chains.local.harness import use_local_store

pytestmark = pytest.mark.unit

_KEY = "sk-proj-synthetic-omn26620-f17-key"
_SENTENCE = "PROVIDER-SENTENCE-f17 org-f17 is not allowed here"
#: What a person must never see in a key-check line.
_FORBIDDEN = (
    "PROVIDER_",
    "CREDENTIAL_",
    "BYOK_",
    "HTTP ",
    "no status",
    "PROVIDER-SENTENCE-f17",
    "org-f17",
    "openai refused",
    "openai lists",
    "openai does not",
    "Error:",
)

# (name, status or None for a connection failure, body text, model list, chosen)
_CASES: list[tuple[str, int | None, str, list[str], str | None]] = [
    ("rejected", 401, _SENTENCE, [], None),
    ("billing", 402, _SENTENCE, [], None),
    ("refused", 403, "This account has been suspended. " + _SENTENCE, [], None),
    ("model_missing", 404, _SENTENCE, [], None),
    ("rate_limited", 429, _SENTENCE, [], None),
    ("server_error", 500, _SENTENCE, [], None),
    ("unavailable", 503, _SENTENCE, [], None),
    ("unreachable", None, "", [], None),
    ("no_match", 200, "", ["acme-embed-1", "acme-tts-2"], None),
    ("not_listed", 200, "", ["gpt-6-luna", "stub-chat-model-b"], "acme/not-a-model"),
]


class _Provider:
    """The provider's model list for one case: an answer, a refusal or no answer."""

    def __init__(self, status: int | None, text: str, listed: list[str]) -> None:
        self.status, self.text, self.listed = status, text, listed

    def __call__(self, *, url: str, **_: Any) -> Any:
        request = httpx.Request("GET", url)
        if self.status is None:
            raise httpx.ConnectError("connection refused", request=request)
        if self.status != 200:
            body = {"error": {"message": self.text, "code": "f17"}}
            response = httpx.Response(self.status, request=request, json=body)
            response.raise_for_status()
        return {"data": [{"id": model} for model in self.listed]}


@pytest.fixture(autouse=True)
def _store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    return use_local_store(monkeypatch, tmp_path)


def _provider(
    monkeypatch: pytest.MonkeyPatch, status: int | None, text: str, listed: list[str]
) -> None:
    monkeypatch.setattr(
        byok_model_discovery, "get_models_json", _Provider(status, text, listed)
    )


def _clean(line: str) -> None:
    for word in _FORBIDDEN:
        assert word not in line, f"{word!r} reached a person: {line!r}"
    assert _KEY not in line


def test_the_cases_reach_every_refusal_outcome_discovery_declares(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F3: every outcome but ``resolved`` is driven by at least one case."""
    declared = set(
        typing.get_args(ModelByokModelDiscovery.model_fields["outcome"].annotation)
    )
    backend = resolve_byok_provider_backend("openai")
    assert backend is not None
    reached = set()
    for _name, status, text, listed, chosen in _CASES:
        _provider(monkeypatch, status, text, listed)
        reached.add(
            byok_model_discovery.discover_byok_model_sync(
                backend, _KEY, chosen=chosen
            ).outcome
        )
    assert declared - {"resolved"} <= reached, declared - reached


# Amended 2026-12-07 (OMN-26620, Skip Count Ratchet on #7450): the picker names
# no model, so a case that names one is not generated instead of always skipped.
_PICKER_CASES = [case for case in _CASES if case[-1] is None]


@pytest.mark.parametrize(("name", "status", "text", "listed", "chosen"), _PICKER_CASES)
def test_the_default_model_picker_says_it_in_plain_words(
    name: str,
    status: int | None,
    text: str,
    listed: list[str],
    chosen: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F1: ``onex models default-model openai`` for each outcome."""
    assert chosen is None, name
    _provider(monkeypatch, status, text, listed)

    result = CliRunner().invoke(models_group, ["default-model", "openai"], input=_KEY)

    assert result.exit_code != 0, (name, result.output)
    assert result.output.strip(), name
    _clean(result.output)


@pytest.mark.parametrize(("name", "status", "text", "listed", "chosen"), _CASES)
def test_models_add_and_the_tui_add_say_it_in_plain_words(
    name: str,
    status: int | None,
    text: str,
    listed: list[str],
    chosen: str | None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F2: the shared check ``onex models add`` (and so the onex TUI's add) runs.

    Every keyed provider's customer chooses the model, so an add always names one.
    """
    _provider(monkeypatch, status, text, listed)
    chosen = chosen or "gpt-6-luna"
    said: list[str] = []
    try:
        model_keys.resolve_model("openai", None, _KEY, None, chosen, echo=said.append)
    except model_keys.ModelKeyRefusedError as refusal:
        said.append(str(refusal))
        refused = str(refusal)
    else:
        refused = ""
    assert not refused or "Nothing was saved." in refused, name
    for line in said:
        _clean(line)


@pytest.mark.parametrize(
    "failure_class",
    list(EnumDelegationFailureClass),
)
@pytest.mark.parametrize("saved", [True, False])
@pytest.mark.parametrize("app", [True, False])
def test_a_coded_refusal_in_a_test_result_is_said_in_plain_words(
    failure_class: EnumDelegationFailureClass, saved: bool, app: bool
) -> None:
    """F4: the coded refusal a failed test delegation carries, as ``onex models test``,
    ``onex models add`` and the onex TUI word it (``plain_failure``)."""
    raw = describe_provider_refusal(
        failure_class, status_code=402, provider_text=_SENTENCE, model_id="m"
    )

    line = plain_failure(raw, label="OpenAI", local=False, saved=saved, app=app)

    _clean(line)
    assert line.strip(), failure_class


@pytest.mark.parametrize(
    "outcome", ["rejected", "billing", "refused", "not_listed", "no_match"]
)
@pytest.mark.parametrize("adding", [True, False])
def test_every_refusal_outcome_has_its_own_plain_line(
    outcome: str, adding: bool
) -> None:
    """F2/F3: the one plain function names the provider by its label."""
    # Amended 2026-12-07 (OMN-26620, Canonical File Shape OMN-20304): built
    # through the model's own validation, so no type-checker suppression.
    discovery = ModelByokModelDiscovery.model_validate(
        {
            "provider": "openai",
            "plan": "api",
            "outcome": outcome,
            "http_status": 403,
            "provider_message": _SENTENCE,
            "chosen": "acme/not-a-model",
            "listed_count": 2,
        }
    )

    line = model_keys.key_check_refusal("openai", discovery, adding=adding)

    assert line is not None
    assert line.startswith("OpenAI "), line
    _clean(line)
    assert ("Nothing was saved." in line) is adding
