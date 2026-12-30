# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""A tokenizer-free upper bound on the input tokens an endpoint will meter.

The router's own estimate is characters over four. A served model meters its
real tokenisation, which for identifier-dense text (digits, hashes, UUIDs,
base64, generated code with numbered names) is 1.0 to 2.0 characters per
token, so a prompt inside the estimated budget can still fill the window and,
with the backend's full ``max_tokens`` reserved, be refused by the endpoint.

``input_token_upper_bound`` never undercounts the readings taken on the lab
endpoint (``tests/nodes/node_delegation_routing_reducer/fixtures/
metered_token_readings.json``): digits, floats and punctuation count one token
each, a word that holds a digit (``a1b2c3d``, UUIDs, hashes, base64, numbered
identifiers) counts one token per byte, a non-ASCII byte counts one token,
whitespace counts one token per character, a run of ASCII letters that is not
a plain word counts one token per letter (a run of 13 or more letters, a run of
two or more upper-case letters, or a run that switches case twice or more,
overlapping switches counted, as random mixed-case text does), and only the
remaining lower-case or capitalised letter runs of up to 12 letters are
discounted, at two per token.

The size of prompt a local member may be offered comes from its server and from
the settings, never from a table of server names (OMN-23885). The server states
its window per place (``served_window_reader``). A prompt is offered when that window,
less a wrapper margin and the prompt, leaves the backend's whole ``max_tokens`` for the
answer, so an answer is not cut off where another server could give it whole. Only a
window that cannot hold ``max_tokens`` beside any prompt is not held to that: it would be
skipped for every prompt. It is offered every prompt that leaves a useful answer, the
settings store's shortest one (``smallest_answer``), and with no such setting any answer
at all. Whoever sends the prompt cuts the answer to the room (:func:`clamp_max_tokens`).
For a server that states no window the bound is the member's ``max_context_tokens``,
the settings store's declaration, less the margin. A prompt whose upper bound is above
that is still offered when the server's own token count is within it.
:func:`input_bound_members` applies this on every selection path: the reducer, the
same-tier sibling probe, ``first_eligible_tier``, ``next_eligible_tier`` and
``backend_id_for_tier``. A server that cannot be read is skipped, and the log names the
reason.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Protocol

from omnimarket.handlers.routing.served_window_reader import (
    ServedWindowReader,
    default_served_window_reader,
)
from omnimarket.handlers.routing.smallest_answer import smallest_answer_tokens
from omnimarket.models.delegation.model_answer_room import ModelAnswerRoom

__all__ = [
    "LOCAL_TIER_NAME",
    "SERVER_UNREADABLE",
    "WRAPPER_MARGIN_TOKENS",
    "NoOutputRoomError",
    "ProtocolServedBackend",
    "backend_answer_room",
    "clamp_max_tokens",
    "input_bound_members",
    "input_skip_reason",
    "input_token_upper_bound",
]

_log = logging.getLogger(__name__)

LOCAL_TIER_NAME = "local"
# The wrapper is 221 to 429 metered tokens over the 19 local classes
# (fixtures/metered_token_readings.json), inside this margin.
WRAPPER_MARGIN_TOKENS = 1024
#: The start of a skip reason for a member whose server did not answer.
SERVER_UNREADABLE = "server unreadable"

# A whitespace-delimited word that holds a digit is treated as an identifier,
# hash or encoded blob: one token per byte, whatever its length (``a1b2c3d ``
# meters 7.5 tokens per copy on the lab endpoint).
# A run of ASCII letters longer than a natural word is counted per letter.
_LETTER_RUN_MAX_NATURAL = 12
_LETTER_TOKENS = 0.5
_WORD = re.compile(r"\S+")
_LETTER_RUN = re.compile(r"[A-Za-z]+")
# Every position that starts a case switch, overlapping ones included (``aBc``
# holds two: ``aB`` and ``Bc``); a plain ``findall`` of the pair would count one.
_CASE_SWITCH = re.compile(r"(?=[a-z][A-Z]|[A-Z][a-z])")


def _letter_run_tokens(run: str) -> float:
    """Tokens an ASCII letter run can meter: per letter unless it is a plain word."""
    if len(run) > _LETTER_RUN_MAX_NATURAL:
        return float(len(run))
    # Upper-case runs (``ABCDEFGHIJKL``) meter above two letters per token.
    if len(run) >= 2 and run.isupper():
        return float(len(run))
    # ``Word`` has one upper-to-lower switch; ``aBc`` has two, ``aBcD`` has three.
    if len(_CASE_SWITCH.findall(run)) >= 2:
        return float(len(run))
    return len(run) * _LETTER_TOKENS


class NoOutputRoomError(ValueError):
    """The server's window does not hold the prompt and a useful answer."""


def input_token_upper_bound(text: str) -> int:
    """Return a count of tokens the endpoint will not exceed for ``text``."""
    total = 0.0
    last = 0
    for match in _WORD.finditer(text):
        total += match.start() - last
        last = match.end()
        word = match.group()
        if any(c.isdigit() for c in word):
            total += len(word.encode())
            continue
        position = 0
        for run in _LETTER_RUN.finditer(word):
            total += _other_tokens(word[position : run.start()])
            total += _letter_run_tokens(run.group())
            position = run.end()
        total += _other_tokens(word[position:])
    total += len(text) - last
    return math.ceil(total)


def _other_tokens(chars: str) -> int:
    """Tokens of characters that are not ASCII letters: one per byte or per char."""
    return sum(len(c.encode()) if ord(c) > 127 else 1 for c in chars)


class _TierMember(Protocol):
    @property
    def backend_ref(self) -> str: ...

    @property
    def max_context_tokens(self) -> int: ...


class ProtocolServedBackend(Protocol):
    @property
    def endpoint_url(self) -> str: ...

    @property
    def model_name(self) -> str: ...

    @property
    def max_tokens(self) -> int: ...


def _least_answer(window: int, max_tokens: int) -> int:
    """The fewest answer tokens worth sending a prompt for.

    The settings store's shortest answer, one token where it holds none. Never more than
    half of the window, so no setting shuts a small server out for every prompt.
    """
    half = max((window - WRAPPER_MARGIN_TOKENS) // 2, 1)
    return min(max_tokens, smallest_answer_tokens() or 1, half)


def _answer_room(
    prompt_tokens: int,
    window: int,
    needed: int,
    whole: int,
    count: Callable[[], int | None],
) -> ModelAnswerRoom:
    """What ``window`` leaves for the answer, counted by the server when ``whole`` does not fit."""
    if window - WRAPPER_MARGIN_TOKENS - prompt_tokens < whole:
        counted = count()
        if counted is not None:
            # Neither figure is under the text's own; the count may hold the template too.
            prompt_tokens = min(prompt_tokens, counted)
    return ModelAnswerRoom(
        window_tokens=window,
        prompt_tokens=prompt_tokens,
        wrapper_tokens=WRAPPER_MARGIN_TOKENS,
        needed_tokens=needed,
    )


def clamp_max_tokens(
    prompt: str,
    tier_name: str,
    backend_ref: str,
    max_tokens: int,
    *,
    endpoint_url: str,
    model_name: str,
    served: ServedWindowReader | None = None,
) -> int:
    """``max_tokens`` cut so the prompt plus it fits the server's stated window.

    Applied at dispatch to the resolved backend. The prompt is counted by the
    server when the upper bound does not already leave room for ``max_tokens``.
    A tier other than the local one, and a server that states no window, keep
    ``max_tokens``. A prompt that leaves no room for a useful answer is refused
    with :class:`NoOutputRoomError` rather than sent for an answer that is cut off.
    """
    if tier_name != LOCAL_TIER_NAME:
        return max_tokens
    reader = served or default_served_window_reader()
    window = reader.window(endpoint_url).window_per_place
    if window is None:
        return max_tokens
    prompt_tokens = input_token_upper_bound(prompt)
    if window - WRAPPER_MARGIN_TOKENS - prompt_tokens >= max_tokens:
        return max_tokens
    room = _answer_room(
        prompt_tokens,
        window,
        _least_answer(window, max_tokens),
        max_tokens,
        lambda: reader.count(endpoint_url, model_name, prompt),
    )
    if not room.enough:
        raise NoOutputRoomError(f"no output room on {backend_ref}: {room.refusal()}")
    return min(max_tokens, room.left)


def backend_answer_room(
    backend: ProtocolServedBackend,
    prompt: str,
    served: ServedWindowReader | None = None,
    *,
    upper_bound: int | None = None,
) -> ModelAnswerRoom | None:
    """What ``backend``'s server leaves for the answer, or ``None`` when it states no window."""
    reader = served or default_served_window_reader()
    window = reader.window(backend.endpoint_url).window_per_place
    if window is None:
        return None
    max_tokens = backend.max_tokens
    holds_whole = max_tokens < window - WRAPPER_MARGIN_TOKENS
    needed = max_tokens if holds_whole else _least_answer(window, max_tokens)
    return _answer_room(
        input_token_upper_bound(prompt) if upper_bound is None else upper_bound,
        window,
        needed,
        needed,
        lambda: reader.count(backend.endpoint_url, backend.model_name, prompt),
    )


def input_skip_reason(
    member: _TierMember,
    backend: ProtocolServedBackend | None,
    prompt: str,
    served: ServedWindowReader | None = None,
    *,
    upper_bound: int | None = None,
) -> str | None:
    """Why ``member``'s server is not offered ``prompt``, or ``None`` when it is.

    ``backend`` is the member's resolved endpoint; without one only the settings
    declaration bounds the member.
    """
    reader = served or default_served_window_reader()
    if backend is not None:
        unreadable = reader.window(backend.endpoint_url).unreadable_reason
        if unreadable is not None:
            return f"{SERVER_UNREADABLE}: {unreadable}"
        # The settings declaration is held against the characters-over-four
        # estimate by selection; it is not a count of server tokens.
        room = backend_answer_room(backend, prompt, reader, upper_bound=upper_bound)
        if room is not None:
            return None if room.enough else room.refusal()
    bound = member.max_context_tokens - WRAPPER_MARGIN_TOKENS
    tokens = input_token_upper_bound(prompt) if upper_bound is None else upper_bound
    if tokens <= bound:
        return None
    if backend is not None:
        counted = reader.count(backend.endpoint_url, backend.model_name, prompt)
        tokens = tokens if counted is None else counted
    if tokens <= bound:
        return None
    return f"prompt of {tokens} input tokens is over the bound of {bound}"


def input_bound_members[M: _TierMember](
    tier_name: str,
    models: Sequence[M],
    prompt: str,
    backends: Mapping[str, ProtocolServedBackend],
    *,
    served: ServedWindowReader | None = None,
) -> tuple[M, ...]:
    """The members of the tier whose server can take the prompt.

    ``models`` are tier models and ``backends`` the resolved endpoints by backend
    id. A caller with no prompt of its own (an availability diagnostic) passes
    ``""`` and keeps every member without asking any server.
    """
    if tier_name != LOCAL_TIER_NAME or not prompt:
        return tuple(models)
    kept: list[M] = []
    upper_bound = input_token_upper_bound(prompt)
    for model in models:
        reason = input_skip_reason(
            model,
            backends.get(model.backend_ref),
            prompt,
            served,
            upper_bound=upper_bound,
        )
        if reason is None:
            kept.append(model)
        else:
            _log.warning("local backend %s not offered: %s", model.backend_ref, reason)
    return tuple(kept)
