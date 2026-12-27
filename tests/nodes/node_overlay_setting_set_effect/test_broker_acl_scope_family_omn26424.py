# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every broker grant scope named broker_acls_<name> is settable through one declared family row (OMN-26424)."""

from __future__ import annotations

import json
import types
from collections.abc import Mapping
from typing import Any, Literal

import pytest
import yaml
from click.testing import CliRunner
from pydantic import JsonValue

from omnimarket.handlers.overlay_store.age_exempt import (
    loader_unasserted_ids,
    with_declared_age_exemption,
)
from omnimarket.handlers.overlay_store.store_in_memory import InMemoryOverlayStore
from omnimarket.handlers.overlay_store.store_postgres import PostgresOverlayStore
from omnimarket.handlers.settings import settings_cli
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


def test_the_settings_list_shows_a_named_family_scope() -> None:
    result = CliRunner().invoke(
        settings_group,
        ["list", "--overlay", SCOPES[0]],
        obj={"table": InMemoryOverlayStore()},
    )
    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [f"{SCOPES[0]}\tdocument\t<unset>"]


def test_the_settings_list_shows_the_family_row_as_a_placeholder() -> None:
    result = CliRunner().invoke(
        settings_group, ["list"], obj={"table": InMemoryOverlayStore()}
    )
    assert result.exit_code == 0, result.output
    assert f"{PREFIX}{{name}}\tdocument\t<unset>" in result.output.splitlines()


@pytest.mark.parametrize("overlay", [SCOPES[0], None], ids=["named", "every"])
def test_the_settings_seed_takes_a_family_scope_only_when_it_is_named(
    overlay: str | None, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def defaults(ids: list[str], environ: Mapping[str, str]) -> dict[str, Any]:
        asked.extend(ids)
        return {}

    async def seeded(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the ids are read; the seed is not under test")

    bootstrap = tmp_path / "bootstrap"
    bootstrap.write_text("")
    monkeypatch.setattr(settings_cli, "parse_bootstrap_file", lambda _text: None)
    monkeypatch.setattr(settings_cli, "_overlay_defaults", defaults)
    monkeypatch.setattr(settings_cli, "_live_seed_write", lambda *_args: None)
    monkeypatch.setattr(settings_cli, "seed_defaults", seeded)
    args = ["seed", "--bootstrap-file", str(bootstrap)]
    CliRunner().invoke(
        settings_group,
        args if overlay is None else [*args, "--overlay", overlay],
        obj={"table": InMemoryOverlayStore()},
    )
    if overlay is None:
        assert asked
        assert not [i for i in asked if i.startswith(PREFIX)]
    else:
        assert asked == [overlay]


async def test_the_postgres_store_lists_the_ids_under_a_family_prefix() -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []

    class Connection:
        async def fetch(self, query: str, *args: object) -> list[dict[str, str]]:
            calls.append((query, args))
            return [{"overlay_id": scope} for scope in SCOPES]

    class Acquire:
        async def __aenter__(self) -> Connection:
            return Connection()

        async def __aexit__(self, *exc: object) -> None:
            return None

    store = PostgresOverlayStore(types.SimpleNamespace(acquire=Acquire))
    assert await store.read_ids_under(PREFIX) == list(SCOPES)
    ((query, args),) = calls
    assert args == (PREFIX,)
    assert "starts_with(overlay_id, $1)" in query
    assert "overlay_id <> $1" in query


def test_the_drift_read_takes_no_family_prefix_as_a_record() -> None:
    models = declared_document_models()
    assert models
    assert PREFIX not in models
