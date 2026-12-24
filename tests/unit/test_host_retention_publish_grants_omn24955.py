# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Every login that runs the host retention node may write what it publishes; an absent folder is reported (OMN-24955)."""

from __future__ import annotations

from importlib import resources
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.broker_acl import (
    ModelBrokerAclDeriveRequest,
    ModelBrokerAclPrincipalsOverlay,
)
from omnimarket.nodes.node_broker_acl_overlay_render_compute.handlers.handler_broker_acl_derive import (
    HandlerBrokerAclDerive,
)
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.contract_topics import (
    load_topic_uses,
)
from omnimarket.nodes.node_broker_acl_reconcile_effect.handlers.handler_broker_acl_reconcile import (
    aggregate_declared_grants,
)
from omnimarket.nodes.node_host_retention_effect.runtime_host_retention_tick import (
    main,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    run,
    scratch_class,
)

pytestmark = pytest.mark.unit

_NODE = "node_host_retention_effect"
_LOGINS = ("User:lane-login-a", "User:lane-login-b")


def _published_topics() -> set[str]:
    """Every topic the contract says this node publishes: its terminal event and its dispatch terminal events."""
    contract = yaml.safe_load(
        resources.files(f"omnimarket.nodes.{_NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return {
        contract["terminal_event"],
        *contract["runtime_dispatch"]["terminal_events"].values(),
    }


def test_every_login_that_runs_the_node_is_derived_a_write_on_every_published_topic() -> (
    None
):
    overlay = ModelBrokerAclPrincipalsOverlay.model_validate(
        {
            "scope": "broker_acl_principals",
            "ticket": "OMN-24955",
            "why": "fixture",
            "roles": [
                {
                    "name": "lab_units",
                    "role": "fixture",
                    "nodes": [_NODE],
                    "principals": list(_LOGINS),
                }
            ],
        }
    )
    result = HandlerBrokerAclDerive().handle(
        ModelBrokerAclDeriveRequest(
            scope="broker_acl_principals",
            topic_uses=load_topic_uses(),
            principals=overlay,
        )
    )
    derived = {(r.principal, r.name, r.operation.value) for r in result.rows}
    wanted = {
        (login, topic, operation)
        for login in _LOGINS
        for topic in _published_topics()
        for operation in ("WRITE", "DESCRIBE")
    }
    assert wanted - derived == set()


def test_the_contract_declares_a_grant_for_every_published_topic() -> None:
    declared = {(r["name"], r["operation"]) for r in aggregate_declared_grants()}
    wanted = {
        (topic, operation)
        for topic in _published_topics()
        for operation in ("WRITE", "DESCRIBE")
    }
    assert wanted - declared == set()


def test_an_absent_declared_folder_is_reported_and_is_not_an_error(
    tmp_path: Path,
) -> None:
    missing_cache = tmp_path / "gone" / "uv-cache"
    missing_root = tmp_path / "gone" / "scratch"
    result = run(
        tmp_path,
        {
            "age_classes": [scratch_class(missing_root)],
            "uv_caches": [
                {
                    "path": str(missing_cache),
                    "uv_binary": "uv",
                    "min_gib": 1,
                    "timeout_seconds": 5,
                }
            ],
        },
        classes=("lane_scratch", "uv_cache"),
    )
    assert result.status == "ok"
    assert result.errors == ()
    assert set(result.absent) == {str(missing_root), str(missing_cache)}


class _Publisher:
    def __init__(self) -> None:
        self.topics: list[str] = []

    def publish(self, *, topic: str, **_: Any) -> bool:
        self.topics.append(topic)
        return True


def test_the_tick_names_an_absent_cache_and_raises_no_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    missing = tmp_path / "gone" / "uv-cache"
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(
        yaml.safe_dump(
            {
                "hosts": [
                    {
                        "name": "pool-a",
                        "docker_timeout_seconds": 5,
                        "uv_caches": [
                            {
                                "path": str(missing),
                                "uv_binary": "uv",
                                "min_gib": 1,
                                "timeout_seconds": 5,
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ONEX_HOST_RETENTION_OVERLAY", str(overlay))
    publisher = _Publisher()
    code = main(["--host", "pool-a", "--class", "uv_cache"], publisher=publisher)
    out = capsys.readouterr().out
    assert code == 0
    assert str(missing) in out
    assert publisher.topics == []
