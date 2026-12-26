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
its window per place (``served_window_reader``). The bound is that window less
the backend's own output reserve, less a wrapper margin; for a server that
states none it is the member's ``max_context_tokens``, the settings store's
declaration, less the margin. A prompt whose upper bound is above that is still offered
when the server's own token count is within it. :func:`input_bound_members` applies
this on every selection path: the reducer, the same-tier sibling probe,
``first_eligible_tier``, ``next_eligible_tier`` and ``backend_id_for_tier``. A
server that cannot be read is skipped, and the log names the reason.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping, Sequence
from typing import Protocol

from omnimarket.handlers.routing.served_window_reader import (
    ServedWindowReader,
    default_served_window_reader,
)

__all__ = [
    "LOCAL_TIER_NAME",
    "SERVER_UNREADABLE",
    "WRAPPER_MARGIN_TOKENS",
    "NoOutputRoomError",
    "ProtocolServedBackend",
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
    """The server's window holds the prompt and not one token of an answer."""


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
    ``max_tokens``. A prompt that leaves no room for one output token is refused
    with :class:`NoOutputRoomError` rather than sent with ``max_tokens`` 1.
    """
    if tier_name != LOCAL_TIER_NAME:
        return max_tokens
    reader = served or default_served_window_reader()
    window = reader.window(endpoint_url).window_per_place
    if window is None:
        return max_tokens
    room = window - WRAPPER_MARGIN_TOKENS - input_token_upper_bound(prompt)
    if room < max_tokens:
        counted = reader.count(endpoint_url, model_name, prompt)
        if counted is not None:
            room = window - WRAPPER_MARGIN_TOKENS - counted
    if room < 1:
        raise NoOutputRoomError(
            f"prompt leaves no output room on {backend_ref}: "
            f"window {window}, margin {WRAPPER_MARGIN_TOKENS}, room {room}"
        )
    return min(max_tokens, room)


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
    bound = member.max_context_tokens
    if backend is not None:
        stated = reader.window(backend.endpoint_url)
        if stated.unreadable_reason is not None:
            return f"{SERVER_UNREADABLE}: {stated.unreadable_reason}"
        if stated.window_per_place is not None:
            # The settings declaration is held against the characters-over-four
            # estimate by selection; it is not a count of server tokens.
            bound = stated.window_per_place - backend.max_tokens
    bound -= WRAPPER_MARGIN_TOKENS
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
