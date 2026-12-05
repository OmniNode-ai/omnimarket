# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The host row model's ``extra_model_ports`` column: a second serving port beside ``model_port``.

A lab host that serves two models declares its first on ``model_port`` (8111) and the others on
``extra_model_ports`` (8112). The table is written inline so the check runs on every runner.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_keys import resolve_lab_hosts_table
from omnimarket.models.overlay_keys.model_overlay_documents import ModelLabHostRow

pytestmark = pytest.mark.unit


def test_a_row_declares_a_second_serving_port_beside_the_first() -> None:
    row = ModelLabHostRow(
        name="h201", target="h201", model_port=8111, extra_model_ports=(8112,)
    )
    assert row.model_port == 8111
    assert row.extra_model_ports == (8112,)


def test_a_row_without_extra_ports_still_loads_with_none() -> None:
    row = ModelLabHostRow(name="h053", target="h053", model_port=8111)
    assert row.extra_model_ports == ()


@pytest.mark.parametrize("bad", [0, 65536, -1])
def test_an_extra_port_outside_the_port_range_is_refused(bad: int) -> None:
    with pytest.raises(ValidationError, match="extra_model_ports"):
        ModelLabHostRow(
            name="h201", target="h201", model_port=8111, extra_model_ports=(bad,)
        )


def test_an_extra_port_equal_to_the_model_port_is_refused() -> None:
    with pytest.raises(ValidationError, match="extra_model_ports"):
        ModelLabHostRow(
            name="h201", target="h201", model_port=8111, extra_model_ports=(8111,)
        )


def test_a_repeated_extra_port_is_refused() -> None:
    with pytest.raises(ValidationError, match="extra_model_ports"):
        ModelLabHostRow(
            name="h201",
            target="h201",
            model_port=8111,
            extra_model_ports=(8112, 8112),
        )


def test_extra_ports_without_a_model_port_are_refused() -> None:
    with pytest.raises(ValidationError, match="extra_model_ports"):
        ModelLabHostRow(name="h201", target="h201", extra_model_ports=(8112,))


def test_the_table_loader_reads_the_cell_and_names_a_bad_one(tmp_path: Path) -> None:
    table = tmp_path / "lab_run_hosts.yaml"
    table.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": "h201",
                        "target": "h201",
                        "model_port": 8111,
                        "extra_model_ports": [8112],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    loaded = resolve_lab_hosts_table({"ONEX_LAB_RUN_HOSTS": str(table)})
    assert loaded.hosts[0].extra_model_ports == (8112,)

    table.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": "h201",
                        "target": "h201",
                        "model_port": 8111,
                        "extra_model_ports": [8111],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(NodeOverlayError, match=r"hosts\.0"):
        resolve_lab_hosts_table({"ONEX_LAB_RUN_HOSTS": str(table)})
