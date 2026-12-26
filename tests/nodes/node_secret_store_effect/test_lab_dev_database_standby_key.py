# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28366: the password the store generates for the standby's login is the one its pod is handed."""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any

import pytest
import yaml

import omnimarket.nodes.node_secret_store_effect as node
from omnimarket.models.secret_store.model_generate_key_request import (
    ModelGenerateKeyRequest,
)
from omnimarket.models.secret_store.model_secret_store_result import (
    EnumSecretStoreOutcome,
)
from omnimarket.nodes.node_secret_store_effect.adapters import IdentityFileStore
from omnimarket.nodes.node_secret_store_effect.handlers.handler_generate_key import (
    HandlerGenerateKey,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_house_model_key import (
    HOST_ENV_FILE,
    host_env_overlay,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_file import (
    HandlerSecretFile,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    HandlerSecretStore,
)
from omnimarket.nodes.node_secret_store_effect.models.model_secret_file import (
    ModelSecretFileRequest,
    load_secret_file_bindings,
)
from tests.unit.nodes.node_secret_store_effect.fake_infisical import (
    running_fake_store,
)
from tests.unit.nodes.node_secret_store_effect.test_generate_key import _host

pytestmark = pytest.mark.unit

NAME = "lab_dev_database_standby_password"


def _contract() -> dict[str, Any]:
    text = (Path(node.__file__).parent / "contract.yaml").read_text(encoding="utf-8")
    loaded: dict[str, Any] = yaml.safe_load(text)
    return loaded


def test_the_generated_password_is_the_one_written_for_the_pod() -> None:
    contract = _contract()
    generated = contract["generated_keys"][NAME]
    written = contract["secret_files"][NAME]
    assert (written["folder"], written["key"]) == (
        generated["folder"],
        generated["key"],
    )


def test_the_password_is_long_and_written_as_it_is_stored() -> None:
    contract = _contract()
    assert contract["generated_keys"][NAME]["bytes"] >= 32
    assert contract["secret_files"][NAME]["encoding"] == "raw"


def test_the_password_file_stays_under_the_pods_home() -> None:
    path = Path(_contract()["secret_files"][NAME]["home_relative_path"])
    assert not path.is_absolute()
    assert ".." not in path.parts


def test_no_other_binding_shares_the_stored_key() -> None:
    contract = _contract()
    key = contract["generated_keys"][NAME]["key"]
    for section in ("generated_keys", "secret_files"):
        assert [
            name for name, entry in contract[section].items() if entry.get("key") == key
        ] == [NAME]


def _writer(home: Path, onex_home: Path) -> HandlerSecretFile:
    """The file writer over the store the home's env file names, as the generator reads it."""
    return HandlerSecretFile(
        store_handler=HandlerSecretStore(
            overlay=host_env_overlay(home),
            onex_home=onex_home,
            bootstrap_store=IdentityFileStore(home / HOST_ENV_FILE),
        ),
        home=home,
        bindings=load_secret_file_bindings(
            Path(node.__file__).parent / "contract.yaml"
        ),
    )


async def _generate_then_write(
    tmp_path: Path, *, already_stored: str | None = None
) -> tuple[EnumSecretStoreOutcome, str, str, Path]:
    """Both handlers over one fake store: (outcome, stored value, file status, file)."""
    tmp_path.mkdir(exist_ok=True)
    declared = _contract()["secret_files"][NAME]
    slot = (declared["folder"], declared["key"])
    onex_home = tmp_path / "onex_home"
    with running_fake_store() as (address, state):
        home = _host(tmp_path, address)
        home.chmod(0o700)  # the writer refuses a home another user can write
        if already_stored is not None:
            state.secrets[slot] = already_stored
        generated = await HandlerGenerateKey(home=home, onex_home=onex_home).handle(
            ModelGenerateKeyRequest(name=NAME)
        )
        written = await _writer(home, onex_home).handle(
            ModelSecretFileRequest(binding=NAME)
        )
        assert list(state.secrets) == [slot]
        stored = state.secrets[slot]
    return (
        generated.outcome,
        stored,
        written.status,
        home / declared["home_relative_path"],
    )


async def test_the_node_generates_the_password_and_writes_that_stored_key(
    tmp_path: Path,
) -> None:
    outcome, stored, status, path = await _generate_then_write(tmp_path)
    assert outcome is EnumSecretStoreOutcome.CREATED
    assert len(stored) >= 32
    assert status == "written"
    assert path.read_bytes() == stored.encode()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


async def test_each_empty_store_is_given_its_own_password(tmp_path: Path) -> None:
    _, first, _, _ = await _generate_then_write(tmp_path / "a")
    _, second, _, _ = await _generate_then_write(tmp_path / "b")
    assert first != second


async def test_a_stored_password_is_kept_and_is_the_one_written(
    tmp_path: Path,
) -> None:
    earlier = "stored-before-this-run-0123456789abcdef"
    outcome, stored, status, path = await _generate_then_write(
        tmp_path, already_stored=earlier
    )
    assert outcome is EnumSecretStoreOutcome.EXISTS
    assert stored == earlier
    assert status == "written"
    assert path.read_bytes() == earlier.encode()
