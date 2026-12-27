# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every broker grant scope named broker_acls_<name> is settable through one declared family row (OMN-26424)."""

from __future__ import annotations

import asyncio
import json
import types
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal, cast

import pytest
import yaml
from click.testing import CliRunner, Result
from pydantic import JsonValue

from omnimarket.handlers.overlay_store.age_exempt import (
    loader_unasserted_ids,
    with_declared_age_exemption,
)
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.overlay_store.store_postgres import PostgresOverlayStore
from omnimarket.handlers.settings.settings_cli import _resolve, settings_group
from omnimarket.models.overlay_store import ModelOverlayReadPolicy, document_digest
from omnimarket.nodes.node_overlay_drift_effect.adapters.store_documents import (
    declared_document_models,
)
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    SettingNotDeclaredError,
    SettingValueInvalidError,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_overlay_setting_set_request import (
    ModelOverlaySettingSetRequest,
)
from omnimarket.nodes.node_projection_overlay_store.runtime_overlay_store_writer import (
    OverlayStoreWriterProcess,
    declared_overlay_families,
    declared_overlay_ids,
)
from tests.settings_store.test_settings_cli import _pipeline, _seed_env
from tests.unit.nodes.node_overlay_setting_set.support import ACTOR, build, contract

pytestmark = pytest.mark.unit

PREFIX = "broker_acls_"
# Neither name is written anywhere in the contract.
SCOPES = (f"{PREFIX}example_new_scope", f"{PREFIX}pr_handoff_request_lab_logins")


def scope_document(scope: str) -> dict[str, JsonValue]:
    return {
        "scope": scope,
        "ticket": "OMN-26424",
        "why": "a synthetic scope",
        "operator_ssh_target": "example-target",
        "operator_command": "example apply {declaration}",
        "declaration_path": "example/{scope}/overlay.yaml",
        "lane": "dev",
        "host": "example-broker",
        "compose_project": "example",
        "broker_container": "example-broker",
        "superuser_source_container": "example-broker",
        "principals": [
            {
                "principal": "User:example",
                "role": "a synthetic login",
                "grants": [
                    {
                        "resource_type": "TOPIC",
                        "pattern": "LITERAL",
                        "name": "onex.cmd.omnimarket.example.v1",
                        "operation": "WRITE",
                    }
                ],
            }
        ],
    }


def request(overlay: str, key: str, value: JsonValue) -> ModelOverlaySettingSetRequest:
    return ModelOverlaySettingSetRequest.model_validate(
        {"overlay_id": overlay, "key": key, "value": value, "actor": ACTOR}
    )


async def refused(
    error: type[Exception], overlay: str, key: str, value: JsonValue
) -> None:
    handler, bus, _ = build(live={})
    with pytest.raises(error):
        await handler.handle(request(overlay, key, value))
    assert bus.published == []


@pytest.mark.parametrize("scope", SCOPES)
async def test_any_scope_of_the_family_takes_a_document(scope: str) -> None:
    handler, bus, _ = build(live={})
    result = await handler.handle(request(scope, "document", scope_document(scope)))
    ((_, raw),) = bus.on(result.loaded_topic)
    written = json.loads(raw)
    assert written["overlay_id"] == scope
    assert written["document"] == scope_document(scope)


@pytest.mark.parametrize(
    "change",
    [
        {"principals": []},
        {"unknown_cell": "x"},
        {"lane": ""},
    ],
)
async def test_a_malformed_document_writes_nothing(
    change: dict[str, JsonValue],
) -> None:
    scope = SCOPES[0]
    await refused(
        SettingValueInvalidError,
        scope,
        "document",
        {**scope_document(scope), **change},
    )


@pytest.mark.parametrize(
    "overlay",
    [
        PREFIX,
        "broker_acls",
        "broker_aclsx_example",
        "example_broker_acls_example",
        "broker_principals_example",
    ],
)
async def test_another_undeclared_name_is_refused(overlay: str) -> None:
    await refused(
        SettingNotDeclaredError, overlay, "document", scope_document("example")
    )


async def test_a_key_the_family_does_not_declare_is_refused() -> None:
    await refused(SettingNotDeclaredError, SCOPES[0], "principals", [])


def test_the_family_is_one_row_and_names_no_single_scope() -> None:
    rows = [
        row
        for row in contract()["settable_settings"]
        if str(row["overlay_id"]).startswith(PREFIX)
    ]
    assert [(row["overlay_id"], row.get("family")) for row in rows] == [(PREFIX, True)]


def test_the_family_prefix_is_the_one_the_reconcile_scope_declares() -> None:
    from importlib import resources

    reconcile: Mapping[str, Any] = yaml.safe_load(
        resources.files("omnimarket.nodes.node_broker_acl_reconcile_effect")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )

    def prefixes(node: object) -> list[str]:
        if isinstance(node, Mapping):
            found = [
                str(v) for k, v in node.items() if k == "declared_overlay_scope_prefix"
            ]
            return found + [p for v in node.values() for p in prefixes(v)]
        return []

    assert prefixes(reconcile) == [PREFIX]


def test_the_settings_command_resolves_a_family_scope() -> None:
    _, path = _resolve(SCOPES[0], "document")
    assert path == "document"


def test_a_family_scope_is_not_read_as_stale_for_its_age() -> None:
    policy = ModelOverlayReadPolicy(stale_after_s=60, on_stale="refuse")
    found = with_declared_age_exemption(
        {SCOPES[0]: policy, "example_other": policy}, loader_unasserted_ids()
    )
    assert found[SCOPES[0]].age_exempt
    assert not found["example_other"].age_exempt


async def test_the_store_writer_renews_the_family_members_the_table_holds() -> None:
    table = InMemoryOverlayStore()
    scope = SCOPES[0]
    record = {
        "overlay_id": scope,
        "revision": 1,
        "document": scope_document(scope),
        "digest": document_digest(scope_document(scope)),
        "source_ref": "example",
        "loaded_by": ACTOR,
        "loaded_at": "2026-12-26T00:00:00+00:00",
    }
    await table.write_version(record)
    published: list[bytes] = []

    async def publish(topic: str, key: bytes | None, value: bytes) -> None:
        published.append(value)

    class Writer(OverlayStoreWriterProcess):
        def db_for(
            self, table: str, *, operation: Literal["read", "write"] = "write"
        ) -> Any:
            return types.SimpleNamespace(pool=None)

    class Empty:
        async def read_current(self, overlay_id: str) -> None:
            return None

    writer = Writer(
        publish_keyed_fn=publish,
        store_factory=lambda _pool: table,
        mirror_store_factory=Empty,
    )
    assert declared_overlay_families() == (PREFIX,)
    assert PREFIX not in declared_overlay_ids()
    assert await writer.assert_held() == 1
    assert json.loads(published[0])["overlay_id"] == scope


def held(*overlay_ids: str) -> InMemoryOverlayStore:
    table = InMemoryOverlayStore()

    async def write() -> None:
        for overlay_id in overlay_ids:
            await table.write_version(
                {
                    "overlay_id": overlay_id,
                    "revision": 1,
                    "document": {"marker": overlay_id},
                    "digest": "example",
                    "loaded_at": "2026-12-26T00:00:00+00:00",
                }
            )

    asyncio.run(write())
    return table


def family_lines(args: list[str], table: InMemoryOverlayStore) -> list[str]:
    result = CliRunner().invoke(settings_group, args, obj={"table": table})
    assert result.exit_code == 0, result.output
    return [line for line in result.output.splitlines() if line.startswith(PREFIX)]


def test_the_settings_command_lists_the_named_family_scope() -> None:
    scope = SCOPES[0]
    lines = family_lines(["list", "--overlay", scope], held(scope))
    assert lines == [f'{scope}\tdocument\t{{"marker": "{scope}"}}']


def test_the_settings_command_reads_no_record_for_an_unnamed_family_scope() -> None:
    placeholder = f"{PREFIX}{{name}}"
    lines = family_lines(["list"], held(placeholder))
    assert lines == [f"{placeholder}\tdocument\t<unset>"]


def seed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *args: str
) -> tuple[Result, list[object]]:
    """Run the seed with a local default file for the family prefix and for one scope of it."""
    bootstrap = _seed_env(tmp_path, monkeypatch)
    for overlay_id in (PREFIX, SCOPES[0]):
        home = tmp_path / "roots" / overlay_id
        home.mkdir()
        (home / "overlay.yaml").write_text(
            yaml.safe_dump(scope_document(overlay_id)), encoding="utf-8"
        )
    writes: list[object] = []
    result = CliRunner().invoke(
        settings_group,
        ["seed", "--bootstrap-file", str(bootstrap), *args],
        obj=_pipeline(InMemoryOverlayStore(), writes),
    )
    assert result.exit_code == 0, result.output
    return result, writes


def test_a_seed_of_every_overlay_leaves_the_family_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _ = seed(tmp_path, monkeypatch)
    assert "seeded\tdelegation_check_responders" in result.output
    assert PREFIX not in result.output


def test_a_seed_of_a_family_scope_seeds_that_scope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, writes = seed(tmp_path, monkeypatch, "--overlay", SCOPES[0])
    assert result.output.splitlines() == [f"seeded\t{SCOPES[0]}"]
    assert len(writes) == 1


async def test_the_postgres_store_returns_the_ids_its_query_answers() -> None:
    asked: list[tuple[str, tuple[object, ...]]] = []

    class Connection:
        async def fetch(self, query: str, *args: object) -> list[dict[str, str]]:
            asked.append((query, args))
            return [{"overlay_id": scope} for scope in SCOPES]

    class Pool:
        @asynccontextmanager
        async def acquire(self) -> AsyncIterator[Connection]:
            yield Connection()

    store = PostgresOverlayStore(cast(Any, Pool()))
    assert await store.read_ids_under(PREFIX) == list(SCOPES)
    ((query, args),) = asked
    assert "starts_with(overlay_id, $1)" in query
    assert args == (PREFIX,)


def test_the_drift_check_holds_no_model_for_the_family_prefix() -> None:
    models = declared_document_models()
    assert models
    assert PREFIX not in models
