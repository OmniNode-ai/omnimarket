# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The settings store bootstrap overlay has a typed model the overlay home pin check can load it through (OMN-26774).

The document is the one the overlay home writes: ``bootstrap`` (where the store is) and ``secret_refs`` (the names of the
three logins' passwords). The ACL apply entry reads the store address through the same model.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.models.overlay_documents.model_settings_store_bootstrap_overlay import (
    ModelSettingsStoreBootstrapOverlay,
)
from omnimarket.nodes.node_settings_store_acl_apply_effect.runtime_settings_store_acl_apply import (
    main,
    store_inputs_from_overlay,
)

_DOC: dict[str, Any] = {
    "bootstrap": {
        "ONEX_SETTINGS_STORE_KIND": "store_valkey",
        "ONEX_SETTINGS_STORE_ADDRESS": "192.0.2.10",
        "ONEX_SETTINGS_STORE_PORT": "16379",
        "ONEX_SETTINGS_STORE_DATABASE": "0",
        "ONEX_SETTINGS_STORE_KEY_PREFIX": "settings:v1",
        "ONEX_SETTINGS_STORE_LOGIN": "settings-store-reader",
        "ONEX_SETTINGS_STORE_ADMIN_LOGIN": "default",
        "ONEX_SETTINGS_STORE_WRITER_LOGIN": "settings-store-writer",
        "ONEX_SETTINGS_STORE_READER_LOGIN": "settings-store-reader",
        "ONEX_SETTINGS_STORE_CACHE_LOGIN": "settings-store-cache",
        "ONEX_SETTINGS_STORE_CACHE_KEY_PATTERN": "cache:settings:*",
    },
    "secret_store": {
        "provider": "infisical",
        "address": "http://192.0.2.20:8880",
        "project_id": "872e00f4-1279-49a4-8e16-a2bd961f4996",
        "environment": "dev",
        "root_folder": "/",
        "plain_http_hosts": ["192.0.2.20"],
        "identity_file": ".omnibase/.env",
        "client_id_ref": "INFISICAL_CLIENT_ID",
        "client_secret_ref": "INFISICAL_CLIENT_SECRET",
    },
    "secret_refs": {
        "admin_path": "/shared/valkey/VALKEY_PASSWORD",
        "writer": "ONEX_SETTINGS_STORE_WRITER_PASSWORD",
        "reader": "ONEX_SETTINGS_STORE_PASSWORD",
        "cache": "ONEX_SETTINGS_STORE_CACHE_PASSWORD",
    },
}


def _without(name: str) -> dict[str, Any]:
    doc = {k: dict(v) for k, v in _DOC.items()}
    del doc["bootstrap"][name]
    return doc


def test_the_overlay_as_the_patch_writes_it_loads() -> None:
    doc = ModelSettingsStoreBootstrapOverlay.model_validate(_DOC)
    assert doc.bootstrap.address == "192.0.2.10"
    assert doc.bootstrap.port == 16379
    assert doc.secret_refs.reader == "ONEX_SETTINGS_STORE_PASSWORD"


@pytest.mark.parametrize(
    "name",
    list(_DOC["bootstrap"]),
)
def test_a_missing_bootstrap_input_is_refused(name: str) -> None:
    with pytest.raises(ValidationError):
        ModelSettingsStoreBootstrapOverlay.model_validate(_without(name))


def test_the_four_login_names_and_the_cache_key_pattern_are_declared() -> None:
    inputs = ModelSettingsStoreBootstrapOverlay.model_validate(_DOC).bootstrap
    assert (inputs.admin_login, inputs.writer_login) == (
        "default",
        "settings-store-writer",
    )
    assert (inputs.reader_login, inputs.cache_login) == (
        "settings-store-reader",
        "settings-store-cache",
    )
    assert inputs.cache_key_pattern == "cache:settings:*"


def test_the_reader_login_the_backend_reads_is_the_declared_reader() -> None:
    doc = {k: dict(v) for k, v in _DOC.items()}
    doc["bootstrap"]["ONEX_SETTINGS_STORE_READER_LOGIN"] = "someone-else"
    with pytest.raises(ValidationError, match="reader"):
        ModelSettingsStoreBootstrapOverlay.model_validate(doc)


def test_the_secret_store_location_is_declared_and_holds_no_value() -> None:
    doc = ModelSettingsStoreBootstrapOverlay.model_validate(_DOC)
    assert doc.secret_store.provider == "infisical"
    assert doc.secret_store.client_secret_ref == "INFISICAL_CLIENT_SECRET"
    bad = {**_DOC, "secret_store": {**_DOC["secret_store"], "client_secret": "x"}}
    with pytest.raises(ValidationError):
        ModelSettingsStoreBootstrapOverlay.model_validate(bad)


def test_the_entry_reads_the_logins_and_pattern_through_the_model(
    tmp_path: Path,
) -> None:
    path = tmp_path / "overlay.yaml"
    path.write_text(yaml.safe_dump(_DOC), encoding="utf-8")
    inputs = store_inputs_from_overlay(path)
    assert inputs["ONEX_SETTINGS_STORE_ADMIN_LOGIN"] == "default"
    assert inputs["ONEX_SETTINGS_STORE_WRITER_LOGIN"] == "settings-store-writer"
    assert inputs["ONEX_SETTINGS_STORE_READER_LOGIN"] == "settings-store-reader"
    assert inputs["ONEX_SETTINGS_STORE_CACHE_LOGIN"] == "settings-store-cache"
    assert inputs["ONEX_SETTINGS_STORE_CACHE_KEY_PATTERN"] == "cache:settings:*"


def test_main_dry_runs_from_the_overlay_alone(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "overlay.yaml"
    path.write_text(yaml.safe_dump(_DOC), encoding="utf-8")
    assert main(["--overlay-file", str(path), "--dry-run"]) == 0
    out = capsys.readouterr().out
    for login in (
        "settings-store-writer",
        "settings-store-reader",
        "settings-store-cache",
    ):
        assert login in out


def test_a_missing_address_is_refused_naming_it() -> None:
    with pytest.raises(ValidationError, match="ONEX_SETTINGS_STORE_ADDRESS"):
        ModelSettingsStoreBootstrapOverlay.model_validate(
            _without("ONEX_SETTINGS_STORE_ADDRESS")
        )


def test_a_setting_beyond_where_the_store_is_is_refused() -> None:
    doc = {k: dict(v) for k, v in _DOC.items()}
    doc["bootstrap"]["floor_fill.sent_window_minutes"] = "30"
    with pytest.raises(ValidationError):
        ModelSettingsStoreBootstrapOverlay.model_validate(doc)


def test_a_top_level_extra_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelSettingsStoreBootstrapOverlay.model_validate({**_DOC, "settings": {}})


def test_a_missing_secret_ref_is_refused() -> None:
    doc = {k: dict(v) for k, v in _DOC.items()}
    del doc["secret_refs"]["cache"]
    with pytest.raises(ValidationError):
        ModelSettingsStoreBootstrapOverlay.model_validate(doc)


def test_the_entry_reads_the_store_address_through_the_model(tmp_path: Path) -> None:
    path = tmp_path / "overlay.yaml"
    path.write_text(yaml.safe_dump(_DOC), encoding="utf-8")
    inputs = store_inputs_from_overlay(path)
    assert inputs["ONEX_SETTINGS_STORE_ADDRESS"] == "192.0.2.10"
    assert inputs["ONEX_SETTINGS_STORE_PORT"] == "16379"
    assert inputs["ONEX_SETTINGS_STORE_DATABASE"] == "0"
    assert inputs["ONEX_SETTINGS_STORE_KEY_PREFIX"] == "settings:v1"


def test_the_entry_refuses_an_overlay_without_an_address(tmp_path: Path) -> None:
    path = tmp_path / "overlay.yaml"
    path.write_text(
        yaml.safe_dump(_without("ONEX_SETTINGS_STORE_ADDRESS")), encoding="utf-8"
    )
    with pytest.raises(ValidationError):
        store_inputs_from_overlay(path)


def test_the_entry_has_no_hard_coded_store_address() -> None:
    source = Path(
        "src/omnimarket/nodes/node_settings_store_acl_apply_effect/runtime_settings_store_acl_apply.py"
    ).read_text(encoding="utf-8")
    assert "16379" not in source
    assert "100.109" not in source


def test_main_refuses_a_bad_overlay_with_a_nonzero_exit(tmp_path: Path) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(_without("ONEX_SETTINGS_STORE_ADDRESS")), encoding="utf-8"
    )
    boot = tmp_path / "boot.env"
    boot.write_text("ONEX_SETTINGS_STORE_ADMIN_LOGIN=x\n", encoding="utf-8")
    assert (
        main(
            ["--bootstrap-file", str(boot), "--overlay-file", str(overlay), "--dry-run"]
        )
        == 2
    )
