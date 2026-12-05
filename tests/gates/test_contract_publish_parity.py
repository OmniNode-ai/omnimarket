# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract-vs-handler publish parity ratchet [OMN-17017, A10 step 1].

A contract that declares a publish topic its handler never publishes is worse
than a missing feature: every downstream reader — the CLI registry, the skill
docs, an audit — treats the declaration as the system (2026-08-29 beta
off-the-rails analysis rev 2, §RC-J).

The gate is a burn-down ratchet, not an allowlist: ``PARITY_DEBT`` freezes the
pre-existing offenders and may only shrink. A NEW offender, or growth of the
set, hard-fails.
"""

from __future__ import annotations

import functools
from pathlib import Path

import pytest
import yaml

from omnimarket.handlers import libyaml_loader
from scripts.ci import check_contract_publish_parity
from scripts.ci.check_contract_publish_parity import (
    ModelPublishParityFinding,
    nodes_root,
    scan_publish_parity,
)
from scripts.ci.contract_publish_parity_baseline import PARITY_DEBT

_REPAIRED_NODES = (
    "node_wave_scheduler_orchestrator",
    "node_dispatch_watchdog_orchestrator",
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


@functools.cache
def _real_tree_findings() -> tuple[ModelPublishParityFinding, ...]:
    """One scan of the real tree for every test of this module (OMN-26270).

    This file is in the always set, so a pull request that changes only a ticket contract or
    the changelog runs it. Each test used to scan every node contract again: four scans of
    about 14 seconds each, which alone took the always set past the 51 second bound.
    """
    return tuple(scan_publish_parity(nodes_root(_repo_root())))


@pytest.mark.unit
def test_no_new_publish_parity_offenders() -> None:
    new = sorted({f.node for f in _real_tree_findings()} - set(PARITY_DEBT))

    assert not new, (
        "contract declares publish topics with no matching publish/emit call in "
        f"the node's handler: {new}. Either publish the event or delete the "
        "declaration from contract.yaml (OMN-17017 / A10 step 1)."
    )


@pytest.mark.unit
def test_baseline_only_shrinks() -> None:
    findings = {f.node for f in _real_tree_findings()}
    stale = sorted(set(PARITY_DEBT) - findings)

    assert not stale, (
        "these nodes were repaired but are still frozen in "
        f"contract_publish_parity_baseline.PARITY_DEBT: {stale}. Remove them — "
        "the baseline is a burn-down list, not an allowlist."
    )


@pytest.mark.unit
@pytest.mark.parametrize("node", _REPAIRED_NODES)
def test_repaired_nodes_are_not_in_the_debt_baseline(node: str) -> None:
    assert node not in PARITY_DEBT


@pytest.mark.unit
@pytest.mark.parametrize("node", _REPAIRED_NODES)
def test_repaired_nodes_declare_only_publishable_topics(node: str) -> None:
    assert not [f for f in _real_tree_findings() if f.node == node], (
        f"{node} still declares an unpublished topic"
    )


@pytest.mark.unit
def test_the_real_tree_is_scanned_once_per_session() -> None:
    """The tests above share one scan of the real tree, not one scan each."""
    _real_tree_findings.cache_clear()
    first = _real_tree_findings()
    second = _real_tree_findings()

    assert first is second
    assert _real_tree_findings.cache_info().misses == 1


@pytest.mark.unit
def test_the_scanner_parses_contracts_with_the_libyaml_loader_when_present() -> None:
    """The pure-Python loader is ~10x slower and was nearly all of the gate's time."""
    expected = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

    assert libyaml_loader.YAML_LOADER is expected
    assert check_contract_publish_parity.load_yaml_text is libyaml_loader.load_yaml_text
    assert libyaml_loader.load_yaml_text("a: [1, 2]\n") == {"a": [1, 2]}


@pytest.mark.unit
def test_gate_is_red_on_the_pre_repair_wave_scheduler(tmp_path: Path) -> None:
    """RED-first proof: the checker fails on the contract as it stood on dev."""
    node_dir = tmp_path / "node_wave_scheduler_orchestrator"
    (node_dir / "handlers").mkdir(parents=True)
    (node_dir / "handlers" / "handler_wave_scheduler_orchestrator.py").write_text(
        "class HandlerWaveSchedulerOrchestrator:\n    pass\n", encoding="utf-8"
    )
    (node_dir / "contract.yaml").write_text(
        "\n".join(
            [
                "name: node_wave_scheduler_orchestrator",
                "terminal_event: onex.evt.omnimarket.wave-scheduler-completed.v1",
                "event_bus:",
                "  publish_topics:",
                "    - onex.evt.omnimarket.wave-scheduler-wave-dispatched.v1",
                "    - onex.evt.omnimarket.wave-scheduler-wave-completed.v1",
                "    - onex.evt.omnimarket.wave-scheduler-completed.v1",
                "    - onex.evt.omnimarket.wave-scheduler-stall-detected.v1",
                "    - onex.evt.omnimarket.wave-scheduler-dependency-violation.v1",
                "",
            ]
        ),
        encoding="utf-8",
    )

    findings = scan_publish_parity(tmp_path)

    assert findings == [
        ModelPublishParityFinding(
            node="node_wave_scheduler_orchestrator",
            undeclared_topics=(
                "onex.evt.omnimarket.wave-scheduler-dependency-violation.v1",
                "onex.evt.omnimarket.wave-scheduler-stall-detected.v1",
                "onex.evt.omnimarket.wave-scheduler-wave-completed.v1",
                "onex.evt.omnimarket.wave-scheduler-wave-dispatched.v1",
            ),
        )
    ]


@pytest.mark.unit
def test_terminal_event_is_exempt(tmp_path: Path) -> None:
    """The runtime publishes ``terminal_event``; the handler never does."""
    node_dir = tmp_path / "node_example_effect"
    (node_dir / "handlers").mkdir(parents=True)
    (node_dir / "handlers" / "handler_example.py").write_text(
        "class HandlerExample:\n    pass\n", encoding="utf-8"
    )
    (node_dir / "contract.yaml").write_text(
        "\n".join(
            [
                "name: node_example_effect",
                "terminal_event: onex.evt.omnimarket.example-completed.v1",
                "event_bus:",
                "  publish_topics:",
                "    - onex.evt.omnimarket.example-completed.v1",
                "",
            ]
        ),
        encoding="utf-8",
    )

    assert scan_publish_parity(tmp_path) == []


def _failure_terminal_node(tmp_path: Path, handler_source: str) -> None:
    node_dir = tmp_path / "node_example_compute"
    (node_dir / "handlers").mkdir(parents=True)
    (node_dir / "handlers" / "handler_example.py").write_text(
        handler_source, encoding="utf-8"
    )
    (node_dir / "contract.yaml").write_text(
        "\n".join(
            [
                "name: node_example_compute",
                "terminal_event: onex.evt.omnimarket.example-decided.v1",
                "runtime_dispatch:",
                "  terminal_events:",
                "    success: onex.evt.omnimarket.example-decided.v1",
                "    failure: onex.evt.omnimarket.example-failed.v1",
                "event_bus:",
                "  publish_topics:",
                "    - onex.evt.omnimarket.example-decided.v1",
                "    - onex.evt.omnimarket.example-failed.v1",
                "",
            ]
        ),
        encoding="utf-8",
    )


@pytest.mark.unit
def test_failure_terminal_is_exempt_when_the_node_returns_a_failure_cause(
    tmp_path: Path,
) -> None:
    """The runtime's failure-terminal guard publishes a result carrying
    ``terminal_failure_cause`` on the declared failure terminal (OMN-20867)."""
    _failure_terminal_node(
        tmp_path,
        "class Result:\n    terminal_failure_cause: str | None = None\n",
    )

    assert scan_publish_parity(tmp_path) == []


@pytest.mark.unit
def test_failure_terminal_without_a_failure_cause_is_still_an_offender(
    tmp_path: Path,
) -> None:
    """A failure terminal no result can reach stays a declaration nothing publishes."""
    _failure_terminal_node(tmp_path, "class Result:\n    ok: bool = True\n")

    assert scan_publish_parity(tmp_path) == [
        ModelPublishParityFinding(
            node="node_example_compute",
            undeclared_topics=("onex.evt.omnimarket.example-failed.v1",),
        )
    ]


def _published_events_node(tmp_path: Path, handler_source: str) -> None:
    node_dir = tmp_path / "node_example_effect"
    (node_dir / "handlers").mkdir(parents=True)
    (node_dir / "handlers" / "handler_example.py").write_text(
        handler_source, encoding="utf-8"
    )
    (node_dir / "contract.yaml").write_text(
        "\n".join(
            [
                "name: node_example_effect",
                "terminal_event: onex.evt.omnimarket.example-completed.v1",
                "event_bus:",
                "  publish_topics:",
                "    - onex.evt.omnimarket.example-completed.v1",
                "    - onex.evt.omnimarket.example-read-completed.v1",
                "published_events:",
                "  - event_type: ModelExampleReadResult",
                "    topic: onex.evt.omnimarket.example-read-completed.v1",
                "",
            ]
        ),
        encoding="utf-8",
    )


@pytest.mark.unit
def test_topic_the_runtime_routes_a_node_result_class_to_is_exempt(
    tmp_path: Path,
) -> None:
    """The runtime publishes a handler's returned model on the topic ``published_events`` names for its class."""
    _published_events_node(
        tmp_path, "class ModelExampleReadResult:\n    ok: bool = True\n"
    )

    assert scan_publish_parity(tmp_path) == []


@pytest.mark.unit
def test_published_events_class_the_node_never_defines_is_still_an_offender(
    tmp_path: Path,
) -> None:
    """Negative control: a published_events entry for a class no code of the node defines publishes nothing."""
    _published_events_node(tmp_path, "class Other:\n    ok: bool = True\n")

    assert scan_publish_parity(tmp_path) == [
        ModelPublishParityFinding(
            node="node_example_effect",
            undeclared_topics=("onex.evt.omnimarket.example-read-completed.v1",),
        )
    ]


def _provisioning_only_node(
    tmp_path: Path, provisioning_only: list[str], externally_consumed: list[str]
) -> None:
    node_dir = tmp_path / "node_example_effect"
    (node_dir / "handlers").mkdir(parents=True)
    (node_dir / "handlers" / "handler_example.py").write_text(
        "class HandlerExample:\n    pass\n", encoding="utf-8"
    )
    lines = [
        "name: node_example_effect",
        "terminal_event: onex.evt.omnimarket.example-completed.v1",
        "event_bus:",
        "  publish_topics:",
        "    - onex.evt.omnimarket.example-completed.v1",
        "    - onex.cmd.omnimarket.example-requested.v1",
        "externally_consumed_topics:",
        *[f"  - {t}" for t in externally_consumed],
        "provisioning_only_publish_topics:",
        *[f"  - {t}" for t in provisioning_only],
        "",
    ]
    (node_dir / "contract.yaml").write_text("\n".join(lines), encoding="utf-8")


@pytest.mark.unit
def test_provisioning_only_topic_that_is_externally_consumed_is_exempt(
    tmp_path: Path,
) -> None:
    """OMN-24070: a topic listed only so boot provisioning creates it, and that an outside
    caller consumes or publishes to, needs no publish call in the node."""
    topic = "onex.cmd.omnimarket.example-requested.v1"
    _provisioning_only_node(tmp_path, [topic], [topic])

    assert scan_publish_parity(tmp_path) == []


@pytest.mark.unit
def test_provisioning_only_topic_not_externally_consumed_is_still_an_offender(
    tmp_path: Path,
) -> None:
    """Negative control: the declaration alone exempts nothing; the topic must also be
    declared externally consumed."""
    topic = "onex.cmd.omnimarket.example-requested.v1"
    _provisioning_only_node(tmp_path, [topic], [])

    assert scan_publish_parity(tmp_path) == [
        ModelPublishParityFinding(
            node="node_example_effect", undeclared_topics=(topic,)
        )
    ]


@pytest.mark.unit
def test_unlisted_publish_topic_stays_an_offender_beside_a_provisioning_only_one(
    tmp_path: Path,
) -> None:
    """Negative control: the exemption covers the listed topic only."""
    _provisioning_only_node(
        tmp_path,
        ["onex.evt.omnimarket.example-completed.v1"],
        ["onex.evt.omnimarket.example-completed.v1"],
    )

    assert scan_publish_parity(tmp_path) == [
        ModelPublishParityFinding(
            node="node_example_effect",
            undeclared_topics=("onex.cmd.omnimarket.example-requested.v1",),
        )
    ]
