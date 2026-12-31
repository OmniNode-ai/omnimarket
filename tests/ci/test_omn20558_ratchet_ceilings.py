# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""No ratchet baseline holds more entries than before the burn-down (OMN-20558 AC3).

The ceilings are the entry counts at ``005aa89f43``, the dev commit the burn-down started
from. They are written here, not read from git, so the check runs on a shallow runner.
A baseline that has since been deleted counts as empty.

Only baselines that existed at that commit have a ceiling. A ratchet adopted later has
nothing to compare against here and is held by its own gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytestmark = pytest.mark.unit

_REPO_ROOT = Path(__file__).resolve().parents[2]

# (file, how its entries are counted, the mapping key that lists them, ceiling)
# "lines": non-blank, non-comment lines. "list": items under the key.
# "mapping": top-level keys. "max_skips" and "node_ids": summed over every suite.
_CEILINGS: tuple[tuple[str, str, str, int], ...] = (
    (".leaked-literals-allowlist.yaml", "list", "exemptions", 35),
    (".onex_ratchets/canonical_file_shape_baseline.txt", "lines", "", 684),
    (".onex_ratchets/direct_model_call_baseline.yaml", "list", "entries", 48),
    (".onex_ratchets/noncanonical_class_allowlist.yaml", "list", "allowlist", 79),
    (".onex_state/dep_health_baseline.json", "list", "findings", 49),
    (".projection-exposure-allowlist.yaml", "list", "omissions", 9),
    (
        "architecture-handshakes/validator-requirements-baseline.yaml",
        "list",
        "gaps",
        28,
    ),
    ("config/skip_count_baseline.yaml", "max_skips", "", 284),
    ("config/skip_count_baseline.yaml", "node_ids", "", 284),
    (
        "config/validation/subscriber_dispatcher_resolution_baseline.yaml",
        "list",
        "known_unresolved_subscriptions",
        2,
    ),
    ("scripts/ci/action_pin_baseline.txt", "lines", "", 22),
    (
        "scripts/ci/registry_projection_reconcile_allowlist.yaml",
        "list",
        "exemptions",
        1,
    ),
    ("scripts/validation/event_registry_drift_baseline.txt", "lines", "", 52),
    ("scripts/validation/projection_cursor_baseline.txt", "lines", "", 55),
    ("scripts/validation/state_coverage_baseline.txt", "lines", "", 269),
    ("scripts/validation/topic_naming_baseline.txt", "lines", "", 7),
    ("scripts/validation/unimported_handler_baseline.txt", "lines", "", 69),
    ("src/dep_health_allowlist.yaml", "list", "allowlist", 2),
    (
        "src/omnimarket/nodes/node_compliance_sweep/data/compliance_sweep_baseline.yaml",
        "list",
        "accepted",
        77,
    ),
    ("tests/delegation_golden/xfail_baseline.yaml", "list", "known_xfail", 2),
    (
        "validation/handler_dispatch_entrypoint_baseline.yaml",
        "list",
        "known_entrypointless",
        23,
    ),
    ("validation/runtime_profiles_allowlist.yaml", "list", "allowlist", 0),
    ("validation/transport_mock_baseline.yaml", "mapping", "", 0),
)

_IDS = [f"{relative}:{kind}" for relative, kind, _, _ in _CEILINGS]


def _count(text: str, kind: str, key: str) -> int:
    if kind == "lines":
        return sum(
            1
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        )
    document = yaml.safe_load(text) or {}
    if kind == "mapping":
        return len(document)
    if kind == "max_skips":
        return sum(int(suite["max_skips"]) for suite in document["suites"].values())
    if kind == "node_ids":
        return sum(
            len(suite.get("node_ids") or []) for suite in document["suites"].values()
        )
    # A renamed key must fail here, never read as an empty baseline.
    if document and key not in document:
        raise KeyError(key)
    return len(document.get(key) or [])


def _entries(root: Path, relative: str, kind: str, key: str) -> int:
    path = root / relative
    if not path.exists():
        return 0
    return _count(path.read_text(encoding="utf-8"), kind, key)


def _planted(kind: str, key: str, size: int) -> str:
    """A baseline document holding ``size`` entries in the shape ``kind`` reads."""
    rows = [f"row-{index}" for index in range(size)]
    if kind == "lines":
        return "# header\n\n" + "".join(f"{row}\n" for row in rows)
    if kind == "mapping":
        return yaml.safe_dump(dict.fromkeys(rows, 1))
    if kind == "max_skips":
        return yaml.safe_dump({"suites": {"s": {"max_skips": size}}})
    if kind == "node_ids":
        return yaml.safe_dump({"suites": {"s": {"node_ids": rows}}})
    return yaml.safe_dump({key: rows})


@pytest.mark.parametrize(("relative", "kind", "key", "ceiling"), _CEILINGS, ids=_IDS)
def test_baseline_only_shrinks(
    relative: str, kind: str, key: str, ceiling: int
) -> None:
    held = _entries(_REPO_ROOT, relative, kind, key)
    assert held <= ceiling, f"{relative} holds {held} entries, ceiling {ceiling}"


@pytest.mark.parametrize(("relative", "kind", "key", "ceiling"), _CEILINGS, ids=_IDS)
def test_baseline_only_shrinks_counter_sees_growth(
    tmp_path: Path, relative: str, kind: str, key: str, ceiling: int
) -> None:
    """A planted copy holding one entry over the ceiling is counted as over it."""
    planted = tmp_path / relative
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text(_planted(kind, key, ceiling + 1), encoding="utf-8")
    assert _entries(tmp_path, relative, kind, key) == ceiling + 1
