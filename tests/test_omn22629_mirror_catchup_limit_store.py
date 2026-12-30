# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-22629: the mirror catch-up limit comes from the settings store.

A delegation record whose tenant row is missing waits until the row is there or
until the stored limit after the event's own time, whichever comes first. A limit
that cannot be read refuses without dead-lettering the record.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import yaml

from omnimarket.handlers import tenant_mirror_catchup_limit as catchup_limit
from omnimarket.handlers.overlay_store import customer_path_settings
from omnimarket.models import tenant_mirror_catchup_policy as catchup_policy
from omnimarket.projection import tenant_registry_resolution as resolution
from omnimarket.projection.error_classification import (
    ProjectionErrorClass,
    classify_projection_error,
)
from omnimarket.projection.tenant_registry_resolution import (
    TenantRegistryResolutionError,
    async_resolve_write_tenant_uuid,
)

pytestmark = pytest.mark.unit

NOW = datetime(2026, 11, 6, 9, 30, 0, tzinfo=UTC)
STORED_LIMIT = 40.0


class _Store:
    def __init__(self, document: Mapping[str, object] | None) -> None:
        self.document = document
        self.reads: list[str] = []

    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        self.reads.append(overlay_id)
        return None if self.document is None else {"document": dict(self.document)}


class _DownStore:
    async def read_current(self, overlay_id: str) -> Mapping[str, object] | None:
        raise ConnectionError("no answer")


class _Clock:
    """A monotonic and wall clock that only a sleep moves."""

    def __init__(self) -> None:
        self.elapsed = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.elapsed

    def utc_now(self) -> datetime:
        return NOW + timedelta(seconds=self.elapsed)

    async def sleep(self, seconds: float) -> None:
        assert len(self.sleeps) < 10_000, "the wait never ended"
        self.sleeps.append(seconds)
        self.elapsed += seconds


class _Db:
    """The mirror: the row appears at ``row_at`` seconds on the clock."""

    def __init__(self, clock: _Clock, tenant: UUID, row_at: float | None) -> None:
        self.clock = clock
        self.tenant = tenant
        self.row_at = row_at

    async def fetchval(self, sql: str, *args: object) -> object:
        if "max(observed_at)" in sql:
            # A quiet registry: the newest observation is two days old.
            return NOW - timedelta(days=2)
        if self.row_at is not None and self.clock.elapsed >= self.row_at:
            return self.tenant
        return None


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Clock]:
    fake = _Clock()
    monkeypatch.setattr(catchup_policy, "utc_now", fake.utc_now)
    monkeypatch.setattr(resolution.time, "monotonic", fake.monotonic)
    monkeypatch.setattr(resolution.asyncio, "sleep", fake.sleep)
    monkeypatch.delenv("TENANT_MIRROR_CATCHUP_EVENT_AGE_LIMIT_SECONDS", raising=False)
    catchup_policy.get_catchup_settings.cache_clear()
    catchup_limit.stored_catchup_limit_seconds.cache_clear()
    yield fake
    catchup_policy.get_catchup_settings.cache_clear()
    catchup_limit.stored_catchup_limit_seconds.cache_clear()


def _declare(monkeypatch: pytest.MonkeyPatch, store: object) -> None:
    monkeypatch.setattr(
        customer_path_settings,
        "declared_store_from_inputs",
        lambda *_: store,
    )


async def _resolve(db: _Db, age_seconds: float) -> str | None:
    return await async_resolve_write_tenant_uuid(
        db, str(db.tenant), event_timestamp=NOW - timedelta(seconds=age_seconds)
    )


@pytest.mark.asyncio
async def test_a_missing_row_is_waited_for_until_it_is_there(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock
) -> None:
    store = _Store({"limit_seconds": STORED_LIMIT})
    _declare(monkeypatch, store)
    db = _Db(clock, uuid4(), row_at=30.0)

    assert await _resolve(db, age_seconds=2) == str(db.tenant)
    assert 30.0 <= clock.elapsed < 31.0
    assert store.reads == [catchup_limit.CATCHUP_LIMIT_OVERLAY_ID]


@pytest.mark.asyncio
async def test_the_wait_ends_at_the_event_time_plus_the_stored_limit(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock
) -> None:
    _declare(monkeypatch, _Store({"limit_seconds": STORED_LIMIT}))
    db = _Db(clock, uuid4(), row_at=None)

    with pytest.raises(TenantRegistryResolutionError) as refused:
        await _resolve(db, age_seconds=15)

    assert clock.elapsed == pytest.approx(STORED_LIMIT - 15)
    message = str(refused.value)
    assert "OMN-22629" in message
    assert "behind" not in message
    assert "watermark" not in message


@pytest.mark.asyncio
async def test_a_burst_from_one_missing_tenant_waits_once(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock
) -> None:
    _declare(monkeypatch, _Store({"limit_seconds": STORED_LIMIT}))
    db = _Db(clock, uuid4(), row_at=None)

    for _ in range(5):
        with pytest.raises(TenantRegistryResolutionError):
            await _resolve(db, age_seconds=0)

    assert clock.elapsed == pytest.approx(STORED_LIMIT)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "store",
    [None, _Store(None), _DownStore(), _Store({"limit": 1}), _Store({})],
    ids=["undeclared", "no-record", "unanswered", "wrong-key", "empty"],
)
async def test_an_unread_limit_refuses_without_dropping_the_record(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock, store: object
) -> None:
    _declare(monkeypatch, store)
    db = _Db(clock, uuid4(), row_at=None)

    with pytest.raises(catchup_limit.TenantMirrorCatchupLimitUnreadError) as refused:
        await _resolve(db, age_seconds=2)

    assert classify_projection_error(refused.value) is ProjectionErrorClass.RECOVERABLE
    assert catchup_limit.CATCHUP_LIMIT_OVERLAY_ID in str(refused.value)
    assert not clock.sleeps


@pytest.mark.asyncio
async def test_a_tenant_the_mirror_holds_needs_no_limit(
    monkeypatch: pytest.MonkeyPatch, clock: _Clock
) -> None:
    _declare(monkeypatch, None)
    db = _Db(clock, uuid4(), row_at=0.0)

    assert await _resolve(db, age_seconds=2) == str(db.tenant)


def test_the_contract_names_the_setting_and_holds_no_value() -> None:
    contract = yaml.safe_load(
        (
            Path(__file__).resolve().parents[1]
            / "src/omnimarket/nodes/node_projection_delegation/contract.yaml"
        ).read_text(encoding="utf-8")
    )
    declared = contract["settings"][catchup_limit.CATCHUP_LIMIT_OVERLAY_ID]

    assert declared["overlay_id"] == catchup_limit.CATCHUP_LIMIT_OVERLAY_ID
    assert declared["unit"] == "seconds after the event time"
    assert declared["model"] == (
        f"{catchup_policy.__name__}.ModelTenantMirrorCatchupLimit"
    )
    assert set(declared) == {"overlay_id", "model", "key", "type", "unit", "meaning"}
    assert declared["key"] == "limit_seconds"
    assert not hasattr(resolution, "MIRROR_CATCHUP_DEADLINE_SECONDS")
