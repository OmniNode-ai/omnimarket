# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Both cloud writers count a run at the price in the table (OMN-26688 AC20).

The two events of a run come from the code that sends them. They go through the real
writer of the delegation record and the real writer of the savings, on a real Postgres
with the shipped SQL. The table is read as ``omninode_runtime``, the role of the cloud.
The tests start a server of their own in Docker, whose address is in
``INTEGRATION_POSTGRES_DSN``; without the command docker this whole file is skipped.

Failure modes, listed before the tests. "Guard" passes on the code before the change too:
  C1  the delegation record is counted at a fixed price although the table states another,
      or at the price that another provider states for the same model name
  C2  the same for the saving, so that cost and saving of one run do not fit together
  C3  no table, an empty table or a refused read loses the run, or nobody is told; or a run
      that no price list prices asks the table too
  C3b a table that does not answer holds up the record for as long as the connection allows
  C3c a server that takes the connection and then says nothing holds up the record without
      an end, or the connection is not given back when the server speaks again
  C3e a read that was given up keeps its connection, so that the writer, which closes its
      pools after a connection error, never ends closing them
  C3f a read that was given up cuts, later, the connection that another statement has got
      in its place
  C3g reads that were given up go on waiting on the server while the table is locked
  C3d a run that is ended from outside leaves its read behind, or goes on when its
      connection is lost at the same moment
  C4  a price of 25 hours is used without its date, or one of the writers does not say it
  C5  guard: the second event of a stored run counts the run again at a newer price
  C6  guard: the charge that the provider states no longer comes first
  C7  the table takes the place of the whole cost that a failed run states
  P2  one price without the other is read as the price
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import asyncpg
import pytest

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.handlers import handler_provider_price_lists, model_catalog
from omnimarket.handlers.routing import byok_provider_backends
from omnimarket.handlers.routing.byok_provider_backends import (
    resolve_byok_provider_backend,
)
from omnimarket.nodes.node_model_setup_effect.container.container_provider_price_lists import (
    PROVIDER_PRICE_LISTS,
)
from omnimarket.nodes.node_projection_delegation.handlers.handler_delegation import (
    DelegationProjectionRunner,
)
from omnimarket.projection.runner import MessageMeta
from omnimarket.projection.tenant_isolation import HOUSE_TENANT_UUID
from tests.test_omn20303_real_postgres_savings_one_row_per_run import (
    _noop_publish,
    _provisioned_runner,
)
from tests.test_omn20303_real_postgres_savings_one_row_per_run import (
    integration_postgres_dsn as integration_postgres_dsn,
)
from tests.test_omn20303_real_postgres_savings_one_row_per_run import (
    local_postgres as local_postgres,
)
from tests.test_omn20303_real_postgres_savings_one_row_per_run import (
    postgres as postgres,
)
from tests.unit.routing.test_omn26688_live_prices import LISTED, write_artifact
from tests.unit.routing.test_omn26688_unknown_cost_saves_nothing import (
    CHARGE,
    EARLIER,
    FIRST,
    HOUSE,
    SECOND,
    TOKENS,
    UNPRICED,
    Call,
    Run,
    _first_event,
    _says_zero,
    _second_event,
    failed_event,
)

_MIGRATIONS = (
    Path(__file__).resolve().parents[1]
    / "src/omnimarket/nodes/node_provider_price_refresh_effect/migrations"
)
_TABLE = "provider_price_lists"
_MODEL = "a-model-of-three-lists"
#: A fixed price of every model. No list states it.
_FIXED = (Decimal(1), Decimal(1))

Prices = tuple[str | None, str | None] | tuple[Decimal, Decimal]


def _cost(prices: Prices) -> Decimal:
    price_in, price_out = (Decimal(str(price)) for price in prices)
    return (TOKENS[0] * price_in + TOKENS[1] * price_out) / 1_000_000


def _call(provider: str, model: str = _MODEL, *, says_zero: bool = False) -> Call:
    backend = resolve_byok_provider_backend(provider)
    assert backend is not None
    return Call(
        model,
        endpoint=backend.endpoint_url,
        backend=backend.backend_id,
        says_zero=says_zero,
    )


def _run(*calls: Call) -> Run:
    """A run whose events state no cost: only a price list knows it."""
    return Run(calls, None, change=_says_zero)


@dataclass
class _Cloud:
    """Both writers over one database."""

    delegation: Any
    savings: Any
    conn: asyncpg.Connection
    prices: AsyncpgAdapter

    async def play(self, topic: str, event: dict[str, Any]) -> str:
        """Send one event to both writers, and name its run."""
        correlation = str(event["correlation_id"])
        meta = MessageMeta(topic=topic, partition=0, offset=0, fallback_id=correlation)
        payload = {**event, "tenant_id": str(HOUSE_TENANT_UUID)}
        for writer in (self.delegation, self.savings):
            done = await writer.project_event(topic, dict(payload), meta)
            assert done
        return correlation

    async def costs(self, correlation: str) -> tuple[Decimal | None, Decimal | None]:
        """What the delegation record and the savings record say that the run cost."""
        recorded = await self.conn.fetchval(
            "SELECT cost_usd FROM delegation_events WHERE correlation_id = $1",
            correlation,
        )
        saved = await self.conn.fetchval(
            "SELECT local_cost_usd FROM savings_estimates WHERE session_id = $1",
            correlation,
        )
        return recorded, saved

    async def state(
        self, provider: str, model: str, prices: Prices, read_at: datetime
    ) -> None:
        price_in, price_out = (
            None if price is None else Decimal(str(price)) for price in prices
        )
        await self.conn.execute(
            f"INSERT INTO omninode_internal.{_TABLE} (provider, model_id,"
            " input_usd_per_million, output_usd_per_million, read_at)"
            " VALUES ($1, $2, $3, $4, $5) ON CONFLICT (provider, model_id) DO UPDATE"
            " SET input_usd_per_million = EXCLUDED.input_usd_per_million,"
            " output_usd_per_million = EXCLUDED.output_usd_per_million,"
            " read_at = EXCLUDED.read_at",
            provider,
            model,
            price_in,
            price_out,
            read_at,
        )

    async def state_all(self, read_at: datetime) -> None:
        for provider, prices in LISTED.items():
            await self.state(provider, _MODEL, prices, read_at)


@asynccontextmanager
async def _cloud(dsn: str, *, migrations: int = 2) -> AsyncIterator[_Cloud]:
    """The writers, and the table as far as the first ``migrations`` files make it."""
    files = sorted(_MIGRATIONS.glob("*.sql"))
    assert len(files) == 2
    async with _provisioned_runner(dsn) as (savings, conn):
        await conn.execute(
            "CREATE TABLE tenant_registry_mirror "
            "(tenant_slug text PRIMARY KEY, tenant_uuid uuid UNIQUE NOT NULL)"
        )
        await conn.execute(
            "INSERT INTO tenant_registry_mirror VALUES ($1, $2)",
            "table-prices-test",
            HOUSE_TENANT_UUID,
        )
        await conn.execute(
            "DO $$ BEGIN CREATE ROLE omninode_runtime NOLOGIN;"
            " EXCEPTION WHEN duplicate_object THEN NULL; END $$"
        )
        # The server is one for the whole file, and an earlier test left its table.
        await conn.execute(f"DROP TABLE IF EXISTS omninode_internal.{_TABLE}")
        for path in files[:migrations]:
            await conn.execute(path.read_text(encoding="utf-8"))
        prices = AsyncpgAdapter(dsn=dsn)
        prices._pool = await asyncpg.create_pool(
            dsn, min_size=1, max_size=1, server_settings={"role": "omninode_runtime"}
        )
        tenant_db = savings.db

        def db_for(table: str, *, operation: str = "write") -> AsyncpgAdapter:
            if table != _TABLE:
                return tenant_db
            assert operation == "read"
            return prices

        delegation = DelegationProjectionRunner(publish_fn=_noop_publish)
        delegation._db = tenant_db
        for runner in (delegation, savings):
            vars(runner)["db_for"] = db_for
        try:
            yield _Cloud(delegation, savings, conn, prices)
        finally:
            await prices.close()


@pytest.fixture(autouse=True)
def _present_prices(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No list is kept on this computer, and every model has one fixed price."""
    monkeypatch.setattr(model_catalog, "_onex_home", lambda: tmp_path)
    monkeypatch.setattr(
        byok_provider_backends, "byok_declared_price_per_1m", lambda *_: _FIXED
    )


def _wait_for_the_table(monkeypatch: pytest.MonkeyPatch, seconds: float) -> None:
    settings = {**handler_provider_price_lists._settings(), "table_seconds": seconds}
    monkeypatch.setattr(handler_provider_price_lists, "_settings", lambda: settings)


def _named_sources(caplog: pytest.LogCaptureFixture) -> dict[str, set[str]]:
    """The price sources that each writer named, with the time of the list."""
    starts = {"record": "BYOK call priced: ", "saving": "Saving priced: "}
    return {
        writer: {
            message.partition("price_source=")[2]
            for message in caplog.messages
            if message.startswith(start)
        }
        for writer, start in starts.items()
    }


def _warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno == logging.WARNING and _TABLE in record.getMessage()
    ]


@pytest.mark.integration
async def test_both_writers_count_a_run_at_the_price_in_the_table(
    integration_postgres_dsn: str, caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    """C1, C2, P2. Each run is told by its first event, by its second, and by both."""
    now = datetime.now(UTC)
    runs = {
        provider: (_run(_call(provider)), _cost(prices))
        for provider, prices in LISTED.items()
    }
    runs["a stated 0"] = _run(_call("opencode", "free")), Decimal(0)
    runs["half a price"] = _run(_call("opencode", "half")), _cost(_FIXED)
    runs["not in the list"] = _run(_call("opencode", "unlisted")), _cost(_FIXED)
    runs["two providers"] = (
        _run(_call("openrouter", says_zero=True), _call("opencode-go")),
        _cost(LISTED["openrouter"]) + _cost(LISTED["opencode-go"]),
    )
    orders = {"first": (FIRST,), "second": (SECOND,), "both": (FIRST, SECOND)}
    expected: dict[tuple[str, str], tuple[Decimal, Decimal]] = {}
    found: dict[tuple[str, str], tuple[Decimal | None, Decimal | None]] = {}
    async with _cloud(integration_postgres_dsn) as cloud:
        await cloud.state_all(now)
        await cloud.state("opencode", "free", ("0", "0"), now)
        await cloud.state("opencode", "half", ("3", None), now)
        with caplog.at_level(logging.INFO):
            for name, (run, cost) in runs.items():
                for order, topics in orders.items():
                    if name == "two providers" and order == "second":
                        continue  # the second event has no tokens for an earlier call
                    first = _first_event(run)
                    events = {FIRST: first, SECOND: _second_event(first)}
                    for topic in topics:
                        correlation = await cloud.play(topic, events[topic])
                    expected[name, order] = (cost, cost)
                    found[name, order] = await cloud.costs(correlation)
    assert found == expected
    assert _warnings(caplog) == []
    sources = _named_sources(caplog)
    read = f"price_read_at={now.isoformat()}"
    for provider in LISTED:
        assert f"{provider} {read}" in sources["record"]
        assert f"{provider} {read}" in sources["saving"]
    write_artifact(
        tmp_path,
        "the two cloud writers",
        {
            provider: {
                "listed_usd_per_1m": prices,
                "fixed_usd_per_1m": [str(price) for price in _FIXED],
                "cost_usd": str(found[provider, "both"][0]),
                "cost_in_the_saving_usd": str(found[provider, "both"][1]),
                "source_and_date": f"{provider} {read}",
            }
            for provider, prices in LISTED.items()
        },
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("migrations", "why"),
    [(0, "UndefinedTableError"), (1, "InsufficientPrivilegeError"), (2, "it is empty")],
    ids=["no table", "no right", "an empty table"],
)
async def test_without_the_table_a_run_is_recorded_at_the_present_price(
    integration_postgres_dsn: str,
    caplog: pytest.LogCaptureFixture,
    migrations: int,
    why: str,
) -> None:
    """C3. Each writer says it once for each event, and not for a run of the house."""
    async with _cloud(integration_postgres_dsn, migrations=migrations) as cloud:
        house = await cloud.play(FIRST, _first_event(_run(HOUSE)))
        assert await cloud.costs(house) == (0, 0)
        assert _warnings(caplog) == []
        first = _first_event(_run(_call("openrouter")))
        for topic, event in ((FIRST, first), (SECOND, _second_event(first))):
            caplog.clear()
            correlation = await cloud.play(topic, event)
            assert await cloud.costs(correlation) == (_cost(_FIXED), _cost(_FIXED))
            said = _warnings(caplog)
            # The first event has already said what the run cost: the delegation
            # writer does not ask for a price at the second one.
            assert len(said) == (2 if topic == FIRST else 1)
            assert all(f"({why})" in one for one in said)


async def _no_read_waits_on_the_server(conn: asyncpg.Connection) -> None:
    for _ in range(50):
        waiting = await conn.fetchval(
            "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
            " AND datname = current_database() AND strpos(query, $1) > 0",
            _TABLE,
        )
        if not waiting:
            return
        await asyncio.sleep(0.1)
    pytest.fail(f"{waiting} reads that were given up still wait on the server")


@pytest.mark.integration
async def test_a_table_that_does_not_answer_holds_up_no_run(
    integration_postgres_dsn: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C3b, C3g. Another session holds the table; later the next run uses it again."""
    _wait_for_the_table(monkeypatch, 0.5)
    cost = _cost(LISTED["openrouter"])
    async with _cloud(integration_postgres_dsn) as cloud:
        await cloud.state_all(datetime.now(UTC))
        other = await asyncpg.connect(integration_postgres_dsn)
        try:
            async with other.transaction():
                await other.execute(
                    f"LOCK TABLE omninode_internal.{_TABLE} IN ACCESS EXCLUSIVE MODE"
                )
                started = time.monotonic()
                run = _first_event(_run(_call("openrouter")))
                correlation = await cloud.play(FIRST, run)
                assert time.monotonic() - started < 10
                assert await cloud.costs(correlation) == (_cost(_FIXED), _cost(_FIXED))
                await _no_read_waits_on_the_server(cloud.conn)
        finally:
            await other.close()
        assert ["(TimeoutError)" in one for one in _warnings(caplog)] == [True, True]
        later = await cloud.play(FIRST, _first_event(_run(_call("openrouter"))))
        assert await cloud.costs(later) == (cost, cost)


@asynccontextmanager
async def _relay(
    server: tuple[str, int] | str,
) -> AsyncIterator[tuple[int, asyncio.Event, Callable[[], None]]]:
    """A stand-in for the server, at a port of its own. It takes every connection, and says
    something only while the event is set. The call that comes with it cuts them all."""
    speaks = asyncio.Event()
    speaks.set()
    writers: list[asyncio.StreamWriter] = []

    async def pass_on(
        source: asyncio.StreamReader, target: asyncio.StreamWriter
    ) -> None:
        while data := await source.read(65536):
            await speaks.wait()
            target.write(data)
        target.close()

    async def take(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)
        await speaks.wait()
        behind, to_server = await (
            asyncio.open_unix_connection(server)
            if isinstance(server, str)
            else asyncio.open_connection(*server)
        )
        writers.append(to_server)
        await asyncio.gather(
            pass_on(reader, to_server), pass_on(behind, writer), return_exceptions=True
        )

    def cut() -> None:
        while writers:
            writers.pop().transport.abort()

    relay = await asyncio.start_server(take, "127.0.0.1", 0)
    try:
        yield relay.sockets[0].getsockname()[1], speaks, cut
    finally:
        speaks.set()
        cut()
        relay.close()


@asynccontextmanager
async def _silent_cloud(
    dsn: str,
) -> AsyncIterator[tuple[_Cloud, asyncio.Event, Callable[[], None]]]:
    """The writers with one connection for prices, whose server says nothing until the
    event is set."""
    async with _cloud(dsn) as cloud, _relay(cloud.conn._addr) as (port, speaks, cut):
        await cloud.state_all(datetime.now(UTC))
        await cloud.prices.close()
        cloud.prices._pool = await asyncpg.create_pool(
            dsn,
            host="127.0.0.1",
            port=port,
            min_size=1,
            max_size=1,
            server_settings={"role": "omninode_runtime"},
        )
        speaks.clear()
        yield cloud, speaks, cut


@pytest.mark.integration
async def test_a_silent_server_holds_up_no_run(
    integration_postgres_dsn: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """C3c. Two runs in a row are recorded, and a later one reads the table again."""
    _wait_for_the_table(monkeypatch, 0.5)
    listed, fixed = _cost(LISTED["openrouter"]), _cost(_FIXED)
    async with _silent_cloud(integration_postgres_dsn) as (cloud, speaks, _):
        for _ in range(2):
            run = _first_event(_run(_call("openrouter")))
            played = asyncio.ensure_future(cloud.play(FIRST, run))
            await asyncio.wait({played}, timeout=10)
            assert played.done(), "the run still waits for the silent server"
            assert await cloud.costs(played.result()) == (fixed, fixed)
        assert ["(TimeoutError)" in one for one in _warnings(caplog)] == [True] * 4
        speaks.set()
        later = await cloud.play(FIRST, _first_event(_run(_call("openrouter"))))
        assert await cloud.costs(later) == (listed, listed)


@pytest.mark.integration
@pytest.mark.parametrize("answers", [False, True], ids=["no answer", "an answer"])
async def test_after_a_silent_read_the_writer_can_close_its_pools(
    integration_postgres_dsn: str, monkeypatch: pytest.MonkeyPatch, answers: bool
) -> None:
    """C3e. The server is still silent while the pool is closed. It has said nothing at
    all, or it has answered and goes silent while the connection is given back."""
    _wait_for_the_table(monkeypatch, 0.5)
    async with _silent_cloud(integration_postgres_dsn) as (cloud, speaks, _):

        async def go_silent(connection: asyncpg.Connection) -> None:
            speaks.clear()
            await connection.execute("SELECT 1")

        if answers:
            speaks.set()
            cloud.prices.pool._reset = go_silent
        await cloud.play(FIRST, _first_event(_run(_call("openrouter"))))
        assert not speaks.is_set()
        closing = asyncio.ensure_future(cloud.prices.close())
        done, _pending = await asyncio.wait({closing}, timeout=10)
        closing.cancel()
        assert done, "the read that was given up still holds its connection"
        await closing


@pytest.mark.integration
async def test_a_read_that_was_given_up_disturbs_no_later_statement(
    integration_postgres_dsn: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """C3f. The connection is really lost just after the read was given up, and the
    server is back at once."""
    _wait_for_the_table(monkeypatch, 0.5)
    called = _call("openrouter")
    async with _silent_cloud(integration_postgres_dsn) as (cloud, speaks, cut):
        read = asyncio.ensure_future(
            PROVIDER_PRICE_LISTS.prices_in_table(
                lambda price: price(backend_id=called.backend, model_name=called.model),
                cloud.prices,
            )
        )
        await asyncio.sleep(0.7)
        cut()
        speaks.set()
        assert await cloud.prices.fetchval("SELECT 1 FROM pg_sleep(1.5)") == 1
        assert await read is None


async def test_a_run_that_is_ended_from_outside_ends_its_read() -> None:
    """C3d. Its connection is lost at the same moment."""
    called = _call("openrouter")
    begun, ended = asyncio.Event(), asyncio.Event()

    class _Database:
        @property
        def pool(self) -> _Database:
            return self

        @asynccontextmanager
        async def acquire(self, **_: object) -> AsyncIterator[_Database]:
            yield self

        async def execute(self, *_: object) -> None:
            """The time limit of the query."""

        async def fetch(self, *_: object) -> list[dict[str, Any]]:
            begun.set()
            try:
                await asyncio.Event().wait()
            finally:
                ended.set()
            return []

        def terminate(self) -> None:
            raise asyncpg.InterfaceError("the connection was lost at the same moment")

    run = asyncio.ensure_future(
        PROVIDER_PRICE_LISTS.prices_in_table(
            lambda price: price(backend_id=called.backend, model_name=called.model),
            _Database(),
        )
    )
    await asyncio.wait_for(begun.wait(), 5)
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    await asyncio.wait_for(ended.wait(), 5)


@pytest.mark.integration
async def test_an_old_price_is_named_with_its_date(
    integration_postgres_dsn: str, caplog: pytest.LogCaptureFixture
) -> None:
    """C4."""
    read_at = datetime.now(UTC) - timedelta(hours=25)
    async with _cloud(integration_postgres_dsn) as cloud:
        await cloud.state_all(read_at)
        with caplog.at_level(logging.INFO):
            correlation = await cloud.play(FIRST, _first_event(_run(_call("opencode"))))
        cost = _cost(LISTED["opencode"])
        assert await cloud.costs(correlation) == (cost, cost)
    dated = (
        f"opencode, price of {read_at.date().isoformat()}"
        f" price_read_at={read_at.isoformat()}"
    )
    assert _named_sources(caplog) == {"record": {dated}, "saving": {dated}}


@pytest.mark.integration
async def test_a_stored_run_keeps_its_cost_when_the_price_changes(
    integration_postgres_dsn: str,
) -> None:
    """C5, guard: the list is renewed between the two events of a run."""
    now = datetime.now(UTC)
    first = _first_event(_run(_call("opencode")))
    async with _cloud(integration_postgres_dsn) as cloud:
        await cloud.state_all(now)
        await cloud.play(FIRST, first)
        await cloud.state("opencode", _MODEL, ("3", "3"), now)
        correlation = await cloud.play(SECOND, _second_event(first))
        recorded, saved = await cloud.costs(correlation)
    assert recorded == _cost(LISTED["opencode"])
    # A known limit: the saving is counted at its last event, at the price of then.
    assert saved == _cost(("3", "3"))


@pytest.mark.integration
async def test_the_charge_that_the_provider_states_comes_first(
    integration_postgres_dsn: str, caplog: pytest.LogCaptureFixture
) -> None:
    """C6, guard. The table states another price for the same model."""
    charged = _call("openrouter", UNPRICED.model)
    first = _first_event(Run((charged,), float(CHARGE), charged=True))
    assert first["final_attempt_cost"] == float(CHARGE)
    async with _cloud(integration_postgres_dsn) as cloud:
        await cloud.state("openrouter", charged.model, ("9", "9"), datetime.now(UTC))
        with caplog.at_level(logging.INFO):
            for topic, event in ((FIRST, first), (SECOND, _second_event(first))):
                correlation = await cloud.play(topic, event)
                assert await cloud.costs(correlation) == (CHARGE, CHARGE)
    assert _named_sources(caplog) == {"record": set(), "saving": set()}


@pytest.mark.integration
@pytest.mark.parametrize(
    ("charge", "earlier"),
    [(CHARGE, 0.0), (CHARGE, EARLIER), (None, EARLIER)],
    ids=["one call", "an earlier call", "the last call states nothing"],
)
async def test_a_failed_run_keeps_the_cost_that_it_states(
    integration_postgres_dsn: str,
    caplog: pytest.LogCaptureFixture,
    charge: Decimal | None,
    earlier: float,
) -> None:
    """C7. Only the price of a call that states no charge comes from the table, and the
    log line of the record then names the list as its source."""
    now = datetime.now(UTC)
    first = failed_event(charge=charge, earlier=earlier)
    second = _second_event(first, status="failed", quality_gate_passed=False)
    last = _cost(("9", "9")) if charge is None else charge
    async with _cloud(integration_postgres_dsn) as cloud:
        await cloud.state("openrouter", UNPRICED.model, ("9", "9"), now)
        with caplog.at_level(logging.INFO):
            for topic, event in ((FIRST, first), (SECOND, second)):
                failed = topic.replace("completed", "failed")
                recorded, saved = await cloud.costs(await cloud.play(failed, event))
                assert recorded == last + Decimal(str(earlier))
                assert saved is None
    listed = (
        {f"openrouter price_read_at={now.isoformat()}"} if charge is None else set()
    )
    assert _named_sources(caplog)["record"] == listed
