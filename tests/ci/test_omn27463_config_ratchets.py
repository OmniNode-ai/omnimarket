# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-27463: omnimarket refuses a new source file that reads an overlay root.

The ratchet is a pre-commit hook and a CI job the CI Summary requires, with a committed count ceiling that only falls.
Follows tests/ci/test_omn24432_effect_bypass_ratchet_wiring.py.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from omnimarket.models.model_overlay_root_read_ratchet import (
    ModelOverlayRootReadRatchetRequest,
)
from omnimarket.nodes.node_overlay_root_read_ratchet_effect.handlers.handler_overlay_root_read_ratchet import (
    HandlerOverlayRootReadRatchet,
    find_overlay_root_readers,
)
from omnimarket.nodes.node_overlay_root_read_ratchet_effect.runtime_overlay_root_read_ratchet import (
    main,
)
from scripts.ci.ci_summary_gate import STRICT_GATE_JOBS

pytestmark = [pytest.mark.unit]

REPO_ROOT = Path(__file__).resolve().parents[2]
OVERLAY_JOB_ID = "overlay-root-read-ratchet"
OVERLAY_JOB_NAME = "Overlay Root Read Ratchet (OMN-27463)"
OVERLAY_HOOK_ID = "overlay-root-read-ratchet"
OVERLAY_HANDLER_MODULE = "omnimarket.nodes.node_overlay_root_read_ratchet_effect.handlers.handler_overlay_root_read_ratchet"
OVERLAY_MODULE = "omnimarket.nodes.node_overlay_root_read_ratchet_effect.runtime_overlay_root_read_ratchet"
OVERLAY_BASELINE = ".onex_ratchets/overlay_root_read_ceiling.yaml"
OVERLAY_COMPLETED = "onex.evt.omnimarket.overlay-root-read-ratchet-completed.v1"
# The reader names are spelled in pieces so this file's own text never matches the scan it tests.
READER_NAME = "overlay" + "_roots"


def _workflow_job(job_id: str) -> dict[str, Any]:
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    assert job_id in workflow["jobs"], f"ci.yml has no job {job_id!r}"
    job: dict[str, Any] = workflow["jobs"][job_id]
    return job


def _job_text(job_id: str) -> str:
    return "\n".join(str(s.get("run", "")) for s in _workflow_job(job_id)["steps"])


def _hook(hook_id: str) -> dict[str, Any]:
    config = yaml.safe_load(
        (REPO_ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    )
    for repo in config["repos"]:
        for hook in repo["hooks"]:
            if hook["id"] == hook_id:
                found: dict[str, Any] = hook
                return found
    raise AssertionError(f"no pre-commit hook {hook_id!r}")


def _ceiling_text(count: int) -> str:
    return (
        "schema_version: 1\nrepositories:\n  omnimarket:\n    counts:\n"
        f"      overlay_root_readers: {count}\n"
    )


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# --- overlay root read ratchet ----------------------------------------------------------------------------


def _request(
    root: Path, ceiling: int, base: int | None = None
) -> ModelOverlayRootReadRatchetRequest:
    return ModelOverlayRootReadRatchetRequest(
        count=len(find_overlay_root_readers(root)),
        ceiling=ceiling,
        base_ceiling=base,
    )


def test_overlay_root_read_ratchet_finds_only_source_files_that_read_a_root(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "src/pkg/reads.py", f"{READER_NAME} = ()\n")
    _write(tmp_path, "src/pkg/clean.py", "x = 1\n")
    _write(tmp_path, "tests/reads_in_a_test.py", f"{READER_NAME} = ()\n")
    assert find_overlay_root_readers(tmp_path) == ("src/pkg/reads.py",)


def test_overlay_root_read_ratchet_refuses_a_count_over_the_ceiling(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "src/pkg/old.py", f"{READER_NAME} = ()\n")
    _write(tmp_path, "src/pkg/new.py", f"{READER_NAME} = ()\n")
    verdict = HandlerOverlayRootReadRatchet().handle(_request(tmp_path, ceiling=1))
    assert not verdict.ok
    assert verdict.over


def test_overlay_root_read_ratchet_passes_at_the_ceiling(tmp_path: Path) -> None:
    _write(tmp_path, "src/pkg/old.py", f"{READER_NAME} = ()\n")
    verdict = HandlerOverlayRootReadRatchet().handle(_request(tmp_path, ceiling=1))
    assert verdict.ok
    assert not verdict.over
    assert not verdict.slack
    assert not verdict.raised


def test_overlay_root_read_ratchet_a_removal_must_lower_the_ceiling(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "src/pkg/clean.py", "x = 1\n")
    verdict = HandlerOverlayRootReadRatchet().handle(_request(tmp_path, ceiling=1))
    assert not verdict.ok
    assert verdict.slack


def test_overlay_root_read_ratchet_refuses_a_ceiling_raised_past_the_base(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "src/pkg/a.py", f"{READER_NAME} = ()\n")
    _write(tmp_path, "src/pkg/b.py", f"{READER_NAME} = ()\n")
    verdict = HandlerOverlayRootReadRatchet().handle(
        _request(tmp_path, ceiling=2, base=1)
    )
    assert not verdict.ok
    assert verdict.raised


def test_overlay_root_read_ratchet_reads_the_resolver_helpers_and_env_names(
    tmp_path: Path,
) -> None:
    for i, text in enumerate(
        (
            "from omnimarket.handlers.node_overlay" + "_reader import x\n",
            "from omnimarket.handlers.node_overlay_resolved" + "_roots import x\n",
            "from omnimarket.handlers.overlay" + "_keys import x\n",
            "OVERLA" + "YS_CLONE = 1\n",
            "ONEX_SKILL_OVERLAY" + "_ROOTS = 1\n",
        )
    ):
        _write(tmp_path, f"src/pkg/m{i}.py", text)
    assert len(find_overlay_root_readers(tmp_path)) == 5


def test_overlay_root_read_ratchet_cli_refuses_an_added_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _write(tmp_path, "src/pkg/new.py", f"{READER_NAME} = ()\n")
    _write(tmp_path, "ceiling.yaml", _ceiling_text(0))
    code = main(
        ["check", "--root", str(tmp_path), "--baseline", str(tmp_path / "ceiling.yaml")]
    )
    assert code == 1
    assert "ceiling" in capsys.readouterr().out


def test_overlay_root_read_ratchet_cli_refuses_a_raised_base_ceiling(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "src/pkg/a.py", f"{READER_NAME} = ()\n")
    _write(tmp_path, "ceiling.yaml", _ceiling_text(1))
    _write(tmp_path, "base.yaml", _ceiling_text(0))
    code = main(
        [
            "check",
            "--root",
            str(tmp_path),
            "--baseline",
            str(tmp_path / "ceiling.yaml"),
            "--base-baseline",
            str(tmp_path / "base.yaml"),
        ]
    )
    assert code == 1


def test_overlay_root_read_ratchet_real_tree_equals_its_committed_ceiling(
    capsys: pytest.CaptureFixture[str],
) -> None:
    baseline = REPO_ROOT / OVERLAY_BASELINE
    assert baseline.is_file()
    code = main(["check", "--root", str(REPO_ROOT), "--baseline", str(baseline)])
    assert code == 0, capsys.readouterr().out


def test_overlay_root_read_ratchet_is_a_count_not_a_list_of_files() -> None:
    """The committed ratchet file is a ceiling in effect_bypass_ceiling.yaml's shape, never a list of exception files."""
    data = yaml.safe_load((REPO_ROOT / OVERLAY_BASELINE).read_text(encoding="utf-8"))
    count = data["repositories"]["omnimarket"]["counts"]["overlay_root_readers"]
    assert isinstance(count, int)
    assert not (REPO_ROOT / ".onex_ratchets/overlay_root_read_baseline.txt").exists()


# --- wiring -----------------------------------------------------------------------------------------------


def test_overlay_root_ratchet_wired_hook_runs_the_module_on_the_baseline() -> None:
    hook = _hook(OVERLAY_HOOK_ID)
    entry = str(hook["entry"])
    assert OVERLAY_MODULE in entry
    assert OVERLAY_BASELINE in entry
    assert hook["pass_filenames"] is False
    assert hook["stages"] == ["pre-commit"]


def test_overlay_root_ratchet_wired_job_is_unconditional_and_a_strict_summary_gate() -> (
    None
):
    job = _workflow_job(OVERLAY_JOB_ID)
    assert job["name"] == OVERLAY_JOB_NAME
    assert "needs" not in job
    assert job.get("if") in (None, "${{ !github.event.pull_request.draft }}")
    assert "continue-on-error" not in job
    assert all("continue-on-error" not in s for s in job["steps"])
    assert OVERLAY_JOB_NAME in STRICT_GATE_JOBS


def test_overlay_root_ratchet_wired_job_and_hook_share_module_and_baseline() -> None:
    text = _job_text(OVERLAY_JOB_ID)
    assert OVERLAY_MODULE in text
    assert OVERLAY_BASELINE in text
    assert "--base-baseline" in text
    assert "git merge-base" in text
    assert "|| true" not in text


def test_overlay_root_ratchet_wired_handler_is_bound_by_a_node_contract() -> None:
    """The handler lives in a node whose contract binds it (canonical file shape), and the node is registered."""
    node = "node_overlay_root_read_ratchet_effect"
    node_dir = REPO_ROOT / "src" / "omnimarket" / "nodes" / node
    contract = yaml.safe_load((node_dir / "contract.yaml").read_text(encoding="utf-8"))
    assert contract["handler"]["module"] == OVERLAY_HANDLER_MODULE
    assert contract["handler"]["class"] == "HandlerOverlayRootReadRatchet"
    assert (node_dir / "metadata.yaml").is_file()
    assert not (
        REPO_ROOT / "src/omnimarket/handlers/handler_overlay_root_read_ratchet.py"
    ).exists()
    entry = f'{node} = "omnimarket.nodes.{node}"'
    assert entry in (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")


def test_overlay_root_ratchet_wired_contract_is_an_effects_runtime_node() -> None:
    """An effect that consumes a command declares the effects runtime profile and completes on its terminal event."""
    node_dir = (
        REPO_ROOT
        / "src"
        / "omnimarket"
        / "nodes"
        / "node_overlay_root_read_ratchet_effect"
    )
    contract = yaml.safe_load((node_dir / "contract.yaml").read_text(encoding="utf-8"))
    assert "effects" in contract["descriptor"]["runtime_profiles"]
    assert contract["terminal_event"] == OVERLAY_COMPLETED
    assert (
        contract["runtime_dispatch"]["terminal_events"]["success"] == OVERLAY_COMPLETED
    )
    assert contract["event_bus"]["publish_topics"] == [OVERLAY_COMPLETED]
