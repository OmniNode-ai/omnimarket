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

Claude does not see a delegated exchange, so accepted exchanges are kept whole
in a per-session history, deduplicated by run id, and handed to Claude oldest
first on the prompts that reach it, in numbered parts when one is longer than
Claude Code accepts in one field (OMN-28671). An exchange leaves the history
only after its text was written out and flushed. A damaged history is never
written over, and the user is told which file holds delegation back. While a
delegation is running, or while more than one hand-over waits, a further prompt
goes to Claude undelegated, so what waits stays bounded.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import sys
import time
import unicodedata
import uuid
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
    ModelHistoryReceipt,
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

__all__ = [
    "SKIP_PREFIX",
    "HandlerPromptDelegate",
    "resolve_session_id",
    "route",
    "skip_reason",
]

_LOG = logging.getLogger(__name__)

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

#: The most one hook output may hand Claude. Claude Code's hooks page: each
#: output field holds 10,000 characters, a longer one is saved to a file and
#: replaced by its path and a preview. Claude Code 2.1.354 counts UTF-16 code
#: units (measured: 10,000 kept, 10,001 saved; a character outside the basic
#: plane counts as two).
OUTPUT_BORDER = 10_000
#: Between the prompt and the answer in the one text of an exchange.
_DIVIDER = "\nDELEGATED ANSWER:\n> "
#: Why a prompt was not delegated (each is its routing row's rule).
_IN_FLIGHT = "delegation_in_flight"
_HISTORY_FULL = "history_full"
_HISTORY_DAMAGED = "history_damaged"
_NO_SESSION = "no_session_id"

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
_MARK = re.compile(r"<(?=[\W_]{0,16}delegated[\W_]{0,16}answer)", re.IGNORECASE)

_HISTORY_INTRO = (
    "Earlier in this session these prompts were answered by ONEX delegation "
    'and you did not see them. A line that starts with ">" belongs to the prompt or the '
    "answer above it:\n\n"
)
_NOT_KEPT = "onex could not keep this exchange for Claude's later turns."


def resolve_session_id(fields: object, fallback: str) -> str:
    """The event's session id, else the one Claude Code put in the environment."""
    value = fields.get("session_id") if isinstance(fields, dict) else None
    return str(value or fallback)


def units(text: str) -> int:
    """The length of ``text`` as Claude Code counts it."""
    return len(text.encode("utf-16-le", "surrogatepass")) // 2


def split_end(text: str, start: int, room: int) -> int:
    """Where the part of ``text`` that begins at ``start`` ends: as much as
    ``room`` holds, not inside a combined character, and always at least one
    character."""
    end = start
    used = 0
    while end < len(text):
        cost = 2 if ord(text[end]) > 0xFFFF else 1
        if used + cost > room:
            break
        used += cost
        end += 1

    if end == start:
        return start + 1

    initial_end = end

    while end < len(text):
        bad = (
            unicodedata.combining(text[end]) != 0
            or text[end] == "\u200d"
            or text[end - 1] == "\u200d"
            or 0xFE00 <= ord(text[end]) <= 0xFE0F
            or 0x1F3FB <= ord(text[end]) <= 0x1F3FF
            or any(text.startswith("&lt;", end - back) for back in (1, 2, 3))
        )
        if not bad:
            break
        if end - 1 == start:
            return initial_end
        end -= 1

    return end


def which_copy(prompt_a: str, answer_a: str, prompt_b: str, answer_b: str) -> str:
    """Which of two copies of one exchange stays: "a", "b" or "conflict"."""
    if prompt_a.startswith(prompt_b) and answer_a.startswith(answer_b):
        return "a"
    if prompt_b.startswith(prompt_a) and answer_b.startswith(answer_a):
        return "b"
    return "conflict"


def _parts(text: str, start: int, room: int) -> list[int]:
    """The end of each part of ``text`` from ``start``."""
    ends: list[int] = []
    while start < len(text):
        start = split_end(text, start, room)
        ends.append(start)
    return ends


def _text_of(entry: dict[str, Any]) -> str:
    """The one text of an exchange as it is told: the prompt, then the answer, both
    whole, quoted and with their marks replaced. Parts and the ``told`` mark are
    counted on this text."""
    return f"{_quoted(entry.get('prompt', ''))}{_DIVIDER}{_quoted(entry.get('answer', ''))}"


def _is_entry(entry: object) -> bool:
    """The one check of a stored exchange, for the hook and the merge alike."""
    if not isinstance(entry, dict):
        return False
    if not all(isinstance(entry.get(key, ""), str) for key in ("prompt", "answer")):
        return False
    told = entry.get("told", 0)
    return type(told) is int and 0 <= told < len(_text_of(entry))


def _read_history(path: Path) -> list[dict[str, Any]] | None:
    """The exchanges kept in ``path``; [] when there is no file, None when it is
    unreadable or damaged, which is not the same as empty."""
    try:
        entries = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(entries, list) or not all(map(_is_entry, entries)):
        return None
    return entries


def _read_state(path: Path) -> tuple[int, str, float]:
    """How often exchanges were consumed, and the reservation's owner and end."""
    try:
        state = json.loads(path.with_suffix(".state").read_text())
        held = state.get("reservation") or {}
        return (
            int(state.get("consumed", 0)),
            str(held.get("owner", "")),
            float(held.get("until", 0.0)),
        )
    except (OSError, ValueError, TypeError, AttributeError):
        return 0, "", 0.0


def _write_json(path: Path, value: object) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value))
    temporary.replace(path)


def _write_state(path: Path, consumed: int, owner: str, until: float) -> None:
    held = {"owner": owner, "until": until} if owner else None
    _write_json(path.with_suffix(".state"), {"consumed": consumed, "reservation": held})


def _fingerprint(entry: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True).encode()).hexdigest()


def _block(
    entry: dict[str, Any], start: int, end: int, part: tuple[int, int] | None
) -> str:
    """One exchange, or one numbered part of it, between its two frame lines."""
    text = _text_of(entry)
    name = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:12]
    heading = (
        f"--- exchange {name} ({_quoted(entry.get('model', ''))}, "
        f"run {_quoted(entry.get('run_id', ''))})"
    )
    if part is not None:
        number, total = part
        more = (
            "more follows with a later hand-over"
            if number < total
            else "this is the last part"
        )
        heading += (
            f" part {number} of {total}: incomplete, do not treat it as the whole; "
            f"{more}"
        )
    return f"{heading} ---\n> {text[start:end]}\n--- end of exchange {name} ---"


def _compose(entries: list[dict[str, Any]]) -> tuple[str, int, int]:
    """One hand-over, oldest first: its context, how many exchanges it ends, and
    how far it tells the one after them (0 when it does not touch that one)."""
    blocks: list[str] = []
    used = units(_HISTORY_INTRO)
    ended = mark = 0
    for entry in entries:
        text, told = _text_of(entry), entry.get("told", 0)
        gap = 2 if blocks else 0
        # A part's frame at its widest, to leave room for any part number.
        frame = units(_block(entry, told, told, (999_998, 999_999)))
        room = OUTPUT_BORDER - units(_HISTORY_INTRO) - frame
        part = None
        if told:
            before = len(_parts(text[:told], 0, room))
            part = (before + 1, before + len(_parts(text, told, room)))
        rest = _block(entry, told, len(text), part)
        # The room of a part is less than the room of a field: a rest counted as
        # two parts can still fit one, and then goes out as the two its label says.
        one_left = part is None or part[0] == part[1]
        if one_left and used + gap + units(rest) <= OUTPUT_BORDER:
            blocks.append(rest)
            used += gap + units(rest)
            ended += 1
            continue
        if not blocks:
            before = len(_parts(text[:told], 0, room))
            ends = _parts(text, told, room)
            part = (before + 1, before + len(ends))
            blocks.append(_block(entry, told, ends[0], part))
            if ends[0] < len(text):
                mark = ends[0]
            else:
                ended += 1
        break
    context = _HISTORY_INTRO + "\n\n".join(blocks) if blocks else ""
    return context, ended, mark


def _quoted(text: object) -> str:
    """``text`` with a mark before each line but the first, so none reads as the start of
    a prompt or an answer (OMN-28191). The line ends stay as they are, so the text is
    told character for character (OMN-28671)."""
    return "> ".join(_MARK.sub("&lt;", str(text)).splitlines(keepends=True))


def answer_output(
    answer: str,
    model: str,
    run_id: str,
    correlation_id: str = "",
    where: str = "",
    note: str = "",
    kept: bool = True,
) -> str:
    """The delegated answer as non-blocking context that Claude replies with.

    decision "block" skips the model call (verified 2026-11-13: num_turns 0,
    total_cost_usd 0) but Claude Code draws every blocked prompt as a yellow
    "UserPromptSubmit operation blocked by hook" warning, so a working
    delegation read as an error (OMN-26776). The answer, with lines naming
    the model and run, goes out as additionalContext, the documented non-blocking
    output, with the order to reply with exactly that text. The first line says
    who answered, and the /workflow? fragment is left out because no page serves
    it (OMN-26688). The answer is the model's, character for character. One whose
    output would be longer than OUTPUT_BORDER is shown as its first part, said
    to be incomplete; ``kept`` says whether the rest follows later (OMN-28671).
    """
    # OMN-27629 C8: a cloud answer names its environment; C1/C3/C5: a prompt
    # that ran here because Cloud could not says why on its own line.
    who = f"in the cloud ({where}) with {model}" if where else f"with {model}"

    def context(shown: str, heading: str) -> str:
        text = (
            f"Answered by onex {who}.\n"
            "\n"
            + (f"{note}\n\n" if note else "")
            + (f"{heading}\n\n" if heading else "")
            + shown
            + "\n\n"
            + f"Details: run {run_id}"
            + (
                ", or open it with: onex dashboard open --correlation-id "
                f"{correlation_id}"
                if correlation_id
                else ""
            )
            + f"\nTo ask Claude instead, start your prompt with {SKIP_PREFIX}."
        )
        # A mark in the answer would end the block, and the rest would read as an order.
        text = _MARK.sub("&lt;", text)
        return (
            "ONEX delegation already answered the user's prompt. Reply with exactly "
            "the text between the markers, including its first line and its last two "
            "lines, and nothing else: no tool calls, no preface, no comment of your "
            "own.\n"
            f"<delegated-answer>\n{text}\n</delegated-answer>"
        )

    def first_part(total: int) -> str:
        if kept:
            return (
                f"Part 1 of {total}, incomplete, do not treat it as the whole answer. "
                "The rest follows with later hand-overs, which tell the prompt and "
                "the answer from the beginning, so this part will come again."
            )
        return (
            f"Only part 1 of {total} is here, incomplete: do not treat it as the "
            f"whole answer. {_NOT_KEPT} The rest could not be kept; ask again."
        )

    whole = context(answer, "" if kept else _NOT_KEPT)
    if units(whole) <= OUTPUT_BORDER:
        return context_output(whole)
    room = OUTPUT_BORDER - units(context("", first_part(999_999)))
    # Cut and counted as it goes out, with its marks already replaced.
    safe = _MARK.sub("&lt;", answer)
    ends = _parts(safe, 0, room)
    return context_output(context(safe[: ends[0]], first_part(len(ends))))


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


def _damaged_notice(path: Path) -> str:
    """What the user sees when a damaged history holds a prompt back (OMN-28671)."""
    return (
        f"onex left {path} unchanged because it cannot read it as a delegation "
        "history, so this session's prompts are not delegated until you move "
        "that file elsewhere."
    )


def context_output(context: str, notice: str = "") -> str:
    """Context for Claude and a line for the user, never the hook envelope;
    nothing when there is neither."""
    if not context and not notice:
        return ""
    output: dict[str, Any] = {}
    if notice:
        output["systemMessage"] = notice
    if context:
        output["hookSpecificOutput"] = {
            "hookEventName": "UserPromptSubmit",
            "additionalContext": context,
        }
    return json.dumps(output)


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
        #: ``sensitive`` is accepted from callers built before Amendment 18: it
        #: checked the recent conversation, and none is sent now. Such a caller
        #: prints ``hook_output`` itself and never acknowledges it, so what it
        #: is handed is consumed as it is prepared, or it would repeat for ever.
        self._consumes_on_prepare = sensitive is not None

    def handle(self, request: ModelPromptDelegateRequest) -> ModelPromptDelegateResult:
        result = self._decide(request)
        if self._consumes_on_prepare and result.receipt is not None:
            self.acknowledge(result.receipt)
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
        session_id, rule = request.session_id, decided.rule
        if not session_id:
            return self._pass(
                session_id, EnumPromptDelegateOutcome.HELD, rule=_NO_SESSION
            )
        lifetime = self._hook_request(request).timeout_seconds
        owner, held = self._reserve(session_id, lifetime)
        if held:
            return self._pass(session_id, EnumPromptDelegateOutcome.HELD, rule=held)
        try:
            return self._run(request, rule, owner)
        finally:
            self._release(session_id, owner)

    def _run(
        self, request: ModelPromptDelegateRequest, rule: str, owner: str
    ) -> ModelPromptDelegateResult:
        """Delegate one prompt this session holds the reservation for."""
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
                kept = self._record(
                    request.session_id,
                    request.prompt,
                    cloud.answer,
                    cloud.model,
                    cloud.run_id,
                    owner,
                )
                return ModelPromptDelegateResult(
                    outcome=EnumPromptDelegateOutcome.ANSWERED,
                    rule=rule,
                    model=cloud.model,
                    run_id=cloud.run_id,
                    hook_output=answer_output(
                        cloud.answer,
                        cloud.model,
                        cloud.run_id,
                        where=cloud.where,
                        kept=kept,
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
        kept = self._record(
            request.session_id,
            request.prompt,
            result.answer,
            result.model,
            result.run_id,
            owner,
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
                kept=kept,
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
    def drain_history(cls, session_id: str) -> tuple[str, ModelHistoryReceipt | None]:
        """Prepare a hand-over without classifying or delegating a prompt: the
        hook output, and what to acknowledge once it is written out."""
        context, receipt, _damaged = cls._prepare(session_id)
        return context_output(context), receipt

    @classmethod
    def deliver(
        cls, output: str, receipt: ModelHistoryReceipt | None
    ) -> tuple[str, ...]:
        """Write the hook output and flush it, and only then advance the history.
        Returns the hook log's lines; a failure keeps everything waiting."""
        try:
            if output:
                sys.stdout.write(output)
                sys.stdout.flush()
        except (OSError, ValueError) as error:
            return (f"pass output_failed:{type(error).__name__}",)
        if receipt is None or cls.acknowledge(receipt):
            return ()
        return ("pass history_not_advanced",)

    @classmethod
    def history_hook(cls, session_id_fallback: str = "") -> str:
        """The context-only installed adapter: no classifier or model call. It
        writes its own output, so it returns nothing for its caller to write."""
        from omnimarket.handlers.delegation_hook_switch import delegation_switch_enabled
        from omnimarket.nodes.node_hook_delegate_effect import container

        if delegation_switch_enabled():
            return ""
        session_id = resolve_session_id(json.load(sys.stdin), session_id_fallback)
        if not session_id:
            return ""
        container.build_handler().begin_turn(session_id)
        cls.deliver(*cls.drain_history(session_id))
        return ""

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
        context, receipt, damaged = self._prepare(session_id)
        return ModelPromptDelegateResult(
            outcome=outcome,
            rule=rule,
            detail=detail or (_HISTORY_DAMAGED if damaged else ""),
            model=model,
            run_id=run_id,
            hook_output=context_output(
                context,
                notice=_damaged_notice(self._history_file(session_id))
                if rule == _HISTORY_DAMAGED
                else "",
            ),
            receipt=receipt,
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
    def _locked(
        cls, session_id: str
    ) -> Iterator[tuple[Path, list[dict[str, Any]] | None]]:
        path = cls._history_file(session_id)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with open(path.with_suffix(".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield path, _read_history(path)

    @classmethod
    def _reserve(cls, session_id: str, lifetime: float) -> tuple[str, str]:
        """Take this session's one delegation, for at most the hook's own time
        limit: the owner's name, or the rule that holds the prompt back."""
        try:
            with cls._locked(session_id) as (path, entries):
                if entries is None:
                    return "", _HISTORY_DAMAGED
                consumed, owner, until = _read_state(path)
                if owner and until > time.time():
                    return "", _IN_FLIGHT
                if _compose(entries)[1] < len(entries):
                    return "", _HISTORY_FULL
                owner = uuid.uuid4().hex
                _write_state(path, consumed, owner, time.time() + lifetime)
                return owner, ""
        except OSError:
            # Nothing can be kept here either; the answer will say so.
            return "", ""

    @classmethod
    def _release(cls, session_id: str, owner: str) -> None:
        """Give the reservation back, unless a successor holds it by now."""
        if not owner:
            return
        with suppress(OSError), cls._locked(session_id) as (path, _entries):
            consumed, holder, _until = _read_state(path)
            if holder == owner:
                _write_state(path, consumed, "", 0.0)

    @classmethod
    def _record(
        cls,
        session_id: str,
        prompt: str,
        answer: str,
        model: str,
        run_id: str,
        owner: str = "",
    ) -> bool:
        """Keep an accepted exchange whole for Claude; a run id already kept is
        ignored. False when it could not be kept: no session, a damaged file, a
        failed write, or an owner whose reservation passed to a successor."""
        if not session_id:
            return False
        try:
            with cls._locked(session_id) as (path, entries):
                if entries is None or (owner and _read_state(path)[1] != owner):
                    return False
                if run_id and any(entry.get("run_id") == run_id for entry in entries):
                    return True
                entry = {
                    "run_id": run_id,
                    "model": model,
                    "prompt": prompt,
                    "answer": answer,
                }
                _write_json(path, [*entries, entry])
                return True
        except OSError:
            return False

    @classmethod
    def _prepare(cls, session_id: str) -> tuple[str, ModelHistoryReceipt | None, bool]:
        """The next hand-over, its receipt, and whether the history is damaged."""
        if not session_id:
            return "", None, False
        try:
            with cls._locked(session_id) as (path, entries):
                if entries is None:
                    return "", None, True
                if not entries:
                    return "", None, False
                context, ended, mark = _compose(entries)
                touched = entries[: ended + bool(mark)]
                receipt = ModelHistoryReceipt(
                    session_id=session_id,
                    consumed=_read_state(path)[0],
                    exchanges=tuple(map(_fingerprint, touched)),
                    told=mark,
                )
                return context, receipt, False
        except OSError:
            return "", None, True

    @classmethod
    def acknowledge(cls, receipt: ModelHistoryReceipt) -> bool:
        """Advance or remove the exchanges a written hand-over told, only if no
        hand-over was consumed since and they are still the ones prepared."""
        try:
            with cls._locked(receipt.session_id) as (path, entries):
                consumed, owner, until = _read_state(path)
                count = len(receipt.exchanges)
                if (
                    entries is None
                    or consumed != receipt.consumed
                    or tuple(map(_fingerprint, entries[:count])) != receipt.exchanges
                ):
                    return False
                rest = entries[count:]
                if receipt.told:
                    rest = [{**entries[count - 1], "told": receipt.told}, *rest]
                # Counted first: if the history is then not written, everything
                # still waits.
                _write_state(path, consumed + 1, owner, until)
                _write_json(path, rest)
                return True
        except OSError:
            return False

    # --- the old shell hook's file ----------------------------------------

    @staticmethod
    def move_history(source: Path, kept: Path) -> bool:
        """Join one old history file into the one in use, both locks held by the
        caller; False when there was nothing it could move. A damaged file or two
        copies that do not fit leave both files as they are, and the old file
        that sessions without an id once shared is never touched."""
        if source.name == HandlerPromptDelegate._history_file("").name:
            return False
        earlier, there = _read_history(source), _read_history(kept)
        if earlier is None or there is None:
            _LOG.warning("old delegation history damaged, left as it is")
            return False
        if not earlier:
            source.unlink(missing_ok=True)
            return False
        added: list[dict[str, Any]] = []
        for entry in earlier:
            run_id = entry.get("run_id")
            index = next(
                (
                    i
                    for i, other in enumerate(there)
                    if isinstance(run_id, str)
                    and run_id
                    and other.get("run_id") == run_id
                ),
                None,
            )
            if index is None:
                added.append(entry)
                continue
            other = there[index]
            stays = which_copy(
                other.get("prompt", ""),
                other.get("answer", ""),
                entry.get("prompt", ""),
                entry.get("answer", ""),
            )
            if stays == "conflict":
                _LOG.warning("old delegation history conflicting, left as it is")
                return False
            # The smaller mark, and never past the text the two copies share.
            told = min(
                other.get("told", 0),
                entry.get("told", 0),
                len(os.path.commonprefix([_text_of(other), _text_of(entry)])),
            )
            chosen = dict(other if stays == "a" else entry)
            chosen.pop("told", None)
            there[index] = {**chosen, "told": told} if told else chosen
        joined = added + there
        _write_json(kept, joined)
        if _read_history(kept) != joined:
            _LOG.warning("joined delegation history not read back, left as it is")
            return False
        source.unlink(missing_ok=True)
        return True
