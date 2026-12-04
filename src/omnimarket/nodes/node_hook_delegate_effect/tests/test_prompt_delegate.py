# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_hook_delegate_effect prompt_delegate: every prompt goes to delegation first (OMN-23413 AC33).

Spec: OMN-23413 Amendment 9. Failure modes, each caught below:

  P1  a prompt the classifier would reject is not delegated (AC33 says every prompt).
  P2  a model that cannot answer still replaces Claude (a decline must pass through).
  P3  the model gets the bare prompt, without the rules or the recent conversation,
      so follow-ups lose their meaning.
  P4  "@claude" at the start of a prompt still delegates it.
  P5  a slash command or a sensitive prompt is sent to a model.
  P6  Claude never learns what delegation answered while it was blocked.
  P7  that history repeats or grows without bound.
  S1  an accepted answer only adds context, so Claude still runs (and is billed)
      for the same prompt. decision "block" makes Claude Code skip the model call
      (verified 2026-11-13: num_turns 0, total_cost_usd 0), but it also draws a
      yellow "operation blocked by hook" warning, so OMN-26776 delivers the answer
      as additionalContext and Claude replies with it.
  S2  a prompt that passes through prints anything but context for Claude.
  L1  the prompt is graded by the task class's rubric: a short decline was
      vetoed and retried down the ladder (run a165bc2e: 4 attempts, 48 s) and a
      one-sentence answer took 63 s and about 6000 tokens (run 18cdbca6).
  L2  a prompt waits as long as a subagent task (240 s).

OMN-23413 AC46, recorded 2026-11-27 (runs 9687abf1-9465-4f37-a2ae-f033a6227010
and ae9da52b-6996-4347-921c-8a49aff0ff7e): the hook answered two messages that
belong to the working session. Failure modes, each caught below:

  W1  a work request that opens with a filler verb ("do check deeply ... also")
      does not match the work-request rule, so a model answers it.
  W2  a follow-up that only makes sense against the session ("What about
      delegation claude code hook") is delegated and answered from nothing.
  W3  the fix over-reaches and a general question or an instruction to write
      prose stops being delegated (positive controls).

OMN-23413 Amendment 18 (AC52) narrows P1 and P3: only a self-contained prompt is
delegated (test_prompt_route_ac52), and it is sent with the rules alone, never
the recent conversation. Prompts that stay with Claude by an allow-list rule now
report NOT_SELF_CONTAINED; CONTROL is kept for approvals, control words, short
prompts and permission requests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.nodes.node_hook_delegate_effect.container import build_prompt_handler
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_prompt_delegate import (
    HISTORY_CHARS,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    DECLINE_TOKEN,
    EnumDelegateCliState,
    EnumPromptDelegateOutcome,
    ModelDelegateCliRun,
    ModelPromptDelegateRequest,
    ModelPromptDelegateResult,
)

pytestmark = pytest.mark.unit

_ANSWER = "TCP is connection-oriented and reliable; UDP is connectionless and faster."


def _doc(answer: str, run: str, model: str = "Qwen3.8-27B") -> dict[str, object]:
    return {"run_id": run, "result": {"response": answer, "model_name": model}}


def _vetoed(raw: str, run: str) -> dict[str, object]:
    """A decline onex delegate's gates vetoed: the reply lives only in raw_response."""
    evidence = {"raw_response": {"text": raw}}
    return {
        "run_id": run,
        "status": "failed",
        "receipt": {
            "status": "failed",
            "result": {
                "handler_result": {
                    "response": "",
                    "response_contract_evidence": evidence,
                }
            },
        },
    }


class _Cli:
    """Answers from ``docs`` in turn and records every call."""

    def __init__(self, *docs: dict[str, object]) -> None:
        self.docs = list(docs)
        self.calls: list[tuple[list[str], float]] = []

    def run(self, args: list[str], timeout_seconds: float) -> ModelDelegateCliRun:
        self.calls.append((args, timeout_seconds))
        if not self.docs:
            return ModelDelegateCliRun(state=EnumDelegateCliState.TIMED_OUT)
        doc = self.docs[min(len(self.calls), len(self.docs)) - 1]
        return ModelDelegateCliRun(
            state=EnumDelegateCliState.EXITED,
            exit_code=1 if doc.get("status") == "failed" else 0,
            stdout=json.dumps(doc),
        )


@pytest.fixture(autouse=True)
def _state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ONEX_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))


def _ask(cli: _Cli, prompt: str, **fields: Any) -> ModelPromptDelegateResult:
    request = ModelPromptDelegateRequest(
        prompt=prompt, session_id=str(fields.pop("session_id", "ac33")), **fields
    )
    return build_prompt_handler(cli).handle(request)


def _arg(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def _task(argv: list[str]) -> str:
    return _arg(argv, "delegate")


# --- delegating ---------------------------------------------------------------


@pytest.mark.parametrize("wrapped", [False, True])
def test_receipt_and_correlation_identity_are_not_interchanged(wrapped: bool) -> None:
    correlation = "c079f9fe-51a2-425c-b39d-5f55ba29469b"
    doc = _doc(_ANSWER, "receipt-run")
    receipt_result = doc["result"]
    assert isinstance(receipt_result, dict)
    receipt_result["correlation_id"] = correlation
    if wrapped:
        doc = {"receipt": doc}
    result = _ask(
        _Cli(doc),
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert result.run_id == "receipt-run"
    assert result.correlation_id == correlation
    reason = _shown(result.hook_output)
    assert "run receipt-run" in reason
    assert f"onex dashboard open --correlation-id {correlation}" in reason


@pytest.mark.parametrize(
    "correlation", [None, "", "not-an-id", "../workflow?tenant=foreign"]
)
def test_absent_or_invalid_correlation_is_not_invented(correlation: object) -> None:
    doc = _doc(_ANSWER, "receipt-only")
    receipt_result = doc["result"]
    assert isinstance(receipt_result, dict)
    receipt_result["correlation_id"] = correlation
    result = _ask(
        _Cli(doc),
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert result.outcome is EnumPromptDelegateOutcome.ANSWERED
    assert result.correlation_id == ""
    assert "correlation_id=" not in result.hook_output


@pytest.mark.parametrize(
    ("prompt", "outcome"),
    [
        ("you can fix it", EnumPromptDelegateOutcome.NOT_SELF_CONTAINED),
        ("can we fix end to end all issues", EnumPromptDelegateOutcome.CONTROL),
        (
            "coordinate with codex and both together fix the issues",
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        ("why is my answer text yellow", EnumPromptDelegateOutcome.NOT_SELF_CONTAINED),
        ("why yellow answer text", EnumPromptDelegateOutcome.NOT_SELF_CONTAINED),
        (
            "one command for all permission and do it in the best way",
            EnumPromptDelegateOutcome.CONTROL,
        ),
        (
            "can you approve the pending deployment",
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        ("give me permission to push this branch", EnumPromptDelegateOutcome.CONTROL),
        (
            "generate a YES approval id for the pending change",
            EnumPromptDelegateOutcome.CONTROL,
        ),
    ],
)
def test_action_requests_and_local_installation_questions_are_not_intercepted(
    prompt: str, outcome: EnumPromptDelegateOutcome
) -> None:
    cli = _Cli(_doc("This must never replace the working assistant", "r-action"))
    result = _ask(cli, prompt)
    assert result.outcome is outcome
    assert result.hook_output == ""
    assert cli.calls == []


@pytest.mark.parametrize(
    ("prompt", "outcome"),
    [
        # Recorded 2026-11-26 23:42Z, run 9687abf1: answered "I cannot verify the URLs".
        (
            "do check deeply regaridng the urls also",
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        # Recorded 2026-11-27 11:34Z, run ae9da52b: answered with an unrelated
        # statement about grants and approvals.
        (
            "What about delegation claude code hook",
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        ("do check the links as well", EnumPromptDelegateOutcome.NOT_SELF_CONTAINED),
        ("also check the urls", EnumPromptDelegateOutcome.NOT_SELF_CONTAINED),
        ("go ahead and verify the redirects", EnumPromptDelegateOutcome.CONTROL),
        ("how about the hook", EnumPromptDelegateOutcome.NOT_SELF_CONTAINED),
        ("and what about the dashboard", EnumPromptDelegateOutcome.NOT_SELF_CONTAINED),
    ],
)
def test_work_requests_and_follow_ups_in_a_session_stay_with_claude(
    prompt: str, outcome: EnumPromptDelegateOutcome
) -> None:
    """W1, W2."""
    cli = _Cli(_doc("This must never replace the working assistant", "r-follow"))
    result = _ask(cli, prompt)
    assert result.outcome is outcome
    assert result.hook_output == ""
    assert cli.calls == []


# Accepted costs: general prompts these tests once required to be delegated.
# Under the allow-list only carries_material delegates (Amendment 22; before it
# Amendments 20 and 21), so each stays with Claude. Listed in the work report,
# not tuned for. The tests named here were removed; their prompts live on here.
_ACCEPTED_COSTS = [
    # test_general_questions_still_delegate_after_the_follow_up_rules
    "Write one short sentence explaining what a hash map is.",
    "Explain how a mutex differs from a semaphore",
    "Do mutexes need to be reentrant?",
    "What happens when a hash map resizes?",
    # test_conceptual_permission_questions_still_delegate
    "Explain how permission inheritance works in Unix",
    "What is an approval workflow?",
    "Describe Unix file permissions in plain language",
    # test_informational_questions_still_show_the_delegated_answer
    "Explain what a binary search is",
    "Explain why renaming a variable can break code",
    "Why is a beta-critical label useful?",
    "What happens when a Git label is removed?",
    "How can you update a Python dictionary?",
    # test_prompt_delegate_claude_tools.py::
    # test_questions_about_agents_and_ordinary_answers_still_come_from_onex
    "How do agents use tools?",
    "What is a subagent in Claude Code?",
    "What is the fastest way to look up a key?",
]


@pytest.mark.parametrize("prompt", _ACCEPTED_COSTS)
def test_general_prompts_outside_the_safe_shapes_stay_with_claude(prompt: str) -> None:
    cli = _Cli(_doc(_ANSWER, "r-accepted-cost"))
    result = _ask(cli, prompt)
    assert result.outcome is EnumPromptDelegateOutcome.NOT_SELF_CONTAINED
    assert result.rule == "unrecognised"
    assert result.hook_output == ""
    assert cli.calls == []


def test_sensitive_conversation_is_never_sent_with_the_prompt(tmp_path: Path) -> None:
    """P7 (OMN-23413): a secret said earlier in the session never reaches the
    delegated model; the prompt is still delegated, without that conversation."""
    transcript = tmp_path / "transcript.jsonl"
    rows = [
        {"type": "user", "message": {"content": "my db login is SECRET-VALUE"}},
        {"type": "user", "message": {"content": "now about TCP"}},
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    cli = _Cli(_doc(_ANSWER, "r-sens"))
    request = ModelPromptDelegateRequest(
        prompt="Explain this text: TCP keeps a connection and resends lost packets, while UDP just sends them.",
        session_id="ac33",
        transcript_path=str(transcript),
    )
    handler = build_prompt_handler(cli, sensitive=lambda text: "SECRET" in text)
    assert handler.handle(request).outcome is EnumPromptDelegateOutcome.ANSWERED
    ((argv, _),) = cli.calls
    assert "SECRET-VALUE" not in _task(argv)
    assert "now about TCP" not in _task(argv)  # the whole excerpt is withheld
    assert (
        "Explain this text: TCP keeps a connection and resends lost packets, while UDP just sends them."
        in _task(argv)
    )


def _shown(hook_output: str) -> str:
    """What the answered prompt hands Claude: context, never a block (OMN-26776)."""
    out = json.loads(hook_output)
    assert "decision" not in out
    assert "reason" not in out
    assert set(out) == {"hookSpecificOutput"}
    assert out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    shown = out["hookSpecificOutput"]["additionalContext"]
    assert isinstance(shown, str)
    return shown


def test_a_self_contained_prompt_is_delegated_and_its_answer_reaches_the_user() -> None:
    """P1 as narrowed by AC52, S1, OMN-26776 AC1 and AC2. Claude Code draws every
    "block" as a yellow "operation blocked by hook" warning, so the answer is
    non-blocking context that orders Claude to reply with exactly the answer,
    which names the model and run id."""
    cli = _Cli(_doc("Hello! How can I help?", "r-hi"))
    result = _ask(
        cli,
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert result.outcome is EnumPromptDelegateOutcome.ANSWERED
    shown = _shown(result.hook_output)
    assert "Hello! How can I help?" in shown
    assert "Qwen3.8-27B" in shown
    assert "run r-hi" in shown
    assert "@claude" in shown
    ((argv, _),) = cli.calls
    assert "--task-type" not in argv


@pytest.mark.parametrize(
    "reply",
    [
        DECLINE_TOKEN,
        f"{DECLINE_TOKEN}: needs the user's files",
        # Qwen3.8-27B reasoned aloud and put it inline at the end (run 33bab27a).
        f"This needs local files. Therefore the response is `{DECLINE_TOKEN}: needs files`.",
    ],
)
def test_a_declined_prompt_passes_to_claude(reply: str) -> None:
    """P2: a bare token, the token with a reason, or the token inline at the end.
    The decline names its model and run: a decline the gates accepted comes back
    as {"result": {"model_name": ...}} with no receipt wrapper (run 843f23f7
    logged model=- on 2026-11-14)."""
    # AC54: the model's decline stays as a backstop for a self-contained prompt.
    result = _ask(
        _Cli(_doc(reply, "r-no")),
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert result.outcome is EnumPromptDelegateOutcome.DECLINED
    assert result.hook_output == ""
    assert result.model == "Qwen3.8-27B"
    assert result.run_id == "r-no"


def test_a_decline_the_quality_gate_vetoed_passes_to_claude() -> None:
    """P2: onex delegate's gates veto short declines (runs 05a7be20, 0e876819), so
    the run fails with the reply only in raw_response."""
    cli = _Cli(_vetoed(f"### ANSWER\n{DECLINE_TOKEN}: needs files", "r-vetoed"))
    result = _ask(
        cli,
        "Explain this text: a mutex has a single owner, while a semaphore only counts available permits.",
    )
    assert result.outcome is EnumPromptDelegateOutcome.DECLINED
    assert result.run_id == "r-vetoed"


def test_prose_that_merely_mentions_the_token_is_an_answer() -> None:
    """P2 control: a decline is declared, never inferred from prose."""
    prose = f"The string {DECLINE_TOKEN} is a sentinel some tools use."
    result = _ask(
        _Cli(_doc(prose, "r-prose")),
        "Explain this text: a sentinel value marks the end of the data, like a zero byte after a string.",
    )
    assert result.outcome is EnumPromptDelegateOutcome.ANSWERED


def test_a_failed_or_timed_out_delegation_passes_to_claude() -> None:
    result = _ask(
        _Cli(),
        "Explain this text: TCP keeps a connection and resends lost packets, while UDP just sends them.",
    )
    assert result.outcome is EnumPromptDelegateOutcome.NOT_ANSWERED
    assert result.detail == "timed_out"
    assert result.hook_output == ""


def test_the_model_gets_the_rules_and_the_prompt_never_the_conversation(
    tmp_path: Path,
) -> None:
    """P3 under Amendment 18: a delegated prompt is self-contained, so the recent
    conversation is never sent, even when the caller's check passes it."""
    transcript = tmp_path / "transcript.jsonl"
    rows = [
        {"type": "user", "message": {"content": "Tell me about TCP."}},
        {
            "type": "assistant",
            "message": {
                "content": [{"type": "text", "text": "TCP is a transport protocol."}]
            },
        },
        {"type": "user", "isMeta": True, "message": {"content": "meta row"}},
    ]
    transcript.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot json\n")
    cli = _Cli(_doc(_ANSWER, "r-ctx"))
    request = ModelPromptDelegateRequest(
        prompt="Explain this text: UDP sends datagrams without a connection, and TCP delivers an ordered byte stream.",
        session_id="ac33",
        transcript_path=str(transcript),
    )
    build_prompt_handler(cli, sensitive=lambda _: False).handle(request)
    ((argv, _),) = cli.calls
    assert (
        _task(argv)
        == "User message:\nExplain this text: UDP sends datagrams without a connection, and TCP delivers an ordered byte stream.\n"
    )
    for said in ("Tell me about TCP.", "TCP is a transport protocol.", "meta row"):
        assert said not in " ".join(argv)
    assert f"{DECLINE_TOKEN}: " in _arg(argv, "--system-prompt")
    assert DECLINE_TOKEN not in _task(argv)


@pytest.mark.parametrize("intent", ["", "implement", "research", "unknown"])
def test_prompt_uses_plain_delegate_defaults(intent: str) -> None:
    """AC50: hook-only flags previously changed routing, gates and output budget."""
    cli = _Cli(_doc(_ANSWER, "r-bar"))
    _ask(
        cli,
        "Explain this text: TCP keeps a connection and resends lost packets, while UDP just sends them.",
        intent=intent,
    )
    ((argv, limit),) = cli.calls
    for flag in ("--criteria", "--criteria-mode", "--max-tokens", "--task-type"):
        assert flag not in argv
    assert (
        "User message:\nExplain this text: TCP keeps a connection and resends lost packets, while UDP just sends them.\n"
        in _task(argv)
    )
    assert DECLINE_TOKEN in _arg(argv, "--system-prompt")
    assert limit == 240


def test_a_shorter_hook_limit_wins() -> None:
    cli = _Cli(_doc(_ANSWER, "r-limit"))
    _ask(
        cli,
        "Explain this text: TCP keeps a connection and resends lost packets, while UDP just sends them.",
        timeout_seconds=5,
    )
    assert cli.calls[0][1] == 5


@pytest.mark.parametrize(
    ("prompt", "fields", "outcome"),
    [
        ("@claude explain TCP", {}, EnumPromptDelegateOutcome.SKIPPED),
        ("  @Claude explain TCP", {}, EnumPromptDelegateOutcome.SKIPPED),
        ("/model", {}, EnumPromptDelegateOutcome.SLASH_COMMAND),
        ("   ", {}, EnumPromptDelegateOutcome.EMPTY),
        (
            "Explain how API keys are rotated",
            {"sensitive": True},
            EnumPromptDelegateOutcome.SENSITIVE,
        ),
        # A greeting asks for nothing the allow-list delegates (AC52).
        (
            "hello there, how are you today?",
            {},
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        # Claude Code puts only "[Image #N]" in the prompt text; the image itself
        # never reaches a delegated model (read in this Mac's transcripts).
        ("[Image #1] why is this red?", {}, EnumPromptDelegateOutcome.HAS_IMAGE),
        ("what is in [Image #12]", {}, EnumPromptDelegateOutcome.HAS_IMAGE),
        # Claude Code delivers these as prompts, but the user did not type them;
        # they need the session's own tools (seen 2026-11-15: a peer session's
        # message was answered by a delegated model and Claude never saw it).
        (
            '<cross-session-message from="uds:/tmp/x.sock">status is on</cross-session-message>',
            {},
            EnumPromptDelegateOutcome.NOT_FROM_USER,
        ),
        (
            '<agent-message from="a1">report</agent-message>',
            {},
            EnumPromptDelegateOutcome.NOT_FROM_USER,
        ),
        (
            "<task-notification>\n<task-id>x</task-id>",
            {},
            EnumPromptDelegateOutcome.NOT_FROM_USER,
        ),
        (
            "[SYSTEM NOTIFICATION - NOT USER INPUT]\nA background task finished.",
            {},
            EnumPromptDelegateOutcome.NOT_FROM_USER,
        ),
        (
            "<local-command-caveat>Caveat</local-command-caveat>",
            {},
            EnumPromptDelegateOutcome.NOT_FROM_USER,
        ),
        # Approvals and control words steer the session and short prompts lean on
        # it (seen 2026-11-15: "continue" and "YES C1 C2 C3 C4 C5" answered by a
        # delegated model, so the session never saw the approval).
        ("YES C1 C2 C3 C4 C5", {}, EnumPromptDelegateOutcome.CONTROL),
        (
            "yes, go ahead with the plan you described",
            {},
            EnumPromptDelegateOutcome.CONTROL,
        ),
        ("continue", {}, EnumPromptDelegateOutcome.CONTROL),
        ("Do it now please and report back", {}, EnumPromptDelegateOutcome.CONTROL),
        ("stop", {}, EnumPromptDelegateOutcome.CONTROL),
        ("fix all", {}, EnumPromptDelegateOutcome.CONTROL),
        ("check and do", {}, EnumPromptDelegateOutcome.CONTROL),
        (
            "i mean onex cli/tui we can enable disable hooks - one or two or both in all possible ways",
            {},
            EnumPromptDelegateOutcome.CONTROL,
        ),
        # A longer correction was answered with advice to close a PR instead of
        # reaching the working session (operator report, 2026-11-16).
        (
            "beta crital i removed it's not needed",
            {},
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        (
            "I already removed the beta-critical label",
            {},
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        (
            "We have changed the plan; use the new one",
            {},
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        (
            "Fix the prompt interception and report back",
            {},
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        (
            "Please check the PR and its comments",
            {},
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        ("now edit my file", {}, EnumPromptDelegateOutcome.NOT_SELF_CONTAINED),
        ("and run the tests", {}, EnumPromptDelegateOutcome.NOT_SELF_CONTAINED),
        (
            "Help me fix the workspace hooks",
            {},
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        (
            "I want you to close PR6134",
            {},
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        (
            "Can you update the hook configuration for me?",
            {},
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
        (
            "Close example-repo#2048 because it is obsolete",
            {},
            EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
        ),
    ],
)
def test_some_prompts_go_to_claude_without_delegating(
    prompt: str, fields: dict[str, object], outcome: EnumPromptDelegateOutcome
) -> None:
    """P4, P5, P13 (not typed by the user)."""
    cli = _Cli(_doc(_ANSWER, "r-skip"))
    result = _ask(cli, prompt, **fields)
    assert result.outcome is outcome
    assert result.hook_output == ""
    assert cli.calls == []


def test_a_correction_receives_delegated_history_once_without_another_model_call() -> (
    None
):
    cli = _Cli(_doc(_ANSWER, "r-before-correction"))
    _ask(
        cli,
        "Explain this text: TCP keeps a connection and resends lost packets, while UDP just sends them.",
    )
    correction = "beta crital i removed it's not needed"
    first = _ask(cli, correction)
    assert first.outcome is EnumPromptDelegateOutcome.NOT_SELF_CONTAINED
    output = json.loads(first.hook_output)
    assert "decision" not in output
    assert _ANSWER in output["hookSpecificOutput"]["additionalContext"]
    assert _ask(cli, correction).hook_output == ""
    assert len(cli.calls) == 1


# --- what Claude learns ------------------------------------------------------------


def test_claude_is_told_once_what_delegation_answered_while_blocked() -> None:
    """P6, P7: the next prompt that reaches Claude carries the delegated
    exchange as context, once."""
    cli = _Cli(
        _doc(_ANSWER, "r-1"), _doc(DECLINE_TOKEN, "r-2"), _doc(DECLINE_TOKEN, "r-3")
    )
    _ask(
        cli,
        "Explain this text: TCP keeps a connection and resends lost packets, while UDP just sends them.",
    )
    first = _ask(cli, "now edit my file")
    assert first.outcome is EnumPromptDelegateOutcome.NOT_SELF_CONTAINED
    out = json.loads(first.hook_output)
    assert out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    context = out["hookSpecificOutput"]["additionalContext"]
    assert (
        "Explain this text: TCP keeps a connection and resends lost packets, while UDP just sends them."
        in context
    )
    assert _ANSWER in context
    assert "r-1" in context
    assert "decision" not in out
    assert len(cli.calls) == 1  # Work requests reach Claude without another run.
    again = _ask(cli, "and run the tests")
    assert again.hook_output == ""


def test_the_same_run_is_kept_once_and_sessions_do_not_mix() -> None:
    cli = _Cli(_doc(_ANSWER, "r-same"), _doc(_ANSWER, "r-same"))
    _ask(
        cli,
        "Explain this text: TCP keeps a connection and resends lost packets, while UDP just sends them.",
    )
    _ask(
        cli,
        "Explain this text: TCP delivers an ordered byte stream, and UDP sends datagrams without a connection.",
    )
    # A different session must neither receive nor consume pending history.
    assert _ask(_Cli(), "edit my file", session_id="other").hook_output == ""
    context = _ask(_Cli(), "edit my file").hook_output
    assert (
        json.loads(context)["hookSpecificOutput"]["additionalContext"].count("r-same")
        == 1
    )
    assert _ask(_Cli(), "edit my file", session_id="other").hook_output == ""


def test_the_history_given_to_claude_is_bounded() -> None:
    """P7: many long delegated answers never produce unbounded context."""
    cli = _Cli(*[_doc("x" * 5000, f"r-{i}") for i in range(10)])
    for i in range(10):
        _ask(cli, f'Translate "this is question number {i}" into French')
    out = json.loads(_ask(_Cli(), "now edit my file").hook_output)
    context = out["hookSpecificOutput"]["additionalContext"]
    assert 0 < len(context) <= HISTORY_CHARS
    assert "question number 9" in context  # the newest exchange is kept
    assert "question number 0" not in context
