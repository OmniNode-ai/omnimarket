# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One command writes a bus forwarder's login file from stored names, whole or not at all (OMN-24239 AC27)."""

from __future__ import annotations

import hashlib
import logging
import stat
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.nodes.node_secret_store_effect.handlers.handler_lane_credential_map import (
    HandlerLaneCredentialMap,
)
from omnimarket.nodes.node_secret_store_effect.models.model_lane_credential_map import (
    ModelLaneCredentialMapRequest,
    load_lane_credential_map_bindings,
)
from omnimarket.nodes.node_secret_store_effect.runtime_secret_store_cli import (
    read_lane_credential_names,
)
from tests.unit.nodes.node_secret_store_effect.test_handler_secret_store import (
    _FakeSecretStore,
    _handler,
)

pytestmark = pytest.mark.unit

_CONTRACT = (
    Path(__file__).resolve().parents[4]
    / "src/omnimarket/nodes/node_secret_store_effect/contract.yaml"
)
_BINDING = "lane_mirror"
_FIELDS = ("username", "password")
_REFS = ("lane.source.kafka.scram", "lane.dev.kafka.scram")
# stored name by ref and field, and the made-up value the fake store holds for it
_NAMES = {
    ref: {field: f"FIXTURE_{ref.split('.')[1]}_{field}".upper() for field in _FIELDS}
    for ref in _REFS
}
_VALUES = {
    name: f"fixture: {index} 'quoted' # not a comment"
    for index, name in enumerate(n for names in _NAMES.values() for n in names.values())
}


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    path.mkdir(mode=0o700)
    return path


def _writer(
    home: Path, values: dict[str, str], section: Any = _NAMES
) -> HandlerLaneCredentialMap:
    store = _FakeSecretStore({f"/shared/env/{k}": v for k, v in values.items()})
    return HandlerLaneCredentialMap(
        store_handler=_handler(store),
        home=home,
        bindings=load_lane_credential_map_bindings(_CONTRACT),
        read_names=read_lane_credential_names(_names_file(home, section)),
    )


def _names_file(home: Path, section: Any) -> Path:
    path = home / "names.yaml"
    path.write_text(
        yaml.safe_dump({"lane_credential_names": section, "another_section": {}}),
        encoding="utf-8",
    )
    return path


def _target(home: Path) -> Path:
    binding = load_lane_credential_map_bindings(_CONTRACT)[_BINDING]
    return home / binding.home_relative_path


async def test_writes_one_entry_per_ref_and_reports_only_digests(
    home: Path,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.DEBUG)
    result = await _writer(home, _VALUES).handle(
        ModelLaneCredentialMapRequest(binding=_BINDING)
    )

    assert result.status == "written"
    target = _target(home)
    assert yaml.safe_load(target.read_text(encoding="utf-8")) == {
        ref: {field: _VALUES[name] for field, name in names.items()}
        for ref, names in _NAMES.items()
    }
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert list(target.parent.iterdir()) == [target]
    assert set(result.credential_refs) == set(_REFS)
    assert {r.name: r.sha256 for r in result.secrets} == {
        name: hashlib.sha256(value.encode()).hexdigest()
        for name, value in _VALUES.items()
    }
    captured = capsys.readouterr()
    for text in (result.model_dump_json(), caplog.text, captured.out, captured.err):
        assert not any(value in text for value in _VALUES.values())


async def test_one_absent_name_writes_no_file(home: Path) -> None:
    absent = _NAMES[_REFS[1]]["password"]
    held = {name: value for name, value in _VALUES.items() if name != absent}

    result = await _writer(home, held).handle(
        ModelLaneCredentialMapRequest(binding=_BINDING)
    )

    assert result.status == "missing"
    assert [r.name for r in result.secrets if not r.present] == [absent]
    assert not _target(home).exists()


@pytest.mark.parametrize(
    "section",
    [
        {},
        {_REFS[0]: {"username": "FIXTURE_ONLY"}},
        {_REFS[0]: {"username": "FIXTURE_ONLY", "password": "not a name"}},
        {_REFS[0]: "FIXTURE_ONLY"},
    ],
)
async def test_an_unusable_setting_is_refused(home: Path, section: Any) -> None:
    result = await _writer(home, _VALUES, section).handle(
        ModelLaneCredentialMapRequest(binding=_BINDING)
    )

    assert result.status == "refused"
    assert result.secrets == ()
    assert not _target(home).exists()


async def test_no_names_and_no_settings_store_is_refused(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ONEX_SETTINGS_STORE_KIND", raising=False)
    writer = HandlerLaneCredentialMap(
        store_handler=_handler(_FakeSecretStore({})),
        home=home,
        bindings=load_lane_credential_map_bindings(_CONTRACT),
        read_names=read_lane_credential_names(None),
    )

    result = await writer.handle(ModelLaneCredentialMapRequest(binding=_BINDING))

    assert result.status == "refused"
    assert not _target(home).exists()


async def test_an_undeclared_binding_is_refused(home: Path) -> None:
    result = await _writer(home, _VALUES).handle(
        ModelLaneCredentialMapRequest(binding="not_declared")
    )
    assert result.status == "refused"


def test_the_contract_names_no_stored_name_host_or_address() -> None:
    declared = yaml.safe_load(_CONTRACT.read_text(encoding="utf-8"))
    assert declared["lane_credential_maps"] == {
        _BINDING: {
            "setting": "node_bus_forwarder_effect",
            "folder": "/shared/env",
            "home_relative_path": ".lane-mirror/lane-credentials.yaml",
        }
    }
