# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Mac uv cache unit's tick reaches the uv cache and nothing else (OMN-26097).

A host's retention row also declares the pre-commit store and the lane run folders (receipts that an archive policy
holds). The shared tick runs those classes too, so installing the uv cache unit as it stood would have deleted more than
the uv cache. The unit's own module runs the uv_cache class alone.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from omnimarket.nodes.node_host_installer_registry_units.handlers.handler_registry_units import (
    load_units,
)
from omnimarket.nodes.node_host_retention_effect import (
    runtime_host_retention_uv_cache_tick as tick,
)
from omnimarket.nodes.node_host_retention_effect.handlers.handler_host_retention import (
    HandlerHostRetention,
)
from tests.nodes.node_host_retention_effect.host_retention_fakes import (
    NOW,
    FakePreCommitStore,
    FakeUv,
    age,
    entry,
    make_ports,
    overlay_file,
    precommit_class,
    results_class,
)

pytestmark = pytest.mark.unit

_GIB = 2**30
UNIT = "host-retention-uv-cache-launchd"
MODULE = (
    "omnimarket.nodes.node_host_retention_effect.runtime_host_retention_uv_cache_tick"
)


def test_the_launchd_unit_runs_the_uv_cache_tick_module() -> None:
    unit = load_units()[UNIT]
    assert unit["module"] == MODULE
    assert unit["entry_file"] == f"src/{MODULE.replace('.', '/')}.py"
    assert (Path(__file__).parents[3] / unit["entry_file"]).is_file()


def test_the_pass_names_only_the_uv_cache_class(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A row with a pre-commit store, ended-lane receipts and a uv cache: only the uv cache is touched."""
    precommit_root = tmp_path / "pre-commit"
    precommit_root.mkdir()
    hook = entry(precommit_root, "hookrepo", days=30)
    receipts_root = tmp_path / "remote-lanes"
    receipts_root.mkdir()
    receipt = entry(receipts_root, "lane-a", days=30)
    uv_root = tmp_path / "uv"
    uv_root.mkdir()
    for path in (precommit_root, receipts_root):
        age(path, 30)
    uv = FakeUv(size=3 * _GIB, after=_GIB)
    store = FakePreCommitStore()
    monkeypatch.setenv(
        "ONEX_HOST_RETENTION_OVERLAY",
        overlay_file(
            tmp_path,
            age_classes=[
                precommit_class(precommit_root),
                results_class(receipts_root, keep_days=7),
            ],
            uv_caches=[
                {
                    "path": str(uv_root),
                    "uv_binary": "uv",
                    "min_gib": 1,
                    "ci_prune": False,
                    "timeout_seconds": 60,
                }
            ],
        ),
    )
    handler = HandlerHostRetention(
        now=lambda: NOW, ports=make_ports(uv=uv, pre_commit=store)
    )
    code = tick.main(
        ["--host", "pool-a", "--state-dir", str(tmp_path / "state")], handler
    )
    line = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert code == 0, line
    assert line["classes"] == ["uv_cache"]
    assert [item["class"] for item in line["per_class"]] == ["uv_cache"]
    assert uv.prunes, "the uv cache was pruned"
    assert hook.exists()
    assert receipt.exists()
    assert store.calls == []
