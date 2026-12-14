"""Pin: lane prompts send a lane to the red-facts record before the raw job-log."""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
NODES = ROOT / "src" / "omnimarket" / "nodes"


def test_overlay_example_names_red_facts_before_job_log() -> None:
    text = (
        NODES / "node_lane_work_worker_brief_compute" / "overlay.example.yaml"
    ).read_text()
    assert "onex scm red-facts OWNER/REPO#N" in text


def test_dispatch_worker_monitor_prompt_names_red_facts_first() -> None:
    text = (
        NODES / "node_dispatch_worker" / "handlers" / "handler_dispatch_worker.py"
    ).read_text()
    assert "onex scm red-facts OmniNode-ai/{target_repo}#{target_pr} first" in text
