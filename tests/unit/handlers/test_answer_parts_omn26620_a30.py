# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC196: an answer sent in parts is the same answer as one sent whole.

Servers differ in how they send the parts. The stand-in here sends what each kind is
known to send, and the reader has to give the reply they would have sent in one piece.

Failure modes:
  A1  the usage is lost: sent with the last words, after them, or as ``null`` before.
  A2  an error that comes half way, after status 200, is taken for an answer.
  A3  what a model thinks is mixed into its answer, or not counted.
  A4  the lines a server sends to keep the connection open break the reader.
  A5  a server that sends a few letters for ever is never given up.
  A6  the provider's own charge for the call is lost.
  A7  a reply without the closing ``[DONE]`` is refused although it is complete.
  A8  the provider's own words for a refusal are lost.
  A9  a refusal that has nothing to do with parts sends the request again.
  A10 the listener is told so often that it slows the reading down.
  A11 a long answer is told as often as a short one, although each time all of it has
      to be drawn again, so the screen falls behind and Esc waits.
  A12 a file the model asks for is lost: its name and its path come in parts too, two
      files at once are mixed up, or a server gives both the same number.
  A13 a server that can send parts, but not to a model that may ask for files, fails
      the task; and any text with "upstream" in it is taken for such a refusal.
"""

from __future__ import annotations

import itertools
import json
import time
from collections.abc import Iterable, Iterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnimarket.handlers import answer_parts
from omnimarket.handlers.answer_parts import (
    AnswerSoFar,
    PartsRefusedError,
    read_in_parts,
)

__all__ = ["pytestmark"]

pytestmark = pytest.mark.unit

MODEL = "house-model:8b"
USAGE = {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
URL = "http://127.0.0.1:1/v1/chat/completions"


def _part(
    text: str = "", *, finish: str | None = None, **more: object
) -> dict[str, Any]:
    delta = {"content": text} if text else {}
    one = {"index": 0, "delta": delta, "finish_reason": finish}
    return {"id": "a1", "model": MODEL, "choices": [one], **more}


def _stream(parts: Iterable[dict[str, Any] | str], *, done: bool = True) -> bytes:
    lines = [
        part if isinstance(part, str) else f"data: {json.dumps(part)}" for part in parts
    ]
    return "\n\n".join([*lines, *(["data: [DONE]"] if done else []), ""]).encode()


class _Slow(httpx.SyncByteStream):
    """One part after another, with a wait before each."""

    def __init__(self, parts: Iterable[bytes], wait: float) -> None:
        self._parts, self._wait = parts, wait

    def __iter__(self) -> Iterator[bytes]:
        for part in self._parts:
            time.sleep(self._wait)
            yield part


def _read(
    content: bytes | httpx.SyncByteStream,
    *,
    status: int = 200,
    kind: str = "text/event-stream; charset=utf-8",
    seconds: float = 5,
) -> tuple[dict[str, Any], list[AnswerSoFar], list[dict[str, Any]]]:
    heard: list[AnswerSoFar] = []
    asked: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        how = {"stream": content} if not isinstance(content, bytes) else {}
        whole = {"content": content} if isinstance(content, bytes) else {}
        return httpx.Response(status, headers={"Content-Type": kind}, **how, **whole)

    with httpx.Client(transport=httpx.MockTransport(answer)) as client:
        reply = read_in_parts(
            client,
            URL,
            {"model": MODEL, "messages": []},
            headers={},
            timeout_seconds=seconds,
            hear=heard.append,
        )
    return reply.json(), heard, asked


def _message(body: dict[str, Any]) -> dict[str, Any]:
    message = body["choices"][0]["message"]
    assert isinstance(message, dict)
    return message


@pytest.mark.parametrize(
    "parts",
    [
        [_part("It "), _part("adds."), _part(finish="stop", usage=USAGE)],
        [
            _part("It ", usage=None),
            _part("adds.", usage=None),
            _part(finish="stop", usage=None),
            {"id": "a1", "model": MODEL, "choices": [], "usage": USAGE},
        ],
        [_part("It "), _part("adds.", finish="stop", usage=USAGE)],
    ],
    ids=["with the end", "after the end", "with the last words"],
)
def test_the_reply_is_the_one_a_server_sends_whole(parts: list[dict[str, Any]]) -> None:
    """A1."""
    body, heard, asked = _read(_stream(parts))
    assert body == {
        "id": "a1",
        "object": "chat.completion",
        "model": MODEL,
        "choices": [
            {
                "index": 0,
                "finish_reason": "stop",
                "message": {"role": "assistant", "content": "It adds."},
            }
        ],
        "usage": USAGE,
    }
    assert heard[-1] == AnswerSoFar("It adds.", 4, about=False)
    assert asked == [
        {
            "model": MODEL,
            "messages": [],
            "stream": True,
            "stream_options": {"include_usage": True},
        }
    ]


def test_an_error_half_way_is_the_error() -> None:
    """A2: as OpenRouter sends it."""
    error = {"code": 502, "message": "the provider went away"}
    parts = [_part("It "), {**_part(finish="error"), "error": error}]
    body, _, _ = _read(_stream(parts, done=False))
    assert body["error"] == error


@pytest.mark.parametrize("name", ["reasoning_content", "reasoning", "thinking"])
def test_what_a_model_thinks_is_counted_and_is_not_the_answer(name: str) -> None:
    """A3."""
    thought = _part()
    thought["choices"][0]["delta"] = {name: "two numbers, so a sum", "content": None}
    end = _part("It adds.", finish="stop")
    body, heard, _ = _read(
        _Slow([_stream([thought], done=False), _stream([end])], 0.15)
    )
    assert _message(body)["content"] == "It adds."
    assert _message(body)[name] == "two numbers, so a sum"
    assert heard[0].text == ""
    assert heard[0].tokens > 0
    assert heard[0].about


def test_lines_that_only_keep_the_connection_open_do_not_count() -> None:
    """A4."""
    parts = [": OPENROUTER PROCESSING", "event: ping", _part("It adds.", finish="stop")]
    body, _, _ = _read(_stream(parts))
    assert _message(body)["content"] == "It adds."


def test_a_server_that_never_ends_is_given_up() -> None:
    """A5: each part comes in time, the answer never does."""

    def for_ever() -> Iterator[bytes]:
        while True:
            yield _stream([_part("and ")], done=False)

    began = time.monotonic()
    with pytest.raises(httpx.TimeoutException):
        _read(_Slow(for_ever(), 0.05), seconds=0.6)
    assert time.monotonic() - began < 3


def test_the_providers_own_charge_is_kept() -> None:
    """A6."""
    usage = {**USAGE, "cost": 0.0021, "cost_details": {"upstream": 0.002}}
    body, _, _ = _read(_stream([_part("It adds.", finish="stop"), {"usage": usage}]))
    assert body["usage"] == usage


def test_a_complete_reply_needs_no_last_line() -> None:
    """A7, and the control: without its end it is broken off."""
    body, _, _ = _read(_stream([_part("It adds.", finish="stop")], done=False))
    assert _message(body)["content"] == "It adds."
    with pytest.raises(httpx.RemoteProtocolError):
        _read(_stream([_part("It ")], done=False))


def test_a_refused_key_keeps_the_providers_words_and_is_not_asked_again() -> None:
    """A8, A9."""
    said = json.dumps({"error": {"message": "this key has expired"}}).encode()
    with pytest.raises(httpx.HTTPStatusError) as refused:
        _read(said, status=401, kind="application/json")
    assert "this key has expired" in refused.value.response.text
    long = json.dumps({"error": {"message": "the prompt is too long"}}).encode()
    with pytest.raises(httpx.HTTPStatusError):
        _read(long, status=400, kind="application/json")


@pytest.mark.parametrize(
    ("status", "words"),
    [
        (400, "`stream_options` is unknown"),
        (422, "`stream_options` is unknown"),
        (500, "Cannot use tools with stream"),
    ],
)
def test_a_server_that_refuses_parts_says_so(status: int, words: str) -> None:
    """A13: the last one is what llama.cpp said for a long time."""
    said = json.dumps({"error": {"message": words}}).encode()
    with pytest.raises(PartsRefusedError):
        _read(said, status=status, kind="application/json")


def test_another_refusal_is_not_asked_again() -> None:
    """A13, the other half."""
    said = json.dumps({"error": {"message": "the upstream model is busy"}}).encode()
    with pytest.raises(httpx.HTTPStatusError):
        _read(said, status=400, kind="application/json")


def _asks(*calls: dict[str, Any]) -> dict[str, Any]:
    part = _part()
    part["choices"][0]["delta"] = {"content": None, "tool_calls": list(calls)}
    return part


def _call(path: str, *, number: int | None, name: str) -> list[dict[str, Any]]:
    """One wish for a file: its name first, then its path in two pieces."""
    at = {} if number is None else {"index": number}
    first = {"name": "read_file", "arguments": ""}
    words = json.dumps({"path": path})
    return [
        {**at, "id": name, "type": "function", "function": first},
        {**at, "function": {"arguments": words[:7]}},
        {**at, "function": {"arguments": words[7:]}},
    ]


@pytest.mark.parametrize("numbers", [(0, 1), (0, 0), (None, None)])
def test_ac196_the_files_a_model_asks_for_are_read_from_the_parts(
    numbers: tuple[int | None, int | None],
) -> None:
    """A12: two files at once, numbered, both with the same number, and without any."""
    pieces = [
        *_call("app.py", number=numbers[0], name="c1"),
        *_call("lib/util.py", number=numbers[1], name="c2"),
    ]
    parts = [_part("I look "), _part("at both."), *(_asks(piece) for piece in pieces)]
    body, heard, _ = _read(_stream([*parts, _part(finish="tool_calls", usage=USAGE)]))
    assert body["choices"] == [
        {
            "index": 0,
            "finish_reason": "tool_calls",
            "message": {
                "role": "assistant",
                "content": "I look at both.",
                "tool_calls": [
                    {
                        "id": name,
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": path}),
                        },
                    }
                    for name, path in (("c1", "app.py"), ("c2", "lib/util.py"))
                ],
            },
        }
    ]
    assert heard[-1].text == "I look at both."


def test_ac196_a_file_asked_for_in_one_piece_is_read_too() -> None:
    """A12: some servers send the whole wish at once, and it has no words of its own."""
    wish = {
        "index": 0,
        "id": "c1",
        "type": "function",
        "function": {"name": "read_file", "arguments": '{"path": "app.py"}'},
    }
    body, _, _ = _read(_stream([_asks(wish), _part(finish="tool_calls")]))
    message = _message(body)
    assert message["content"] is None
    assert [call["function"] for call in message["tool_calls"]] == [wish["function"]]


def test_the_listener_is_told_ten_times_a_second_at_most() -> None:
    """A10."""
    words = [_part(f"word{number} ") for number in range(400)]
    _, heard, _ = _read(_stream([*words, _part(finish="stop", usage=USAGE)]))
    assert 1 <= len(heard) < 20
    assert heard[-1].text.endswith("word399 ")


@pytest.mark.parametrize(
    ("letters", "least", "most"),
    [(1_000, 15, 21), (20_000, 2, 3)],
    ids=["short", "long"],
)
def test_a_long_answer_is_told_less_often(
    monkeypatch: pytest.MonkeyPatch, letters: int, least: int, most: int
) -> None:
    """A11: two seconds of writing after a first part of that many letters."""
    clock = itertools.count(1000, 0.02)
    now = SimpleNamespace(monotonic=lambda: next(clock))
    monkeypatch.setattr(answer_parts, "time", now)
    parts = [_part("x" * letters), *(_part("x") for _ in range(100))]
    _, heard, _ = _read(_stream([*parts, _part(finish="stop")]))
    assert least <= len(heard[:-1]) <= most  # the last one is the whole answer
    assert len(heard[-1].text) == letters + 100


def test_nobody_listens_unless_asked_to() -> None:
    assert answer_parts.listener.get() is None
