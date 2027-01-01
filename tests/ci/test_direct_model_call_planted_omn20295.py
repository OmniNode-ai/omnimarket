# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A planted direct chat-completions call is refused in this repository (OMN-20295)."""

from __future__ import annotations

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

SAMPLES = Path(__file__).resolve().parents[1] / "fixtures" / "direct_model_call"


@pytest.mark.parametrize(("sample", "expected"), [("s5a", 1), ("clean", 0)])
def test_planted_call_in_product_code(
    tmp_path: Path, sample: str, expected: int
) -> None:
    planted = tmp_path / "src" / "omnimarket" / f"planted_{sample}.py"
    planted.parent.mkdir(parents=True)
    planted.write_text((SAMPLES / f"{sample}.py.txt").read_text("utf-8"))
    for args in (("init", "-q"), ("add", "src")):
        subprocess.run(
            ["git", *args], cwd=tmp_path, check=True, env=scrub_git_location_env()
        )
    argv = ["--repo", "omnimarket", "--repo-root", str(tmp_path)]
    assert main(argv) == expected
