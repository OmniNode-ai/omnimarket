# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A lab host row may declare ``lane_env``: variables set in the environment of a lane that runs on the host (OMN-19998).

The deployment overlay's lab host rows declare ``ONEX_LAB_BROKER_SSH_TARGET`` there; the row model forbids extras, so the
overlay was refused whole by the overlay load until the model knew the cell.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from omnimarket.models.overlay_keys import ModelLabHostRow, ModelLabHostsTable

pytestmark = pytest.mark.unit


def test_lane_env_default_is_empty() -> None:
    assert ModelLabHostRow(name="h1", target="host-1").lane_env == {}


def test_lane_env_accepts_declared_variables_through_the_table() -> None:
    table = ModelLabHostsTable.model_validate(
        {
            "hosts": [
                {
                    "name": "h1",
                    "target": "host-1",
                    "lane_env": {"ONEX_LAB_BROKER_SSH_TARGET": "192.0.2.1"},
                }
            ]
        }
    )
    assert table.hosts[0].lane_env == {"ONEX_LAB_BROKER_SSH_TARGET": "192.0.2.1"}


@pytest.mark.parametrize("name", ["lower_case", "1LEADING_DIGIT", "HAS-DASH", ""])
def test_lane_env_refuses_a_name_that_is_not_an_environment_variable(
    name: str,
) -> None:
    with pytest.raises(ValidationError):
        ModelLabHostRow(name="h1", target="host-1", lane_env={name: "x"})
