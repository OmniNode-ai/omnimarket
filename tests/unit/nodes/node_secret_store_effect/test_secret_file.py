# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Proof for writing one multi-line store secret to a private file (OMN-28006).

The fixture is the base64 form of a generated throwaway ed25519 key, the form the
seed path stores. It protects nothing and is never a real key.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import stat
from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_file import (
    HandlerSecretFile,
)
from omnimarket.nodes.node_secret_store_effect.models.model_secret_file import (
    ModelSecretFileRequest,
    ModelSecretFileResult,
    load_secret_file_bindings,
)
from tests.unit.nodes.node_secret_store_effect.test_handler_secret_store import (
    _FakeSecretStore,
    _handler,
)

pytestmark = pytest.mark.unit

_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "fixtures"
    / "secret_files"
    / "throwaway_id_ed25519.b64"
)
_CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_secret_store_effect/contract.yaml"
)
_BINDING = "fill_tick_ssh_id_ed25519"
_STORED = "/shared/env/FILL_TICK_SSH_ID_ED25519_B64"


@pytest.fixture
def stored() -> str:
    return _FIXTURE.read_text(encoding="utf-8").strip()


@pytest.fixture
def expected(stored: str) -> bytes:
    return base64.b64decode(stored, validate=True)


def _handle(tmp_path: Path, values: dict[str, str]) -> HandlerSecretFile:
    return HandlerSecretFile(
        store_handler=_handler(_FakeSecretStore(values)),
        home=tmp_path,
        bindings=load_secret_file_bindings(_CONTRACT),
    )


def _request() -> ModelSecretFileRequest:
    return ModelSecretFileRequest(binding=_BINDING)


def test_fixture_is_a_multi_line_file(expected: bytes) -> None:
    assert expected.count(b"\n") > 1
    assert expected.endswith(b"\n")


def test_contract_declares_the_bindings() -> None:
    declared = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))["secret_files"]
    assert {name: binding["encoding"] for name, binding in declared.items()} == {
        "fill_tick_ssh_id_ed25519": "base64",
        "fill_tick_ssh_known_hosts": "base64",
        "fill_tick_ssh_config": "base64",
        "lab_dev_database_standby_password": "raw",
        "lab_db_offsite_copy_key": "raw",
        "lab_db_offsite_writer_access_key_id": "raw",
        "lab_db_offsite_writer_secret_access_key": "raw",
    }
    for binding in declared.values():
        assert not binding["home_relative_path"].startswith("/")


async def test_write_multi_line_file_mode_0600(
    tmp_path: Path,
    stored: str,
    expected: bytes,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    ssh = tmp_path / ".ssh"
    ssh.mkdir(mode=0o700)

    result = await _handle(tmp_path, {_STORED: stored}).handle(_request())

    assert result.ok
    target = ssh / "id_ed25519"
    assert target.read_bytes() == expected
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert list(ssh.iterdir()) == [target]
    assert result.secret is not None
    assert result.secret.sha256 == hashlib.sha256(expected).hexdigest()
    captured = capsys.readouterr()
    for text in (result.model_dump_json(), caplog.text, captured.out, captured.err):
        assert stored[60:100] not in text
        assert expected.splitlines()[1].decode() not in text


async def test_write_creates_the_directory_private(
    tmp_path: Path, stored: str, expected: bytes
) -> None:
    result = await _handle(tmp_path, {_STORED: stored}).handle(_request())

    assert result.ok
    assert stat.S_IMODE((tmp_path / ".ssh").stat().st_mode) == 0o700
    assert (tmp_path / ".ssh" / "id_ed25519").read_bytes() == expected


async def test_missing_value_writes_nothing(tmp_path: Path) -> None:
    result = await _handle(tmp_path, {}).handle(_request())

    assert result.status == "missing"
    assert result.secret is not None
    assert not result.secret.present
    assert not (tmp_path / ".ssh").exists()


@pytest.mark.parametrize("bad", ["not base64 !!", "===="])
async def test_undecodable_value_is_refused(tmp_path: Path, bad: str) -> None:
    result = await _handle(tmp_path, {_STORED: bad}).handle(_request())

    assert result.status == "refused"
    assert not (tmp_path / ".ssh" / "id_ed25519").exists()


async def test_undeclared_binding_is_refused(tmp_path: Path, stored: str) -> None:
    result = await _handle(tmp_path, {_STORED: stored}).handle(
        ModelSecretFileRequest(binding="not_declared")
    )

    assert result.status == "refused"
    assert not (tmp_path / ".ssh").exists()


async def test_wide_existing_file_is_left_alone(tmp_path: Path, stored: str) -> None:
    ssh = tmp_path / ".ssh"
    ssh.mkdir(mode=0o700)
    target = ssh / "id_ed25519"
    target.write_text("unchanged", encoding="utf-8")
    target.chmod(0o640)

    result = await _handle(tmp_path, {_STORED: stored}).handle(_request())

    assert result.status == "refused"
    assert target.read_text(encoding="utf-8") == "unchanged"


async def test_symlink_target_is_refused(tmp_path: Path, stored: str) -> None:
    ssh = tmp_path / ".ssh"
    ssh.mkdir(mode=0o700)
    sentinel = tmp_path / "guard"
    sentinel.write_text("unchanged", encoding="utf-8")
    sentinel.chmod(0o600)
    (ssh / "id_ed25519").symlink_to(sentinel)

    result = await _handle(tmp_path, {_STORED: stored}).handle(_request())

    assert result.status == "refused"
    assert sentinel.read_text(encoding="utf-8") == "unchanged"


async def test_rewrite_replaces_the_file(
    tmp_path: Path, stored: str, expected: bytes
) -> None:
    ssh = tmp_path / ".ssh"
    ssh.mkdir(mode=0o700)
    target = ssh / "id_ed25519"
    target.write_text("old\n", encoding="utf-8")
    target.chmod(0o600)

    result = await _handle(tmp_path, {_STORED: stored}).handle(_request())

    assert result.ok
    assert target.read_bytes() == expected


def test_write_file_cli_fake_store(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    stored: str,
    expected: bytes,
) -> None:
    import asyncio

    from omnimarket.inference import local_byok_credential_adapter as local_adapter
    from omnimarket.nodes.node_secret_store_effect.__main__ import main

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    store_file = tmp_path / "fake-store.sqlite"
    monkeypatch.setattr(local_adapter, "default_evidence_db_path", lambda: store_file)
    fake_store = local_adapter.LocalByokCredentialStore()
    assert asyncio.run(fake_store.set_secret("FILL_TICK_SSH_ID_ED25519_B64", stored))
    onex_home = tmp_path / ".onex"
    onex_home.mkdir()
    monkeypatch.setattr(
        "omnibase_infra.doctor.delegation_doctor_support.default_onex_home",
        lambda: onex_home,
    )
    (onex_home / "config.yaml").write_text(
        "secret_store:\n  provider: local\n", encoding="utf-8"
    )

    exit_code = main(["write-file", "--binding", _BINDING])

    captured = capsys.readouterr()
    result = ModelSecretFileResult.model_validate_json(captured.out)
    assert exit_code == 0, result.status
    target = tmp_path / ".ssh" / "id_ed25519"
    assert target.read_bytes() == expected
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stored[60:100] not in captured.out + captured.err
    print(f"sha256={result.secret.sha256 if result.secret else None}")
