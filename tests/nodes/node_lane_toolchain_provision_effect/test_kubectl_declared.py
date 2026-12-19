# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The kubectl tool the committed table declares for the operator Mac (OMN-19998)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import pytest

from omnimarket.nodes.node_lane_toolchain_provision_effect.handlers.adapter_host_files import (
    load_table,
)
from omnimarket.nodes.node_lane_toolchain_provision_effect.handlers.handler_lane_toolchain_provision import (
    HandlerLaneToolchainProvision,
)
from omnimarket.nodes.node_lane_toolchain_provision_effect.models import (
    ModelLaneToolchainProvisionRequest,
)
from tests.nodes.node_lane_toolchain_provision_effect.test_lane_toolchain_provision import (
    FakeHost,
    overlay,
)

pytestmark = pytest.mark.unit


def test_kubectl_is_declared_for_the_operator_mac_and_probes_the_client() -> None:
    table = load_table()
    assert tuple(table.tools["kubectl"].probe) == ("kubectl", "version", "--client")
    assert table.tools["kubectl"].repair.kind == "install"
    assert "kubectl" in table.hosts["h200"]
    assert table.hosts["h200"].index("kubectl") < table.hosts["h200"].index("pyright")


def test_a_dangling_kubectl_is_installed_by_the_overlay_argv_and_reprobed() -> None:
    table = load_table().model_copy(update={"hosts": {"lane-a.test": ("kubectl",)}})
    install = ("brew", "install", "kubernetes-cli")

    class DanglingKubectl(FakeHost):
        installed = False

        def run(self, argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
            self.ran.append(tuple(argv))
            if tuple(argv) == install:
                self.installed = True
                return 0, "installed"
            if self.installed:
                return 0, "Client Version: v1.36.2"
            return 127, "FileNotFoundError"

    port = DanglingKubectl()
    handler = HandlerLaneToolchainProvision(overlay({"kubectl": install}), table, port)
    request = ModelLaneToolchainProvisionRequest(host="lane-a.test")
    assert [s.state for s in handler.handle(request).steps] == ["changed"]
    assert port.ran == [
        table.tools["kubectl"].probe,
        install,
        table.tools["kubectl"].probe,
    ]
    port.ran.clear()
    assert [s.state for s in handler.handle(request).steps] == ["unchanged"]
