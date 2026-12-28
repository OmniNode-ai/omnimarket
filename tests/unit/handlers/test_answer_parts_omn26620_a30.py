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
  A5  a server that sends a few letters for ever, or only the lines that keep the
      connection open, or empty ones, is never given up.
  A6  the provider's own charge for the call is lost.
  A7  a reply without the closing ``[DONE]`` is refused although it is complete.
  A8  the provider's own words for a refusal are lost.
  A9  a refused key is sent again.
  A10 the listener is told so often that it slows the reading down.
  A11 a long answer is told as often as a short one, although each time all of it has
      to be drawn again, so the screen falls behind and Esc waits.
  A12 a file the model asks for is lost: its name and its path come in parts too, two
      files at once are mixed up, or a server gives both the same number.
  A13 a server that can send parts, but not to a model that may ask for files, fails
      the task, because its refusal does not name the parts.
  A14 a server that knows nothing of parts sends the whole answer and does not say
      that it is JSON, and the answer is lost.
  A15 a letter at which Python ends a line and JSON does not, such as U+2028, breaks a
      part in two.
  A16 a stream that ends its lines with CR alone, or begins with a byte order mark, as
      the standard for such streams allows, loses its answer or the first words of it.
  A17 an answer that was complete in time is thrown away, because the connection ends
      after the limit, never, or not as it should.
  A18 a server names an error in every part, and it is none: a part of an answer is taken
      for the whole one.
  A19 the error that comes half way is only words or only a number, or an empty one comes
      after it, and nobody sees it: a part of an answer is taken for the whole one.
  A20 the error comes while the model asks for a file: the file is read, the model is
      asked again, and what the server said is lost.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from omnimarket.handlers import answer_parts
from omnimarket.handlers.answer_parts import (
    AnswerSoFar,
    PartsRefusedError,
)
from omnimarket.inference.provider_response_error import provider_error_from_body
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import transport
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.read_only_file_tools import (
    ReadOnlyFileTools,
    run_tool_loop,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.transport import (
    read_in_parts,
)

__all__ = ["pytestmark"]

pytestmark = pytest.mark.unit

MODEL = "house-model:8b"
USAGE = {"prompt_tokens": 9, "completion_tokens": 4, "total_tokens": 13}
URL = "http://stand-in.test/"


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
    kind: str | None = "text/event-stream; charset=utf-8",
    seconds: float = 5,
) -> tuple[dict[str, Any], list[AnswerSoFar], list[dict[str, Any]]]:
    heard: list[AnswerSoFar] = []
    asked: list[dict[str, Any]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content))
        how = {"stream": content} if not isinstance(content, bytes) else {}
        whole = {"content": content} if isinstance(content, bytes) else {}
        named = {"Content-Type": kind} if kind else {}
        return httpx.Response(status, headers=named, **how, **whole)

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


@pytest.mark.parametrize("line", [_part("and "), ": OPENROUTER PROCESSING", ""])
def test_a_server_that_never_ends_is_given_up(line: dict[str, Any] | str) -> None:
    """A5: each line comes in time, the answer never does."""

    began = time.monotonic()

    def for_ever() -> Iterator[bytes]:
        while time.monotonic() - began < 4:  # long enough, and a fault is seen at once
            yield _stream([line], done=False)

    with pytest.raises(httpx.TimeoutException):
        _read(_Slow(for_ever(), 0.05), seconds=0.6)
    assert time.monotonic() - began < 3


def test_a_complete_answer_is_kept_when_only_the_connection_ends_late(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A17: only empty lines come after its end."""
    now = SimpleNamespace(at=1000.0, monotonic=lambda: now.at)
    monkeypatch.setattr(transport, "time", now)

    def written() -> Iterator[bytes]:
        yield _stream([_part("It adds.", finish="stop")], done=False)
        for _ in range(100):  # long enough, and a fault is seen at once
            now.at += 10
            yield b"\n"
        pytest.fail("it is still waiting for the end")

    body, _, _ = _read(_Slow(written(), 0), seconds=5)
    assert _message(body)["content"] == "It adds."


@pytest.mark.parametrize(
    "fault",
    [httpx.ReadTimeout("silence"), httpx.RemoteProtocolError("cut off")],
    ids=["silence", "cut off"],
)
def test_only_a_complete_answer_is_kept_when_the_connection_fails(
    fault: httpx.TransportError,
) -> None:
    """A17: and one that is not complete still fails."""

    def written(part: dict[str, Any]) -> Iterator[bytes]:
        yield _stream([part], done=False)
        raise fault

    body, _, _ = _read(_Slow(written(_part("It adds.", finish="stop")), 0))
    assert _message(body)["content"] == "It adds."
    with pytest.raises(type(fault)):
        _read(_Slow(written(_part("It ")), 0))


@pytest.mark.parametrize("none", [None, {}, ""])
def test_an_error_that_is_none_does_not_end_the_answer(none: object) -> None:
    """A18."""
    begun = _part("It ", error=none)
    with pytest.raises(httpx.RemoteProtocolError):
        _read(_stream([begun], done=False))
    body, _, _ = _read(_stream([begun, _part("adds.", finish="stop", error=none)]))
    assert _message(body)["content"] == "It adds."


@pytest.mark.parametrize("after", [[], [{"error": ""}], [{"error": {}}]])
@pytest.mark.parametrize(
    "said",
    [
        "it went away",
        {"code": 502},
        {"message": "it went away"},
        {"message": 502},
        {"message": ["it", "went"], "code": 502},
        {"message": " ", "code": 502},
        " ",
    ],
    ids=["words", "a code", "a message", "no text", "a list", "blank", "a space"],
)
def test_an_error_half_way_is_seen_whatever_its_form(
    said: object, after: list[dict[str, Any]]
) -> None:
    """A19: also when the connection breaks off after it."""

    def written() -> Iterator[bytes]:
        yield _stream([_part("It "), {"error": said}, *after], done=False)
        raise httpx.RemoteProtocolError("cut off")

    body, _, _ = _read(_Slow(written(), 0))
    error = provider_error_from_body(body)
    assert error is not None
    assert error.code == (said.get("code") if isinstance(said, dict) else None)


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


@pytest.mark.parametrize(
    ("status", "words"),
    [
        (400, "`stream_options` is unknown"),
        (422, "`stream_options` is unknown"),
        (500, "Cannot use tools with stream"),
        (500, "tools are not supported with this model"),
        (400, "Bad Request"),
    ],
)
def test_a_server_that_cannot_take_the_request_is_asked_for_the_whole_answer(
    status: int, words: str
) -> None:
    """A13: the third is what llama.cpp said for a long time. The last two do not say
    what they refuse, and the same task without parts may well get its answer."""
    said = json.dumps({"error": {"message": words}}).encode()
    with pytest.raises(PartsRefusedError):
        _read(said, status=status, kind="application/json")


@pytest.mark.parametrize("kind", ["application/json", "text/plain", None])
@pytest.mark.parametrize("indent", [None, 2], ids=["one line", "many lines"])
def test_a_whole_answer_is_taken_whatever_it_is_called(
    kind: str | None, indent: int | None
) -> None:
    """A14: and nobody hears it before it is there."""
    message = {"role": "assistant", "content": "It adds.\n\nBoth numbers."}
    one = {"index": 0, "finish_reason": "stop", "message": message}
    whole = {"id": "a1", "model": MODEL, "choices": [one], "usage": USAGE}
    body, heard, _ = _read(json.dumps(whole, indent=indent).encode(), kind=kind)
    assert body == whole
    assert heard == []


def test_a_reply_that_is_no_answer_stays_what_it_is() -> None:
    """A14: a page of some proxy, as it is without parts."""
    with pytest.raises(json.JSONDecodeError):
        _read(b"<html>\nplease log in\n</html>", kind="text/html")


@pytest.mark.parametrize("letter", ["\u2028", "\u2029", "\x85"])
def test_a_letter_that_ends_a_line_for_python_only(letter: str) -> None:
    """A15: servers send the letters of an answer as they are."""
    text = f"one{letter}two"
    parts = [
        f"data: {json.dumps(part, ensure_ascii=False)}\r"
        for part in (_part(text), _part(finish="stop"))
    ]
    body, _, _ = _read(_stream(parts))
    assert _message(body)["content"] == text


@pytest.mark.parametrize("mark", ["", "\ufeff"], ids=["no mark", "a mark"])
@pytest.mark.parametrize("end", ["\n", "\r\n", "\r"], ids=["LF", "CRLF", "CR"])
def test_a_stream_ends_its_lines_as_it_likes(end: str, mark: str) -> None:
    """A16."""
    sent = _stream([_part("It "), _part("adds.", finish="stop")]).decode()
    body, _, _ = _read((mark + sent.replace("\n", end)).encode())
    assert _message(body)["content"] == "It adds."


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


@pytest.mark.parametrize(
    ("ends", "posts", "said"),
    [
        ([_part(finish="tool_calls")], 2, None),  # the control: read, and asked again
        ([{"error": "upstream died"}], 1, "upstream died"),
        ([{"error": {"message": "upstream died", "code": 502}}], 1, "upstream died"),
        ([_part(finish="tool_calls"), {"error": "upstream died"}], 2, "upstream died"),
    ],
    ids=["no error", "only words", "with a code", "at the second file"],
)
def test_ac196_an_error_while_a_file_is_asked_for_is_the_error(
    ends: list[dict[str, Any]], posts: int, said: str | None, tmp_path: Path
) -> None:
    """A20: what the model asked for may be cut off there, so nothing is read."""
    (tmp_path / "app.py").write_text("total = 1\n", encoding="utf-8")
    wish = [_asks(piece) for piece in _call("app.py", number=0, name="c1")]
    replies = [
        *(_read(_stream([*wish, end]))[0] for end in ends),
        _read(_stream([_part("It adds."), _part(finish="stop")]))[0],
    ]
    asked: list[dict[str, Any]] = []

    def post(sent: dict[str, Any]) -> SimpleNamespace:
        asked.append(sent)
        return SimpleNamespace(json_body=replies[len(asked) - 1])

    question = {"model": MODEL, "messages": [{"role": "user", "content": "Explain."}]}
    response, read = run_tool_loop(post, question, ReadOnlyFileTools(tmp_path))
    error = provider_error_from_body(response.json_body)
    assert (error.message if error else None) == said
    assert len(asked) == posts
    assert len(read) == posts - 1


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
    now = SimpleNamespace(at=1000.0, monotonic=lambda: now.at)
    monkeypatch.setattr(transport, "time", now)

    def written() -> Iterator[bytes]:
        for part in [_part("x" * letters), *(_part("x") for _ in range(100))]:
            yield _stream([part], done=False)
            now.at += 0.02
        yield _stream([_part(finish="stop")])

    _, heard, _ = _read(_Slow(written(), 0))
    assert least <= len(heard[:-1]) <= most  # the last one is the whole answer
    assert len(heard[-1].text) == letters + 100


def test_nobody_listens_unless_asked_to() -> None:
    assert answer_parts.listener.get() is None
