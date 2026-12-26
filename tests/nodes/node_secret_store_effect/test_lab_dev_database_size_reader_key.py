# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28366: the password the store generates for the size-reading login is the one its pod is handed."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

import omnimarket.nodes.node_secret_store_effect as node

pytestmark = pytest.mark.unit

NAME = "lab_dev_database_size_reader_password"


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
