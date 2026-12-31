# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex models list`` says for each provider whether it is here, in the cloud, or both
(OMN-28737 AC1, AC9).

Failure modes, listed before the code:

P1  a provider that is in the cloud is not marked, or one that is only there is not shown
P2  someone who is signed out, or keeps to own models, gets another list than before, or a request
    leaves
P3  the cloud does not answer: the list fails, hangs, or calls a provider "only on this computer"
P4  ``--json`` changes its shape, or waits for the cloud
P5  the server of 8 December makes the list fail
"""

from __future__ import annotations

import json

import pytest

from omnimarket.handlers.model_scope_record import write_model_scope
from omnimarket.models.cloud_provider_sync.model_cloud_provider_sync import (
    ModelCloudProviderSyncSettings,
)
from tests.nodes.node_cloud_provider_sync_effect.computer import (
    Computer,
    computer,
    onex,
)

pytestmark = pytest.mark.unit

__all__ = ["computer", "onex", "pytestmark"]


@pytest.fixture(autouse=True)
def providers(computer: Computer) -> None:
    computer.keep_key("openai", "m")
    computer.keep_key("gemini", "g")
    computer.dev.add("openai", ["z-first", "a-second"])
    computer.dev.add("anthropic", ["claude-b"])
    computer.dev.add("deepseek", ["chat"])


def _below(output: str, label: str) -> str:
    """The row of a provider with the line under it."""
    lines = output.splitlines()
    at = next(i for i, line in enumerate(lines) if line.startswith(label))
    return " ".join(" ".join(lines[at : at + 2]).split())


def test_each_provider_has_its_place_under_its_row(computer: Computer) -> None:
    """P1."""
    result = computer.models("list")

    assert result.exit_code == 0, result.output
    assert _below(result.output, "OpenAI ").endswith(
        "On this computer and in cloud dev [cloud models: z-first, a-second]"
    )
    assert _below(result.output, "Google Gemini").endswith("Only on this computer")
    assert _below(result.output, "Anthropic").endswith(
        "not set up Only in cloud dev [cloud models: claude-b]"
    )
    assert "only in cloud dev [cloud models: chat]" in result.output
    assert "Reflection AI" in result.output


@pytest.mark.parametrize("why", ["signed_out", "own_models"])
def test_without_a_cloud_the_list_is_the_one_from_before(
    computer: Computer, why: str
) -> None:
    """P2."""
    if why == "signed_out":
        computer.sign_out()
    else:
        write_model_scope("local")

    result = computer.models("list")

    assert result.exit_code == 0, result.output
    assert "OpenAI" in result.output
    for words in ("cloud", "on this computer"):
        assert words not in result.output.lower()
    assert set(computer.heard().values()) == {0}


def test_a_cloud_with_a_problem_is_said_once_and_the_list_shows(
    computer: Computer,
) -> None:
    """P3."""
    computer.dev.list_answer = (500, "{}")

    result = computer.models("list")

    assert result.exit_code == 0, result.output
    assert "OpenAI" in result.output
    assert result.output.count("Cloud dev had a problem.") == 1
    assert "on this computer" not in result.output.lower()


def test_the_list_waits_a_few_seconds_at_most() -> None:
    """P3: a save may take a minute, a list may not."""
    settings = ModelCloudProviderSyncSettings.model_validate({})

    assert settings.show_timeout_seconds <= 5 < settings.timeout_seconds


def test_json_keeps_its_shape_and_asks_no_cloud(computer: Computer) -> None:
    """P4."""
    result = computer.models("list", "--json")

    rows = [json.loads(line) for line in result.output.splitlines()]
    assert {"openai", "gemini"} <= {row["provider"] for row in rows}
    assert not any("cloud" in key for row in rows for key in row)
    assert set(computer.heard().values()) == {0}


def test_the_server_of_december(computer: Computer) -> None:
    """P5."""
    computer.dev.old = True

    result = computer.models("list")

    assert result.exit_code == 0, result.output
    assert _below(result.output, "OpenAI ").endswith(
        "On this computer and in cloud dev"
    )
    assert result.output.count("does not show models and their order yet") == 1
