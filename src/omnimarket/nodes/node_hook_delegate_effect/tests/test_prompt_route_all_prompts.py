# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""With delegation on, every prompt goes to the person's model (OMN-26620).

Only three kinds of prompt stay with Claude by routing: one starting with
"@claude", a slash command and an empty prompt. This replaces the allow-list of
OMN-23413 AC52 and Amendment 22.
"""

from __future__ import annotations

import json
from contextlib import closing
from pathlib import Path

import pytest

from omnimarket.handlers.adapter_sqlite_existing_read import connect_existing_for_read
from omnimarket.nodes.node_hook_delegate_effect.adapters.adapter_delegate_cli import (
    HandlerDelegateCli,
)
from omnimarket.nodes.node_hook_delegate_effect.container import build_prompt_handler
from omnimarket.nodes.node_hook_delegate_effect.handlers.prompt_route import route
from omnimarket.nodes.node_hook_delegate_effect.models import (
    EnumDelegateCliState,
    EnumPromptDelegateOutcome,
    ModelDelegateCliRun,
    ModelPromptDelegateRequest,
)
from omnimarket.projection.sqlite_database import default_evidence_db_path

pytestmark = pytest.mark.unit

_PARAGRAPHS = (
    "I have been thinking about how our team plans work.\n\n"
    "Yesterday we talked about it again and nobody agreed.\n\n"
    "What would you suggest we try first, and why?"
)

DELEGATED = {
    "greeting": "hi",
    "general question": "what is machine learning?",
    "paragraphs": _PARAGRAPHS,
    "control word": "continue",
    "approval": "yes go ahead",
    "refers back": "do that again for the other one",
    "image": "[Image #1] what is wrong in this picture?",
    "too long": "Explain how a hash map works. " + "word " * 2_000,
    "format character": "what is the​ gateway?",
    "not typed by the user": "<task-notification>done</task-notification>",
}

#: Needs the machine (OMN-27560): kept with Claude, the rule names why.
MACHINE = {
    "names a path": ("Fix the bug in src/app.py", "names_path"),
    "command": ("run git status and tell me what changed", "names_command"),
    "ticket": ("what is left on OMN-26620?", "names_ticket"),
    "host": ("why is the server at 192.0.2.10 slow today?", "names_machine"),
}

STAYS = {
    "at claude": ("@claude hi", EnumPromptDelegateOutcome.SKIPPED),
    "slash command": ("/help", EnumPromptDelegateOutcome.SLASH_COMMAND),
    "empty": ("", EnumPromptDelegateOutcome.EMPTY),
    "blank": ("  \n ", EnumPromptDelegateOutcome.EMPTY),
}


class _Cli:
    def __init__(self) -> None:
        self.calls: list[list[str]] = []

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls.append(args)
        doc = {
            "run_id": "run-1",
            "result": {"response": "An answer.", "model_name": "Qwen3.8-27B"},
        }
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED, exit_code=0, stdout=json.dumps(doc)
        )


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _logged() -> list[tuple[str, str]]:
    with closing(connect_existing_for_read(default_evidence_db_path())) as conn:
        return [
            (str(row[0]), str(row[1]))
            for row in conn.execute("SELECT route, rule FROM hook_routing_decisions")
        ]


@pytest.mark.parametrize("prompt", DELEGATED.values(), ids=DELEGATED)
def test_every_prompt_is_delegated_and_logged(prompt: str) -> None:
    cli = _Cli()
    result = build_prompt_handler(cli).handle(
        ModelPromptDelegateRequest(prompt=prompt, session_id="all")
    )
    assert len(cli.calls) == 1, f"kept with Claude by {result.rule}"
    assert prompt in cli.calls[0][1]
    assert result.outcome is EnumPromptDelegateOutcome.ANSWERED
    assert result.rule == "delegation_on"
    assert _logged() == [("delegated", "delegation_on")]


@pytest.mark.parametrize(("prompt", "outcome"), STAYS.values(), ids=STAYS)
def test_the_three_exceptions_stay_with_claude(
    prompt: str, outcome: EnumPromptDelegateOutcome
) -> None:
    cli = _Cli()
    result = build_prompt_handler(cli).handle(
        ModelPromptDelegateRequest(prompt=prompt, session_id="all")
    )
    assert cli.calls == []
    assert result.outcome is outcome
    assert result.rule
    assert _logged() == [("claude", result.rule)]
    assert route(prompt).outcome is outcome


def test_a_prompt_no_process_can_take_is_not_started_not_raised(
    tmp_path: Path,
) -> None:
    """A NUL cannot be a process argument; the prompt still gets a routing row."""
    onex = tmp_path / "onex"
    onex.write_text("#!/bin/sh\n")
    onex.chmod(0o700)
    ran = HandlerDelegateCli(onex).run(["delegate", "a\x00b"], 5.0)
    assert ran.state is EnumDelegateCliState.NOT_STARTED


@pytest.mark.parametrize(("prompt", "rule"), MACHINE.values(), ids=MACHINE)
def test_a_prompt_that_needs_the_machine_stays_and_is_counted_kept(
    prompt: str, rule: str
) -> None:
    cli = _Cli()
    result = build_prompt_handler(cli).handle(
        ModelPromptDelegateRequest(prompt=prompt, session_id="all")
    )
    assert cli.calls == []
    assert result.outcome is EnumPromptDelegateOutcome.NOT_SELF_CONTAINED
    assert result.rule == rule
    assert _logged() == [("claude", rule)]
