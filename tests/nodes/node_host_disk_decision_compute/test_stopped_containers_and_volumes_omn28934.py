# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The cleaner commands no removal of stopped containers or of volumes, whatever their size (OMN-28934).

Both classes are read as one total: a reading names no container's restart policy and no volume's name, so a prune of
the class could take a stopped container that is set to restart, or an unnamed volume.
"""

from __future__ import annotations

import pytest

from omnimarket.models.model_host_disk_decision import ModelHostDiskPolicy
from omnimarket.nodes.node_host_disk_decision_compute.handlers.handler_host_disk_decision import (
    decide_host_disk,
)
from tests.nodes.node_host_disk_decision_compute.decision_inputs import (
    class_reading,
    example_policy_document,
    group,
    host_reading,
    request,
)

pytestmark = pytest.mark.unit


def _commanded(class_name: str) -> list[str]:
    document = example_policy_document()
    document["defaults"]["classes"] = {class_name: {"cap_bytes": 1}}
    document["hosts"] = {"example-host-a": {}}
    # One total and no entry ages, as docker is read.
    total = group("docker", "", age_days=None, bytes_=10**12)
    reading = host_reading(
        "example-host-a", classes=(class_reading(class_name, (total,)),)
    )
    decision = decide_host_disk(
        request(reading, policy=ModelHostDiskPolicy.model_validate(document))
    )
    return [command.class_name for command in decision.commands]


@pytest.mark.parametrize("class_name", ["docker_exited_containers", "docker_volumes"])
def test_no_command_removes_stopped_containers_or_volumes(class_name: str) -> None:
    assert _commanded(class_name) == []


def test_a_class_without_restart_or_name_risk_is_still_commanded() -> None:
    assert _commanded("docker_build_cache") == ["docker_build_cache"]
