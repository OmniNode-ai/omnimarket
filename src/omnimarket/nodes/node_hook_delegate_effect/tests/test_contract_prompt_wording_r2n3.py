# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_hook_delegate_effect: the contract says what the prompt hook sends (OMN-23413 R2-N3).

Spec AC50: a delegated prompt runs with onex delegate's own criteria, token
limit and 240 s limit; the hook passes no criteria and no token cap. The
contract description named "criteria, token cap, 90 s limit" after the code
stopped sending them. The test reads both the request the handler builds and
the description, so neither can drift from the other.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_hook_delegate_effect.container import build_prompt_handler
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_prompt_delegate import (
    PROMPT_TIMEOUT_S,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    ModelDelegateCliRun,
    ModelPromptDelegateRequest,
)

pytestmark = pytest.mark.unit

_CONTRACT = Path(__file__).resolve().parents[1] / "contract.yaml"


def _prompt_delegate_text() -> str:
    description = yaml.safe_load(_CONTRACT.read_text())["description"]
    start = description.index("The prompt_delegate operation")
    return " ".join(description[start:].split())


class _Capture:
    """Records the onex delegate argv and time limit the hook would run."""

    def __init__(self) -> None:
        self.args: list[str] = []
        self.timeout = 0.0

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.args, self.timeout = list(args), timeout_seconds
        return ModelDelegateCliRun(state=EnumDelegateCliState.TIMED_OUT)


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def test_the_hook_sends_no_criteria_and_no_token_cap() -> None:
    """The run the contract describes: AC50's limit, no criteria, no cap."""
    cli = _Capture()
    build_prompt_handler(cli).handle(
        ModelPromptDelegateRequest(
            prompt="Explain this code:\n```python\ndef fact(n):\n    return 1 if n < 2 else n * fact(n - 1)\n```",
            session_id="s",
        )
    )
    assert cli.args[:1] == ["delegate"]
    assert cli.timeout == PROMPT_TIMEOUT_S == 240.0
    for flag in ("--criteria", "--criteria-mode", "--max-tokens", "--task-type"):
        assert flag not in cli.args


def test_the_contract_states_the_limit_the_hook_uses() -> None:
    text = _prompt_delegate_text()
    limits = re.findall(r"(\d+)\s*s\b(?: time)? limit", text)
    assert limits == [str(int(PROMPT_TIMEOUT_S))], text


@pytest.mark.parametrize("stale", ["criteria", "token cap", "90 s"])
def test_the_contract_names_nothing_the_hook_no_longer_sends(stale: str) -> None:
    text = _prompt_delegate_text()
    delegated = text[text.index("is delegated") : text.index("Each decision writes")]
    assert stale not in delegated, delegated
