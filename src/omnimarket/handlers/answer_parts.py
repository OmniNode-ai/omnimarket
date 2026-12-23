# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Reads a model's answer while the model writes it (OMN-26620 AC196).

A chat request that asks for its answer in parts gets one small JSON object for every few
letters. They are put together here into the reply the server would have sent in one piece,
so the words, the tokens and the model of a result do not depend on how it was sent. Whoever
listens hears how far the answer is, at most ten times a second, and a long one less often:
all of it is drawn again each time.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Final

import httpx

__all__ = [
    "AnswerSoFar",
    "Listen",
    "PartsRefusedError",
    "listener",
    "read_in_parts",
]

#: The shortest time between two reports, in seconds.
_EVERY_SECONDS: Final = 0.1
#: How many letters may be told in a second, all reports together.
_LETTERS_A_SECOND: Final = 20_000
#: The names servers give to what a model thinks before it answers.
_THOUGHTS: Final = ("reasoning_content", "reasoning", "thinking")
#: Letters to a token, for a server that sends more than one token in a part.
_LETTERS_A_TOKEN: Final = 4
#: The statuses a server answers a request it cannot take with. 500 is llama.cpp's for
#: parts together with tools. Not every server says what it is that it cannot take.
_CANNOT_TAKE: Final = (400, 404, 405, 415, 422, 500, 501)
#: How the lines of a stream begin that are no part: a comment, and what nobody needs.
_NO_PART: Final = (":", "event:", "id:", "retry:")


@dataclass(frozen=True)
class AnswerSoFar:
    """What a model has written, and its tokens: ``about`` that many until it has ended."""

    text: str
    tokens: int
    about: bool


Listen = Callable[[AnswerSoFar], None]

#: Who hears the answer of this call as it grows. None: it is asked for in one piece.
listener: ContextVar[Listen | None] = ContextVar("answer_listener", default=None)


class PartsRefusedError(Exception):
    """The server refused to send its answer in parts; it can be asked for in one piece."""


class _Reply:
    """The parts of one reply, put together."""

    def __init__(self) -> None:
        self._body: dict[str, Any] = {}
        self._choice: dict[str, Any] | None = None
        self._texts: dict[str, list[str]] = {}
        self._calls: list[tuple[Any, dict[str, Any]]] = []
        self._parts = 0
        self.begun = False
        self.ended = False

    def add(self, part: dict[str, Any]) -> None:
        self.begun = True
        # The id and the model are in every part, the usage or an error in the last one.
        self._body.update(
            {name: value for name, value in part.items() if value is not None}
        )
        for choice in part.get("choices") or ():
            if choice.get("index"):  # one answer was asked for
                continue
            mine = self._choice = self._choice or {"index": 0, "finish_reason": None}
            delta = choice.get("delta") or {}
            mine.update(
                {k: v for k, v in choice.items() if k != "delta" and v is not None}
            )
            self.ended = self.ended or bool(choice.get("finish_reason"))
            for name, text in delta.items():
                if isinstance(text, str) and name != "role":
                    self._texts.setdefault(name, []).append(text)
                    self._parts += bool(text)
            for piece in delta.get("tool_calls") or ():
                self._add_call(piece)
                self._parts += 1

    def _add_call(self, piece: dict[str, Any]) -> None:
        """One piece of a wish for a tool: its name comes first, its arguments in parts.

        Servers number the wishes. Some give all of them the same number and some give
        none, so a new id begins a new wish as well.
        """
        at, name = piece.get("index"), piece.get("id")
        said = piece.get("function") or {}
        for number, call in reversed(self._calls):
            if at in (None, number) and name in (None, "", call["id"]):
                break
        else:
            wish = {"name": "", "arguments": ""}
            call = {"id": name or "", "type": "function", "function": wish}
            self._calls.append((at, call))
        call["function"]["name"] = call["function"]["name"] or said.get("name") or ""
        call["function"]["arguments"] += said.get("arguments") or ""

    def _text(self, name: str) -> str:
        return "".join(self._texts.get(name, ()))

    def so_far(self) -> AnswerSoFar:
        written = self._text("content")
        thought = max((len(self._text(name)) for name in _THOUGHTS), default=0)
        guess = max(self._parts, (len(written) + thought) // _LETTERS_A_TOKEN)
        usage = self._body.get("usage")
        counted = usage.get("completion_tokens") if isinstance(usage, dict) else None
        if isinstance(counted, int) and self.ended:
            return AnswerSoFar(written, counted, about=False)
        return AnswerSoFar(written, guess, about=True)

    def whole(self) -> dict[str, Any]:
        """The reply as it is when it is sent in one piece."""
        choices = []
        if self._choice is not None:
            texts = {name: self._text(name) for name in self._texts}
            message: dict[str, Any] = {"role": "assistant", "content": "", **texts}
            if self._calls:
                message["content"] = message["content"] or None
                message["tool_calls"] = [call for _, call in self._calls]
            choices = [{**self._choice, "message": message}]
        return {**self._body, "object": "chat.completion", "choices": choices}


def _lines(sent: httpx.Response) -> Iterator[str]:
    """The lines of a reply as they come. CR, LF or both end one, a mark may come first.

    httpx's own reader also ends a line at U+2028 and its like, which an answer may hold.
    """
    rest = b""
    for some in sent.iter_bytes():
        *lines, rest = (rest + some).replace(b"\r", b"\n").split(b"\n")
        yield from (line.decode("utf-8-sig", errors="replace") for line in lines)
    if rest:
        yield rest.decode("utf-8-sig", errors="replace")


def read_in_parts(
    client: httpx.Client,
    url: str,
    payload: dict[str, Any],
    *,
    headers: dict[str, str],
    timeout_seconds: float,
    hear: Listen,
) -> httpx.Response:
    """POST ``payload`` and ask for the answer in parts; the reply as if sent in one piece.

    Raises:
        PartsRefusedError: the server cannot take the request, perhaps for the parts.
        httpx.HTTPStatusError: the server refused the call itself, with its own text.
        httpx.HTTPError: no answer in ``timeout_seconds``, or it broke off half way.
    """
    ends_at = time.monotonic() + timeout_seconds
    asked = {**payload, "stream": True, "stream_options": {"include_usage": True}}
    with client.stream(
        "POST", url, json=asked, headers=headers, timeout=timeout_seconds
    ) as sent:
        if not sent.is_success:
            sent.read()
            if sent.status_code in _CANNOT_TAKE:
                raise PartsRefusedError(sent.text[:300])
            sent.raise_for_status()
        reply = _Reply()
        no_parts: list[str] = []
        tell_at = 0.0
        try:
            for line in _lines(sent):
                now = time.monotonic()
                if now > ends_at:
                    raise httpx.ReadTimeout(
                        "the answer took too long", request=sent.request
                    )
                if not line.startswith("data:"):
                    if line.strip() and not line.startswith(_NO_PART):
                        no_parts.append(line)
                    continue
                event = line[len("data:") :].strip()
                if event == "[DONE]":
                    reply.ended = True
                    break
                part = json.loads(event)
                reply.add(part)
                if part.get("error"):  # it failed half way, and says why
                    reply.ended = True
                if now >= tell_at:
                    so_far = reply.so_far()
                    pause = max(_EVERY_SECONDS, len(so_far.text) / _LETTERS_A_SECOND)
                    tell_at = now + pause
                    hear(so_far)
        except httpx.TransportError:
            # A complete answer stays one, however its connection ends.
            if not reply.ended:
                raise
        if no_parts and not reply.begun:  # the whole answer all the same
            return httpx.Response(
                sent.status_code, text="\n".join(no_parts), request=sent.request
            )
        if not reply.ended:
            raise httpx.RemoteProtocolError(
                "the server closed the connection before the answer was complete",
                request=sent.request,
            )
        hear(reply.so_far())
        return httpx.Response(
            sent.status_code, json=reply.whole(), request=sent.request
        )
