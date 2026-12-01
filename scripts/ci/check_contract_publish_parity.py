#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Contract-vs-handler publish parity gate (OMN-17017, A10 step 1).

A node contract that declares ``event_bus.publish_topics`` its own Python never
publishes is a machine-readable lie: the CLI registry, the skill docs, and every
audit downstream read the declaration as the system. ``node_wave_scheduler_
orchestrator`` declared five publish topics — including
``wave-scheduler-stall-detected.v1`` and
``wave-scheduler-dependency-violation.v1`` — while its handler contained zero
``publish`` / ``Envelope`` / ``event_bus`` references (2026-08-29 beta
off-the-rails analysis rev 2, §RC-J).

Rule
----
For every ``src/omnimarket/nodes/*/contract.yaml``: each declared publish topic
that is NOT the contract's ``terminal_event`` requires evidence of a publish or
emit call somewhere in that node package's Python. ``terminal_event`` is exempt
because the runtime publishes it on the handler's behalf. So is a topic ``published_events`` routes a result class
the node defines to, and a declared failure terminal (``runtime_dispatch.terminal_events.failure``) when the node's
Python carries ``terminal_failure_cause``: the runtime's failure-terminal guard
publishes a result carrying one on that topic (OMN-20867). Without that field no
result can reach the failure terminal, and it stays an offender.

A topic named under the contract's top-level ``provisioning_only_publish_topics``
is exempt as well: it is in ``event_bus.publish_topics`` so boot provisioning
creates it, not because the node's Python publishes it.

The gate is a burn-down ratchet against
``scripts/ci/contract_publish_parity_baseline.py``: the frozen set may only
shrink. A new offender hard-fails.

Exit codes:
    0: no new offenders
    1: at least one node outside the frozen baseline declares an unpublished topic
"""

from __future__ import annotations

import argparse
import importlib.util
import re
import sys
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.handlers.libyaml_loader import load_yaml_text

# Evidence that a node's Python actually reaches the bus. Deliberately broad:
# the gate's job is to catch contracts with ZERO publish surface, not to police
# which publish helper a node chose.
_PUBLISH_EVIDENCE = re.compile(
    r"\bpublish\w*\s*\(|\bevent_bus\b|ModelEventEnvelope|\.emit\s*\(|\bemit_event\b"
)

# The field the runtime's failure-terminal guard reads (omnibase_infra
# contract_terminal_events.resolve_terminal_verdict): a returned model carrying a
# non-None cause is published on the contract's declared failure terminal.
_FAILURE_CAUSE_EVIDENCE = re.compile(r"\bterminal_failure_cause\b")


class ModelPublishParityFinding(BaseModel):
    """One node whose contract declares topics its Python never publishes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    node: str = Field(description="Node package directory name.")
    undeclared_topics: tuple[str, ...] = Field(
        description="Sorted publish topics with no matching publish/emit call."
    )


def nodes_root(repo_root: Path) -> Path:
    """Directory holding one subdirectory per node package."""
    return repo_root / "src" / "omnimarket" / "nodes"


def scan_publish_parity(root: Path) -> list[ModelPublishParityFinding]:
    """Return one finding per node that declares an unpublished topic."""
    findings: list[ModelPublishParityFinding] = []
    for contract_path in sorted(root.glob("*/contract.yaml")):
        raw = load_yaml_text(contract_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            continue
        event_bus = raw.get("event_bus") or {}
        if not isinstance(event_bus, dict):
            continue
        declared = event_bus.get("publish_topics") or []
        if not isinstance(declared, list):
            continue
        node_dir = contract_path.parent
        source = _node_source(node_dir)
        exempt = {str(raw.get("terminal_event"))} | _routed_result_topics(raw, source)
        exempt |= _provisioning_only_topics(raw)
        if _FAILURE_CAUSE_EVIDENCE.search(source):
            exempt |= _failure_terminals(raw)
        candidates = sorted({str(topic) for topic in declared} - exempt)
        if candidates and not _PUBLISH_EVIDENCE.search(source):
            findings.append(
                ModelPublishParityFinding(
                    node=node_dir.name,
                    undeclared_topics=tuple(candidates),
                )
            )
    return findings


def _provisioning_only_topics(raw: dict[str, object]) -> set[str]:
    """Topics a contract marks as listed in publish_topics only for boot provisioning.

    The runtime creates only the topics in a loaded contract's event_bus, so a
    node whose Python does not publish a topic (a command topic another node
    writes, a terminal the runtime publishes) lists it there and names it under
    ``provisioning_only_publish_topics``. Only topics also declared in
    ``event_bus.publish_topics`` count; the marker never adds a declaration.
    """
    marked = raw.get("provisioning_only_publish_topics")
    if not isinstance(marked, list):
        return set()
    return {str(topic) for topic in marked}


def _failure_terminals(raw: dict[str, object]) -> set[str]:
    runtime_dispatch = raw.get("runtime_dispatch")
    if not isinstance(runtime_dispatch, dict):
        return set()
    terminal_events = runtime_dispatch.get("terminal_events")
    if not isinstance(terminal_events, dict):
        return set()
    failure = terminal_events.get("failure")
    return {failure} if isinstance(failure, str) and failure else set()


def _routed_result_topics(raw: dict[str, object], source: str) -> set[str]:
    entries = raw.get("published_events")
    # The runtime publishes a handler's returned model on the topic ``published_events`` names for its class; a class
    # the node never defines exempts nothing.
    return {
        str(e["topic"])
        for e in (entries if isinstance(entries, list) else [])
        if isinstance(e, dict)
        and re.search(rf"^class {re.escape(str(e.get('event_type')))}\b", source, re.M)
    }


def _node_source(node_dir: Path) -> str:
    return "\n".join(
        p.read_text(encoding="utf-8") for p in sorted(node_dir.rglob("*.py"))
    )


def _repo_root() -> Path:
    candidate = Path(__file__).resolve().parent
    while candidate != candidate.parent:
        if (candidate / ".git").exists():
            return candidate
        candidate = candidate.parent
    return Path.cwd()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--update",
        action="store_true",
        help="rewrite the frozen baseline from the current tree (never in CI).",
    )
    parser.add_argument(
        "paths",
        nargs="*",
        help="ignored; accepted so the check can run as a pre-commit files hook.",
    )
    args = parser.parse_args(argv)

    repo_root = _repo_root()
    findings = scan_publish_parity(nodes_root(repo_root))
    baseline_path = repo_root / "scripts" / "ci" / "contract_publish_parity_baseline.py"

    if args.update:
        _write_baseline(baseline_path, tuple(sorted({f.node for f in findings})))
        print(f"wrote {len(findings)} entries to {baseline_path}")
        return 0

    frozen = set(_load_baseline(baseline_path))

    offenders = [f for f in findings if f.node not in frozen]
    stale = sorted(frozen - {f.node for f in findings})

    for finding in offenders:
        print(
            f"FAIL {finding.node}: contract declares publish topics with no "
            f"publish/emit call in the node: {', '.join(finding.undeclared_topics)}"
        )
    for node in stale:
        print(
            f"FAIL {node}: repaired but still frozen in PARITY_DEBT — remove it "
            "(the baseline is a burn-down list, not an allowlist)."
        )

    if offenders or stale:
        return 1
    print(f"contract publish parity OK ({len(frozen)} frozen debt entries)")
    return 0


def _load_baseline(path: Path) -> tuple[str, ...]:
    """Load the frozen baseline by path so the check runs as a bare script too."""
    spec = importlib.util.spec_from_file_location(
        "contract_publish_parity_baseline", path
    )
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load publish-parity baseline from {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    debt: tuple[str, ...] = module.PARITY_DEBT
    return debt


def _write_baseline(path: Path, nodes: tuple[str, ...]) -> None:
    body = "\n".join(f'    "{node}",' for node in nodes)
    path.write_text(
        "# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.\n"
        "# SPDX-License-Identifier: MIT\n"
        '"""FROZEN contract-vs-handler publish parity debt — OMN-17017.\n'
        "\n"
        "Generated by ``scripts/ci/check_contract_publish_parity.py --update``.\n"
        "\n"
        "``PARITY_DEBT`` is the frozen set of nodes whose ``contract.yaml`` declares a\n"
        "publish topic (other than ``terminal_event``) that the node's Python never\n"
        "publishes. It is monotonically NON-INCREASING: it may only shrink. A NEW\n"
        "offender, or growth of this set, HARD-FAILS CI + pre-commit. A node leaves\n"
        "the set by publishing the event or by deleting the declaration.\n"
        '"""\n'
        "\n"
        "PARITY_DEBT: tuple[str, ...] = (\n"
        f"{body}\n"
        ")\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    sys.exit(main())
