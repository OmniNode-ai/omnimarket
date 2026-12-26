# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m ...runtime_release_zero_provider --evidence-dir <dir>`` (OMN-28288).

The omninode-onex release runs one unconfigured ``onex delegate`` from the built wheel under
``strace -f -e trace=connect,openat`` and this reads what it left, before the upload. The C13 zero-provider rule of
omnibase_infra scripts/ci/c13_customer_local_probe.py: no connect to a non-loopback address and no name lookup;
reading its own account record is not a lookup. Three traced controls prove the instrument saw what it grades.

Exit 0 PASS, 1 REFUSED, 2 REFUSED because the evidence could not be read.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from omnimarket.nodes.node_delegation_check_probe_effect.handlers.observe_delegation_run import (
    KIND_ACCOUNT_LOOKUP,
    KIND_EXTERNAL,
    KIND_NAME_LOOKUP,
    Connect,
    load_json,
    of_kind,
    parse_connects,
)

#: Each control must read as the kind it names.
CONTROL_KINDS: Final[dict[str, str]] = {
    "outbound_control": KIND_EXTERNAL,
    "name_lookup_control": KIND_NAME_LOOKUP,
    "account_lookup_control": KIND_ACCOUNT_LOOKUP,
}
#: The names the delegate's typed JSON envelope carries; without one the delegate did not run.
DELEGATE_ENVELOPES: Final[frozenset[str]] = frozenset(
    {"node_delegate_skill_orchestrator", "delegate"}
)


def _connects(evidence: Path, step: str) -> tuple[Connect, ...]:
    trace = (evidence / f"{step}.strace").read_text(errors="replace")
    # No model server exists on this run, so no address is ever the model's.
    return parse_connects(trace, model_host="", model_port=0)


def _ran_delegate(stdout: str) -> bool:
    lines = [line for line in stdout.splitlines() if line.strip()]
    doc = load_json(lines[-1]) if lines else None
    return isinstance(doc, dict) and doc.get("skill_name") in DELEGATE_ENVELOPES


def refusals(evidence: Path) -> list[str]:
    """Why this candidate may not be uploaded; empty when it may."""
    reasons: list[str] = []
    session = _connects(evidence, "unconfigured")
    for kind in (KIND_EXTERNAL, KIND_NAME_LOOKUP):
        if found := of_kind(session, kind):
            labels = ", ".join(c.label() for c in found[:5])
            reasons.append(f"unconfigured: {len(found)} {kind} connect(s): {labels}")
    if (evidence / "unconfigured.rc").read_text().strip() == "0":
        reasons.append("unconfigured delegate succeeded with no model set up")
    if not _ran_delegate(
        (evidence / "unconfigured.stdout").read_text(errors="replace")
    ):
        reasons.append("unconfigured delegate printed no result envelope")
    for name, wanted in CONTROL_KINDS.items():
        read = {c.kind for c in _connects(evidence, name)}
        lookups = {kind for kind in read if kind.endswith("_lookup")}
        if wanted not in read or (wanted != KIND_EXTERNAL and lookups != {wanted}):
            reasons.append(f"control {name} must read as {wanted}, read {sorted(read)}")
    return reasons


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-dir", type=Path, required=True)
    evidence = parser.parse_args(argv).evidence_dir
    try:
        reasons = refusals(evidence)
    except OSError as exc:
        sys.stdout.write(f"zero-provider verdict: REFUSED (unreadable: {exc})\n")
        return 2
    if reasons:
        sys.stdout.write("zero-provider verdict: REFUSED\n")
        sys.stdout.writelines(f"  - {reason}\n" for reason in reasons)
        return 1
    sys.stdout.write("zero-provider verdict: PASS\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
