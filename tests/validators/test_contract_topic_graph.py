# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Tests for the static contract topic graph gate (OMN-14527).

Two things are being proven here, and the second is the one that matters.

1. The gate is GREEN on the real corpus against its frozen baseline, so it does
   not cry wolf on day one and get disabled.

2. The gate can go RED -- and specifically, it goes red against EXISTS-but-WRONG,
   not merely against absence. A check that only fires when something is MISSING
   is vacuous against the defect class that actually ships: a producer that exists
   and is wired and is green, but publishes the wrong topic. Both are proven below.

The golden-chain tests at the bottom are GENERATED from the graph, one per edge.
Nothing is enumerated by hand, because coverage-by-enumeration means the edge you
forgot to enumerate is the one that breaks you.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.command_topic_reader_check import (
    ModelCommandTopicFacts,
    ModelCommandTopicReaderCheckRequest,
)
from omnimarket.nodes.node_command_topic_reader_check_compute.handlers.handler_command_topic_reader_check import (
    HandlerCommandTopicReaderCheck,
)
from omnimarket.validators.contract_topic_graph import (
    CHECKOUT_PACKAGES,
    CHECKOUT_ROOT_ENV,
    FENCED_KEYS,
    GRAPH_PACKAGES,
    SCOPE_FENCE,
    ModelContractNode,
    ModelGraphFinding,
    ModelTopicGraph,
    _evaluate_fence,
    build_graph,
    find_defects,
    main,
    parse_contract,
)

pytestmark = pytest.mark.unit


def _checkout_tier_available() -> bool:
    """True only where every CHECKOUT_PACKAGES repo is actually checked out.

    The dedicated contract-topic-graph.yml gate always sets this up (it is the
    authoritative, always-on enforcement surface for census completeness, and
    it runs on every PR and on merge_group). Other CI jobs that incidentally
    collect this file via the change-aware test selector do not check out
    omniclaude/omniintelligence, so the real-corpus tests below skip there
    rather than hard-failing on a resource that job was never given.
    """
    root = os.environ.get(CHECKOUT_ROOT_ENV)
    if not root:
        return False
    return all((Path(root) / package).is_dir() for package in CHECKOUT_PACKAGES)


def _write(tmp_path: Path, package: str, node: str, contract: dict) -> Path:
    """Write a contract.yaml at the <pkg>/nodes/<node>/ path the runtime loads from."""
    path = tmp_path / package / "nodes" / node / "contract.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(contract))
    return path


def _graph(
    tmp_path: Path,
    external: dict[str, str] | None = None,
    external_consumers: dict[str, str] | None = None,
) -> ModelTopicGraph:
    """Build a graph over an empty-but-resolvable root for every GRAPH_PACKAGES
    entry. build_graph() fails closed if a package root is UNRESOLVABLE (the
    census-completeness invariant), but an empty root is a legitimate state --
    a package can really ship zero contract.yaml files in the real
    corpus. Tests only ever write fixtures into omnibase_infra/omnimarket, so
    every other package here always resolves empty.
    """
    roots = {package: tmp_path / package for package in GRAPH_PACKAGES}
    for root in roots.values():
        root.mkdir(parents=True, exist_ok=True)
    return build_graph(
        roots=roots,
        external_producers=external or {},
        external_consumers=external_consumers or {},
    )


# ---------------------------------------------------------------------------
# GREEN CONTROL — a healthy edge must produce zero defects.
# ---------------------------------------------------------------------------


def test_healthy_producer_consumer_pair_is_clean(tmp_path: Path) -> None:
    """A producer and a consumer that agree on a topic is the whole happy path."""
    _write(
        tmp_path,
        "omnimarket",
        "node_emitter",
        {
            "name": "node_emitter",
            "runtime_dispatch": {"command_topic": "onex.cmd.omnimarket.emit.v1"},
            "event_bus": {"publish_topics": ["onex.evt.omnimarket.thing-happened.v1"]},
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "emit",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "node_reader",
        {
            "name": "node_reader",
            "event_bus": {
                "subscribe_topics": ["onex.evt.omnimarket.thing-happened.v1"]
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "read",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )

    graph = _graph(tmp_path)
    assert find_defects(graph) == []
    assert len(graph.edges()) == 1


# ---------------------------------------------------------------------------
# RED PROOF — the defect classes that actually shipped.
# ---------------------------------------------------------------------------


def test_orphaned_consumer_is_caught__the_ledger_defect(tmp_path: Path) -> None:
    """The real one: a perfectly-wired handler nothing can ever send a message to.

    This is node_ledger_write_effect. Its handler_routing is complete and correct
    (HandlerLedgerAppend, topic-routed). It subscribes. It is healthy. And no
    contract publishes onex.cmd.platform.ledger-append.v1, so it starved for its
    entire life while five tickets closed green on top of it.
    """
    _write(
        tmp_path,
        "omnibase_infra",
        "node_ledger_write_effect",
        {
            "name": "node_ledger_write_effect",
            "event_bus": {
                "subscribe_topics": ["onex.cmd.platform.ledger-append.v1"],
                "publish_topics": ["onex.evt.platform.ledger-appended.v1"],
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "ledger.append",
                        "topic": "onex.cmd.platform.ledger-append.v1",
                        "handler": {"name": "HandlerLedgerAppend"},
                    }
                ]
            },
        },
    )

    defects = find_defects(_graph(tmp_path))
    orphaned = [d for d in defects if d.defect == "ORPHANED_CONSUMER"]

    assert len(orphaned) == 1
    assert orphaned[0].node == "node_ledger_write_effect"
    assert orphaned[0].topic == "onex.cmd.platform.ledger-append.v1"

    # ...and its output goes nowhere either. Both halves of the dead ledger.
    assert any(
        d.defect == "ORPHANED_PRODUCER"
        and d.topic == "onex.evt.platform.ledger-appended.v1"
        for d in defects
    )


def test_red_against_exists_but_wrong__producer_publishes_the_wrong_topic(
    tmp_path: Path,
) -> None:
    """The non-vacuous RED proof.

    A gate that only fires on ABSENCE proves nothing about the defect that ships.
    Here the producer EXISTS, is runtime-loaded, has handler_routing, and publishes
    a real topic -- it just publishes the WRONG one (a v2 the consumer never asked
    for). Every per-node check is green. The graph still catches it, because the
    edge does not close.
    """
    _write(
        tmp_path,
        "omnimarket",
        "node_emitter",
        {
            "name": "node_emitter",
            "runtime_dispatch": {"command_topic": "onex.cmd.omnimarket.emit.v1"},
            # Consumer wants .v1. This publishes .v2. Nothing else is wrong.
            "event_bus": {"publish_topics": ["onex.evt.omnimarket.thing-happened.v2"]},
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "emit",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "node_reader",
        {
            "name": "node_reader",
            "event_bus": {
                "subscribe_topics": ["onex.evt.omnimarket.thing-happened.v1"]
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "read",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )

    defects = find_defects(_graph(tmp_path))

    # The consumer is starved even though a healthy, wired producer exists.
    assert any(
        d.defect == "ORPHANED_CONSUMER"
        and d.node == "node_reader"
        and d.topic == "onex.evt.omnimarket.thing-happened.v1"
        for d in defects
    ), "gate failed to catch EXISTS-but-WRONG — it is vacuous"
    # And the producer's output goes nowhere.
    assert any(
        d.defect == "ORPHANED_PRODUCER"
        and d.node == "node_emitter"
        and d.topic == "onex.evt.omnimarket.thing-happened.v2"
        for d in defects
    )


def test_declared_but_unwired_is_caught(tmp_path: Path) -> None:
    """Subscribes, receives, and drops: the runtime wires the subscription from
    subscribe_topics alone, so a node with no handler_routing consumes events and
    has nothing to dispatch them to."""
    _write(
        tmp_path,
        "omnibase_infra",
        "node_no_dispatch",
        {
            "name": "node_no_dispatch",
            "event_bus": {"subscribe_topics": ["onex.evt.platform.node-heartbeat.v1"]},
        },
    )
    _write(
        tmp_path,
        "omnibase_infra",
        "node_beat",
        {
            "name": "node_beat",
            "runtime_dispatch": {"command_topic": "onex.cmd.platform.beat.v1"},
            "event_bus": {"publish_topics": ["onex.evt.platform.node-heartbeat.v1"]},
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "beat",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )

    defects = find_defects(_graph(tmp_path))
    unwired = [d for d in defects if d.defect == "DECLARED_BUT_UNWIRED"]
    assert [d.node for d in unwired] == ["node_no_dispatch"]


def test_disconnected_subgraph_is_caught__two_rival_ledgers(tmp_path: Path) -> None:
    """A cluster that is internally wired perfectly and fed by nothing.

    This is how two complete rival ledger systems both sat idle: each was a
    self-consistent subgraph with no inbound edge from the platform.
    """
    _write(
        tmp_path,
        "omnimarket",
        "ledger_orchestrator",
        {
            "name": "ledger_orchestrator",
            "event_bus": {
                "subscribe_topics": ["onex.cmd.omnimarket.ledger-tick.v1"],
                "publish_topics": ["onex.evt.omnimarket.ledger-reduced.v1"],
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "tick",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "ledger_state_reducer",
        {
            "name": "ledger_state_reducer",
            "event_bus": {
                "subscribe_topics": ["onex.evt.omnimarket.ledger-reduced.v1"]
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "reduce",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )

    defects = find_defects(_graph(tmp_path))
    subgraphs = [d for d in defects if d.defect == "DISCONNECTED_SUBGRAPH"]
    assert len(subgraphs) == 1
    assert "ledger_orchestrator" in subgraphs[0].detail
    assert "ledger_state_reducer" in subgraphs[0].detail


def _write_catalog(tmp_path: Path, package: str, integrations: list[dict]) -> Path:
    """Write a contracts/integrations/catalog.yaml under a synthetic package root."""
    path = tmp_path / package / "contracts" / "integrations" / "catalog.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump({"integrations": integrations}))
    return path


def test_ondemand_ingress_root_is_not_flagged_disconnected(tmp_path: Path) -> None:
    """OMN-14591: a cron/on-demand root with zero subscriptions is NOT debt --
    but ONLY when a real, positive external-invocation signal backs it up.

    The motivating case: node_gmail_intent_poller_effect (subscribe_topics: [],
    "On-demand trigger" per its own contract comment, AND a real
    contracts/integrations/catalog.yaml poller entry) feeds
    node_gmail_intent_evaluator_effect over a real, correctly-matched topic.
    A node with no subscriptions has no possible way to ever run except by
    being invoked from outside the Kafka graph entirely -- that CAN be the
    entry point, even though neither original signal (command_topic,
    externally-fed subscribe_topics) can fire for a node with no
    subscriptions to examine. But verify round 1 proved the bare SHAPE alone
    is not sufficient (it also matched genuinely dead scaffolding with no
    invocation path at all -- see
    test_bare_ingress_shape_without_a_signal_is_still_flagged_disconnected
    below), so this fixture uses the explicit
    runtime_dispatch.external_trigger annotation as the positive signal (the
    catalog.yaml path is proven separately in
    test_catalog_poller_entry_is_a_valid_ingress_signal). Before either
    signal existed, this 2-node cluster read identically to a genuinely dead
    island (see test_disconnected_subgraph_is_caught__two_rival_ledgers just
    above, which must keep failing).
    """
    _write(
        tmp_path,
        "omnimarket",
        "ingress_poller",
        {
            "name": "ingress_poller",
            "event_bus": {
                "subscribe_topics": [],
                "publish_topics": ["onex.evt.omnimarket.signal-received.v1"],
            },
            "runtime_dispatch": {"external_trigger": True},
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "poll",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "signal_evaluator",
        {
            "name": "signal_evaluator",
            "event_bus": {
                "subscribe_topics": ["onex.evt.omnimarket.signal-received.v1"]
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "evaluate",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )

    defects = find_defects(_graph(tmp_path))
    assert [d for d in defects if d.defect == "DISCONNECTED_SUBGRAPH"] == []
    # Not orphaned either -- the topic IS produced and IS consumed.
    assert [
        d for d in defects if d.defect in ("ORPHANED_CONSUMER", "ORPHANED_PRODUCER")
    ] == []


def test_catalog_poller_entry_is_a_valid_ingress_signal(tmp_path: Path) -> None:
    """The OTHER positive signal: a real contracts/integrations/catalog.yaml
    poller entry, with NO explicit contract annotation -- exactly the shape
    of the real node_gmail_intent_poller_effect (its own catalog entry, no
    runtime_dispatch.external_trigger field at all).
    """
    _write(
        tmp_path,
        "omnimarket",
        "catalog_poller",
        {
            "name": "catalog_poller",
            "event_bus": {
                "subscribe_topics": [],
                "publish_topics": ["onex.evt.omnimarket.catalog-signal.v1"],
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "poll",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "catalog_signal_evaluator",
        {
            "name": "catalog_signal_evaluator",
            "event_bus": {
                "subscribe_topics": ["onex.evt.omnimarket.catalog-signal.v1"]
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "evaluate",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )
    _write_catalog(
        tmp_path,
        "omnimarket",
        [
            {
                "id": "catalog_poller_integration",
                "type": "poller",
                "nodes": ["catalog_poller"],
            }
        ],
    )

    defects = find_defects(_graph(tmp_path))
    assert [d for d in defects if d.defect == "DISCONNECTED_SUBGRAPH"] == []


def test_bare_ingress_shape_without_a_signal_is_still_flagged_disconnected(
    tmp_path: Path,
) -> None:
    """THE critical negative fixture from verify round 1.

    Same structural shape as the gmail poller (subscribe_topics == (), has
    publish_topics, feeds a real downstream consumer) but with NEITHER
    positive signal -- no catalog.yaml entry, no explicit annotation. This is
    exactly the shape of node_baseline_probe_capture / node_pattern_lifecycle_effect:
    dead scaffolding with no invocation path, not a legitimate ingress root.
    Bare shape must NOT be treated as sufficient proof on its own.
    """
    _write(
        tmp_path,
        "omnimarket",
        "unsignaled_producer",
        {
            "name": "unsignaled_producer",
            "event_bus": {
                "subscribe_topics": [],
                "publish_topics": ["onex.evt.omnimarket.unclaimed-signal.v1"],
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "produce",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "unsignaled_consumer",
        {
            "name": "unsignaled_consumer",
            "event_bus": {
                "subscribe_topics": ["onex.evt.omnimarket.unclaimed-signal.v1"]
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "consume",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )

    defects = find_defects(_graph(tmp_path))
    subgraphs = [d for d in defects if d.defect == "DISCONNECTED_SUBGRAPH"]
    assert len(subgraphs) == 1
    assert "unsignaled_producer" in subgraphs[0].detail
    assert "unsignaled_consumer" in subgraphs[0].detail


def test_ingress_root_fix_does_not_mask_a_producer_nobody_consumes(
    tmp_path: Path,
) -> None:
    """The ingress-root exemption is narrow: it does not launder a producer
    whose output genuinely goes nowhere. That defect is ORPHANED_PRODUCER's
    job, evaluated independently of the subgraph check, and must still fire.
    """
    _write(
        tmp_path,
        "omnimarket",
        "ingress_poller_alone",
        {
            "name": "ingress_poller_alone",
            "event_bus": {
                "subscribe_topics": [],
                "publish_topics": ["onex.evt.omnimarket.nobody-listens.v1"],
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "poll",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )

    defects = find_defects(_graph(tmp_path))
    # Singleton component (no edges at all) -- covered by the orphan check,
    # never by the subgraph check (len(component) < 2 excludes it there).
    assert [d for d in defects if d.defect == "DISCONNECTED_SUBGRAPH"] == []
    orphaned = [d for d in defects if d.defect == "ORPHANED_PRODUCER"]
    assert len(orphaned) == 1
    assert orphaned[0].node == "ingress_poller_alone"


def test_ingress_root_rescues_only_its_own_cluster__a_separate_dead_island_still_fails(
    tmp_path: Path,
) -> None:
    """The discriminating negative fixture the fix must not blur.

    One graph, two unrelated weakly-connected components: the ingress-root
    pair (legitimately live, must NOT be flagged) sits ALONGSIDE a genuinely
    dead rival-ledgers-shaped island (two rival_* nodes, internally wired,
    fed by nothing -- must STILL be flagged). If the ingress-root signal ever
    leaked reachability across components, or if the fix accidentally
    softened the subgraph check in general rather than adding one narrow
    signal, the second island would go silent too. It must not.
    """
    _write(
        tmp_path,
        "omnimarket",
        "ingress_poller",
        {
            "name": "ingress_poller",
            "event_bus": {
                "subscribe_topics": [],
                "publish_topics": ["onex.evt.omnimarket.signal-received.v1"],
            },
            "runtime_dispatch": {"external_trigger": True},
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "poll",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "signal_evaluator",
        {
            "name": "signal_evaluator",
            "event_bus": {
                "subscribe_topics": ["onex.evt.omnimarket.signal-received.v1"]
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "evaluate",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )
    # A SEPARATE, unconnected component: internally wired, fed by nothing --
    # neither node has empty subscribe_topics, so the ingress-root signal
    # cannot fire for either one. Same shape as the rival-ledgers test above.
    _write(
        tmp_path,
        "omnimarket",
        "rival_orchestrator",
        {
            "name": "rival_orchestrator",
            "event_bus": {
                "subscribe_topics": ["onex.cmd.omnimarket.rival-tick.v1"],
                "publish_topics": ["onex.evt.omnimarket.rival-reduced.v1"],
            },
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "tick",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "rival_state_reducer",
        {
            "name": "rival_state_reducer",
            "event_bus": {"subscribe_topics": ["onex.evt.omnimarket.rival-reduced.v1"]},
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "reduce",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )

    defects = find_defects(_graph(tmp_path))
    subgraphs = {d.node for d in defects if d.defect == "DISCONNECTED_SUBGRAPH"}

    # The ingress-root pair is legitimately live -- rescued.
    assert "ingress_poller" not in subgraphs
    assert "signal_evaluator" not in subgraphs
    # The unrelated dead island is untouched by the fix -- still flagged.
    assert "rival_orchestrator" in subgraphs
    assert len([d for d in defects if d.defect == "DISCONNECTED_SUBGRAPH"]) == 1


def test_declared_external_producer_makes_a_consumer_reachable(tmp_path: Path) -> None:
    """Some topics really are published off-graph (the skill CLI, a GitHub webhook).

    That is legitimate, but it must be DECLARED, never assumed. An undeclared
    external producer is indistinguishable from a starved consumer -- which is
    exactly why the ledger sat dead for months.
    """
    _write(
        tmp_path,
        "omnimarket",
        "node_webhook_reader",
        {
            "name": "node_webhook_reader",
            "event_bus": {"subscribe_topics": ["onex.evt.github.pr-webhook.v1"]},
            "handler_routing": {
                "handlers": [
                    {
                        "operation": "read",
                        "handler": {"module": "test_module", "name": "TestHandler"},
                    }
                ]
            },
        },
    )

    assert [d.defect for d in find_defects(_graph(tmp_path))] == ["ORPHANED_CONSUMER"]

    declared = _graph(
        tmp_path,
        external={"onex.evt.github.pr-webhook.v1": "GitHub webhook -> gateway ingress"},
    )
    assert find_defects(declared) == []


def test_declared_external_consumer_clears_an_orphaned_producer(
    tmp_path: Path,
) -> None:
    """The consume-side mirror of the external-producer declaration.

    A topic can be consumed only OUTSIDE the checked corpus (the onex-api
    gateway_sessions projection in private omninode_infra). The producing
    contract's own externally_consumed_topics is the preferred declaration,
    but when that contract arrives via a PINNED foreign wheel it cannot be
    amended from this repo -- the baseline's external_consumers is the
    declared-never-assumed escape for exactly that case.
    """
    _write(
        tmp_path,
        "omnibase_infra",
        "node_session_emitter",
        {
            "name": "node_session_emitter",
            "event_bus": {
                "publish_topics": ["onex.evt.omnibase-infra.session-lifecycle.v1"]
            },
        },
    )

    assert [d.defect for d in find_defects(_graph(tmp_path))] == ["ORPHANED_PRODUCER"]

    declared = _graph(
        tmp_path,
        external_consumers={
            "onex.evt.omnibase-infra.session-lifecycle.v1": (
                "onex-api projection (private omninode_infra), off-corpus"
            )
        },
    )
    assert find_defects(declared) == []


# ---------------------------------------------------------------------------
# THE PARSER — a shape it cannot read is a defect it cannot see.
# ---------------------------------------------------------------------------


def test_parser_reads_every_topic_declaration_shape(tmp_path: Path) -> None:
    """The corpus declares topics through many key shapes that accreted over time.

    A parser that knew only event_bus.publish_topics would miss ~40% of them and
    report the resulting phantom orphans as defects. Every shape below is real and
    in use today.
    """
    path = _write(
        tmp_path,
        "omnimarket",
        "node_many_shapes",
        {
            # The contract name is authoritative and is NOT the directory name.
            "name": "the_real_name",
            "event_bus": {
                "publish_topics": ["onex.evt.omnimarket.a.v1"],
                "publish": {
                    "success_topic": "onex.evt.omnimarket.b.v1",
                    "failure_topic": "onex.evt.omnimarket.c.v1",
                },
                "subscribe_topics": ["onex.cmd.omnimarket.d.v1"],
                "subscribe": {"topic": "onex.cmd.omnimarket.e.v1"},
            },
            "runtime_dispatch": {
                "command_topic": "onex.cmd.omnimarket.f.v1",
                "terminal_events": {
                    "success": "onex.evt.omnimarket.g.v1",
                    "failure": "onex.evt.omnimarket.h.v1",
                },
            },
            "published_events": [{"topic": "onex.evt.omnimarket.i.v1"}],
            "consumed_events": [{"topic": "onex.evt.omnimarket.j.v1"}],
        },
    )

    node = parse_contract(path, "omnimarket")
    assert node is not None
    assert node.name == "the_real_name"
    assert set(node.publish_topics) == {
        "onex.evt.omnimarket.a.v1",
        "onex.evt.omnimarket.b.v1",
        "onex.evt.omnimarket.c.v1",
        "onex.evt.omnimarket.g.v1",
        "onex.evt.omnimarket.h.v1",
        "onex.evt.omnimarket.i.v1",
    }
    assert set(node.subscribe_topics) == {
        "onex.cmd.omnimarket.d.v1",
        "onex.cmd.omnimarket.e.v1",
        "onex.cmd.omnimarket.f.v1",
        "onex.evt.omnimarket.j.v1",
    }
    assert node.command_topic == "onex.cmd.omnimarket.f.v1"


def test_build_graph_fails_closed_on_partial_package_surface(tmp_path: Path) -> None:
    """A partial graph is worse than no graph: every cross-package producer becomes
    a phantom orphan. Refuse to answer rather than answer wrongly."""
    (tmp_path / "omnimarket").mkdir()
    with pytest.raises(RuntimeError, match="UNSOUND"):
        build_graph(roots={"omnimarket": tmp_path / "omnimarket"})


def test_build_graph_fails_closed_on_missing_census_only_package(
    tmp_path: Path,
) -> None:
    """A census-completeness gap must ALSO fail closed, even with both
    ACTIVE_RUNTIME_PACKAGES present -- a silent partial here is exactly how
    OMN-14527 went blind the first time (3 of 9 topic-declaring packages
    scanned, ~410 topics invisible, for months, with nothing erroring)."""
    roots = {
        package: tmp_path / package
        for package in GRAPH_PACKAGES
        if package != "omniclaude"
    }
    for root in roots.values():
        root.mkdir(parents=True, exist_ok=True)
    with pytest.raises(RuntimeError, match="INCOMPLETE"):
        build_graph(roots=roots)


def test_checkout_tier_package_is_never_runtime_loaded(tmp_path: Path) -> None:
    """omniclaude/omniintelligence resolve via filesystem checkout, not install,
    and contribute producer/consumer edges only. They must never be flagged
    runtime_loaded -- and therefore can never themselves be defect-flagged --
    no matter how a node in them is (mis)wired."""
    _write(
        tmp_path,
        "omniclaude",
        "node_delegation_orchestrator",
        {
            "name": "node_delegation_orchestrator",
            "event_bus": {
                "subscribe_topics": ["onex.cmd.omniclaude.nobody-sends-this.v1"]
            },
            # Deliberately no handler_routing -- if this node were
            # runtime_loaded it would be DECLARED_BUT_UNWIRED. It must not be.
        },
    )
    graph = _graph(tmp_path)
    node = next(n for n in graph.nodes if n.name == "node_delegation_orchestrator")
    assert node.runtime_loaded is False
    assert not any(d.package == "omniclaude" for d in find_defects(graph))


def test_ambiguous_node_name_across_packages_is_not_misattributed(
    tmp_path: Path,
) -> None:
    """OMN-14575, RED->GREEN. A real, pre-existing collision surfaced by
    OMN-14568's broadening: node_intelligence_orchestrator exists in BOTH
    omnimarket (runtime_loaded) and omniintelligence (not). Before the fix,
    find_defects()'s by_name was a single {name: node} dict, so it collapsed
    to whichever copy's package sorted last -- attributing the OTHER copy's
    topics to the wrong package's runtime_loaded flag. Here the two copies
    subscribe to two DIFFERENT topics; only the omnimarket one may ever be
    defect-flagged.
    """
    _write(
        tmp_path,
        "omnimarket",
        "node_dup",
        {
            "name": "node_dup",
            "event_bus": {"subscribe_topics": ["onex.cmd.omnimarket.real-orphan.v1"]},
            "handler_routing": {
                "handlers": [
                    {"operation": "x", "handler": {"module": "m", "name": "H"}}
                ]
            },
        },
    )
    _write(
        tmp_path,
        "omniintelligence",
        "node_dup",
        {
            "name": "node_dup",
            "event_bus": {
                "subscribe_topics": ["onex.cmd.omniintelligence.not-runtime-loaded.v1"]
            },
            # No handler_routing -- if this were ever (mis)treated as the
            # runtime_loaded omnimarket copy it would ALSO show up as
            # DECLARED_BUT_UNWIRED, which is exactly the kind of
            # misattribution this test guards against.
        },
    )
    defects = find_defects(_graph(tmp_path))

    # The omnimarket copy's own topic is a real, legitimate orphan.
    assert any(
        d.defect == "ORPHANED_CONSUMER"
        and d.node == "node_dup"
        and d.topic == "onex.cmd.omnimarket.real-orphan.v1"
        for d in defects
    )
    # The omniintelligence copy is NOT runtime_loaded. Its topic must never be
    # defect-flagged under any defect class, regardless of the name collision
    # with the runtime_loaded omnimarket copy.
    assert not any(
        d.topic == "onex.cmd.omniintelligence.not-runtime-loaded.v1" for d in defects
    )
    assert not any(
        d.defect == "DECLARED_BUT_UNWIRED" and d.package == "omniintelligence"
        for d in defects
    )


# ---------------------------------------------------------------------------
# THE RATCHET — the baseline may only ever shrink.
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not _checkout_tier_available(),
    reason=(
        f"requires {CHECKOUT_ROOT_ENV} pointing at a checkout of "
        f"{CHECKOUT_PACKAGES} -- see contract-topic-graph.yml"
    ),
)
def test_gate_is_green_on_the_real_corpus_in_hard_scope() -> None:
    """GREEN CONTROL, HARD mode, no baseline.

    OMN-18013 burned the omnimarket scope to zero and DELETED
    contract_topic_graph_baseline.yaml, so this asserts the real corpus is
    closed rather than merely ratcheted. If it fails on an untouched tree the
    gate is crying wolf, and a gate that cries wolf gets disabled by lunchtime.
    """
    assert main(["--scope", "omnimarket"]) == 0


@functools.lru_cache(maxsize=1)
def _real_graph() -> ModelTopicGraph:
    """The real corpus graph. Built once — an rglob over every installed package is
    far too expensive to repeat per parametrized edge."""
    # OMN-18013: no baseline is loaded because none exists. External producers
    # and consumers are declared in the contracts themselves.
    return build_graph()


def _live_edges() -> list[object]:
    """One test case per declared edge, ratcheted against the baseline.

    An edge whose consumer is a KNOWN unwired node is marked xfail(strict=True):
    it stays visible as debt, and the moment someone fixes it the strict xfail
    turns red and forces the baseline entry to be removed. A NEW broken edge has
    no such mark and hard-fails immediately.

    These five are the sharpest defects the graph found, because unlike a starved
    consumer they have a LIVE producer: node_contract_registry_reducer subscribes
    to onex.evt.platform.node-heartbeat.v1 -- a topic carrying over a million
    messages -- and declares no handler_routing, so it has been consuming and
    silently dropping every single one.
    """
    if not _checkout_tier_available():
        return [
            pytest.param(
                "-",
                "-",
                "-",
                marks=pytest.mark.skip(
                    reason=(
                        f"requires {CHECKOUT_ROOT_ENV} pointing at a checkout of "
                        f"{CHECKOUT_PACKAGES} -- see contract-topic-graph.yml"
                    )
                ),
            )
        ]
    graph = _real_graph()
    by_name = {n.name: n for n in graph.nodes}
    unwired = {
        n.name
        for n in graph.nodes
        if n.runtime_loaded and n.subscribe_topics and not n.has_dispatch_wiring
    }
    # OMN-18013: the baseline is deleted. The only nodes still permitted to be
    # DECLARED_BUT_UNWIRED are the ones the SCOPE_FENCE names, each with an owner.
    baselined = {
        node
        for defect, node, _t, _o, _r in SCOPE_FENCE
        if defect == "DECLARED_BUT_UNWIRED"
    }
    # OMN-14575 (filed, not fixed here): by_name is keyed on bare contract
    # `name`, so a name that exists in more than one package collapses to
    # whichever copy was inserted last -- the OTHER copy's real topics get
    # attributed to the wrong ModelContractNode. OMN-14568 broadened the scan
    # far enough to make several of these pre-existing cross-package name
    # collisions collide for the first time (e.g. node_intelligence_orchestrator
    # in both omnimarket and omniintelligence). Fixing node identity is a
    # separate, larger change (OMN-14575); skip edges touching an ambiguous
    # name here rather than asserting against a `by_name` lookup that is known
    # to sometimes resolve to the wrong package's node.
    name_counts: dict[str, int] = {}
    for n in graph.nodes:
        name_counts[n.name] = name_counts.get(n.name, 0) + 1
    ambiguous_names = {name for name, count in name_counts.items() if count > 1}

    cases: list[object] = []
    for producer, topic, consumer in sorted(set(graph.edges())):
        if producer in ambiguous_names or consumer in ambiguous_names:
            cases.append(
                pytest.param(
                    producer,
                    topic,
                    consumer,
                    marks=pytest.mark.skip(
                        reason=(
                            f"{producer!r}/{consumer!r} -- ambiguous node name exists "
                            "in more than one package; by_name lookup can resolve to "
                            "the wrong package's node (OMN-14575, not fixed here)"
                        )
                    ),
                )
            )
            continue
        consumer_node = by_name.get(consumer)
        if consumer_node is not None and not consumer_node.runtime_loaded:
            # OMN-14568: dispatch-wiring enforcement is scoped to
            # ACTIVE_RUNTIME_PACKAGES, same as the DECLARED_BUT_UNWIRED census
            # defect (see runtime_loaded in ModelContractNode). A census-only
            # package (omniclaude/omniintelligence/omnimemory/...) contributes
            # this edge for graph completeness, not for wiring-soundness
            # enforcement -- holding it to has_dispatch_wiring would fail
            # every edge into a package the runtime never loads contracts
            # from in the first place.
            cases.append(
                pytest.param(
                    producer,
                    topic,
                    consumer,
                    marks=pytest.mark.skip(
                        reason=(
                            f"{consumer} ({consumer_node.package}) is not "
                            "runtime_loaded -- dispatch-wiring is not enforced "
                            "outside ACTIVE_RUNTIME_PACKAGES"
                        )
                    ),
                )
            )
        elif consumer in unwired and consumer in baselined:
            cases.append(
                pytest.param(
                    producer,
                    topic,
                    consumer,
                    marks=pytest.mark.xfail(
                        strict=True,
                        reason=(
                            f"{consumer} has a live producer but NO dispatcher — every "
                            "event on this chain is consumed and dropped; fenced on "
                            "OMN-18013 with a named owner (see SCOPE_FENCE)"
                        ),
                    ),
                )
            )
        elif (
            consumer in unwired
            and consumer_node is not None
            and consumer_node.package != "omnimarket"
        ):
            # OMN-18013: this repo's gate is `--scope omnimarket`. A runtime-loaded
            # consumer in ANOTHER package is that package's scoped gate to close, and
            # this repo cannot edit its contract. strict=True so the moment that repo
            # fixes it, this turns red and the branch is removed rather than rotting.
            cases.append(
                pytest.param(
                    producer,
                    topic,
                    consumer,
                    marks=pytest.mark.xfail(
                        strict=True,
                        reason=(
                            f"{consumer} ({consumer_node.package}) has a live producer "
                            "but NO dispatcher — owned by that package's own --scope "
                            "gate, not editable from omnimarket"
                        ),
                    ),
                )
            )
        else:
            cases.append(pytest.param(producer, topic, consumer))
    return cases


@pytest.mark.parametrize(("producer", "topic", "consumer"), _live_edges())
def test_golden_chain_edge_closes(producer: str, topic: str, consumer: str) -> None:
    """For every declared edge: the producer really publishes it, the consumer
    really subscribes to it, and the consumer can actually dispatch what arrives.

    An edge whose consumer has no dispatcher is a chain that terminates in a
    silent drop -- the event is consumed, then discarded, and nothing surfaces.
    """
    by_name = {n.name: n for n in _real_graph().nodes}

    assert topic in by_name[producer].publish_topics
    assert topic in by_name[consumer].subscribe_topics
    assert by_name[consumer].has_dispatch_wiring, (
        f"{consumer} consumes {topic} but declares no handler_routing/handler — "
        "the event arrives and is dropped"
    )


class TestScopeFenceCannotBecomeABaseline:
    """The fence replaces the deleted baseline. These are the properties that make
    that a real difference rather than a rename."""

    def test_no_baseline_file_exists(self) -> None:
        """The ratchet file is GONE, not emptied. An empty-but-present baseline is
        one line away from re-accepting the class it was built to remove."""
        repo = Path(__file__).parents[2]
        assert not (
            repo / "src/omnimarket/validators/data/contract_topic_graph_baseline.yaml"
        ).exists()

    def test_gate_has_no_baseline_or_write_baseline_flag(self) -> None:
        """There is no flag that softens the gate and none that re-freezes it."""
        with pytest.raises(SystemExit):
            main(["--scope", "omnimarket", "--baseline", "/tmp/x.yaml"])
        with pytest.raises(SystemExit):
            main(["--scope", "omnimarket", "--write-baseline"])

    def test_scope_is_required_so_there_is_no_ratcheted_mode_left(self) -> None:
        """Running with no --scope used to mean 'ratcheted against the baseline'.
        That mode is gone; omitting --scope is now an error, not a soft run."""
        with pytest.raises(SystemExit):
            main([])

    def test_every_fence_entry_names_an_owner_and_a_reason(self) -> None:
        """A fence row without an owner is an anonymous exemption."""
        for defect, node, _topic, owner, reason in SCOPE_FENCE:
            assert defect
            assert node
            assert owner.strip(), f"{node}: fence row has no owner"
            assert reason.strip(), f"{node}: fence row has no reason"
            assert "pre-existing" not in reason.lower(), (
                f"{node}: 'pre-existing' is not a reason -- it is the absence of one"
            )

    def test_fence_is_keyed_on_the_exact_triple_not_the_node(self) -> None:
        """A fenced node gets no licence for any OTHER topic on it. Proven by
        constructing a sibling defect on a fenced node and asserting it is unfenced."""
        fenced_node = "node_redeploy_orchestrator"
        assert any(n == fenced_node for _d, n, _t, _o, _r in SCOPE_FENCE)
        sibling = ModelGraphFinding(
            defect="ORPHANED_CONSUMER",
            node=fenced_node,
            topic="onex.evt.omnimarket.a-topic-no-fence-row-covers.v1",  # onex-topic-allow: synthetic probe topic, never published
            package="omnimarket",
        )
        unfenced, _rotted = _evaluate_fence([sibling])
        assert unfenced == [sibling]

    def test_a_fence_row_that_no_longer_matches_is_a_hard_failure(self) -> None:
        """THE anti-rot property. A baseline's stale row sits there forever; a stale
        fence row fails the gate and forces its own deletion."""
        _unfenced, rotted = _evaluate_fence([])
        assert sorted(rotted) == sorted(FENCED_KEYS)

    def test_fence_matches_the_live_corpus_exactly(self) -> None:
        """Every fence row corresponds to a real, currently-occurring defect, and
        every remaining omnimarket defect is fenced. No slack in either direction."""
        if not _checkout_tier_available():
            pytest.skip(f"requires {CHECKOUT_ROOT_ENV}")
        scoped = [f for f in find_defects(_real_graph()) if f.package == "omnimarket"]
        unfenced, rotted = _evaluate_fence(scoped)
        assert unfenced == [], (
            f"unfenced omnimarket defects: {[f.key() for f in unfenced]}"
        )
        assert rotted == [], f"fence rows matching nothing: {rotted}"


class TestExternallyProducedTopicsMustNameAProducer:
    """The in-contract replacement for the deleted external_producers map."""

    def _contract(self, tmp_path: Path, body: str) -> Path:
        d = tmp_path / "node_x"
        d.mkdir(parents=True, exist_ok=True)
        path = d / "contract.yaml"
        path.write_text(body)
        return path

    def test_a_named_external_producer_makes_a_consumer_reachable(
        self, tmp_path: Path
    ) -> None:
        path = self._contract(
            tmp_path,
            "name: node_x\n"
            "event_bus:\n"
            "  subscribe_topics:\n"
            "    - onex.evt.platform.probe-thing.v1\n"
            "externally_produced_topics:\n"
            "  - topic: onex.evt.platform.probe-thing.v1\n"
            '    producer: "the structured logger, not a node contract"\n',
        )
        node = parse_contract(path, "omnimarket")
        assert node is not None
        assert node.externally_produced == (
            (
                "onex.evt.platform.probe-thing.v1",
                "the structured logger, not a node contract",
            ),
        )

    def test_a_bare_topic_string_is_refused(self, tmp_path: Path) -> None:
        """RED. A bare list would assert 'something somewhere publishes this' --
        the exact unfalsifiable claim the deleted baseline laundered."""
        path = self._contract(
            tmp_path,
            "name: node_x\n"
            "externally_produced_topics:\n"
            "  - onex.evt.platform.probe-thing.v1\n",
        )
        with pytest.raises(RuntimeError, match="must be NAMED, not assumed"):
            parse_contract(path, "omnimarket")

    def test_a_blank_producer_is_refused(self, tmp_path: Path) -> None:
        path = self._contract(
            tmp_path,
            "name: node_x\n"
            "externally_produced_topics:\n"
            "  - topic: onex.evt.platform.probe-thing.v1\n"
            '    producer: "   "\n',
        )
        with pytest.raises(RuntimeError, match="Declared, never assumed"):
            parse_contract(path, "omnimarket")


# --- a command topic nobody reads (OMN-28278) -----------------------------------------
#
# ``find_defects`` believes ``externally_consumed_topics``. The check below does not:
# a command topic has a reader only when a contract subscribes to it or names it as its
# ``runtime_dispatch.command_topic``. The topics that have none today are listed in
# ``command_topics_without_reader.yaml``, and that list can only shrink.

_PLANTED_CMD_TOPIC = "onex.cmd.omnimarket.planted-request.v1"  # onex-topic-allow: planted, never published
_PLANTED_EVT_TOPIC = "onex.evt.omnimarket.planted-request.v1"  # onex-topic-allow: planted, never published


def _declared_replies(data: dict[str, object]) -> set[str]:
    """The topics a contract declares as a reply; never judged by the name."""
    found: list[object] = [data.get("terminal_event")]
    dispatch = data.get("runtime_dispatch")
    if isinstance(dispatch, dict):
        terminals = dispatch.get("terminal_events")
        if isinstance(terminals, dict):
            found += [terminals.get("success"), terminals.get("failure")]
    bus = data.get("event_bus")
    if isinstance(bus, dict):
        request_response = bus.get("request_response")
        if isinstance(request_response, dict):
            for instance in request_response.get("instances") or []:
                replies = instance.get("reply_topics") or {}
                found += [replies.get("completed"), replies.get("failed")]
    clients = data.get("client_bindings")
    if isinstance(clients, dict):
        for client in clients.values():
            if isinstance(client, dict):
                for binding in client.get("bindings") or []:
                    found += binding.get("awaited_events") or []
    return {t for t in found if isinstance(t, str) and t.startswith("onex.")}


def _facts(nodes: Sequence[ModelContractNode]) -> tuple[ModelCommandTopicFacts, ...]:
    """The graph reduced to who sends, marks, reads and declares a reply."""
    sent: dict[str, set[str]] = {}
    marked: dict[str, set[str]] = {}
    read: dict[str, set[str]] = {}
    replies: dict[str, set[str]] = {}
    for node in nodes:
        label = f"{node.package}:{node.name}"
        for topic in node.publish_topics:
            sent.setdefault(topic, set()).add(label)
        for topic in node.externally_consumed:
            marked.setdefault(topic, set()).add(label)
        # parse_contract already folds runtime_dispatch.command_topic in here.
        for topic in node.subscribe_topics:
            read.setdefault(topic, set()).add(label)
        contract = yaml.safe_load(Path(node.path).read_text(errors="replace"))
        for topic in _declared_replies(contract):
            replies.setdefault(topic, set()).add(label)
    return tuple(
        ModelCommandTopicFacts(
            topic=topic,
            sent_by=tuple(sorted(sent.get(topic, ()))),
            marked_read_elsewhere_by=tuple(sorted(marked.get(topic, ()))),
            read_by=tuple(sorted(read.get(topic, ()))),
            reply_declared_by=tuple(sorted(replies.get(topic, ()))),
        )
        for topic in sorted(set(sent) | set(marked) | set(read))
    )


def _unread(
    nodes: Sequence[ModelContractNode],
) -> tuple[dict[str, tuple[str, ...]], dict[str, tuple[str, ...]]]:
    """Unread command topics: their senders, and who declares each as a reply."""
    result = HandlerCommandTopicReaderCheck().handle(
        ModelCommandTopicReaderCheckRequest(topics=_facts(nodes))
    )
    return (
        {finding.topic: finding.senders for finding in result.findings},
        {f.topic: f.reply_declared_by for f in result.findings if f.reply_declared_by},
    )


def test_command_topic_without_reader_marked_externally_consumed_is_refused(
    tmp_path: Path,
) -> None:
    """A sent ``onex.cmd.`` topic with no reader is refused.

    Marking the topic as ``externally_consumed_topics`` does not clear
    it: the finding names the sender so the missing reader is visible.
    """
    _write(
        tmp_path,
        "omnimarket",
        "node_planted_sender",
        {
            "name": "node_planted_sender",
            "event_bus": {"publish_topics": [_PLANTED_CMD_TOPIC]},
            "externally_consumed_topics": [_PLANTED_CMD_TOPIC],
        },
    )

    facts = _facts(_graph(tmp_path).nodes)
    assert facts[0].topic == _PLANTED_CMD_TOPIC
    assert facts[0].sent_by == ("omnimarket:node_planted_sender",)
    assert facts[0].marked_read_elsewhere_by == ("omnimarket:node_planted_sender",)
    assert facts[0].read_by == ()

    result = HandlerCommandTopicReaderCheck().handle(
        ModelCommandTopicReaderCheckRequest(topics=facts)
    )

    assert len(result.findings) == 1
    assert result.findings[0].topic == _PLANTED_CMD_TOPIC
    assert result.findings[0].senders == ("omnimarket:node_planted_sender",)


def test_command_topic_without_reader_with_subscriber_passes(
    tmp_path: Path,
) -> None:
    """The same sent and marked ``onex.cmd.`` topic passes with a reader."""
    _write(
        tmp_path,
        "omnimarket",
        "node_planted_sender",
        {
            "name": "node_planted_sender",
            "event_bus": {"publish_topics": [_PLANTED_CMD_TOPIC]},
            "externally_consumed_topics": [_PLANTED_CMD_TOPIC],
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "node_planted_reader",
        {
            "name": "node_planted_reader",
            "event_bus": {"subscribe_topics": [_PLANTED_CMD_TOPIC]},
        },
    )

    facts = _facts(_graph(tmp_path).nodes)
    assert facts[0].read_by == ("omnimarket:node_planted_reader",)

    result = HandlerCommandTopicReaderCheck().handle(
        ModelCommandTopicReaderCheckRequest(topics=facts)
    )

    assert result.findings == ()


def test_command_topic_without_reader_with_runtime_dispatch_reader_passes(
    tmp_path: Path,
) -> None:
    """A reader only via ``runtime_dispatch.command_topic`` still counts."""
    _write(
        tmp_path,
        "omnimarket",
        "node_planted_sender",
        {
            "name": "node_planted_sender",
            "event_bus": {"publish_topics": [_PLANTED_CMD_TOPIC]},
            "externally_consumed_topics": [_PLANTED_CMD_TOPIC],
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "node_planted_dispatch_reader",
        {
            "name": "node_planted_dispatch_reader",
            "runtime_dispatch": {"command_topic": _PLANTED_CMD_TOPIC},
        },
    )

    facts = _facts(_graph(tmp_path).nodes)
    assert facts[0].read_by == ("omnimarket:node_planted_dispatch_reader",)

    result = HandlerCommandTopicReaderCheck().handle(
        ModelCommandTopicReaderCheckRequest(topics=facts)
    )

    assert result.findings == ()


def test_command_topic_without_reader_evt_topic_marked_externally_consumed_passes(
    tmp_path: Path,
) -> None:
    """An ``onex.evt.`` topic never produces a reader finding.

    Even when sent, marked externally consumed, and read by nobody, the
    check only applies to ``onex.cmd.`` topics.
    """
    _write(
        tmp_path,
        "omnimarket",
        "node_planted_evt_sender",
        {
            "name": "node_planted_evt_sender",
            "event_bus": {"publish_topics": [_PLANTED_EVT_TOPIC]},
            "externally_consumed_topics": [_PLANTED_EVT_TOPIC],
        },
    )

    facts = _facts(_graph(tmp_path).nodes)
    assert facts[0].topic == _PLANTED_EVT_TOPIC
    assert facts[0].sent_by == ("omnimarket:node_planted_evt_sender",)
    assert facts[0].read_by == ()

    result = HandlerCommandTopicReaderCheck().handle(
        ModelCommandTopicReaderCheckRequest(topics=facts)
    )

    assert result.findings == ()


# --- the list of command topics with no reader -----------------------------------------

_UNREAD_LIST = Path(__file__).with_name("command_topics_without_reader.yaml")
_UNREAD_REASONS = frozenset(
    {
        "read by a program that has no contract",
        "sender does not run",
        "lost",
        "unknown",
    }
)
# The most the list may hold. Remove a pair with its entry; never add one.
_MAY_BE_UNREAD: frozenset[tuple[str, str]] = frozenset(
    {
        (
            "onex.cmd.deploy.rebuild-requested.v1",
            "omnimarket:monitor_alert_responder",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.deploy.rebuild-requested.v1",
            "omnimarket:node_branch_deploy_command_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.deploy.rebuild-requested.v1",
            "omnimarket:node_redeploy_deploy_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.deploy.standalone-service-recreate-requested.v1",
            "omnimarket:node_standalone_service_redeploy_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnibase-infra.consumer-restart.v1",
            "omnibase_infra:node_consumer_health_triage_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnibase-infra.lane-mirror-refresh.v1",
            "omnimarket:node_lane_mirror_refresh_scheduled_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omniintelligence.context-pack-built.v1",
            "omnimarket:node_context_pack_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omniintelligence.context-pack-failed.v1",
            "omnimarket:node_context_pack_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omniintelligence.extraction-rung-harnessed.v1",
            "omnimarket:node_extraction_rung_harness_compute",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omniintelligence.lane-brief-section-rendered.v1",
            "omnimarket:node_lane_brief_section_compute",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omniintelligence.quality-assessment.v1",
            "omniintelligence:node_pattern_feedback_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omniintelligence.tool-result-reduce-compute-completed.v1",
            "omnimarket:node_tool_result_reduce_compute",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omniintelligence.utilization-scoring.v1",
            "omnimarket:emit_daemon",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omniintelligence.utilization-scoring.v1",
            "omnimarket:node_event_emit_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.alert-fix-requested.v1",
            "omnimarket:monitor_alert_responder",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.broker-auth-refusal-requested.v1",
            "omnimarket:node_broker_auth_refusal_reading_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.build-dispatch-effect-start.v1",
            "omnimarket:swarm_supervisor_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.closeout-fitness-gate.v1",
            "omnimarket:node_runtime_closeout_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.closeout-preflight.v1",
            "omnimarket:node_runtime_closeout_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.closeout-proof-matrix.v1",
            "omnimarket:node_runtime_closeout_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.commitment-check-requested.v1",
            "omnimarket:node_commitment_check_runner_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.contract-generate.v1",
            "omnimarket:node_decompose_epic_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.cross-cli-delegation-requested.v1",
            "omnimarket:node_cross_cli_originator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.delegation-completion-rate-run-requested.v1",
            "omnimarket:node_delegation_completion_rate_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.delegation-events-defect-scan-run-requested.v1",
            "omnimarket:node_delegation_events_defect_scan_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.delegation-request.v1",
            "omnimarket:build_loop_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.delegation-request.v1",
            "omnimarket:dispatch_worker_execution_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.delegation-request.v1",
            "omnimarket:pr_polish",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.demo-inference-request.v1",
            "omnimarket:node_demo_fanout_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.error-rule-admission.v1",
            "omnimarket:node_lane_failure_recovery_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.host-disk-evict-requested.v1",
            "omnimarket:node_host_disk_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.lane-block-owner-requested.v1",
            "omnimarket:node_lane_failure_recovery_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.linear-epic-create.v1",
            "omnimarket:node_ticketing_epic_org_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.linear-ticket-reparent.v1",
            "omnimarket:node_ticketing_epic_org_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.memgraph-repopulation-requested.v1",
            "omnimarket:node_post_merge_knowledge_sync_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.order-advance-requested.v1",
            "omnimarket:node_order_advance_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.overlay-drift-requested.v1",
            "omnimarket:node_overlay_drift_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.pattern-b-dispatch.v1",
            "omnimarket:pattern_b_broker",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.qdrant-antipattern-reindex-requested.v1",
            "omnimarket:node_post_merge_knowledge_sync_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.recovery-plan-requested.v1",
            "omnimarket:node_lane_failure_recovery_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.repowise-reindex-requested.v1",
            "omnimarket:node_post_merge_knowledge_sync_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.session-halt-required.v1",
            "omnimarket:session_phase_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.stop-escalation-requested.v1",
            "omnimarket:node_stop_escalation_effect",
        ),  # onex-topic-allow: shrink-only ceiling
        (
            "onex.cmd.omnimarket.verified-dispatch-escalate.v1",
            "omnimarket:verified_dispatch_orchestrator",
        ),  # onex-topic-allow: shrink-only ceiling
    }
)


def _unread_entries() -> list[dict[str, Any]]:
    loaded = yaml.safe_load(_UNREAD_LIST.read_text(encoding="utf-8"))
    entries: list[dict[str, Any]] = loaded["command_topics_without_reader"]
    return entries


def _entry_problems(listed: list[dict[str, Any]]) -> list[str]:
    """Why the list itself is not acceptable, whatever the graph says."""
    problems: list[str] = []
    topics = [entry["topic"] for entry in listed]
    problems += [
        f"{t}: listed twice" for t in sorted(set(topics)) if topics.count(t) > 1
    ]
    for entry in listed:
        topic = entry["topic"]
        if not entry.get("senders"):
            problems.append(f"{topic}: an entry names its senders")
        if not entry.get("owner") or not entry.get("reading"):
            problems.append(f"{topic}: an entry names an owner and a reading")
        if entry.get("reason") not in _UNREAD_REASONS:
            problems.append(f"{topic}: unknown reason {entry.get('reason')!r}")
        if entry.get("reply_declared_by") and entry.get("reason") == "lost":
            problems.append(f"{topic}: a declared reply is not a lost request")
        problems += [
            f"{topic}: {sender} is new, and the list can only shrink"
            for sender in entry.get("senders", [])
            if (topic, sender) not in _MAY_BE_UNREAD
        ]
    return problems


def _list_problems(
    unread: dict[str, tuple[str, ...]],
    listed: list[dict[str, Any]],
    replies: dict[str, tuple[str, ...]] | None = None,
) -> list[str]:
    """Where the whole graph and the list disagree."""
    by_topic = {entry["topic"]: tuple(sorted(entry["senders"])) for entry in listed}
    problems = [
        f"{t}: no contract reads it, sent by {list(unread[t])}"
        for t in sorted(set(unread) - set(by_topic))
    ]
    problems += [
        f"{t}: listed, and it now has a reader or is no longer sent; remove it"
        for t in sorted(set(by_topic) - set(unread))
    ]
    problems += [
        f"{t}: listed senders {list(by_topic[t])}, found {list(unread[t])}"
        for t in sorted(set(by_topic) & set(unread))
        if by_topic[t] != unread[t]
    ]
    declared = replies or {}
    problems += [
        f"{entry['topic']}: reply_declared_by must be {list(declared.get(entry['topic'], ()))}"
        for entry in listed
        if entry["topic"] in unread
        and tuple(sorted(entry.get("reply_declared_by", ())))
        != declared.get(entry["topic"], ())
    ]
    return problems


def _repo_nodes() -> list[ModelContractNode]:
    """This repository's contracts, read from the tree with no package discovery."""
    root = Path(__file__).parents[2] / "src/omnimarket"
    nodes = (
        parse_contract(path, "omnimarket")
        for path in sorted(root.rglob("contract.yaml"))
    )
    return [node for node in nodes if node is not None]


def test_command_topic_without_reader_list_matches_the_graph() -> None:
    """With every package present the findings and the list are equal.

    A job that lacks the checkout packages cannot see all the readers or senders,
    so it judges only what those cannot change: a listed topic that a contract of
    this repository now reads, and a listed sender of this repository that no
    longer sends. It never skips.
    """
    listed = _unread_entries()
    assert _entry_problems(listed) == []
    if _checkout_tier_available():
        unread, replies = _unread(_real_graph().nodes)
        assert _list_problems(unread, listed, replies) == []
        return
    nodes = _repo_nodes()
    loaded = {f"{node.package}:{node.name}" for node in nodes}
    packages = {node.package for node in nodes}
    facts = {fact.topic: fact for fact in _facts(nodes)}
    for entry in listed:
        topic, fact = entry["topic"], facts.get(entry["topic"])
        assert fact is None or not fact.read_by, f"{topic}: now read; remove it"
        here = {s for s in entry["senders"] if s.split(":")[0] in packages}
        assert here <= loaded, f"{topic}: a listed sender is gone"
        assert fact is None or here == set(fact.sent_by), f"{topic}: senders differ"
        assert not here or fact is not None, f"{topic}: no longer sent; remove it"


_PLANTED_SENDER = "omnimarket:a"


def _entry(topic: str, *senders: str) -> dict[str, Any]:
    return {
        "topic": topic,
        "senders": list(senders),
        "owner": "planted",
        "reason": "lost",
        "reading": "planted",
    }


def test_command_topic_without_reader_new_entry_is_refused() -> None:
    entry = _entry(_PLANTED_CMD_TOPIC, _PLANTED_SENDER)
    assert any("only shrink" in p for p in _entry_problems([entry]))


def test_command_topic_without_reader_unlisted_finding_is_refused() -> None:
    unread = {_PLANTED_CMD_TOPIC: (_PLANTED_SENDER,)}
    assert len(_list_problems(unread, [])) == 1


def test_command_topic_without_reader_stale_entry_is_refused() -> None:
    entry = _entry(_PLANTED_CMD_TOPIC, _PLANTED_SENDER)
    assert any("remove it" in p for p in _list_problems({}, [entry]))


def test_command_topic_without_reader_changed_senders_are_refused() -> None:
    unread = {_PLANTED_CMD_TOPIC: (_PLANTED_SENDER, "omnimarket:b")}
    entry = _entry(_PLANTED_CMD_TOPIC, _PLANTED_SENDER)
    assert len(_list_problems(unread, [entry])) == 1


def test_command_topic_without_reader_reply_is_still_listed_and_named(
    tmp_path: Path,
) -> None:
    """A topic a contract declares as a reply carries who declares it.

    It stays a finding: a declared reply with no reader is not excused, it is told
    apart from a request by the declaration.
    """
    _write(
        tmp_path,
        "omnimarket",
        "node_planted_sender",
        {
            "name": "node_planted_sender",
            "event_bus": {"publish_topics": [_PLANTED_CMD_TOPIC]},
            "externally_consumed_topics": [_PLANTED_CMD_TOPIC],
            "terminal_event": _PLANTED_CMD_TOPIC,
        },
    )
    _write(
        tmp_path,
        "omnimarket",
        "node_planted_caller",
        {
            "name": "node_planted_caller",
            "event_bus": {
                "request_response": {
                    "instances": [{"reply_topics": {"completed": _PLANTED_CMD_TOPIC}}]
                }
            },
        },
    )

    result = HandlerCommandTopicReaderCheck().handle(
        ModelCommandTopicReaderCheckRequest(topics=_facts(_graph(tmp_path).nodes))
    )

    (finding,) = result.findings
    assert finding.reply_declared_by == (
        "omnimarket:node_planted_caller",
        "omnimarket:node_planted_sender",
    )


def test_command_topic_without_reader_name_alone_never_makes_a_reply(
    tmp_path: Path,
) -> None:
    topic = "onex.cmd.omnimarket.planted-completed.v1"  # onex-topic-allow: planted
    _write(
        tmp_path,
        "omnimarket",
        "node_planted_sender",
        {"name": "node_planted_sender", "event_bus": {"publish_topics": [topic]}},
    )

    (fact,) = _facts(_graph(tmp_path).nodes)

    assert fact.reply_declared_by == ()


def test_command_topic_without_reader_reply_listed_as_lost_is_refused() -> None:
    entry = _entry(_PLANTED_CMD_TOPIC, _PLANTED_SENDER)
    entry["reply_declared_by"] = [_PLANTED_SENDER]
    assert any("reply" in p for p in _entry_problems([entry]))


def test_command_topic_without_reader_undeclared_reply_mark_is_refused() -> None:
    entry = _entry(_PLANTED_CMD_TOPIC, _PLANTED_SENDER)
    unread = {_PLANTED_CMD_TOPIC: (_PLANTED_SENDER,)}
    declared = {_PLANTED_CMD_TOPIC: (_PLANTED_SENDER,)}
    assert len(_list_problems(unread, [entry], declared)) == 1
    entry["reply_declared_by"] = [_PLANTED_SENDER]
    assert _list_problems(unread, [entry], declared) == []


def test_command_topic_without_reader_ceiling_holds_only_listed_pairs() -> None:
    """A pair left here after its entry is gone would let the entry come back."""
    listed_pairs = {
        (entry["topic"], sender)
        for entry in _unread_entries()
        for sender in entry["senders"]
    }
    missing = sorted(set(_MAY_BE_UNREAD) - listed_pairs)
    assert missing == [], f"Remove the following pairs from _MAY_BE_UNREAD: {missing}"


@pytest.mark.parametrize("field", ["senders", "owner", "reason", "reading"])
def test_command_topic_without_reader_entry_missing_a_field_is_refused(
    field: str,
) -> None:
    entry = _entry(_PLANTED_CMD_TOPIC, _PLANTED_SENDER)
    del entry[field]
    problems = _entry_problems([entry])
    assert problems
    assert any("only shrink" not in p for p in problems)
