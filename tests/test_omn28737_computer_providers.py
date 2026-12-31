# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28737 AC10: the providers of a signed-in computer, from its report to the stored row.

Failure modes, written before the code:

* F1 a key, an address or a fingerprint is sent, stored or logged.
* F2 another account's computer is changed or read.
* F3 a list that arrives after the sign-out brings the computer back.
* F4 two computers with one name overwrite each other.
* F6 a provider removed in onex stays in the row.
* F7 the table or the right to write it is missing, and the saved keys, which the
  same consumer stores, wait or are lost; or another error is hidden that way.
* F9 a report changes a key or a model order of the cloud.
* F10 a report without an end (too many models, too long a name) is taken.
* F12 a model is named by its file path or by a host, and the folder of a person
  or the name of a machine goes up; or a real model id is refused for its dots.
  A word, a quote or a bracket before it, or a dot after it, hides it from the check.
* F13 one model that may not go up stops the whole list.
* F14 many new computers at one moment pass the largest number of an account.
* F15 a sign-out for a computer that is not there makes a row.
* F16 names of a computer that stopped sending stay in the database for ever.
* F17 the refused event goes to the dead-letter topic with the key that it was refused for.
* F18 a sign-out that arrives after a newer list takes the computer off the page.

The stored row is checked on real Postgres with the migrations of the node.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote_plus
from uuid import uuid4

import asyncpg
import pytest
from pydantic import ValidationError

from omnimarket.adapters.asyncpg_adapter import AsyncpgAdapter
from omnimarket.handlers.delivery_cache import load_contract
from omnimarket.handlers.handler_computer_names import (
    HandlerComputerNames,
    model_to_send,
)
from omnimarket.handlers.routing.byok_provider_backends import model_overlay_section
from omnimarket.models.model_computer_model_name import ModelComputerModelName
from omnimarket.models.model_computer_providers import (
    ModelComputerProvidersReport,
    ModelComputerProvidersReportedEvent,
)
from omnimarket.models.model_provider_name import DECLARED_PROVIDERS
from omnimarket.nodes.node_computer_providers_publish_effect import (
    computer_providers_limits,
    publish_computer_providers,
    publish_computer_signed_out,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers import (
    handler_tenant_credentials_projection as projection,
)
from omnimarket.nodes.node_projection_tenant_credentials.handlers.handler_tenant_credentials_projection import (
    HandlerTenantCredentialsProjectionRunner,
    store_computer_providers,
)
from omnimarket.projection.runner import MessageMeta
from tests import constants
from tests.conftest import _CROSS_NODE_MIGRATION_ROLES
from tests.helpers.isolated_schema_sql import for_isolated_schema
from tests.nodes.scratch_identity_postgres import server_or_scratch_dsn

_REPO = Path(__file__).resolve().parents[1]
TENANT = "5d1f6c1e-0b4a-4c53-8f0e-3b8f1b9a7c01"
OTHER_TENANT = "9c2e7d3f-1a5b-4d64-9a1f-4c9a2c0b8d12"
COMPUTER = "0123456789abcdef0123456789abcdef"
SECOND_COMPUTER = "fedcba9876543210fedcba9876543210"
TOPIC = "onex.evt.omnimarket.computer-providers-reported.v1"
NOW = datetime(2026, 12, 30, 12, 0, tzinfo=UTC)
#: Shaped like a key and made up here; it opens nothing.
PLANTED_KEY = "sk-" + "planted0" * 4
#: Longer than a computer name and a model name may be, and nothing else is wrong with them.
LONG_COMPUTER_NAME = "ab " * 20 + "c"
LONG_MODEL_NAME = "xyz-" * 50 + "x"


def _report(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "computer_name": "My computer",
        "providers": [
            {
                "provider": "local",
                "models": ["house3:8b", "house3.3"],
                "last_test": {"result": "passed", "at": "2026-12-30T11:00:00Z"},
            },
            {"provider": "openrouter", "models": ["vendor/a:free"]},
        ],
    }
    return {**body, **changes}


def _one(provider: dict[str, Any]) -> dict[str, Any]:
    return _report(providers=[provider])


def test_a_plain_report_is_taken_with_its_order() -> None:
    report = ModelComputerProvidersReport.model_validate(_report())
    assert [p.provider for p in report.providers] == ["local", "openrouter"]
    assert report.providers[0].models == ("house3:8b", "house3.3")
    assert report.providers[1].last_test is None


@pytest.mark.parametrize("provider", DECLARED_PROVIDERS)
def test_each_of_the_ten_providers_can_be_reported(provider: str) -> None:
    ModelComputerProvidersReport.model_validate(
        _one({"provider": provider, "models": ["some-model"]})
    )


@pytest.mark.parametrize(
    "body",
    [
        _report(api_key=PLANTED_KEY),
        _report(fingerprint="0a1b2c3d"),
        _one({"provider": "local", "models": [], "base_url": "http://192.0.2.5:8000"}),
        _one({"provider": "openai", "models": [], "fingerprint": "0a1b2c3d"}),
        _one(
            {
                "provider": "local",
                "models": [],
                "last_test": {
                    "result": "failed",
                    "at": "2026-12-30T11:00:00Z",
                    "reason": "http://192.0.2.5:8000 refused",
                },
            }
        ),
        _report(computer_name=PLANTED_KEY),
        _report(computer_name="http://box.home:8000"),
        _report(computer_name="192.0.2.20"),
        _report(computer_name="box.home:8000"),
        _report(computer_name="[fe80::1]"),
        _report(computer_name="   "),
        _report(computer_name=LONG_COMPUTER_NAME),
        _report(computer_name="two\nlines"),
        _one({"provider": "openai", "models": [PLANTED_KEY]}),
        _one({"provider": "local", "models": ["https://192.0.2.5/v1/llama"]}),
        _one({"provider": "local", "models": ["localhost:11434/llama"]}),
        _one({"provider": "local", "models": [LONG_MODEL_NAME]}),
        _one({"provider": "local", "models": [f"m{i}" for i in range(51)]}),
        _one({"provider": "not-a-provider", "models": []}),
        _report(
            providers=[
                {"provider": "local", "models": ["a"]},
                {"provider": "local", "models": ["b"]},
            ]
        ),
    ],
)
def test_f1_f10_what_may_not_go_up_is_refused_and_not_repeated(
    body: dict[str, Any],
) -> None:
    with pytest.raises(ValidationError) as refused:
        ModelComputerProvidersReport.model_validate(body)
    said = str(refused.value)
    for text in (PLANTED_KEY, "192.0.2.5", "192.0.2.20", "box.home"):
        assert text not in said


_NOT_A_NAME = (
    "/srv/models/qwen.gguf",
    "/Users/user/x.gguf",
    "home/alice/models/qwen.gguf",
    "~/models/qwen.gguf",
    "./qwen.gguf",
    "C:\\Users\\alice\\qwen.gguf",
    "D:/models/qwen",
    "nas.local/v1",
    "gpu-box:8000",
    "gpu-box:11434/house3",
    "box.home",
    "server.example.com",
    "server.example.com:8000",
    "Alices-MacBook-Pro.local",
    "fe80::1",
    "2001:db8:0:0:0:0:0:1",
    "alice@mail.example",
    "file:/srv/alice/m",
    "llama (/srv/alice/m)",
    "home/alice/models/house3",
    "Users/alice/house3",
    "~/house3",
    "~alice/models/house3",
    "$HOME/models/x",
    "192.0.2.5.",
    "192\u30020\u30022\u30025",
    "gpu-box:80",
    "gpu-box:443",
    "box.home:house3",
    '"box.home"',
    "http:box",
    "https:/box/v1",
    "0a:1b:2c:3d:4e:5f",
    "BOX.HOME",
    "box.home.",
    "localhost",
    "HTTPS://box",
    "сервер.рф",
    "主机.公司",
    "gerät.büro",
    "\uff42\uff4f\uff58.\uff48\uff4f\uff4d\uff45",
    "nas.xn--p1ai",
    "nas.xn--p1ai/llama",
    "llama:fe80::1",
    "fe80::1:llama",
    "0a:1b:2c:3d:4e:5f:llama",
    "00-1A-2B-3C-4D-5E",
    "1.192.0.2.5",
    "ip-192-0-2-5",
    "models/srv/alice/m",
    "c/srv/alice/m",
    "C:srv/alice/m",
    "opt/alice/m",
)

#: Keys in a form that no provider of ours has, and keys with a word before them.
_KEYS = (
    "Bearer " + "a1B2c3D4" * 4,
    "api_key=planted0planted0",
    "ghp_" + "a1B2c3D4" * 4,
    "github_pat_" + "a1B2c3D4" * 4,
    "AKIA" + "A1B2C3D4E5F6G7H8",
    "0123456789abcdef" * 2,
    "a1B2c3D4" * 5,
    f"house3 {PLANTED_KEY}",
    "fw_" + "a1B2c3D4" * 2,
    # Too short for the rule about a long run, so each needs its own rule.
    "ghp_" + "a1B2c3D4" * 2,
    "github_pat_a1B2c3D4",
    "xoxb-a1B2c3D4",
    "planted0-planted0-planted0-planted0",
    "token:planted0planted0abcd",
    ".".join(["planted0planted0abcd"] * 3),
)


@pytest.mark.parametrize("name", _KEYS)
def test_f1_a_key_in_another_form_is_no_name(name: str) -> None:
    for body in (
        _one({"provider": "local", "models": [name]}),
        _report(computer_name=name),
    ):
        with pytest.raises(ValidationError) as refused:
            ModelComputerProvidersReport.model_validate(body)
        assert name not in str(refused.value)
    assert model_to_send(name) is None


@pytest.mark.parametrize("name", _NOT_A_NAME)
def test_f12_a_path_or_a_host_is_no_model_name(name: str) -> None:
    with pytest.raises(ValidationError) as refused:
        ModelComputerProvidersReport.model_validate(
            _one({"provider": "local", "models": [name]})
        )
    assert name not in str(refused.value)


@pytest.mark.parametrize(
    "name",
    [
        *_NOT_A_NAME,
        "my box.home pc",
        "pc 192.0.2.5. x",
        "192. 0. 2. 5",
        "\uff4c\uff4f\uff43\uff41\uff4c\uff48\uff4f\uff53\uff54",
    ],
)
def test_f12_a_path_or_a_host_is_no_computer_name(name: str) -> None:
    with pytest.raises(ValidationError):
        ModelComputerProvidersReport.model_validate(_report(computer_name=name))


@pytest.mark.parametrize(
    "name",
    [
        "vendor/model:free",
        "house3:8b",
        "house3.3",
        "hse-4.5",
        "house-ai/HouseModel-V3.1",
        "accounts/fireworks/models/llama-v3p3-70b-instruct",
        "vendor.house-3-5-large-20241022-v2:0",
        "Big-House-3.1-8B-Instruct-Q4_K_M.gguf",
        "qwen.gguf",
        "~vendor/house-latest",
        "@cf/vendor/house-3.1-8b",
        "hf.co/vendor/House-3.2-3B-GGUF:Q4_K_M",
        "ft:house-4o-mini-2024-07-18:acme::AbC123",
    ],
)
def test_f12_each_form_of_a_model_id_is_taken_and_sent_as_it_is(name: str) -> None:
    ModelComputerProvidersReport.model_validate(
        _one({"provider": "local", "models": [name]})
    )
    assert model_to_send(name) == name


def test_f12_a_model_name_has_plain_letters_only() -> None:
    with pytest.raises(ValidationError):
        ModelComputerProvidersReport.model_validate(
            _one({"provider": "local", "models": ["modèle"]})
        )


def test_f1_a_refusal_does_not_repeat_an_unknown_field() -> None:
    said = projection.reported_event(_event(NOW, **{PLANTED_KEY: "x"}))
    assert said == "computer-providers-reported refused: ['unknown field']"


@pytest.mark.parametrize(
    "changes", [{"computer_name": None}, {"computer_id": "my-laptop"}]
)
def test_f3_a_list_names_its_computer_by_a_name_and_an_id(
    changes: dict[str, Any],
) -> None:
    body = {
        "tenant_id": TENANT,
        "computer_id": COMPUTER,
        "reported_at": NOW,
        "computer_name": "My computer",
    }
    ModelComputerProvidersReportedEvent.model_validate(body)
    with pytest.raises(ValidationError):
        ModelComputerProvidersReportedEvent.model_validate({**body, **changes})


def _real_model_ids() -> set[str]:
    """Every model id that the catalogue, the price list and the test constants name."""
    prices = _REPO / "src/omnimarket/data/model_prices/model_price_list.v1.json"
    listed = json.loads(prices.read_text("utf-8"))["providers"]
    rows = model_overlay_section("rows")
    bound = (_REPO / "src/omnimarket/configs/model_bindings.v1.yaml").read_text("utf-8")
    groups = (
        {name for row in rows for name in row.get("default_models", ())},
        {price["model_name"] for row in rows for price in row.get("model_prices", ())},
        {name for row in rows for name in row.get("not_chat", {}).get("models", ())},
        set(re.findall(r'- model_id: "([^"]+)"', bound)),
        {name for key, name in vars(constants).items() if key.startswith("MODEL_")},
        {name for models in listed.values() for name in models},
    )
    assert all(groups), "control: each source names models"
    return set().union(*groups)


def test_f12_every_real_model_id_we_know_is_taken_and_sent_as_it_is() -> None:
    names = _real_model_ids()
    assert {name: model_to_send(name) for name in names} == {n: n for n in names}


@pytest.mark.parametrize(
    "name",
    [
        "Alice's laptop",
        "Alice\u2019s Mac (2)",
        "Work laptop 2",
        "Büro-Mac",
        "Dr. Smith's laptop",
        "Mac 2024-08-06",
        "Алиса ноутбук",
        "PC v1.2.3",
    ],
)
def test_f12_a_plain_computer_name_is_taken(name: str) -> None:
    ModelComputerProvidersReport.model_validate(_report(computer_name=name))


@pytest.mark.parametrize(
    ("named", "sent"),
    [
        ("/srv/models/qwen.gguf", "qwen.gguf"),
        ("C:\\Users\\alice\\qwen.gguf", "qwen.gguf"),
        ("home/alice/models/qwen.gguf", "qwen.gguf"),
        ("~/models/house3.3/", "house3.3"),
        ("home/alice/models/house3", "house3"),
        ("file:/srv/alice/house3", "house3"),
        ("nas.local/v1", None),
        ("alice@mail.example", None),
        ("/srv/box.home", None),
        (PLANTED_KEY, None),
        (f"/keys/{PLANTED_KEY}", None),
        ("/", None),
        ("", None),
        (LONG_MODEL_NAME, None),
        ("/srv/models/house3", "house3"),
        ("D:/models/qwen", "qwen"),
        ("models/srv/alice/house3", "house3"),
        ("C:srv/alice/house3", "house3"),
    ],
)
def test_f12_f13_onex_sends_the_last_part_or_leaves_the_model_out(
    named: str, sent: str | None
) -> None:
    assert model_to_send(named) == sent
    handled = HandlerComputerNames().handle(ModelComputerModelName(name=named))
    assert handled.name == sent
    if sent is not None:
        ModelComputerProvidersReport.model_validate(
            _one({"provider": "local", "models": [sent]})
        )


class _Bus:
    def __init__(self) -> None:
        self.sent: list[tuple[str, bytes | None, dict[str, Any]]] = []

    async def start(self) -> None: ...

    async def close(self) -> None: ...

    async def publish_envelope(
        self, envelope: Any, topic: str, *, key: bytes | None = None
    ) -> None:
        payload = json.loads(envelope.model_dump_json())["payload"]
        self.sent.append((topic, key, payload))


@pytest.mark.asyncio
async def test_f3_a_list_and_a_sign_out_go_to_one_topic_with_one_key() -> None:
    bus = _Bus()
    report = ModelComputerProvidersReport.model_validate(_report())
    await publish_computer_providers(
        report, tenant_id=TENANT, computer_id=COMPUTER, event_bus=bus
    )
    await publish_computer_signed_out(
        tenant_id=TENANT, computer_id=COMPUTER, event_bus=bus
    )
    assert {topic for topic, _, _ in bus.sent} == {TOPIC}
    assert len({key for _, key, _ in bus.sent}) == 1
    assert [payload["signed_out"] for _, _, payload in bus.sent] == [False, True]
    assert bus.sent[1][2]["providers"] == []
    assert bus.sent[1][2]["computer_name"] is None


@pytest.mark.asyncio
async def test_f2_f4_the_key_differs_by_account_and_by_computer() -> None:
    bus = _Bus()
    for tenant, computer in (
        (TENANT, COMPUTER),
        (TENANT, SECOND_COMPUTER),
        (OTHER_TENANT, COMPUTER),
    ):
        await publish_computer_signed_out(
            tenant_id=tenant, computer_id=computer, event_bus=bus
        )
    assert len({key for _, key, _ in bus.sent}) == 3


def test_the_limits_come_from_the_contract() -> None:
    limits = computer_providers_limits()
    assert limits.hidden_after_days == 7
    assert limits.max_computers >= 1
    assert limits.reports_per_minute >= 1
    assert limits.max_report_bytes >= 1
    # A looping computer is stopped by its own limit before it uses up the account's.
    assert limits.account_requests_per_minute > limits.reports_per_minute
    # Emptied only when the page no longer shows it.
    assert limits.emptied_after_days > limits.hidden_after_days


# --- the stored row, on real Postgres -----------------------------------------

_NODES = _REPO / "src/omnimarket/nodes"
_MIGRATIONS = (
    *sorted((_NODES / "node_projection_tenant_credentials/migrations").glob("*.sql")),
    *sorted((_NODES / "node_delegation_routing_reducer/migrations").glob("*.sql")),
)


def _server_dsn() -> str | None:
    """The Postgres server of the run, or None when the run names none."""
    host = os.environ.get("INTEGRATION_POSTGRES_HOST")
    password = os.environ.get("INTEGRATION_POSTGRES_PASSWORD")
    if not host or not password:
        return None
    port = os.environ.get("INTEGRATION_POSTGRES_PORT", "5432")
    user = os.environ.get("INTEGRATION_POSTGRES_USER", "postgres")
    db = os.environ.get("INTEGRATION_POSTGRES_DB", "omnibase_infra")
    return f"postgresql://{quote_plus(user)}:{quote_plus(password)}@{host}:{port}/{db}"


@asynccontextmanager
async def _database(
    *, as_writer: bool = False, without_right: bool = False
) -> AsyncIterator[tuple[HandlerTenantCredentialsProjectionRunner, asyncpg.Connection]]:
    dsn = await server_or_scratch_dsn(_server_dsn())
    conn = await asyncpg.connect(dsn)
    schema = f"omn28737_{uuid4().hex[:16]}"
    pool = None
    try:
        await conn.execute(_CROSS_NODE_MIGRATION_ROLES)
        await conn.execute(f"CREATE SCHEMA {schema}")
        await conn.execute(f"SET search_path TO {schema}, public")
        for migration in _MIGRATIONS:
            await conn.execute(for_isolated_schema(migration.read_text("utf-8")))
        settings = {"search_path": schema}
        if as_writer or without_right:
            # A role as in the cloud. The policy of an account binds it, and not the
            # superuser that the other tests use.
            await conn.execute(
                f"""
                CREATE ROLE {schema} NOLOGIN;
                GRANT USAGE ON SCHEMA {schema} TO {schema};
                GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA {schema} TO {schema};
                GRANT USAGE ON ALL SEQUENCES IN SCHEMA {schema} TO {schema}
                """
            )
            if without_right:
                await conn.execute(
                    f"REVOKE ALL ON tenant_computer_providers FROM {schema}"
                )
            settings["role"] = schema
        pool = await asyncpg.create_pool(
            dsn, min_size=1, max_size=3, server_settings=settings
        )
        runner = HandlerTenantCredentialsProjectionRunner()
        adapter = AsyncpgAdapter(dsn=dsn)
        adapter._pool = pool
        runner._db = adapter
        yield runner, conn
    finally:
        if pool is not None:
            await pool.close()
        await conn.execute("SET search_path TO public")
        await conn.execute(f"DROP SCHEMA IF EXISTS {schema} CASCADE")
        await conn.execute(f"DROP ROLE IF EXISTS {schema}")
        await conn.close()


def _event(at: datetime, **changes: Any) -> dict[str, Any]:
    event = {
        "tenant_id": TENANT,
        "computer_id": COMPUTER,
        "reported_at": at.isoformat(),
        "signed_out": False,
        **_report(),
    }
    return {**event, **changes}


def _signed_out(at: datetime, **changes: Any) -> dict[str, Any]:
    return _event(at, signed_out=True, computer_name=None, providers=[], **changes)


async def _apply(
    runner: HandlerTenantCredentialsProjectionRunner, *events: dict[str, Any]
) -> None:
    for offset, event in enumerate(events):
        assert await runner.project_event(
            TOPIC,
            event,
            MessageMeta(
                partition=0,
                offset=offset,
                fallback_id=f"computer-{offset}",
                topic=TOPIC,
            ),
        )


async def _rows(conn: asyncpg.Connection) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        "SELECT * FROM tenant_computer_providers ORDER BY tenant_id, computer_id"
    )
    return [{**dict(r), "providers": json.loads(r["providers"])} for r in rows]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f6_the_newest_list_replaces_the_older_one() -> None:
    async with _database() as (runner, conn):
        shorter = [{"provider": "openrouter", "models": ["vendor/b", "vendor/a"]}]
        await _apply(
            runner,
            _event(NOW),
            _event(NOW + timedelta(minutes=1), providers=shorter),
            _event(NOW),
        )
        (row,) = await _rows(conn)
        assert [p["provider"] for p in row["providers"]] == ["openrouter"]
        assert row["providers"][0]["models"] == ["vendor/b", "vendor/a"]
        assert row["reported_at"] == NOW + timedelta(minutes=1)
        assert row["signed_out_at"] is None


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f3_a_late_list_does_not_undo_the_sign_out() -> None:
    async with _database() as (runner, conn):
        out = NOW + timedelta(minutes=5)
        await _apply(runner, _event(NOW), _signed_out(out), _event(NOW), _event(out))
        (row,) = await _rows(conn)
        assert row["signed_out_at"] == out
        assert row["providers"] == []
        assert row["computer_name"] is None

        await _apply(runner, _event(out + timedelta(minutes=1)))
        (row,) = await _rows(conn)
        assert row["signed_out_at"] is None
        assert len(row["providers"]) == 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f18_an_old_sign_out_does_not_take_a_newer_list_away() -> None:
    async with _database() as (runner, conn):
        newer = NOW + timedelta(minutes=5)
        await _apply(runner, _event(newer), _signed_out(NOW))
        (row,) = await _rows(conn)
        assert (row["signed_out_at"], row["reported_at"]) == (None, newer)
        assert len(row["providers"]) == 2


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f15_a_sign_out_changes_a_row_and_never_makes_one() -> None:
    async with _database() as (runner, conn):
        await _apply(
            runner, _signed_out(NOW), _signed_out(NOW, computer_id=SECOND_COMPUTER)
        )
        assert await _rows(conn) == []


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f14_many_new_computers_at_one_moment_stay_within_the_number() -> None:
    most = computer_providers_limits().max_computers
    at = datetime.now(UTC)
    async with _database() as (runner, conn):
        # Each apply runs on a connection of its own, as two consumers would.
        await asyncio.gather(
            *(
                _apply(runner, _event(at, computer_id=f"{n:032x}"))
                for n in range(most + 10)
            )
        )
        rows = await _rows(conn)
        assert len(rows) == most

        # One that is there goes on, and another account is not held back.
        later = at + timedelta(seconds=1)
        await _apply(
            runner,
            _event(later, computer_id=rows[0]["computer_id"], computer_name="Mine"),
            _event(later, tenant_id=OTHER_TENANT),
        )
        assert (
            await conn.fetchval(
                "SELECT computer_name FROM tenant_computer_providers "
                "WHERE computer_id = $1 AND tenant_id = $2",
                rows[0]["computer_id"],
                TENANT,
            )
            == "Mine"
        )
        assert len(await _rows(conn)) == most + 1

        # A sign-out makes room, and the one that left cannot come back over it.
        await _apply(
            runner,
            _signed_out(later, computer_id=rows[1]["computer_id"]),
            _event(later, computer_id="f" * 32),
            _event(later + timedelta(seconds=1), computer_id=rows[1]["computer_id"]),
        )
        shown = await conn.fetch(
            "SELECT computer_id FROM tenant_computer_providers "
            "WHERE tenant_id = $1 AND signed_out_at IS NULL",
            TENANT,
        )
        assert len(shown) == most
        assert "f" * 32 in {r["computer_id"] for r in shown}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f14_a_computer_the_page_hides_takes_no_place() -> None:
    limits = computer_providers_limits()
    at = datetime.now(UTC)
    old = at - timedelta(days=limits.hidden_after_days, minutes=1)
    async with _database() as (runner, conn):
        for n in range(limits.max_computers):
            await _apply(runner, _event(old, computer_id=f"{n:032x}"))
        await _apply(runner, _event(at, computer_id="f" * 32))
        assert "f" * 32 in {r["computer_id"] for r in await _rows(conn)}


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f16_a_new_list_empties_the_accounts_old_rows() -> None:
    days = computer_providers_limits().emptied_after_days
    at = datetime.now(UTC)
    old, younger = at - timedelta(days=days, minutes=1), at - timedelta(days=days - 1)
    async with _database() as (runner, conn):
        await _apply(
            runner,
            _event(old),
            _event(old, tenant_id=OTHER_TENANT),
            _event(younger, computer_id=SECOND_COMPUTER),
        )
        assert all(r["providers"] for r in await _rows(conn)), "control: all are full"
        await _apply(runner, _event(at, computer_id="f" * 32))
        emptied = [
            (r["tenant_id"], r["computer_id"])
            for r in await _rows(conn)
            if r["providers"] == [] and r["computer_name"] is None
        ]
        assert emptied == [(TENANT, COMPUTER)]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f2_f4_accounts_and_computers_stay_apart() -> None:
    async with _database() as (runner, conn):
        await _apply(
            runner,
            _event(NOW),
            _event(NOW, computer_id=SECOND_COMPUTER),
            _event(NOW, tenant_id=OTHER_TENANT),
            _signed_out(NOW + timedelta(minutes=1)),
        )
        left = {
            (r["tenant_id"], r["computer_id"])
            for r in await _rows(conn)
            if r["providers"]
        }
        assert left == {(TENANT, SECOND_COMPUTER), (OTHER_TENANT, COMPUTER)}


async def _save_a_key(runner: HandlerTenantCredentialsProjectionRunner) -> str:
    ref = f"cred_{TENANT}_openrouter_{uuid4().hex}"
    assert await runner.project_event(
        "onex.evt.omnimarket.credential-registered.v1",
        {
            "tenant_id": TENANT,
            "provider": "openrouter",
            "name": "saved",
            "api_key_ref": ref,
            "models": ["vendor/x", "vendor/y"],
            "metadata": {"model": "vendor/x"},
        },
        MessageMeta(partition=0, offset=0, fallback_id="saved"),
    )
    return ref


@pytest.mark.integration
@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["table", "right"])
async def test_f7_without_the_table_or_the_right_the_next_key_is_still_stored(
    missing: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with _database(without_right=missing == "right") as (runner, conn):
        if missing == "table":
            await conn.execute("DROP TABLE tenant_computer_providers")
        else:
            # Control: the row is refused by the database, not by the event model.
            assert await _rows(conn) == []
        # A list and a sign-out: both count as handled, so the consumer moves on.
        await _apply(runner, _event(NOW), _signed_out(NOW + timedelta(minutes=1)))
        said = [r.getMessage() for r in caplog.records if r.levelno == logging.ERROR]
        assert len([m for m in said if f"the {missing}" in m]) == 2, said
        assert "My computer" not in caplog.text
        if missing == "right":
            assert await _rows(conn) == []

        ref = await _save_a_key(runner)
        stored = await conn.fetch(
            "SELECT api_key_ref FROM tenant_inference_credentials"
        )
        assert [r["api_key_ref"] for r in stored] == [ref]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f7_without_the_lists_section_of_the_contract_a_key_is_still_stored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    def without_the_section(path: Path) -> dict[str, Any]:
        return {
            k: v for k, v in load_contract(path).items() if k != "computer_providers"
        }

    monkeypatch.setattr(f"{projection.__name__}.load_contract", without_the_section)
    async with _database() as (runner, conn):
        with pytest.raises(KeyError, match="computer_providers"):
            await _apply(runner, _event(NOW))
        ref = await _save_a_key(runner)
        stored = await conn.fetch(
            "SELECT api_key_ref FROM tenant_inference_credentials"
        )
        assert [r["api_key_ref"] for r in stored] == [ref]


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f7_the_account_policy_lets_a_list_in_and_its_refusal_is_raised() -> None:
    """With the policy in force a list is stored, so the account is set for the write.
    A row that the policy refuses has the SQLSTATE of a missing right, and is raised."""
    async with _database(as_writer=True) as (runner, conn):
        await _apply(runner, _event(NOW), _event(NOW, tenant_id=OTHER_TENANT))
        stored = await _rows(conn)
        assert {r["tenant_id"] for r in stored} == {TENANT, OTHER_TENANT}

        # A sign-out that the policy hides from its row would change nothing, silently.
        await _apply(runner, _signed_out(NOW + timedelta(seconds=1)))
        stored = await _rows(conn)
        assert {r["tenant_id"] for r in stored if r["signed_out_at"]} == {TENANT}

        writer = runner.db_for("tenant_computer_providers", operation="write")
        seen = await writer.execute(
            "SELECT tenant_id FROM tenant_computer_providers", tenant=TENANT
        )
        assert [r["tenant_id"] for r in seen] == [TENANT]

        await conn.execute(
            "ALTER POLICY tenant_isolation ON tenant_computer_providers"
            " WITH CHECK (tenant_id = 'nobody')"
        )
        with pytest.raises(asyncpg.InsufficientPrivilegeError, match="row-level"):
            await _apply(runner, _event(NOW + timedelta(minutes=1)))
        assert await _rows(conn) == stored


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "error",
    [
        asyncpg.UndefinedColumnError('column "providers" does not exist'),
        asyncpg.CheckViolationError("a check failed"),
        asyncpg.ConnectionDoesNotExistError("connection was closed"),
        TimeoutError("no SQLSTATE"),
    ],
    ids=lambda e: type(e).__name__,
)
async def test_f7_every_other_error_is_raised_as_before(error: Exception) -> None:
    class _Db:
        async def execute_in_transaction(self, *_args: Any, **_kwargs: Any) -> None:
            raise error

    event = ModelComputerProvidersReportedEvent.model_validate(_event(NOW))
    with pytest.raises(type(error)):
        await store_computer_providers(
            cast(AsyncpgAdapter, _Db()),
            event,
            tenant=TENANT,
            limits=computer_providers_limits(),
        )


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f9_a_report_leaves_the_saved_keys_and_their_order_alone() -> None:
    async with _database() as (runner, conn):
        await _save_a_key(runner)

        async def cloud() -> list[list[dict[str, Any]]]:
            return [
                [dict(r) for r in await conn.fetch(f"SELECT * FROM {table}")]
                for table in (
                    "tenant_inference_credentials",
                    "delegation_routing_tenant_overlay",
                )
            ]

        before = await cloud()
        assert all(before), "control: the saved key and its route are there"
        await _apply(runner, _event(NOW), _signed_out(NOW + timedelta(minutes=1)))
        assert await cloud() == before


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f1_a_forged_event_with_a_key_is_not_stored_and_not_logged(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    caplog.set_level(logging.DEBUG)
    async with _database() as (runner, conn):
        dropped: list[str] = []

        async def refuse(_data: Any, reason: str, _meta: Any) -> bool:
            dropped.append(reason)
            return True

        monkeypatch.setattr(runner, "_route_malformed_to_dlq", refuse)
        await _apply(
            runner,
            _event(NOW, api_key=PLANTED_KEY),
            _event(NOW, computer_name=PLANTED_KEY),
        )
        assert await _rows(conn) == []
        assert len(dropped) == 2
        assert PLANTED_KEY not in "".join(dropped) + caplog.text


@pytest.mark.integration
@pytest.mark.asyncio
async def test_f17_the_dead_letter_topic_gets_no_word_of_a_refused_event(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _database() as (runner, conn):
        letters: list[tuple[dict[str, Any], str]] = []
        real = runner._route_malformed_to_dlq

        async def seen(data: dict[str, Any], reason: str, meta: MessageMeta) -> bool:
            letters.append((data, reason))
            return await real(data, reason, meta)

        monkeypatch.setattr(runner, "_route_malformed_to_dlq", seen)
        await _apply(
            runner,
            _event(NOW, api_key=PLANTED_KEY),
            _event(NOW, computer_name=PLANTED_KEY),
            _event(NOW, signed_out=True),
        )
        assert await _rows(conn) == []
    assert [data for data, _ in letters] == [{}, {}, {}]
    assert PLANTED_KEY not in json.dumps(letters)


async def test_f7_the_dashboard_reads_the_lists_of_one_account_and_writes_none() -> (
    None
):
    async with _database() as (runner, conn):
        await _apply(runner, _event(NOW), _event(NOW, tenant_id=OTHER_TENANT))
        schema = await conn.fetchval("SELECT current_schema()")
        await conn.execute(f"GRANT USAGE ON SCHEMA {schema} TO app_dashboard")
        read = "SELECT tenant_id FROM tenant_computer_providers"
        await conn.execute("SET ROLE app_dashboard")
        try:
            assert await conn.fetch(read) == []
            await conn.execute(
                "SELECT set_config('app.tenant_id', $1, false)", OTHER_TENANT
            )
            assert [row["tenant_id"] for row in await conn.fetch(read)] == [
                OTHER_TENANT
            ]
            for write in (
                "INSERT INTO tenant_computer_providers SELECT * FROM tenant_computer_providers",
                "UPDATE tenant_computer_providers SET computer_name = 'x'",
                "DELETE FROM tenant_computer_providers",
            ):
                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute(write)
        finally:
            await conn.execute("RESET ROLE")
