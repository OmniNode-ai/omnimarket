# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""node_frame_place_compute through its typed call (OMN-28743).

``-k 'placement or outside_bytes or same_bytes'`` selects what the node does with a good
request, ``-k refused`` what it turns away.
"""

from __future__ import annotations

import importlib
from typing import Any

import pytest

from .cases import OPEN, REFUSALS, SUCCESSES, body, case
from .support import HANDLER, call, digest_of, outside, request_of, sha

pytestmark = pytest.mark.unit


def _id(value: dict[str, Any]) -> str:
    return str(value["id"])


def _ranges(result: Any) -> list[tuple[str, int, int, int, int]]:
    return [
        (
            r.relative_path,
            r.present_first,
            r.present_last,
            r.returned_first,
            r.returned_last,
        )
        for r in result.ranges
    ]


def _files(result: Any) -> dict[str, str]:
    return {f.relative_path: f.content for f in result.files}


@pytest.mark.parametrize("item", SUCCESSES, ids=_id)
def test_placement(item: dict[str, Any]) -> None:
    result = call(request_of(item))
    assert result.refusal is None
    assert _files(result) == item["want"]
    assert [f.relative_path for f in result.files] == sorted(item["want"])
    assert _ranges(result) == item["ranges"]


@pytest.mark.parametrize("item", SUCCESSES, ids=_id)
def test_outside_bytes_unchanged(item: dict[str, Any]) -> None:
    result = call(request_of(item))
    returned = _files(result)
    assert sorted(returned) == sorted(item["want"])
    for path, content in returned.items():
        spans = [r for r in _ranges(result) if r[0] == path]
        before = outside(item["files"][path], [(r[1], r[2]) for r in spans])
        after = outside(content, [(r[3], r[4]) for r in spans])
        assert before == after
        assert spans


@pytest.mark.parametrize("item", SUCCESSES, ids=_id)
def test_same_bytes_and_one_digest(item: dict[str, Any]) -> None:
    request = request_of(item)
    first, second = call(request), call(request_of(item))
    assert first.model_dump_json() == second.model_dump_json()
    assert first.digest == digest_of(request, first)


def test_same_bytes_digest_covers_the_request() -> None:
    first = case("a", {"src/pkg/handler.py": OPEN}, [body()], {"a": _GOOD})
    second = case(
        "b",
        {"src/pkg/handler.py": OPEN},
        [body()],
        {"a": _GOOD, "unused": "x"},
    )
    assert call(request_of(first)).digest != call(request_of(second)).digest


_GOOD = "def decide(value: int) -> int:\n    return value * 2\n"


@pytest.mark.parametrize("item", REFUSALS, ids=_id)
def test_whole_request_refused(item: dict[str, Any]) -> None:
    result = call(request_of(item))
    assert result.refusal is not None
    assert result.refusal.reason.value == item["refused"]
    if "name" in item:
        assert result.refusal.name == item["name"]
    assert result.files == ()
    assert result.ranges == ()
    assert result.digest == ""


def test_refused_when_the_names_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = case("a", {"src/pkg/handler.py": OPEN}, [body()], {"a": _GOOD})
    request = request_of(item)
    handler = importlib.import_module(HANDLER)
    names = importlib.import_module("omnimarket.handlers.python_names")
    for target in (handler, names):
        monkeypatch.setattr(target, "bound_and_read", lambda _: None, raising=False)
    result = call(request)
    assert result.refusal is not None
    assert result.refusal.reason.value == "unresolved_name"
    assert result.files == ()


def test_refused_answer_digest_is_of_the_raw_text() -> None:
    fenced = "```python\n" + _GOOD + "```\n"
    item = case("a", {"src/pkg/handler.py": OPEN}, [body()], {"a": fenced})
    request = request_of(item)
    assert request.answers[0].sha256 == sha(fenced)
    assert call(request).refusal is None
