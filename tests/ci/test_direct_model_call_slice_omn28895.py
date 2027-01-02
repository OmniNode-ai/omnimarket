# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""These files make no direct model call, and the removed ones stay removed (OMN-28895)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from omnibase_core.nodes.node_direct_model_call_check_effect.runtime_direct_model_call import (
    main,
)
from omnibase_core.validators.no_unguarded_git_subprocess import (
    scrub_git_location_env,
)

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
_NODES = "src/omnimarket/nodes"
_SCANNER = f"{_NODES}/node_environment_health_scanner/handlers"

MOVED = (
    "src/omnimarket/cli/cli_ab_compare_suite.py",
    "src/omnimarket/inference/adapter_inference_bridge.py",
    f"{_NODES}/node_ab_inference_effect/handlers/handler_ab_inference_effect.py",
    f"{_NODES}/node_code_enrichment_effect/handlers/handler_code_enrichment_effect.py",
    f"{_SCANNER}/handler_environment_health_scanner.py",
    f"{_SCANNER}/prober_model_endpoints.py",
    "tests/test_golden_chain_environment_health_scanner.py",
    "tests/test_omn19454_install_canary.py",
)
REMOVED = (
    "benchmarks/delegation_false_pass_growth/grade.sh",
    "benchmarks/delegation_false_pass_growth/rate_third.py",
    "benchmarks/delegation_false_pass_growth/run_raters.sh",
    "scripts/ci/record_delegation_ladder_fixtures.py",
    "src/omnimarket/delegation/swe_discriminator/model_client.py",
)


def test_moved_files_hold_no_direct_model_call(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for name in MOVED:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(REPO / name, target)
    for args in (("init", "-q"), ("add", ".")):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, env=scrub_git_location_env()
        )

    code = main(["--repo", "omnimarket", "--repo-root", str(tmp_path)])

    assert code == 0, capsys.readouterr()


@pytest.mark.parametrize("name", REMOVED)
def test_removed_caller_stays_removed(name: str) -> None:
    assert not (REPO / name).exists()
