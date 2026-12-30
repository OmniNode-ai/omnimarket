# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex models cloud``: which providers are here, in the cloud in use, or both (OMN-28737 AC1, AC9).

Failure modes, listed before the code:

L1  a provider that is only in the cloud is missing, or is drawn as set up on this computer
L2  the cloud's models lose their order, or a revoked key's models show
L3  the list of another environment shows after ``--staging`` or on prod
L4  the cloud could not be read, and a provider is called "only on this computer" all the same
L5  a refusal does not say why, or gives the command of another environment
L6  a request leaves although nobody is signed in, the cloud key is of another environment, or
    every task stays on own models
L7  the server of 8 December has no models in its list: the command fails, or says that there are none
L8  the command is written but not installed, so the person who types it hears "No such command"
L9  a script that asks for JSON gets sentences, or a key
L10 the page names the account that was typed at the cloud login, or hides the list because the
    cloud does not say whose cloud key it is
L11 times with and without a zone in one list end in a traceback
"""

from __future__ import annotations

import json
from collections.abc import Callable
from importlib.metadata import entry_points

import pytest

from omnimarket.handlers.model_scope_record import write_model_scope
from tests.nodes.node_cloud_provider_sync_effect.computer import (
    PLANTED,
    Computer,
    computer,
    onex,
)

pytestmark = pytest.mark.unit

__all__ = ["computer", "onex", "pytestmark"]


def _line(output: str, label: str) -> str:
    found = [line for line in output.splitlines() if line.startswith(label)]
    assert len(found) == 1, output
    return " ".join(found[0].removeprefix(label).split())


def test_each_provider_says_where_it_is_with_its_cloud_models_in_order(
    computer: Computer,
) -> None:
    """L1, L2."""
    computer.keep_key("openai", "here-model")
    computer.keep_key("gemini", "g")
    computer.dev.add("openai", ["old-choice"])
    computer.dev.add("openai", ["z-first", "a-second"])
    computer.dev.add("anthropic", ["claude-b", "claude-a"])
    computer.dev.add("openrouter", ["gone"], revoked=True)

    result = computer.models("cloud")

    assert result.exit_code == 0, result.output
    assert "Cloud dev, account team-a" in result.output
    assert _line(result.output, "Google Gemini") == "only on this computer"
    assert (
        _line(result.output, "OpenAI")
        == "on this computer and in cloud dev [cloud models: z-first, a-second]"
    )
    assert (
        _line(result.output, "Anthropic")
        == "only in cloud dev [cloud models: claude-b, claude-a]"
    )
    assert "OpenRouter" not in result.output
    assert "old-choice" not in result.output
    assert PLANTED not in result.output


@pytest.mark.parametrize(
    ("environment", "said"),
    [("dev", "cloud dev"), ("staging", "cloud staging"), ("prod", "OmniNode Cloud")],
)
def test_only_the_environment_in_use_is_read_and_named(
    computer: Computer, environment: str, said: str
) -> None:
    """L3."""
    for name, cloud in computer.clouds.items():
        cloud.add("openai", [f"model-of-{name}"])
    computer.use(environment)
    computer.onex.keep_cloud_key(environment)

    result = computer.models("cloud")

    assert _line(result.output, "OpenAI").startswith(f"only in {said} ")
    assert f"model-of-{environment}" in result.output
    others = {name for name in computer.clouds if name != environment}
    assert {n for n, count in computer.heard().items() if count == 0} == others


def _signed_out(computer: Computer) -> None:
    computer.sign_out()


def _key_of_staging(computer: Computer) -> None:
    computer.onex.keep_cloud_key("staging")


def _no_cloud_key(computer: Computer) -> None:
    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    StoreGatewayCredential(onex_home=computer.onex.home / ".onex").clear()


def _own_models(computer: Computer) -> None:
    write_model_scope("local")


@pytest.mark.parametrize(
    ("before", "said"),
    [
        (_signed_out, "Run: onex --dev login"),
        (_key_of_staging, "Run: onex --dev cloud login --api-key-stdin"),
        (_no_cloud_key, "Run: onex --dev cloud login --api-key-stdin"),
        (_own_models, "Run: onex models only --clear"),
    ],
)
def test_nothing_is_asked_when_cloud_work_cannot_start_and_the_fix_is_said(
    computer: Computer, before: Callable[[Computer], None], said: str
) -> None:
    """L4, L5, L6."""
    computer.keep_key("openai", "m")
    before(computer)

    result = computer.models("cloud")

    assert result.exit_code == 1
    assert said in result.output
    assert _line(result.output, "OpenAI") == "on this computer"
    assert set(computer.heard().values()) == {0}


@pytest.mark.parametrize(
    ("answer", "said"),
    [
        ((500, "{}"), "Cloud dev had a problem. Try again in a few minutes."),
        ((401, "{}"), "Cloud dev did not accept your cloud key."),
    ],
)
def test_a_list_that_was_not_read_calls_no_provider_only_here(
    computer: Computer, answer: tuple[int, str], said: str
) -> None:
    """L4, L5."""
    computer.keep_key("openai", "m")
    computer.dev.list_answer = answer

    result = computer.models("cloud")

    assert result.exit_code == 1
    assert said in result.output
    assert _line(result.output, "OpenAI") == "on this computer"


def test_the_server_of_december_shows_names_and_one_line_about_models(
    computer: Computer,
) -> None:
    """L7."""
    computer.dev.old = True
    computer.dev.add("openai", ["m"])
    computer.dev.add("gemini", ["n"])

    result = computer.models("cloud")

    assert result.exit_code == 0, result.output
    assert _line(result.output, "OpenAI") == "only in cloud dev"
    assert _line(result.output, "Google Gemini") == "only in cloud dev"
    assert result.output.count("does not show models and their order yet") == 1


def test_nothing_anywhere_is_said(computer: Computer) -> None:
    """L1: an empty page would look like a failure."""
    result = computer.models("cloud")

    assert result.exit_code == 0
    assert "No provider is set up here or in cloud dev." in result.output


def test_json_is_one_document_without_a_key(computer: Computer) -> None:
    """L9."""
    computer.keep_key("openai", "m")
    computer.dev.add("anthropic", ["claude"])

    result = computer.models("cloud", "--json")

    rows = json.loads(result.output)["providers"]
    assert [(r["provider"], r["here"], r["in_cloud"]) for r in rows] == [
        ("openai", True, False),
        ("anthropic", False, True),
    ]
    assert PLANTED not in result.output


def test_the_command_is_installed_and_on_the_help_page(computer: Computer) -> None:
    """L8."""
    assert "cloud" in {found.name for found in entry_points(group="onex.models")}
    page = computer.models("--help", "--all").output
    assert "Which providers are on this computer, in your cloud, or both." in " ".join(
        page.split()
    )


@pytest.mark.parametrize("missing", [False, True])
def test_the_account_is_the_one_the_cloud_names(
    computer: Computer, missing: bool
) -> None:
    """L10: the list itself does not depend on the name."""
    computer.onex.keep_cloud_key("dev", team="a-name-someone-typed")
    computer.dev.add("openai", ["m"])
    if missing:
        computer.dev.whoami_answer = (404, '{"detail": "Not Found"}')

    result = computer.models("cloud")

    assert result.exit_code == 0, result.output
    said = "account not known" if missing else "account team-a"
    assert f"Cloud dev, {said}" in result.output
    assert "a-name-someone-typed" not in result.output
    assert _line(result.output, "OpenAI") == "only in cloud dev [cloud models: m]"


def test_times_with_and_without_a_zone_are_compared_as_utc(computer: Computer) -> None:
    """L11: 20:30 in India is 15:00 UTC, so the key of 16:00 is the newer one."""
    rows = [
        {
            "api_key_ref": model,
            "provider": "openai",
            "created_at": when,
            "models": [model],
        }
        for model, when in (
            ("older", "2026-12-01T20:30:00+05:30"),
            ("newer", "2026-12-01T16:00:00"),
        )
    ]
    computer.dev.list_answer = (200, json.dumps(rows))

    result = computer.models("cloud")

    assert result.exit_code == 0, result.output
    assert _line(result.output, "OpenAI") == "only in cloud dev [cloud models: newer]"
