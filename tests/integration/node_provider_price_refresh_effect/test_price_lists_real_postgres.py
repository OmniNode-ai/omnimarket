# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The price lists in a real database, with the shipped SQL (OMN-26688 AC20).

The node's own two migrations are applied to an empty database, and the node connects as
``omninode_runtime``, the role that it has in the cloud.

Failure modes, listed before the tests:
  D1  the node may not write or read the table with the rights that the migrations give
  D2  a price arrives changed, because a float went to the database
  D3  the same model name of two providers is one row, or a renewed list adds rows
  D4  a model that left the list loses its price or its old time
  D5  one provider's list that the database refuses costs the others theirs
  D6  the contract asks for a right that a topology file of the runtime does not give
  D7  the refusal of a connection tells the address or the account
  D8  the node does not reach the database that its contract names, or counts a list that
      the database refused as kept
  D9  the cloud's secret store does not name the address, and the node finds none; its
      server is silent, and the node waits without an end; or it raises an error of
      another kind, and the read is lost without a word
  D10 a server that says nothing after the login holds the node without an end
  D11 the alarm for a stopped timer asks the table for something that it does not have
  D12 a long list is lost although the database answers, only slowly
  D13 guard: a model that a list names twice costs the whole list
  D14 the computer has no free handle or thread, and the read is lost without a word
"""

from __future__ import annotations

import os
import socket
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg2
import pytest
import yaml
from omnibase_infra.errors import InfraUnavailableError
from omnibase_infra.runtime.models.model_runtime_tick import ModelRuntimeTick
from omnibase_infra.topology import load_topology_profile
from omnibase_infra.topology.application_database import SUPPORTED_TOPOLOGY_PROFILES
from omnibase_infra.validation.omninode_internal_live_acl import declared_acl

from omnimarket.handlers.routing import byok_model_discovery
from omnimarket.inference.secret_store_resolver import (
    clear_secret_store_resolver_cache,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.freshness_reader import (
    PostgresFreshnessReader,
)
from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.load_freshness_config import (
    load_freshness_config,
)
from omnimarket.nodes.node_provider_price_refresh_effect.handlers import (
    handler_provider_price_store,
)
from omnimarket.nodes.node_provider_price_refresh_effect.handlers.handler_provider_price_refresh import (
    HandlerProviderPriceRefresh,
)
from omnimarket.nodes.node_provider_price_refresh_effect.handlers.handler_provider_price_store import (
    HandlerProviderPriceStore,
)
from omnimarket.nodes.node_provider_price_refresh_effect.models import (
    ModelProviderListedPrice,
    ModelProviderPriceStoreRequest,
)
from tests.test_omn15359_ac3_replay_real_postgres import (
    local_postgres as local_postgres,  # registered as a pytest fixture
)

pytestmark = pytest.mark.integration

_NODE = (
    Path(__file__).resolve().parents[3]
    / "src/omnimarket/nodes/node_provider_price_refresh_effect"
)
_ENV = "OMNINODE_INTERNAL_DB_URL"
_MONDAY = datetime(2026, 12, 28, 6, tzinfo=UTC)
_TUESDAY = _MONDAY + timedelta(days=1)


@pytest.fixture
def server(request: pytest.FixtureRequest) -> str:
    """CI's INTEGRATION_POSTGRES_* server when set, else a disposable local one."""
    password = os.environ.get("INTEGRATION_POSTGRES_PASSWORD")
    if password:
        host = os.environ.get("INTEGRATION_POSTGRES_HOST", "localhost")
        port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
        user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
        return f"host={host} port={port} user={user} password={password}"
    pg = request.getfixturevalue("local_postgres")[0]
    return f"host={pg.host} user=postgres"


def _run(dsn: str, *statements: str) -> list[tuple[Any, ...]]:
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            for statement in statements:
                cur.execute(statement)
            return cur.fetchall() if cur.description else []
    finally:
        conn.close()


@pytest.fixture
def database(server: str) -> Iterator[str]:
    """An empty database of its own, with the schema and the role that the cloud has."""
    name = f"omn26688_{uuid.uuid4().hex[:12]}"
    _run(f"{server} dbname=postgres", f'CREATE DATABASE "{name}"')
    dsn = f"{server} dbname={name}"
    try:
        _run(
            dsn,
            "CREATE SCHEMA omninode_internal",
            "DO $$ BEGIN CREATE ROLE omninode_runtime NOLOGIN;"
            " EXCEPTION WHEN duplicate_object THEN NULL; END $$",
        )
        yield dsn
    finally:
        _run(f"{server} dbname=postgres", f'DROP DATABASE "{name}" WITH (FORCE)')


def _migrate(dsn: str, count: int = 2) -> None:
    files = sorted((_NODE / "migrations").glob("*.sql"))
    assert len(files) == 2
    _run(dsn, *(path.read_text(encoding="utf-8") for path in files[:count]))


class _Store:
    """The two questions to the node's store, in short."""

    def newest_reads(self, now: datetime = _MONDAY) -> dict[str, datetime]:
        request = ModelProviderPriceStoreRequest(read_at=now)
        result = HandlerProviderPriceStore().handle(request)
        assert result.refused == {}
        return result.newest_reads

    def write(
        self, lists: dict[str, list[ModelProviderListedPrice]], read_at: datetime
    ) -> dict[str, str]:
        request = ModelProviderPriceStoreRequest(
            read_at=read_at, lists={name: tuple(rows) for name, rows in lists.items()}
        )
        return HandlerProviderPriceStore().handle(request).refused


def _refusal() -> dict[str, str]:
    request = ModelProviderPriceStoreRequest(read_at=_MONDAY)
    return HandlerProviderPriceStore().handle(request).refused


@pytest.fixture
def store(database: str, monkeypatch: pytest.MonkeyPatch) -> _Store:
    """The node's own store, connected as the runtime's role."""
    monkeypatch.setenv(_ENV, f"{database} options='-c role=omninode_runtime'")
    return _Store()


def _price(
    model: str, price_in: str | None, price_out: str | None, tokens: int | None = None
) -> ModelProviderListedPrice:
    return ModelProviderListedPrice(
        model_id=model,
        input_usd_per_million=None if price_in is None else Decimal(price_in),
        output_usd_per_million=None if price_out is None else Decimal(price_out),
        context_tokens=tokens,
    )


def _stored(dsn: str) -> list[tuple[Any, ...]]:
    return _run(
        dsn,
        "SELECT provider, model_id, input_usd_per_million, output_usd_per_million,"
        " context_tokens, read_at FROM omninode_internal.provider_price_lists"
        " ORDER BY provider, model_id",
    )


def test_the_runtime_role_writes_renews_and_dates_the_lists(
    database: str, store: _Store
) -> None:
    """D1 to D4, on two reads a day apart; the second no longer names ``gone``."""
    _migrate(database)
    assert store.newest_reads() == {}
    first = {
        "openrouter": [_price("m", "0.06", "1.96", 262144), _price("gone", "1", "2")],
        "opencode": [_price("m", "0.1", None)],
    }
    refused_first = store.write(first, _MONDAY)
    refused_second = store.write({"openrouter": [_price("m", "0.05", "1.9")]}, _TUESDAY)
    assert (refused_first, refused_second) == ({}, {})
    assert _stored(database) == [
        ("opencode", "m", Decimal("0.1"), None, None, _MONDAY),
        ("openrouter", "gone", Decimal(1), Decimal(2), None, _MONDAY),
        ("openrouter", "m", Decimal("0.05"), Decimal("1.9"), None, _TUESDAY),
    ]
    assert store.newest_reads(_TUESDAY) == {"openrouter": _TUESDAY, "opencode": _MONDAY}
    # A time that is still to come was written while a clock was ahead.
    assert store.newest_reads(_MONDAY) == {"openrouter": _MONDAY, "opencode": _MONDAY}


def test_a_list_that_the_database_refuses_costs_no_other_list(
    database: str, store: _Store
) -> None:
    """D5: the refused list is not stored in part either."""
    _migrate(database)
    lists = {
        "openrouter": [_price("good", "1", "2"), _price("bad", "-1", "2")],
        "opencode": [_price("m", "1", "2")],
    }
    refused = store.write(lists, _MONDAY)
    assert refused == {"openrouter": "CheckViolation"}
    assert [row[:2] for row in _stored(database)] == [("opencode", "m")]


@pytest.mark.usefixtures("store")
def test_a_tick_fills_the_table_and_names_the_list_that_it_refused(
    database: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D8: tick, public lists, real table. One list states a size that no column holds."""
    _migrate(database)

    def answer(*, url: str, **_: Any) -> dict[str, Any]:
        size = 10**30 if url.startswith("https://openrouter.ai/") else 1000
        return {"data": [{"id": "m", "type": "chat", "context_length": size}]}

    monkeypatch.setattr(byok_model_discovery, "get_models_json", answer)
    run = HandlerProviderPriceRefresh().handle(
        ModelRuntimeTick(
            now=_MONDAY,
            tick_id=uuid.uuid4(),
            sequence_number=1,
            scheduled_at=_MONDAY,
            correlation_id=uuid.uuid4(),
            scheduler_id="price-refresh-test",
            tick_interval_ms=1000,
        )
    )
    assert run is not None
    assert (run.outcome, run.detail) == (
        "failed",
        "openrouter: NumericValueOutOfRange",
    )
    assert [row[:2] for row in _stored(database)] == [
        ("opencode", "m"),
        ("opencode-go", "m"),
    ]


def test_without_the_rights_the_node_is_refused(database: str, store: _Store) -> None:
    """D1, the other way round: only the second migration gives the rights."""
    _migrate(database, count=1)
    assert _refusal() == {"database": "InsufficientPrivilege"}
    refused = store.write({"opencode": [_price("m", "1", "2")]}, _MONDAY)
    assert refused == {"opencode": "InsufficientPrivilege"}


def test_no_address_of_the_database_is_a_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(_ENV, raising=False)
    assert _refusal() == {"database": f"{_ENV} is not set"}


def test_a_refused_connection_does_not_tell_the_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """D7."""
    monkeypatch.setenv(_ENV, "host=127.0.0.1 port=1 user=somebody password=secret")
    assert _refusal() == {"database": "OperationalError"}


@pytest.mark.parametrize("profile", sorted(SUPPORTED_TOPOLOGY_PROFILES))
def test_every_topology_file_gives_what_the_contract_asks_for(profile: str) -> None:
    """D6: the runtime does not compare the two for a node of this form."""
    contract = yaml.safe_load((_NODE / "contract.yaml").read_text(encoding="utf-8"))
    [table] = contract["db_io"]["db_tables"]
    assert (table["schema"], table["access"]) == ("omninode_internal", "read_write")
    declared = {
        (principal, privilege)
        for principal, relation, privilege in declared_acl(
            load_topology_profile(profile)
        ).table_grants
        if relation == table["name"]
    }
    asked = {"SELECT", "INSERT", "UPDATE"}
    assert declared == {("omninode_runtime", privilege) for privilege in asked}


@pytest.mark.parametrize("server_answers", [True, False])
def test_the_address_is_found_beside_the_clouds_secret_store(
    store: _Store,
    database: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    server_answers: bool,
) -> None:
    """D9. The store that names other secrets asks a server for them at its start."""
    _migrate(database)
    config = tmp_path / "secret_resolver.yaml"
    source = "{source_type: env, source_path: OTHER}"
    if not server_answers:
        source = "{source_type: infisical, source_path: /dev/runtime/TENANT_DB_URL}"
        monkeypatch.setattr(handler_provider_price_store, "_SECONDS", 2)
    config.write_text(
        "enable_convention_fallback: false\n"
        "mappings:\n"
        f"- {{logical_name: database.tenant_projection.dsn, source: {source}}}\n"
    )
    monkeypatch.delenv("ONEX_SECRET_RESOLVER_CONFIG_JSON", raising=False)
    monkeypatch.setenv("ONEX_SECRET_RESOLVER_CONFIG_PATH", str(config))
    answers: list[dict[str, str]] = []
    clear_secret_store_resolver_cache()
    try:
        with socket.create_server(("127.0.0.1", 0)) as silent:
            address = f"http://127.0.0.1:{silent.getsockname()[1]}"
            monkeypatch.setenv("INFISICAL_ADDR", address)
            monkeypatch.setenv("INFISICAL_CLIENT_ID", "test-client")
            monkeypatch.setenv("INFISICAL_CLIENT_SECRET", "test-value")
            monkeypatch.setenv("INFISICAL_PROJECT_ID", str(uuid.uuid4()))
            monkeypatch.setenv("INFISICAL_ENVIRONMENT_SLUG", "dev")
            call = threading.Thread(
                target=lambda: answers.append(_refusal()), daemon=True
            )
            call.start()
            call.join(timeout=20)
            assert not call.is_alive(), "the node waits for the secret store's server"
    finally:
        clear_secret_store_resolver_cache()
    assert answers == [{} if server_answers else {"database": "TimeoutError"}]


def test_an_error_of_the_secret_store_is_a_refusal(
    store: _Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D9. The runtime's own errors are no RuntimeError."""

    def refuse(*_args: object, **_kwargs: object) -> None:
        raise InfraUnavailableError("the address of the secret store")

    monkeypatch.setattr(
        handler_provider_price_store, "resolve_api_key_loop_safe", refuse
    )
    assert _refusal() == {"database": "InfraUnavailableError"}


@contextmanager
def _silent_from(
    word: bytes | None, dsn: str, *, delay: float = 0.0
) -> Iterator[tuple[int, threading.Event]]:
    """A stand-in for the server: its port, and whether it is silent by now. It passes on
    what both sides say, each time after ``delay`` seconds, until ``word`` comes; then it
    says nothing and stays connected."""
    with closing(psycopg2.connect(dsn)) as conn:
        host, port = conn.info.host, conn.info.port
    lines: list[socket.socket] = []
    silent = threading.Event()

    def pass_on(source: socket.socket, target: socket.socket) -> None:
        try:
            while data := source.recv(65536):
                if word and word in data:
                    silent.set()
                    return
                time.sleep(delay)
                target.sendall(data)
        except OSError:
            return

    def take(listener: socket.socket) -> None:
        try:
            while True:
                client, _ = listener.accept()
                if host.startswith("/"):
                    server = socket.socket(socket.AF_UNIX)
                    server.connect(f"{host}/.s.PGSQL.{port}")
                else:
                    server = socket.create_connection((host, port))
                lines.extend((client, server))
                for pair in ((client, server), (server, client)):
                    threading.Thread(target=pass_on, args=pair, daemon=True).start()
        except OSError:
            return

    with socket.create_server(("127.0.0.1", 0)) as listener:
        threading.Thread(target=take, args=(listener,), daemon=True).start()
        try:
            yield listener.getsockname()[1], silent
        finally:
            for line in lines:
                line.close()


@pytest.mark.parametrize(
    ("word", "lists"),
    [
        (b"statement_timeout", False),
        (b"max(read_at)", False),
        (b"INSERT INTO", True),
    ],
    ids=["right after the login", "reading", "writing"],
)
def test_a_server_that_goes_silent_is_given_up(
    database: str, monkeypatch: pytest.MonkeyPatch, word: bytes, lists: bool
) -> None:
    """D10."""
    _migrate(database)
    monkeypatch.setattr(handler_provider_price_store, "_SECONDS", 3)
    rows = {
        "openrouter": (_price("m", "1", "2"),),
        "opencode": (_price("m", "1", "2"),),
    }
    request = ModelProviderPriceStoreRequest(
        read_at=_MONDAY, lists=rows if lists else {}
    )
    answers: list[dict[str, str]] = []
    with _silent_from(word, database) as (port, silent):
        monkeypatch.setenv(_ENV, f"{database} host=127.0.0.1 port={port}")
        call = threading.Thread(
            target=lambda: answers.append(
                HandlerProviderPriceStore().handle(request).refused
            ),
            daemon=True,
        )
        started = time.monotonic()
        call.start()
        call.join(timeout=15)
        waited = time.monotonic() - started
        assert silent.is_set(), "the stand-in was never asked"
        assert not call.is_alive(), "the node still waits for the silent server"
    assert waited < 10
    assert set(answers[0]) == (set(rows) if lists else {"database"})
    assert _stored(database) == []


def test_a_slow_database_keeps_a_long_list(
    database: str, store: _Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D12. The limit is for a server that does not answer, not for the length of a list."""
    _migrate(database)
    monkeypatch.setattr(handler_provider_price_store, "_SECONDS", 3)
    models = [_price(f"m{number}", "1", "2") for number in range(1000)]
    with _silent_from(None, database, delay=0.005) as (port, _):
        monkeypatch.setenv(_ENV, f"{database} host=127.0.0.1 port={port}")
        assert store.write({"openrouter": models}, _MONDAY) == {}
    assert len(_stored(database)) == 1000


def test_a_model_that_a_list_names_twice_costs_nothing(
    database: str, store: _Store
) -> None:
    """D13, guard. The last one counts."""
    _migrate(database)
    twice = [_price("m", "1", "2"), _price("n", "3", "4"), _price("m", "5", "6")]
    assert store.write({"openrouter": twice}, _MONDAY) == {}
    prices = {row[1]: row[2] for row in _stored(database)}
    assert prices == {"m": Decimal(5), "n": Decimal(3)}


@pytest.mark.parametrize(
    ("owner", "name", "error"),
    [
        (os, "dup", OSError("Too many open files")),
        (threading.Timer, "start", RuntimeError("can't start new thread")),
    ],
    ids=["no handle", "no thread"],
)
def test_a_computer_without_room_is_a_refusal(
    database: str,
    store: _Store,
    monkeypatch: pytest.MonkeyPatch,
    owner: Any,
    name: str,
    error: Exception,
) -> None:
    """D14: from the start, and only for the second of two lists."""
    _migrate(database)
    real, room = getattr(owner, name), 0

    def limited(*args: Any) -> Any:
        nonlocal room
        room -= 1
        if room < 0:
            raise error
        return real(*args)

    monkeypatch.setattr(owner, name, limited)
    assert _refusal() == {"database": type(error).__name__}
    lists = {n: [_price("m", "1", "2")] for n in ("openrouter", "opencode")}
    room = 2  # The setting after the login, and the first list.
    assert store.write(lists, _MONDAY) == {"opencode": type(error).__name__}
    assert [row[:2] for row in _stored(database)] == [("openrouter", "m")]


def test_the_alarm_reads_the_newest_time_of_the_table(
    database: str, store: _Store
) -> None:
    """D11. An empty table has no provider, so the alarm stays quiet until the first read."""
    _migrate(database)
    contract = _NODE.parent / "node_projection_freshness_alert_effect/contract.yaml"
    checks = {check.check_id: check for check in load_freshness_config(contract)[2]}
    reader = PostgresFreshnessReader(dsn=os.environ[_ENV], now=lambda: _TUESDAY)
    try:
        empty = reader.read(checks["provider_price_lists"])
        refused = store.write({"openrouter": [_price("m", "1", "2")]}, _MONDAY)
        kept = reader.read(checks["provider_price_lists"])
    finally:
        reader.close()
    assert refused == {}
    assert (empty.supply_newest_at, empty.demand_distinct_active) == (None, 0)
    assert (kept.supply_newest_at, kept.demand_distinct_active) == (_MONDAY, 1)
