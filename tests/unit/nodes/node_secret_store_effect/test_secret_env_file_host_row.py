# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25104: write_env_file for one named row of a list overlay (the dashboard host rows).

Failure modes, each a test below: the named row is absent or declared twice; the row lacks the
binding's path or name; a section binding is asked for a row, or a row binding for none; the
existing section binding still resolves unchanged; the value never leaves the handler.
"""

from __future__ import annotations

import hashlib
import secrets
import stat
from pathlib import Path

import pytest
import yaml

from omnimarket.models.secret_store.model_secret_env_file import (
    ModelSecretEnvFileRequest,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_env_file import (
    HandlerSecretEnvFile,
)
from tests.unit.nodes.node_secret_store_effect.test_handler_secret_store import (
    _FakeSecretStore,
    _handler,
)

pytestmark = pytest.mark.unit

_ROW_KEY = "omnidash_host.secret_env_file"
_SECTION_KEY = "floor_fill_live.store_dsn_env_file"
_NAME = "KEYCLOAK_CLIENT_SECRET"
_FOLDER = "/shared/env"
_HOST_NODE = "node_omnidash_host_effect"


@pytest.fixture
def value() -> str:
    return "kc-" + secrets.token_hex(24)


def _host_row(name: str, home: Path, **extra: object) -> dict[str, object]:
    row: dict[str, object] = {
        "name": name,
        "secret_env_file": str(home / ".config" / name / "secret.env"),
        "secret_env_name": _NAME,
    }
    row.update(extra)
    return {k: v for k, v in row.items() if v is not None}


def _overlays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, object]]
) -> None:
    root = tmp_path / "overlays"
    host = root / _HOST_NODE / "overlay.yaml"
    host.parent.mkdir(parents=True)
    host.write_text(yaml.safe_dump({"hosts": rows}), encoding="utf-8")
    floor = root / "node_floor_fill_orchestrator" / "overlay.yaml"
    floor.parent.mkdir(parents=True)
    floor.write_text(
        yaml.safe_dump(
            {
                "floor_fill_live": {
                    "store_dsn_env": "FLOOR_DSN",
                    "store_dsn_env_file": str(tmp_path / "floor" / "fill.env"),
                }
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_SKILL_OVERLAY_ROOTS", str(root))


def _make(
    tmp_path: Path, value: str, extra: dict[str, str] | None = None
) -> HandlerSecretEnvFile:
    store = _FakeSecretStore({f"{_FOLDER}/{_NAME}": value, **(extra or {})})
    return HandlerSecretEnvFile(store_handler=_handler(store), home=tmp_path)


def _request(**kwargs: object) -> ModelSecretEnvFileRequest:
    values: dict[str, object] = {"overlay_key": _ROW_KEY, "folder": _FOLDER}
    values.update(kwargs)
    return ModelSecretEnvFileRequest.model_validate(values)


async def test_host_row_binding_writes_the_named_rows_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _overlays(
        tmp_path, monkeypatch, [_host_row("h-a", tmp_path), _host_row("h-b", tmp_path)]
    )
    result = await _make(tmp_path, value).handle(_request(row="h-b"))
    assert result.status == "written"
    written = tmp_path / ".config" / "h-b" / "secret.env"
    assert written.read_text(encoding="utf-8") == f"{_NAME}={value}\n"
    assert stat.S_IMODE(written.stat().st_mode) == 0o600
    assert not (tmp_path / ".config" / "h-a").exists()
    assert [(r.name, r.present) for r in result.secrets] == [(_NAME, True)]
    assert result.secrets[0].sha256 == hashlib.sha256(value.encode()).hexdigest()
    assert value not in result.model_dump_json()
    assert value not in repr(result)


async def test_host_row_binding_refuses_an_undeclared_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _overlays(tmp_path, monkeypatch, [_host_row("h-a", tmp_path)])
    result = await _make(tmp_path, value).handle(_request(row="h-z"))
    assert result.status == "refused"
    assert not (tmp_path / ".config").exists()


async def test_host_row_binding_refuses_a_row_declared_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _overlays(
        tmp_path, monkeypatch, [_host_row("h-a", tmp_path), _host_row("h-a", tmp_path)]
    )
    result = await _make(tmp_path, value).handle(_request(row="h-a"))
    assert result.status == "refused"
    assert not (tmp_path / ".config").exists()


@pytest.mark.parametrize("missing", ["secret_env_file", "secret_env_name"])
async def test_host_row_binding_refuses_a_row_without_the_bound_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str, missing: str
) -> None:
    _overlays(tmp_path, monkeypatch, [_host_row("h-a", tmp_path, **{missing: None})])
    result = await _make(tmp_path, value).handle(_request(row="h-a"))
    assert result.status == "refused"
    assert not (tmp_path / ".config").exists()


async def test_row_and_section_bindings_refuse_the_other_request_shape(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _overlays(tmp_path, monkeypatch, [_host_row("h-a", tmp_path)])
    handler = _make(tmp_path, value, {f"{_FOLDER}/FLOOR_DSN": "dsn-" + value})
    assert (await handler.handle(_request())).status == "refused"
    section_with_row = _request(overlay_key=_SECTION_KEY, row="h-a")
    assert (await handler.handle(section_with_row)).status == "refused"
    assert not (tmp_path / ".config").exists()
    assert not (tmp_path / "floor").exists()


async def test_section_binding_still_writes_without_a_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    _overlays(tmp_path, monkeypatch, [_host_row("h-a", tmp_path)])
    handler = _make(tmp_path, value, {f"{_FOLDER}/FLOOR_DSN": "dsn-" + value})
    result = await handler.handle(_request(overlay_key=_SECTION_KEY))
    assert result.status == "written"
    assert (tmp_path / "floor" / "fill.env").read_text(encoding="utf-8") == (
        f"FLOOR_DSN=dsn-{value}\n"
    )


async def test_host_row_binding_reads_an_overlay_file_the_caller_pins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.delenv("ONEX_SKILL_OVERLAY_ROOTS", raising=False)
    pinned = tmp_path / "pinned.yaml"
    pinned.write_text(
        yaml.safe_dump({"hosts": [_host_row("h-a", tmp_path)]}), encoding="utf-8"
    )
    store = _FakeSecretStore({f"{_FOLDER}/{_NAME}": value})
    handler = HandlerSecretEnvFile(
        store_handler=_handler(store),
        home=tmp_path,
        overlay_files={_HOST_NODE: pinned},
    )
    result = await handler.handle(_request(row="h-a"))
    assert result.status == "written"
