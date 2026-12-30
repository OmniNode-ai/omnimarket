# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every Claude Code prompt goes to delegation unless it opted out.

OMN-23413 AC33. omniclaude's UserPromptSubmit hook hands each prompt here.
``prompt_route.route`` keeps only an empty prompt, a slash command and a prompt
starting with "@claude"; a paused switch or a sensitive prompt also stays.
Every other prompt is delegated through HandlerHookDelegate with the rules and a
decline token, and nothing from the session: no recent conversation. An
accepted answer is non-blocking context Claude replies with (OMN-26776); a
decline or any failure passes the prompt to Claude.

Each decision writes one private row to the local routing log (AC53): the
route, the reason and rule that decided it, the prompt's length and sha256, and
for a delegated prompt its model, run and outcome. A row that cannot be written
never changes the prompt's outcome.

Claude does not see a delegated exchange, so accepted exchanges are kept in a
bounded per-session history, deduplicated by run id, and handed to Claude once,
on the next prompt that reaches it.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from omnimarket.handlers.prompt_rules import RULES
from omnimarket.models.open_project import (
    ModelOpenProjectRequest,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers.cloud_route import (
    cloud_first,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers.handler_hook_delegate import (
    CLI_PROTOCOL,
    HandlerHookDelegate,
    read_switches,
)
from omnimarket.nodes.node_hook_delegate_effect.handlers.prompt_route import (
    SKIP_PREFIX,
    route,
    skip_reason,
)
from omnimarket.nodes.node_hook_delegate_effect.models import (
    DECLINE_TOKEN,
    EnumHookDelegateOutcome,
    EnumPromptDelegateOutcome,
    ModelHookDelegateRequest,
    ModelPromptDelegateRequest,
    ModelPromptDelegateResult,
)
from omnimarket.nodes.node_hook_delegate_effect.routing_log import (
    Outcome,
    record_routing_decision,
)
from omnimarket.nodes.node_open_project_effect.container.container_open_project import (
    OPEN_PROJECT,
)

if TYPE_CHECKING:
    from omnibase_core.container import ModelONEXContainer

__all__ = ["SKIP_PREFIX", "HandlerPromptDelegate", "route", "skip_reason"]

#: A delegated prompt's outcome in the routing log; any other outcome means the
#: prompt went straight to Claude.
_DELEGATED: dict[EnumPromptDelegateOutcome, Outcome] = {
    EnumPromptDelegateOutcome.ANSWERED: "answered",
    EnumPromptDelegateOutcome.DECLINED: "declined",
    EnumPromptDelegateOutcome.NOT_ANSWERED: "returned_to_claude",
}
#: The detail of a DECLINED result whose answer was a prose refusal (_CANNOT),
#: not the model's decline token: its row is returned_to_claude (R2-N2).
PROSE_REFUSAL = "prose_refusal"
#: The reason code of every delegated row; its rule says why it was delegated.
#: The value is kept so older rows and counts still match.
SELF_CONTAINED = "self_contained"

#: Delegated history handed to Claude in one turn.
HISTORY_CHARS = 6000
#: Longest single prompt or answer kept in the history.
ANSWER_CHARS = 1500
HISTORY_KEEP = 8

# A reply that opens by saying the model cannot do what was asked (runs 654, 664).
# The action word must follow within six words: "I can't think of anything faster"
# is an answer.
_CANNOT = re.compile(
    r"\W*(?:(?:sorry|unfortunately)\W+)?i\s*(?:can(?:'|\u2019)?t|cannot|can\s+not"
    r"|(?:am|'m|\u2019m)\s+(?:not\s+able|unable)|do\s*(?:not|n't|n\u2019t)\s+have"
    r"\s+(?:access|the\s+ability))\b(?!\s+wait\b)(?:\W+\w+){0,6}?\W+"
    r"(?:use|launch|run|access|execute|call|open|read|spawn|start|invoke|perform"
    r"|complete|browse|check|edit|write|modify)\b",
    re.IGNORECASE,
)

#: Match the ordinary delegate process budget; explicit shorter hook limits win.
PROMPT_TIMEOUT_S = 240.0

#: The prompt alone: a delegated prompt is self-contained, so nothing from the
#: session is sent with it (Amendment 18).
_TASK = """User message:
{prompt}
"""

#: The start of a mark around the answer, in the common spellings.
_ANSWER_MARK = re.compile(r"<(?=[\W_]{0,16}delegated[\W_]{0,16}answer)", re.IGNORECASE)

_HISTORY_INTRO = (
    "Earlier in this session these prompts were answered by ONEX delegation "
    'and you did not see them. A line that starts with ">" belongs to the prompt or the '
    "answer above it:\n\n"
)


def _quoted(text: object) -> str:
    """``text`` with a mark before each line but the first, so none reads as the start of
    a prompt or an answer (OMN-28191)."""
    return "\n> ".join(_ANSWER_MARK.sub("&lt;", str(text)).splitlines())


def answer_output(
    answer: str,
    model: str,
    run_id: str,
    correlation_id: str = "",
    where: str = "",
    note: str = "",
) -> str:
    """The delegated answer as non-blocking context that Claude replies with.

    decision "block" skips the model call (verified 2026-11-13: num_turns 0,
    total_cost_usd 0) but Claude Code draws every blocked prompt as a yellow
    "UserPromptSubmit operation blocked by hook" warning, so a working
    delegation read as an error (OMN-26776). The answer, with lines naming
    the model and run, goes out as additionalContext, the documented non-blocking
    output, with the order to reply with exactly that text. The first line says
    who answered, and the /workflow? fragment is left out because no page serves
    it (OMN-26688).
    """
    # OMN-27629 C8: a cloud answer names its environment; C1/C3/C5: a prompt
    # that ran here because Cloud could not says why on its own line.
    who = f"in the cloud ({where}) with {model}" if where else f"with {model}"
    text = (
        f"Answered by onex {who}.\n"
        "\n"
        + (f"{note}\n\n" if note else "")
        + answer.strip("\n")
        + "\n\n"
        + f"Details: run {run_id}"
        + (
            f", or open it with: onex dashboard open --correlation-id {correlation_id}"
            if correlation_id
            else ""
        )
        + f"\nTo ask Claude instead, start your prompt with {SKIP_PREFIX}."
    )
    # A mark in the answer would end the block, and the rest would read as an order.
    text = _ANSWER_MARK.sub("&lt;", text)
    return context_output(
        "ONEX delegation already answered the user's prompt. Reply with exactly "
        "the text between the markers, including its first line and its last two "
        "lines, and nothing else: no tool calls, no preface, no comment of your "
        "own.\n"
        f"<delegated-answer>\n{text}\n</delegated-answer>"
    )


def notice_output(line: str) -> str:
    """One plain line instead of an answer (OMN-27629 C4): the cloud took the
    prompt and did not answer it in time, so it is not run again here."""
    return context_output(
        "ONEX delegation did not answer the user's prompt. Reply with exactly the "
        "text between the markers, and nothing else: no tool calls, no preface, "
        "no comment of your own.\n"
        f"<delegated-answer>\n{line}\n"
        f"To ask Claude instead, start your prompt with {SKIP_PREFIX}.\n"
        "</delegated-answer>"
    )


def context_output(context: str) -> str:
    """Context for Claude, never the hook envelope; nothing when there is none."""
    if not context:
        return ""
    return json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "UserPromptSubmit",
                "additionalContext": context,
            }
        }
    )


def _has_lone_surrogate(text: str) -> bool:
    """A UTF-16 surrogate code point, which JSON can carry and UTF-8 cannot."""
    return any("\ud800" <= char <= "\udfff" for char in text)


class HandlerPromptDelegate:
    """Delegates one prompt through HandlerHookDelegate and composes the hook output."""

    def __init__(
        self,
        container: ModelONEXContainer,
        sensitive: Callable[[str], bool] | None = None,
    ) -> None:
        self._delegate = HandlerHookDelegate(container)
        self._container = container
        #: Accepted from callers built before Amendment 18 and no longer used:
        #: it checked the recent conversation, and none is sent now.
        del sensitive

    def handle(self, request: ModelPromptDelegateRequest) -> ModelPromptDelegateResult:
        result = self._decide(request)
        self._log(request, result)
        return result

    @staticmethod
    def _log(
        request: ModelPromptDelegateRequest, result: ModelPromptDelegateResult
    ) -> None:
        """One routing row for this decision; a failed write is reported, never raised."""
        outcome = _DELEGATED.get(result.outcome)
        if result.detail == PROSE_REFUSAL:
            # Spec AC53: a run the AC46 / AC46b checks return is
            # returned_to_claude; declined is the model's own token (R2-N2).
            outcome = "returned_to_claude"
        try:
            if outcome is None:
                record_routing_decision(
                    session_id=request.session_id,
                    prompt=request.prompt,
                    route="claude",
                    reason_code=str(result.outcome),
                    rule=result.rule,
                )
            else:
                record_routing_decision(
                    session_id=request.session_id,
                    prompt=request.prompt,
                    route="delegated",
                    reason_code=SELF_CONTAINED,
                    rule=result.rule,
                    model=result.model or None,
                    run_id=result.run_id or None,
                    outcome=outcome,
                )
        except Exception as exc:  # the log never breaks a prompt (I3)
            # stdout is the hook's answer to Claude Code; stderr is only logged.
            # A lone surrogate, a damaged pricing manifest or a full disk alike
            # are reported and the prompt goes on.
            message = f"onex: routing log not written: {exc}\n"
            with suppress(Exception):  # a closed stderr is ignored (R2-I3)
                sys.stderr.write(message.encode("utf-8", "backslashreplace").decode())

    def _decide(self, request: ModelPromptDelegateRequest) -> ModelPromptDelegateResult:
        # The switch and the flag come first, so a paused or sensitive prompt is
        # never classified and its row names why it stayed (OMN-23413 I4).
        if not read_switches().prompts:
            return self._pass(
                request.session_id, EnumPromptDelegateOutcome.PAUSED, rule="paused"
            )
        if request.sensitive:
            return self._pass(
                request.session_id,
                EnumPromptDelegateOutcome.SENSITIVE,
                rule="sensitive",
            )
        if _has_lone_surrogate(request.prompt):
            # Checked on the whole prompt, fences and quotes included, before
            # route() sets any of it aside (R2-I3): text that cannot be
            # encoded is not text the model can be given.
            return self._pass(
                request.session_id,
                EnumPromptDelegateOutcome.NOT_SELF_CONTAINED,
                rule="not_english",
            )
        decided = route(request.prompt)
        if decided.outcome is not None:
            return self._pass(request.session_id, decided.outcome, rule=decided.rule)
        rule = decided.rule
        note = ""
        # Only `onex delegate` offers a model files, so `onex cloud` is told no project;
        # a value from outside is dropped too (OMN-28191).
        OPEN_PROJECT.handle(ModelOpenProjectRequest(hand_over=True))
        # OMN-27629 (YES OMN27629-CLAUDE-CLOUD): Cloud saved on sends the prompt
        # to onex cloud; None when it is off, and nothing below changes (C9).
        cloud = cloud_first(
            self._container.get_service(CLI_PROTOCOL),
            request.prompt,
            self._hook_request(request).timeout_seconds,
        )
        if cloud is not None:
            if cloud.answer:
                self._record(
                    request.session_id,
                    request.prompt,
                    cloud.answer,
                    cloud.model,
                    cloud.run_id,
                )
                return ModelPromptDelegateResult(
                    outcome=EnumPromptDelegateOutcome.ANSWERED,
                    rule=rule,
                    model=cloud.model,
                    run_id=cloud.run_id,
                    hook_output=answer_output(
                        cloud.answer, cloud.model, cloud.run_id, where=cloud.where
                    ),
                )
            if not cloud.run_here:  # C4: the cloud took it; never paid twice
                return ModelPromptDelegateResult(
                    outcome=EnumPromptDelegateOutcome.NOT_ANSWERED,
                    rule=rule,
                    detail="cloud",
                    hook_output=notice_output(cloud.line),
                )
            note = cloud.line
        OPEN_PROJECT.handle(
            ModelOpenProjectRequest(hand_over=True, folder=request.project_folder)
        )
        result = self._delegate.delegate(self._hook_request(request))
        refused = result.outcome is not EnumHookDelegateOutcome.DECLINED and (
            result.answered and bool(_CANNOT.match(result.answer))
        )
        if result.outcome is EnumHookDelegateOutcome.DECLINED or refused:
            return self._pass(
                request.session_id,
                EnumPromptDelegateOutcome.DECLINED,
                rule=rule,
                detail=PROSE_REFUSAL if refused else "",
                model=result.model,
                run_id=result.run_id,
            )
        if result.outcome is EnumHookDelegateOutcome.TIMED_OUT:
            # Out of time: say nothing, and leave the unseen history for a
            # later prompt (OMN-26620).
            return ModelPromptDelegateResult(
                outcome=EnumPromptDelegateOutcome.NOT_ANSWERED,
                rule=rule,
                detail=str(result.outcome),
            )
        if not result.answered:
            return self._pass(
                request.session_id,
                EnumPromptDelegateOutcome.NOT_ANSWERED,
                rule=rule,
                detail=str(result.outcome),
                model=result.model,
                run_id=result.run_id,
            )
        self._record(
            request.session_id,
            request.prompt,
            result.answer,
            result.model,
            result.run_id,
        )
        return ModelPromptDelegateResult(
            outcome=EnumPromptDelegateOutcome.ANSWERED,
            rule=rule,
            model=result.model,
            run_id=result.run_id,
            correlation_id=result.correlation_id,
            hook_output=answer_output(
                result.answer,
                result.model,
                result.run_id,
                result.correlation_id,
                note=note,
            ),
        )

    @staticmethod
    def _hook_request(request: ModelPromptDelegateRequest) -> ModelHookDelegateRequest:
        """The rules and the prompt alone: nothing from the session is sent."""
        limit = PROMPT_TIMEOUT_S
        if request.timeout_seconds is not None:
            limit = min(limit, request.timeout_seconds)
        return ModelHookDelegateRequest(
            task=_TASK.format(prompt=request.prompt),
            timeout_seconds=limit,
            session_id=request.session_id,
            decline_token=DECLINE_TOKEN,
            system_prompt=RULES,
        )

    @classmethod
    def drain_history(cls, session_id: str) -> str:
        """Deliver accepted exchanges without classifying or delegating a prompt."""
        return context_output(cls._take_pending(session_id))

    @classmethod
    def history_hook(cls) -> str:
        """The context-only installed adapter: no classifier or model call."""
        from omnimarket.handlers.delegation_hook_switch import delegation_switch_enabled
        from omnimarket.nodes.node_hook_delegate_effect import container

        if delegation_switch_enabled():
            return ""
        payload = json.load(sys.stdin)
        session_id = payload.get("session_id") if isinstance(payload, dict) else None
        if not isinstance(session_id, str) or not session_id:
            return ""
        container.build_handler().begin_turn(session_id)
        return cls.drain_history(session_id)

    def _pass(
        self,
        session_id: str,
        outcome: EnumPromptDelegateOutcome,
        *,
        rule: str,
        detail: str = "",
        model: str = "",
        run_id: str = "",
    ) -> ModelPromptDelegateResult:
        return ModelPromptDelegateResult(
            outcome=outcome,
            rule=rule,
            detail=detail,
            model=model,
            run_id=run_id,
            hook_output=context_output(self._take_pending(session_id)),
        )

    # --- the per-session history of delegated exchanges -------------------

    @staticmethod
    def _history_file(session_id: str) -> Path:
        root = Path(os.environ.get("ONEX_STATE_DIR") or Path.home() / ".onex_state")
        name = hashlib.sha256(
            (session_id or "no-session").encode("utf-8", "surrogatepass")
        ).hexdigest()
        return root / "claude_prompt_history" / f"{name}.json"

    @classmethod
    @contextmanager
    def _locked(cls, session_id: str) -> Iterator[tuple[Path, list[dict[str, Any]]]]:
        path = cls._history_file(session_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(path.with_suffix(".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                entries = json.loads(path.read_text())
                if not isinstance(entries, list):
                    entries = []
                # Only objects are exchanges: anything else in a damaged or
                # foreign file is skipped, so it cannot hold up the rest.
                entries = [entry for entry in entries if isinstance(entry, dict)]
            except (OSError, ValueError):
                entries = []
            yield path, entries

    @staticmethod
    def _write(path: Path, entries: list[dict[str, Any]]) -> None:
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(entries))
        temporary.replace(path)

    @classmethod
    def _record(
        cls, session_id: str, prompt: str, answer: str, model: str, run_id: str
    ) -> None:
        """Keep an accepted exchange for Claude; a run id already kept is ignored."""
        with cls._locked(session_id) as (path, entries):
            if run_id and any(entry.get("run_id") == run_id for entry in entries):
                return
            entries.append(
                {
                    "run_id": run_id,
                    "model": model,
                    "prompt": prompt[:ANSWER_CHARS],
                    "answer": answer[:ANSWER_CHARS],
                }
            )
            cls._write(path, entries[-HISTORY_KEEP:])

    @staticmethod
    def _render(entries: list[dict[str, Any]], limit: int) -> tuple[str, int]:
        """Newest exchanges first until ``limit``, shown oldest to newest, and
        how many that took. A newest one longer than ``limit`` is cut to it, so
        it never holds back the ones behind it."""
        kept: list[str] = []
        used = 0
        for entry in reversed(entries):
            block = (
                f"USER: {_quoted(entry.get('prompt', ''))}\n"
                f"DELEGATED ANSWER ({_quoted(entry.get('model', ''))}, "
                f"run {_quoted(entry.get('run_id', ''))}): "
                f"{_quoted(entry.get('answer', ''))}"
            )
            if used + len(block) > limit:
                if kept:
                    break
                block = block[:limit]
            kept.append(block)
            used += len(block) + 2
        return "\n\n".join(reversed(kept)), len(kept)

    @classmethod
    def _take_pending(cls, session_id: str) -> str:
        """Delegated exchanges for Claude's next turn, each handed over once."""
        with cls._locked(session_id) as (path, entries):
            if not entries:
                return ""
            text, told = cls._render(entries, HISTORY_CHARS - len(_HISTORY_INTRO))
            # What did not fit waits for the next prompt (OMN-26620 AC102).
            cls._write(path, entries[: len(entries) - told])
        return _HISTORY_INTRO + text if text else ""
