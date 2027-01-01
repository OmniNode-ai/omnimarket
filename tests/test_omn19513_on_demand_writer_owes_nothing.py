# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A writer with no subscribed topic owes no row to a table others owe (OMN-19513)."""

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_projection_freshness_alert_effect.handlers.load_declared_tables import (
    load_declared_tables,
)

pytestmark = pytest.mark.unit


def _contract(nodes_dir: Path, node: str, topics: list[str]) -> None:
    folder = nodes_dir / f"node_{node}"
    folder.mkdir()
    (folder / "contract.yaml").write_text(
        yaml.safe_dump(
            {
                "name": f"node_{node}",
                "db_io": {
                    "db_tables": [
                        {
                            "name": "alpha_rows",
                            "database_ref": "application",
                            "schema": "public",
                            "access": "read_write",
                        }
                    ]
                },
                "event_bus": {"subscribe_topics": topics},
            }
        ),
        encoding="utf-8",
    )


def _writers(nodes_dir: Path) -> list[str]:
    (table,) = load_declared_tables(nodes_dir, writer_group_name="x.{writer}")
    return [writer.node for writer in table.writers]


def test_on_demand_writer_is_left_out_of_a_table_another_writer_owes(
    tmp_path: Path,
) -> None:
    _contract(tmp_path, "alpha", ["evt.a"])
    _contract(tmp_path, "replay", [])
    assert _writers(tmp_path) == ["node_alpha"]


def test_table_with_only_on_demand_writers_keeps_them(tmp_path: Path) -> None:
    _contract(tmp_path, "replay", [])
    assert _writers(tmp_path) == ["node_replay"]
