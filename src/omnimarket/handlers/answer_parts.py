# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A model's answer, put together while the model writes it (OMN-26620 AC196).

A chat request that asks for its answer in parts gets one small JSON object for every few
letters. They become here the reply the server would have sent in one piece, so the words,
the tokens and the model of a result do not depend on how it was sent. The transport of the
model call reads them from the server, and tells whoever listens how far the answer is.
"""

from __future__ import annotations

from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Final

__all__ = [
    "AnswerSoFar",
    "Listen",
    "PartsRefusedError",
    "Reply",
    "listener",
]

#: The names servers give to what a model thinks before it answers.
_THOUGHTS: Final = ("reasoning_content", "reasoning", "thinking")
#: Letters to a token, for a server that sends more than one token in a part.
_LETTERS_A_TOKEN: Final = 4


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


class Reply:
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
            {k: v for k, v in part.items() if v is not None and k != "error"}
        )
        if error := part.get("error"):  # it failed half way, and says why
            told = error if isinstance(error, dict) else {"message": error}
            words = told.get("message")
            if not isinstance(words, str) or not words.strip():
                words = repr(error)
            self._body["error"] = {**told, "message": words}
            self.ended = True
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
