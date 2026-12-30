# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-18925: a load read that got no answer is remembered for the time the settings store holds.

A model server that is away costs the whole read timeout on every routing pick.
The record ``delegation_load_read_memory`` says for how long such a server is
not asked again. With no record every read asks it, as before.

The record reaches the reader the way a deployment's does: through the declared
settings store (here the suite's roots-backed stand-in).
"""

from __future__ import annotations

import json
import logging
import socket
import time
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx
import pytest
import yaml

from omnimarket.handlers.overlay_store import declared_source
from omnimarket.handlers.overlay_store.overlay_errors import (
    NodeOverlayStoreUnansweredError,
)
from omnimarket.handlers.routing import endpoint_load_reader as reader
from omnimarket.handlers.routing import spread_load_snapshot
from omnimarket.models.delegation.model_endpoint_load_snapshot import (
    ModelEndpointLoadSnapshot,
)
from omnimarket.models.delegation.model_load_read_memory import (
    ModelLoadReadMemory,
    ModelLoadScrapeRequest,
)
from omnimarket.nodes import node_llm_delegation_call_effect as owner_node
from omnimarket.nodes.node_llm_delegation_call_effect.handlers import (
    handler_unanswered_load_read as memory,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build

pytestmark = pytest.mark.unit

_AS_OF = datetime(2026, 12, 30, 5, 0, tzinfo=UTC)
_AWAY = "local-away"
_UP = "local-up"
_AWAY_URL = "http://198.51.100.40:8000/v1/chat/completions"
_UP_URL = "http://198.51.100.50:8000/v1/chat/completions"
_TARGETS = {_AWAY: _AWAY_URL, _UP: _UP_URL}
_SCRAPE = "llamacpp:requests_deferred 0\nllamacpp:requests_processing 1\n"


def _server(url: str) -> str:
    return urlsplit(url).netloc


class _Servers:
    """The model servers as the reader sees them: who is away, and who was asked."""

    def __init__(self, *away: str) -> None:
        self.away = {_server(url) for url in away}
        self.broken: set[str] = set()
        self.asked: Counter[str] = Counter()

    def __call__(self, url: str) -> str:
        server = _server(url)
        self.asked[server] += 1
        if server in self.away:
            raise httpx.ConnectTimeout("timed out")
        if server in self.broken:
            raise httpx.HTTPStatusError(
                "500",
                request=httpx.Request("GET", url),
                response=httpx.Response(500),
            )
        return _SCRAPE

    def times_asked(self, endpoint_url: str) -> int:
        return self.asked[_server(endpoint_url)]


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def _nothing_remembered() -> Iterator[None]:
    memory.forget_unanswered_reads()
    yield
    memory.forget_unanswered_reads()


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(memory, "monotonic", fake)
    return fake


def _set_request(value: object) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {
            "overlay_id": memory.LOAD_READ_MEMORY_OVERLAY_ID,
            "key": "unanswered_read_memory_seconds",
            "value": value,
            "actor": ACTOR,
        }
    )


def _declare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, document: str) -> None:
    record = tmp_path / "store" / "delegation_load_read_memory" / "overlay.yaml"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(document, encoding="utf-8")
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(tmp_path / "store"))


@pytest.fixture
def _thirty_seconds(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _declare(tmp_path, monkeypatch, "unanswered_read_memory_seconds: 30\n")


def _read(
    servers: _Servers, targets: dict[str, str] | None = None
) -> ModelEndpointLoadSnapshot:
    return reader.read_endpoint_load(
        _TARGETS if targets is None else targets, as_of=_AS_OF, fetch=servers
    )


@pytest.mark.usefixtures("_thirty_seconds")
def test_a_server_that_gave_no_answer_is_not_asked_again_inside_the_time(
    clock: _Clock,
) -> None:
    servers = _Servers(_AWAY_URL)
    first = _read(servers)
    clock.now += 29.9
    second = _read(servers)

    assert servers.times_asked(_AWAY_URL) == 1
    assert servers.times_asked(_UP_URL) == 2
    assert [load.backend_ref for load in second.loads] == [_AWAY, _UP]
    remembered = second.load_of(_AWAY)
    assert remembered is not None
    assert remembered.answering is False
    assert remembered.waiting is None
    assert second.unanswering() == first.unanswering() == frozenset({_AWAY})
    assert "not asked again" in remembered.reason
    assert "ConnectTimeout" in remembered.reason
    healthy = second.load_of(_UP)
    assert healthy is not None
    assert (healthy.waiting, healthy.running) == (0, 1)
    turned = _read(servers, {_UP: _UP_URL, _AWAY: _AWAY_URL})
    assert [load.backend_ref for load in turned.loads] == [_UP, _AWAY]


@pytest.mark.usefixtures("_thirty_seconds")
def test_it_is_asked_again_when_the_time_has_passed(
    clock: _Clock,
) -> None:
    servers = _Servers(_AWAY_URL)
    _read(servers)
    clock.now += 30.0
    _read(servers)

    assert servers.times_asked(_AWAY_URL) == 2


@pytest.mark.usefixtures("_thirty_seconds")
def test_picks_inside_the_time_do_not_lengthen_it(
    clock: _Clock,
) -> None:
    servers = _Servers(_AWAY_URL)
    _read(servers)
    clock.now += 20.0
    _read(servers)
    clock.now += 11.0
    _read(servers)

    assert servers.times_asked(_AWAY_URL) == 2


@pytest.mark.usefixtures("_thirty_seconds")
def test_the_time_runs_from_the_end_of_the_read_that_got_no_answer(
    clock: _Clock,
) -> None:
    servers = _Servers(_AWAY_URL)

    def _slow(url: str) -> str:
        if _server(url) == _server(_AWAY_URL):
            clock.now += 2.0
        return servers(url)

    reader.read_endpoint_load(_TARGETS, as_of=_AS_OF, fetch=_slow)
    clock.now += 29.0
    _read(servers)

    assert servers.times_asked(_AWAY_URL) == 1


@pytest.mark.usefixtures("_thirty_seconds")
def test_a_server_that_came_back_is_read_on_every_pick_again(
    clock: _Clock,
) -> None:
    servers = _Servers(_AWAY_URL)
    _read(servers)
    servers.away.clear()
    clock.now += 31.0
    back = _read(servers)
    _read(servers)

    assert back.unanswering() == frozenset()
    assert servers.times_asked(_AWAY_URL) == 3


@pytest.mark.usefixtures("_thirty_seconds")
def test_every_backend_on_the_silent_server_is_covered() -> None:
    servers = _Servers(_AWAY_URL)
    _read(servers, {_AWAY: _AWAY_URL})
    other = _read(
        servers, {"local-away-embed": "http://198.51.100.40:8000/v1/embeddings"}
    )

    assert servers.times_asked(_AWAY_URL) == 1
    assert other.unanswering() == frozenset({"local-away-embed"})


@pytest.mark.usefixtures("_thirty_seconds")
def test_a_server_that_answered_with_an_error_is_asked_every_time() -> None:
    servers = _Servers()
    servers.broken.add(_server(_AWAY_URL))
    first = _read(servers, {_AWAY: _AWAY_URL})
    asked_once = servers.times_asked(_AWAY_URL)
    _read(servers, {_AWAY: _AWAY_URL})

    assert first.unanswering() == frozenset()
    assert servers.times_asked(_AWAY_URL) == 2 * asked_once


def test_with_no_record_every_read_asks(caplog: pytest.LogCaptureFixture) -> None:
    servers = _Servers(_AWAY_URL)
    with caplog.at_level(logging.WARNING, logger=memory.__name__):
        _read(servers)
        second = _read(servers)

    assert servers.times_asked(_AWAY_URL) == 2
    assert caplog.text == ""
    remembered = second.load_of(_AWAY)
    assert remembered is not None
    assert "not asked again" not in remembered.reason


def test_the_setting_is_not_read_while_every_server_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookups: list[str] = []

    def _record(overlay_id: str, environ: object = None) -> tuple[None, bool]:
        lookups.append(overlay_id)
        return None, False

    monkeypatch.setattr(declared_source, "resolve_declared_or_lane_store", _record)
    servers = _Servers()
    _read(servers)
    assert lookups == []

    servers.away.add(_server(_AWAY_URL))
    _read(servers)
    assert lookups == ["delegation_load_read_memory"]


@pytest.mark.parametrize(
    "document",
    [
        "unanswered_read_memory_seconds: 0\n",
        "unanswered_read_memory_seconds: -5\n",
        "unanswered_read_memory_seconds: .inf\n",
        "unanswered_read_memory_seconds: thirty\n",
        'unanswered_read_memory_seconds: "30"\n',
        "unanswered_read_memory_seconds: 30\nunit: minutes\n",
        "seconds: 30\n",
    ],
)
def test_a_record_that_is_no_length_of_time_is_named_and_nothing_is_remembered(
    document: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _declare(tmp_path, monkeypatch, document)
    servers = _Servers(_AWAY_URL)
    with caplog.at_level(logging.WARNING, logger=memory.__name__):
        _read(servers)
        _read(servers)

    assert servers.times_asked(_AWAY_URL) == 2
    assert "delegation_load_read_memory" in caplog.text


def test_a_store_that_does_not_answer_never_stops_the_load_read(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def _no_answer(overlay_id: str, environ: object = None) -> tuple[None, bool]:
        raise NodeOverlayStoreUnansweredError(f"{overlay_id}: no answer")

    monkeypatch.setattr(declared_source, "resolve_declared_or_lane_store", _no_answer)
    servers = _Servers(_AWAY_URL)
    with caplog.at_level(logging.WARNING, logger=memory.__name__):
        snapshot = _read(servers)
        _read(servers)

    assert snapshot.unanswering() == frozenset({_AWAY})
    assert servers.times_asked(_AWAY_URL) == 2
    assert "delegation_load_read_memory" in caplog.text


@pytest.mark.usefixtures("_thirty_seconds")
def test_the_next_routing_pick_does_not_ask_the_silent_server(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The read every routing decision takes, not the reader alone."""
    monkeypatch.setattr(
        spread_load_snapshot, "spread_load_targets", lambda **_: dict(_TARGETS)
    )
    monkeypatch.setattr(spread_load_snapshot, "house_places", lambda _url: None)
    servers = _Servers(_AWAY_URL)

    spread_load_snapshot.read_spread_load_snapshot(fetch=servers)
    second = spread_load_snapshot.read_spread_load_snapshot(fetch=servers)

    assert servers.times_asked(_AWAY_URL) == 1
    assert second is not None
    assert second.unanswering() == frozenset({_AWAY})


async def test_the_settings_command_creates_the_record_the_read_takes() -> None:
    handler, bus, _ = build({})
    result = await handler.handle(_set_request(45))
    _key, raw = bus.on(result.loaded_topic)[-1]
    document = json.loads(raw)["document"]

    assert document == {"unanswered_read_memory_seconds": 45}
    assert (
        ModelLoadReadMemory.model_validate(document).unanswered_read_memory_seconds
        == 45.0
    )


async def test_the_settings_command_refuses_a_time_of_nothing() -> None:
    handler, bus, _ = build({})
    with pytest.raises(SettingValueInvalidError):
        await handler.handle(_set_request(0))

    assert bus.published == []


@pytest.mark.usefixtures("_thirty_seconds")
def test_a_status_read_with_no_answer_is_not_repeated_and_the_server_still_answers() -> (
    None
):
    """``/metrics`` answers 404 and ``/api/status`` hangs: the second wait is saved."""
    asked: Counter[str] = Counter()

    def _fetch(url: str) -> str:
        asked[urlsplit(url).path] += 1
        if url.endswith("/metrics"):
            raise httpx.HTTPStatusError(
                "404",
                request=httpx.Request("GET", url),
                response=httpx.Response(404),
            )
        raise httpx.ReadTimeout("timed out")

    for _ in range(2):
        snapshot = reader.read_endpoint_load(
            {_AWAY: _AWAY_URL}, as_of=_AS_OF, fetch=_fetch
        )
        assert snapshot.unanswering() == frozenset()

    assert asked == {"/metrics": 2, "/api/status": 1}


@pytest.mark.usefixtures("_thirty_seconds")
def test_the_default_fetch_remembers_a_refused_port() -> None:
    server = socket.socket()
    server.bind(("localhost", 0))
    port = server.getsockname()[1]
    server.close()
    targets = {_AWAY: f"http://localhost:{port}/v1/chat/completions"}

    first = reader.read_endpoint_load(targets, as_of=_AS_OF)
    second = reader.read_endpoint_load(targets, as_of=_AS_OF)

    assert first.unanswering() == second.unanswering() == frozenset({_AWAY})
    assert "not asked again" not in first.loads[0].reason
    assert "not asked again" in second.loads[0].reason


def test_parallel_unanswered_reads_read_the_setting_one_at_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inside: list[int] = []
    most: list[int] = []

    def _slow(overlay_id: str, environ: object = None) -> tuple[None, bool]:
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.05)
        inside.pop()
        return None, False

    monkeypatch.setattr(declared_source, "resolve_declared_or_lane_store", _slow)
    _read(_Servers(_AWAY_URL, _UP_URL))

    assert most == [1, 1]


def test_a_fetch_with_no_url_is_refused() -> None:
    with pytest.raises(ValueError, match="url"):
        ModelLoadScrapeRequest(url="", fetch=_Servers())


@pytest.mark.usefixtures("_thirty_seconds")
def test_a_read_that_ends_in_an_os_error_is_not_repeated_inside_the_time() -> None:
    asked: Counter[str] = Counter()

    def fetch(url: str) -> str:
        asked[_server(url)] += 1
        raise ConnectionResetError("connection reset")

    first = reader.read_endpoint_load({_AWAY: _AWAY_URL}, as_of=_AS_OF, fetch=fetch)
    second = reader.read_endpoint_load({_AWAY: _AWAY_URL}, as_of=_AS_OF, fetch=fetch)

    assert asked[_server(_AWAY_URL)] == 1
    assert first.unanswering() == second.unanswering() == frozenset({_AWAY})


def test_the_effect_contract_names_the_handler() -> None:
    contract = yaml.safe_load(
        (Path(owner_node.__file__).resolve().parent / "contract.yaml").read_text(
            encoding="utf-8"
        )
    )

    declared = contract["unanswered_load_read"]
    assert declared["handler"] == {
        "name": memory.HandlerUnansweredLoadRead.__name__,
        "module": memory.__name__,
    }
    assert declared["factory"] == (
        f"{memory.__name__}:{memory.HandlerUnansweredLoadRead.__name__}"
    )
