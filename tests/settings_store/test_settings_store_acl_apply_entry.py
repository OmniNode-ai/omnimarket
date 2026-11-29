# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The ACL apply node's secret adapter (create-only over HandlerSecretStore) and command entry, both named by its contract."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest
import yaml
from pydantic import SecretStr

from omnimarket.models.secret_store.model_secret_store_request import (
    EnumSecretStoreOperation,
    ModelSecretStoreRequest,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
    ModelSecretStoreResult,
)
from omnimarket.nodes.node_settings_store_acl_apply_effect.adapters.adapter_acl_secrets import (
    AclSecretError,
    AdapterAclSecrets,
)
from omnimarket.nodes.node_settings_store_acl_apply_effect.runtime_settings_store_acl_apply import (
    build_handler,
    main,
    read_bootstrap_file,
)

NODE = Path("src/omnimarket/nodes/node_settings_store_acl_apply_effect")


class FakeStoreHandler:
    def __init__(
        self, outcome: EnumSecretStoreOutcome, value: str | None = None
    ) -> None:
        self.requests: list[ModelSecretStoreRequest] = []
        self._outcome = outcome
        self._value = value

    async def handle(self, request: ModelSecretStoreRequest) -> ModelSecretStoreResult:
        self.requests.append(request)
        return ModelSecretStoreResult(
            operation=request.operation,
            outcome=self._outcome,
            value=SecretStr(self._value) if self._value is not None else None,
        )


def test_create_puts_a_new_value_create_only_and_returns_it_once() -> None:
    store = FakeStoreHandler(EnumSecretStoreOutcome.CREATED)
    adapter = AdapterAclSecrets(store_handler=store, folder="/f")
    value = adapter.create("SETTINGS_STORE_WRITER_PASSWORD")
    (request,) = store.requests
    assert request.operation is EnumSecretStoreOperation.CREATE
    assert (request.folder, request.key) == ("/f", "SETTINGS_STORE_WRITER_PASSWORD")
    assert request.value is not None
    assert request.value.get_secret_value() == value
    assert len(value) >= 32


def test_create_refuses_when_the_secret_already_exists_and_never_overwrites() -> None:
    store = FakeStoreHandler(EnumSecretStoreOutcome.EXISTS)
    adapter = AdapterAclSecrets(store_handler=store, folder="/f")
    with pytest.raises(AclSecretError) as caught:
        adapter.create("SETTINGS_STORE_READER_PASSWORD")
    assert "SETTINGS_STORE_READER_PASSWORD" in str(caught.value)
    assert len(store.requests) == 1


def test_read_resolves_each_name_and_refuses_a_missing_one_by_name() -> None:
    store = FakeStoreHandler(EnumSecretStoreOutcome.RESOLVED, value="admin-pw")
    adapter = AdapterAclSecrets(store_handler=store, folder="/f")
    assert adapter.read(("A",)) == {"A": "admin-pw"}
    missing = AdapterAclSecrets(
        store_handler=FakeStoreHandler(EnumSecretStoreOutcome.NOT_FOUND), folder="/f"
    )
    with pytest.raises(AclSecretError) as caught:
        missing.read(("A",))
    assert "A" in str(caught.value)


def test_the_handler_never_constructs_the_secret_store() -> None:
    tree = ast.parse(
        (NODE / "handlers/handler_settings_store_acl_apply.py").read_text(
            encoding="utf-8"
        )
    )
    named = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)} | {
        n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)
    }
    imported = {
        a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names
    }
    assert "HandlerSecretStore" not in named | imported
    assert "AdapterAclSecrets" not in named | imported


def test_the_contract_names_the_adapter_the_client_and_the_folder_and_the_entry() -> (
    None
):
    contract = yaml.safe_load((NODE / "contract.yaml").read_text(encoding="utf-8"))
    adapters = contract["acl_apply"]["adapters"]
    assert adapters["secrets"].endswith("adapter_acl_secrets.AdapterAclSecrets")
    assert adapters["valkey_client_factory"].endswith("connect_valkey_admin")
    assert adapters["secret_folder"].startswith("/")
    assert (
        "settings_store_acl_apply"
        in contract["runtime_dispatch"]["on_demand"]["command"]
    )


def test_build_handler_injects_the_adapter_the_contract_names() -> None:
    handler = build_handler()
    assert isinstance(handler._secrets, AdapterAclSecrets)


def test_read_bootstrap_file_parses_name_value_lines_and_ignores_comments(
    tmp_path: Path,
) -> None:
    f = tmp_path / "b.env"
    f.write_text("# c\nA=1\nB = two\n\n", encoding="utf-8")
    assert read_bootstrap_file(f) == {"A": "1", "B": "two"}


def test_main_dry_run_names_the_logins_and_applies_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "b.env"
    f.write_text(
        "\n".join(
            f"{k}={v}"
            for k, v in {
                "ONEX_SETTINGS_STORE_ADDRESS": "a.invalid",
                "ONEX_SETTINGS_STORE_PORT": "1",
                "ONEX_SETTINGS_STORE_DATABASE": "0",
                "ONEX_SETTINGS_STORE_KEY_PREFIX": "p",
                "ONEX_SETTINGS_STORE_ADMIN_LOGIN": "adm",
                "ONEX_SETTINGS_STORE_WRITER_LOGIN": "w1",
                "ONEX_SETTINGS_STORE_READER_LOGIN": "r1",
                "ONEX_SETTINGS_STORE_CACHE_LOGIN": "c1",
                "ONEX_SETTINGS_STORE_CACHE_KEY_PATTERN": "c:*",
            }.items()
        ),
        encoding="utf-8",
    )
    assert main(["--bootstrap-file", str(f), "--dry-run"]) == 0
    out = capsys.readouterr().out
    for login in ("w1", "r1", "c1"):
        assert login in out


def test_main_refuses_a_missing_bootstrap_input_by_name(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    f = tmp_path / "b.env"
    f.write_text("ONEX_SETTINGS_STORE_ADDRESS=a\n", encoding="utf-8")
    assert main(["--bootstrap-file", str(f), "--dry-run"]) != 0
    assert "ONEX_SETTINGS_STORE_PORT" in capsys.readouterr().err


def test_read_takes_a_declared_secret_from_its_declared_path() -> None:
    store = FakeStoreHandler(EnumSecretStoreOutcome.RESOLVED, value="pw")
    adapter = AdapterAclSecrets(
        store_handler=store,
        folder="/f",
        read_paths={"A": "/shared/valkey/VALKEY_PASSWORD"},
    )
    assert adapter.read(("A", "B")) == {"A": "pw", "B": "pw"}
    assert [(r.folder, r.key) for r in store.requests] == [
        ("/shared/valkey", "VALKEY_PASSWORD"),
        ("/f", "B"),
    ]


def test_build_handler_points_the_secret_store_at_the_overlays_location() -> None:
    from omnimarket.models.overlay_documents.model_settings_store_bootstrap_overlay import (
        ModelSettingsStoreSecretStoreLocation,
    )

    location = ModelSettingsStoreSecretStoreLocation.model_validate(
        {
            "provider": "infisical",
            "address": "http://192.0.2.20:8880",
            "project_id": "872e00f4-1279-49a4-8e16-a2bd961f4996",
            "environment": "dev",
            "plain_http_hosts": ["192.0.2.20"],
            "identity_file": ".omnibase/.env",
            "client_id_ref": "INFISICAL_CLIENT_ID",
            "client_secret_ref": "INFISICAL_CLIENT_SECRET",
        }
    )
    handler = build_handler(secret_store=location, admin_path="/shared/valkey/X")
    store = handler._secrets._store
    assert store._overlay is not None
    assert store._overlay.provider == "infisical"
    assert store._overlay.client_secret_ref == "INFISICAL_CLIENT_SECRET"
    assert handler._secrets._read_paths == {
        "SETTINGS_STORE_ADMIN_PASSWORD": "/shared/valkey/X"
    }
