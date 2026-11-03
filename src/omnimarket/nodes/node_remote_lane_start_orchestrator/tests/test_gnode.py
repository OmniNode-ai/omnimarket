# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""G-NODE for the lane start pair: contract, no hard-coded value, injection in omnibase_spi (plan task T15, AC7)."""

from __future__ import annotations

import importlib
from pathlib import Path
from typing import Any

import pytest
import yaml
from omnibase_spi.protocols.core.protocol_clock import ProtocolClock
from omnibase_spi.protocols.lane import (
    ProtocolLaneHostPool,
    ProtocolLaneHostTransport,
    ProtocolWorkLedgerStore,
)

from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    load_structured_overlay,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start_orchestrator import (
    OVERLAY_ID,
    ModelRemoteLaneStartOverlay,
    ModelRemoteLaneStartRunResult,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.models.model_remote_lane_start_orchestrator import (
    EnumRemoteLaneStartStatus as Status,
)
from omnimarket.nodes.node_remote_lane_start_orchestrator.tests.support import (
    EXIT_CODES,
    Rig,
    SteppingClock,
    build_rig,
    engine_ok_logs,
    exits,
    host_reading,
    install_overlay,
    overlay_values,
    pool_with,
    run_request,
)
from tests.node_overlay_support import install_node_overlay

pytestmark = pytest.mark.unit

NODES_ROOT = Path(__file__).resolve().parents[2]
NODES = ("node_remote_lane_start_orchestrator", "node_remote_lane_start_effect")
ORCHESTRATOR_KEYS = tuple(ModelRemoteLaneStartOverlay.model_fields)
SPI_PROTOCOLS = {
    "ProtocolLaneHostPool": ProtocolLaneHostPool,
    "ProtocolLaneHostTransport": ProtocolLaneHostTransport,
    "ProtocolWorkLedgerStore": ProtocolWorkLedgerStore,
    "ProtocolClock": ProtocolClock,
}


def _contract(node: str) -> dict[str, Any]:
    contract: dict[str, Any] = yaml.safe_load(
        (NODES_ROOT / node / "contract.yaml").read_text(encoding="utf-8")
    )
    return contract


@pytest.mark.parametrize("node", NODES)
def test_contract_loads_and_names_its_routing(node: str) -> None:
    contract = _contract(node)
    assert contract["name"] == node
    assert contract["node_type"] in {"ORCHESTRATOR_GENERIC", "EFFECT_GENERIC"}
    for field in ("input_model", "output_model"):
        spec = contract[field]
        assert isinstance(spec, dict)
        assert getattr(importlib.import_module(spec["module"]), spec["name"])
    (route,) = contract["handler_routing"]["handlers"]
    handler = getattr(
        importlib.import_module(route["handler"]["module"]), route["handler"]["name"]
    )
    assert handler.handle.__annotations__["request"]
    assert (NODES_ROOT / node / "metadata.yaml").is_file()
    assert (NODES_ROOT / node / "overlay.example.yaml").is_file()
    assert contract["descriptor"]["node_archetype"] in {"orchestrator", "effect"}


@pytest.mark.parametrize("node", NODES)
def test_seams_in_spi(node: str) -> None:
    """Every protocol a node injects resolves into omnibase_spi, with its defining module listed."""
    declared = _contract(node)["protocol_dependencies"]
    listing: list[str] = []
    assert declared
    for entry in declared:
        module = importlib.import_module(entry["module"])
        protocol = getattr(module, entry["name"])
        assert module.__name__.startswith("omnibase_spi."), (
            entry["name"],
            module.__name__,
        )
        assert protocol is SPI_PROTOCOLS[entry["name"]]
        listing.append(f"{node}: {entry['name']} defined in {module.__name__}")
    assert len(listing) == len(declared)


@pytest.mark.parametrize("key", ORCHESTRATOR_KEYS)
def test_missing_key_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    values = overlay_values(tmp_path)
    del values[key]
    install_node_overlay(monkeypatch, tmp_path / "overlays", OVERLAY_ID, values)
    with pytest.raises(NodeOverlayError, match=key):
        load_structured_overlay(OVERLAY_ID, ModelRemoteLaneStartOverlay)


def test_missing_exit_code_for_a_status_is_refused_naming_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    short = {k: v for k, v in EXIT_CODES.items() if k != "no-host"}
    install_node_overlay(
        monkeypatch,
        tmp_path / "overlays",
        OVERLAY_ID,
        {**overlay_values(tmp_path), "exit_codes": short},
    )
    with pytest.raises(NodeOverlayError, match="exit_codes"):
        load_structured_overlay(OVERLAY_ID, ModelRemoteLaneStartOverlay)


# ---------------------------------------------------------------- config_variation: behaviour follows each key


def _run(
    root: Path, monkeypatch: pytest.MonkeyPatch, **changes: object
) -> tuple[Rig, ModelRemoteLaneStartRunResult]:
    install_overlay(monkeypatch, root, **changes)
    rig = build_rig(
        root, transport_kwargs={"exits": exits(0), "log_batches": engine_ok_logs()}
    )
    return rig, rig.handler.handle(run_request())


def _claim(rig: Rig) -> str:
    return next(
        r
        for r in rig.ledger.read_text(encoding="utf-8").splitlines()
        if " | CLAIM | " in r
    )


@pytest.mark.parametrize(
    ("key", "values"),
    [
        ("claim_actor", ("actor-one", "actor-two")),
        ("claim_est_hours", (2, 5)),
        ("claim_displaces", ("work one", "work two")),
    ],
)
def test_config_variation_claim_cells_follow_the_overlay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    values: tuple[object, object],
) -> None:
    claims = []
    for index, value in enumerate(values):
        root = tmp_path / str(index)
        root.mkdir()
        rig, _ = _run(root, monkeypatch, **{key: value})
        claims.append(_claim(rig))
    shape = {
        "claim_actor": "actor={}",
        "claim_est_hours": "est ~{} lane-hours",
        "claim_displaces": "displaces {};",
    }[key]
    assert [shape.format(v) in c for v, c in zip(values, claims, strict=True)] == [
        True,
        True,
    ]
    assert shape.format(values[1]) not in claims[0]


def test_config_variation_exit_codes_follow_the_overlay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codes = []
    for index, no_host in enumerate((75, 81)):
        root = tmp_path / str(index)
        root.mkdir()
        install_overlay(
            monkeypatch, root, exit_codes={**EXIT_CODES, "no-host": no_host}
        )
        rig = build_rig(root, pool=pool_with())
        codes.append(rig.handler.handle(run_request()).exit_code)
    assert codes == [75, 81]


def test_config_variation_supported_engines_and_placements(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []
    for index, (engines, placements) in enumerate(
        ((["claude_sonnet"], ["lab"]), (["claude_opus"], ["lab", "cloud"]))
    ):
        root = tmp_path / str(index)
        root.mkdir()
        install_overlay(
            monkeypatch,
            root,
            supported_engines=engines,
            supported_placements=placements,
        )
        rig = build_rig(
            root, pool=pool_with(host_reading(engines=("claude_sonnet", "claude_opus")))
        )
        seen.append(rig.handler.handle(run_request(engine="claude_sonnet")).status)
    assert seen[0] is not Status.UNSUPPORTED_SHAPE
    assert seen[1] is Status.UNSUPPORTED_SHAPE


def test_config_variation_poll_interval_is_slept_between_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    slept: list[float] = []
    for index, interval in enumerate((3, 11)):
        root = tmp_path / str(index)
        root.mkdir()
        install_overlay(monkeypatch, root, poll_interval_seconds=interval)
        rig = build_rig(
            root,
            transport_kwargs={"exits": exits(None, 0), "log_batches": engine_ok_logs()},
            sleep=slept.append,
        )
        rig.handler.handle(run_request())
    assert slept == [3.0, 11.0]


def test_config_variation_writer_principal_must_be_a_known_writer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    outcomes = []
    for index, principal in enumerate(("example-lane-principal", "someone-else")):
        root = tmp_path / str(index)
        root.mkdir()
        install_overlay(monkeypatch, root, writer_principal=principal)
        outcomes.append(build_rig(root).handler.handle(run_request()).status)
    assert outcomes[1] is Status.CLAIM_REFUSED
    assert outcomes[0] is not Status.CLAIM_REFUSED


def test_config_variation_requesting_host_travels_on_the_append_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hosts = []
    for index, name in enumerate(("host-one", "host-two")):
        root = tmp_path / str(index)
        root.mkdir()
        install_overlay(monkeypatch, root, requesting_host=name)
        rig = build_rig(
            root, transport_kwargs={"exits": exits(0), "log_batches": engine_ok_logs()}
        )
        rig.handler.handle(run_request())
        hosts.append(set(rig.append.requesting_hosts))
    assert hosts == [{"host-one"}, {"host-two"}]


def test_clock_is_the_injected_protocol() -> None:
    assert isinstance(SteppingClock(), ProtocolClock)
