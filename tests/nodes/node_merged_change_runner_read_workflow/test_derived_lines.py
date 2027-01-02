# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A merged change with no overlay row reads a line derived from the node contract its merge touched (OMN-25484)."""

import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from omnibase_core.validators.no_unguarded_git_subprocess import scrub_git_location_env

from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers.handler_derived_line import (
    derive_line,
    derived_outcome,
    list_merge_changes,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.models.model_runner_read import (
    ModelChangedPaths,
)
from omnimarket.nodes.node_merged_change_runner_read_workflow.runtime_runner_read import (
    contract_config,
)

pytestmark = pytest.mark.unit

# The commits the tests make carry the wall clock, so the read time is an hour past it.
NOW = datetime.now(UTC) + timedelta(hours=1)


@pytest.fixture(autouse=True)
def _times_of_this_test() -> None:
    """Take the time when the test runs: one taken at load ages past the limit."""
    global NOW
    NOW = datetime.now(UTC) + timedelta(hours=1)


DERIVED = contract_config()["derived_lines"]
KEYS = {"nodes_dir": DERIVED["nodes_dir"], "tick_mark": DERIVED["tick_topic_mark"]}
NODE_FILE = "src/omnimarket/nodes/node_a/handlers/handler_a.py"


def derive(change, declared_keys, contracts, dormant_nodes):
    return derive_line(change, declared_keys, contracts, dormant_nodes, **KEYS)


def _change(*paths: str, number: int = 5) -> ModelChangedPaths:
    return ModelChangedPaths(
        repo="omnimarket", number=number, merge_sha="abc123", paths=tuple(paths)
    )


def _contract(topics=(), smoke_request=None) -> dict:
    out: dict = {"event_bus": {"subscribe_topics": list(topics)}}
    if smoke_request is not None:
        out["smoke_request"] = smoke_request
    return out


def test_derived_kind_schedule_topic_and_route():
    cases = {
        "schedule": ["onex.evt.platform.runtime-tick.v1"],
        "topic": ["onex.cmd.omnimarket.node-a-start.v1"],
        "route": [],
    }
    for kind, topics in cases.items():
        line = derive(
            _change(NODE_FILE), frozenset(), {"node_a": _contract(topics)}, frozenset()
        )
        assert (line.source, line.kind, line.nodes) == ("derived", kind, ("node_a",))


def test_overlay_row_wins_over_derivation():
    line = derive(
        _change(NODE_FILE),
        frozenset({"omnimarket#5"}),
        {"node_a": _contract(["onex.cmd.omnimarket.node-a-start.v1"])},
        frozenset({"node_a"}),
    )
    assert (line.source, line.kind, line.nodes, line.verdict) == ("overlay", "", (), "")


def test_change_touching_no_node_is_a_typed_state():
    line = derive(
        _change("src/omnimarket/models/x.py", "docs/a.md"), frozenset(), {}, frozenset()
    )
    assert line.source == "no_node_in_change"
    assert line.nodes == ()


def test_dormant_node_without_smoke_request_needs_a_trigger():
    contracts = {"node_a": _contract(["onex.cmd.omnimarket.node-a-start.v1"])}
    line = derive(_change(NODE_FILE), frozenset(), contracts, frozenset({"node_a"}))
    assert (line.verdict, line.gap_class, line.nodes) == (
        "NOT_RUNNING",
        "needs_reader",
        ("node_a",),
    )
    outcome = derived_outcome(line, read_at=NOW)
    assert outcome.reading is not None
    assert outcome.reading.verdict == "NOT_RUNNING"
    assert outcome.reading.missing_step == "needs_trigger"
    assert "node_a" in outcome.reading.detail


def test_dormant_node_with_smoke_request_is_not_a_trigger_gap():
    smoke = {"topic": "onex.cmd.omnimarket.node-a-start.v1"}
    contracts = {"node_a": _contract([], smoke_request=smoke)}
    line = derive(_change(NODE_FILE), frozenset(), contracts, frozenset({"node_a"}))
    assert line.gap_class == ""
    assert line.verdict == ""


def test_library_line_keeps_the_reading_it_still_owes():
    line = derive(_change(NODE_FILE), frozenset(), {}, frozenset())
    outcome = derived_outcome(line, read_at=NOW)
    assert outcome.reading is None
    assert "derived" in outcome.unread_cause
    assert line.kind == "library"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=scrub_git_location_env(os.environ),
    ).stdout


def test_list_merge_changes_reads_changed_paths_from_the_clone(tmp_path):
    repo = tmp_path / "omnimarket"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    for rel, subject in (
        (NODE_FILE, "one (#11)"),
        ("docs/a.md", "two (#12)"),
    ):
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(subject)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", subject)
    changes = list_merge_changes(
        tmp_path,
        "omnimarket",
        ref="dev",
        since=datetime(2000, 1, 1, tzinfo=UTC),
        until=datetime(2100, 1, 1, tzinfo=UTC),
        timeout=20,
    )
    by_number = {c.number: c for c in changes}
    assert by_number[11].paths == (NODE_FILE,)
    assert by_number[12].paths == ("docs/a.md",)
    assert all(c.merge_sha for c in changes)


def test_derived_selection_reads_the_clone_and_the_dormant_set(tmp_path):
    from omnimarket.nodes.node_merged_change_runner_read_workflow.handlers.handler_runner_reading_integration import (
        HandlerRunnerReadingIntegration,
    )
    from omnimarket.nodes.node_merged_change_runner_read_workflow.models.model_runner_read import (
        ModelRunnerIntegrationConfig,
        ModelRunnerIntegrationRequest,
    )
    from omnimarket.nodes.node_merged_change_runner_read_workflow.runtime_runner_read import (
        BACKFILL_FROM,
        contract_config,
        derived_selected_lines,
    )

    repo = tmp_path / "omnimarket"
    (repo / "src/omnimarket/nodes/node_a").mkdir(parents=True)
    (repo / "src/omnimarket/nodes/node_boot").mkdir(parents=True)
    (repo / "src/omnimarket/nodes/node_a/contract.yaml").write_text(
        "event_bus:\n  subscribe_topics: [onex.cmd.omnimarket.node-a-start.v1]\n"
    )
    (repo / "src/omnimarket/nodes/node_boot/contract.yaml").write_text(
        "event_bus:\n  subscribe_topics: []\n"
    )
    _git(repo, "init", "-q", "-b", "dev")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base (#20)")
    for rel, subject in (
        ("src/omnimarket/nodes/node_a/contract.yaml", "a (#21)"),
        ("src/omnimarket/nodes/node_boot/contract.yaml", "b (#22)"),
        ("README.md", "c (#23)"),
        ("docs/declared.md", "d (#24)"),
    ):
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        before = path.read_text() if path.exists() else ""
        path.write_text(before + f"# {subject}\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", subject)
    overlay = tmp_path / "hotload.yaml"
    overlay.write_text(
        "schema_version: 1\nlanes:\n  dev:\n    enabled: true\n    mode: on_demand\n"
        "    allowed_environments: [dev]\n    lazy_start:\n      ingress_contract: node_boot\n"
    )
    cfg = contract_config()
    cfg["derived_lines"] = {**cfg["derived_lines"], "ref": "dev"}
    environ = {"RUNTIME_CONTRACT_HOTLOAD_OVERLAY_PATH": str(overlay)}
    lines = derived_selected_lines(
        cfg,
        tmp_path,
        frozenset({"omnimarket#24"}),
        BACKFILL_FROM,
        NOW,
        environ=environ,
    )
    by_number = {line.number: line.derived for line in lines}
    assert set(by_number) == {20, 21, 22, 23}  # the overlay row #24 is not derived
    assert (by_number[21].verdict, by_number[21].gap_class) == (
        "NOT_RUNNING",
        "needs_reader",
    )
    assert by_number[22].verdict == ""  # the ingress contract stays awake
    assert by_number[23].source == "no_node_in_change"

    outcome = derived_outcome(by_number[21], read_at=NOW)
    result = HandlerRunnerReadingIntegration().handle(
        ModelRunnerIntegrationRequest(
            as_of=NOW,
            origin="test:derived",
            outcomes=(outcome,),
            config=ModelRunnerIntegrationConfig.model_validate(cfg["integration"]),
        )
    )
    (reading,) = result.batch.readings
    assert (reading.state, reading.gap_class) == ("not_running", "needs_reader")
    assert "node_a" in reading.gap
