# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closer reads each way a bound test command is written and compares the options that matter (OMN-28583)."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.check_proof_class import (
    EnumCheckProofClass,
    classify_check,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.handler_sprint_closer_eligibility import (
    answering_checks,
)
from omnimarket.nodes.node_sprint_closer_effect.handlers.sprint_closer_falsifier import (
    IGNORED_SETTINGS,
    command_targets,
    is_test_command,
    judge_wrapping,
    parse_falsifier,
)
from omnimarket.nodes.node_sprint_closer_effect.models import (
    EnumCheckStatus,
    EnumCloserVerdict,
    EnumFalsifierKind,
    ModelCheckResult,
)
from tests.nodes.node_sprint_closer_effect.closer_seam import (
    Linear,
    one_criterion,
    passing,
    run_closer,
)

pytestmark = pytest.mark.unit

_CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"

# The bound commands recorded in the merged contracts of the seven tickets, as written there. Each row is the
# command's head, what follows the head, and the (file, -k) pairs it selects.
_SKILL_REQS = "--with-requirements tests/skill_suites_requirements.txt"
_B = f"uv run --no-project {_SKILL_REQS} python -B -m pytest"
_PY = f"uv run --no-project --python 3.13 {_SKILL_REQS} python -m pytest"
_Q = "-q -p no:cacheprovider"
_HAND = "plugins/omni/skills/pr-handoff/tests/test_pr_handoff.py"
_READS = "tests/test_pr_handoff_reads_node.py"
_FILL = "tests/test_fill_uses_controller_admission.py"
_HEAL = "tests/test_landing_heal_push.py"
_SHAPE = "tests/test_hosted_shape_proof.py"
_CACHE = "tests/test_typecheck_cache.py"
_RED = "tests/test_landing_nothing_to_fix_on_red_head.py"
_HOLD = "tests/test_landing_no_attempt_hold_on_red_head.py"
_EXIT = "tests/test_landing_nothing_to_fix_exit.py"
_LAB = "tests/nodes/node_lab_fill_temporal_effect"
_SET = "tests/unit/nodes/node_overlay_setting_set/test_setting_set_pool_snapshot_open_claims_timeout.py"

_Row = tuple[str, tuple[tuple[str, str], ...]]


def _one(command: str, path: str, keyword: str = "") -> _Row:
    return command, ((path, keyword),)


_RECORDED: tuple[_Row, ...] = (
    # OMN-27132
    _one(
        f"{_B} {_RED} -k nothing_to_fix_on_red_head {_Q}",
        _RED,
        "nothing_to_fix_on_red_head",
    ),
    _one(f"{_B} {_HOLD} -k no_attempt_hold {_Q}", _HOLD, "no_attempt_hold"),
    _one(f"{_B} {_HOLD} -k holds_not_dispatches {_Q}", _HOLD, "holds_not_dispatches"),
    _one(
        f"{_B} tests/test_landing_push_refusal_memory.py {_Q}",
        "tests/test_landing_push_refusal_memory.py",
    ),
    _one(f"{_B} {_EXIT} -k nothing_to_fix {_Q}", _EXIT, "nothing_to_fix"),
    _one(f"{_B} {_EXIT} -k yield {_Q}", _EXIT, "yield"),
    (
        f"{_B} {_EXIT} tests/test_landing_absent_required.py -k nothing_to_fix_on_red_head {_Q}",
        (
            (_EXIT, "nothing_to_fix_on_red_head"),
            ("tests/test_landing_absent_required.py", "nothing_to_fix_on_red_head"),
        ),
    ),
    _one(f"{_B} {_RED} {_Q}", _RED),
    # OMN-27135, the plugin repository's contract
    _one(
        f"{_PY} {_Q} {_FILL} -k fill_uses_controller_admission",
        _FILL,
        "fill_uses_controller_admission",
    ),
    _one(
        f"{_PY} {_Q} {_FILL} -k 'fill_uses_controller_admission and on_both_sides'",
        _FILL,
        "fill_uses_controller_admission and on_both_sides",
    ),
    _one(
        f"{_PY} {_Q} {_FILL} -k 'fill_uses_controller_admission and (parent or placer)'",
        _FILL,
        "fill_uses_controller_admission and (parent or placer)",
    ),
    _one(
        f"{_PY} {_Q} {_FILL} -k 'fill_uses_controller_admission and q_keyed or brief'",
        _FILL,
        "fill_uses_controller_admission and q_keyed or brief",
    ),
    _one(
        f"{_PY} {_Q} tests/test_queue_line_refusal.py",
        "tests/test_queue_line_refusal.py",
    ),
    _one(
        f"{_PY} {_Q} tests/test_queue_line_guards.py", "tests/test_queue_line_guards.py"
    ),
    # OMN-27135, this repository's contract
    _one(
        f"uv run --frozen pytest {_LAB}/test_queue_intake_runner_checks.py -q --no-cov -k fill_uses_controller_admission",
        f"{_LAB}/test_queue_intake_runner_checks.py",
        "fill_uses_controller_admission",
    ),
    _one(
        f"uv run --frozen pytest {_LAB}/test_lane_queue_fill.py -q --no-cov "
        "-k test_a_controller_keeps_out_refusal_settles_the_line_refused_at_once",
        f"{_LAB}/test_lane_queue_fill.py",
        "test_a_controller_keeps_out_refusal_settles_the_line_refused_at_once",
    ),
    _one(
        f"uv run --frozen pytest {_SET} -q --no-cov "
        "-k test_the_open_claims_time_limit_is_set_in_the_store_and_reads_back",
        _SET,
        "test_the_open_claims_time_limit_is_set_in_the_store_and_reads_back",
    ),
    _one(
        f"uv run --frozen pytest {_SET} -q --no-cov -k test_a_zero_time_limit_writes_nothing",
        _SET,
        "test_a_zero_time_limit_writes_nothing",
    ),
    _one(
        "uv run --frozen pytest src/omnimarket/nodes/node_floor_fill_orchestrator/tests/test_floor_fill_work_queue.py "
        "-q --no-cov -k fill_uses_controller_admission",
        "src/omnimarket/nodes/node_floor_fill_orchestrator/tests/test_floor_fill_work_queue.py",
        "fill_uses_controller_admission",
    ),
    _one(
        f"uv run --frozen pytest {_LAB}/test_lane_queue_fill.py -q --no-cov -k fill_uses_controller_admission",
        f"{_LAB}/test_lane_queue_fill.py",
        "fill_uses_controller_admission",
    ),
    # OMN-27604
    _one(
        f"{_B} {_Q} {_CACHE} -k typecheck_cache_per_version",
        _CACHE,
        "typecheck_cache_per_version",
    ),
    _one(
        f"{_B} {_Q} {_CACHE} -k typecheck_cache_is_bounded",
        _CACHE,
        "typecheck_cache_is_bounded",
    ),
    _one(f"{_B} {_Q} {_CACHE}", _CACHE),
    # OMN-27616
    _one(f"{_B} {_Q} {_HEAL}", _HEAL),
    _one(f"{_B} {_Q} {_HEAL} -k timeout", _HEAL, "timeout"),
    _one(f"{_B} {_Q} {_HEAL} -k recorded", _HEAL, "recorded"),
    _one(f"{_B} {_Q} {_HEAL} -k slow_hook", _HEAL, "slow_hook"),
    # OMN-27626
    _one(
        f"{_B} {_Q} {_HAND} -k control_comment_of_the_author_hands_off",
        _HAND,
        "control_comment_of_the_author_hands_off",
    ),
    _one(
        f"{_B} {_Q} {_HAND} -k control_comment_refused",
        _HAND,
        "control_comment_refused",
    ),
    _one(f"{_B} {_Q} {_HAND} -k stranded", _HAND, "stranded"),
    _one(f"{_B} {_Q} {_READS} -k malformed_control", _READS, "malformed_control"),
    _one(f"{_B} {_Q} {_HAND} -k stale_reader", _HAND, "stale_reader"),
    _one(
        f"{_B} {_Q} {_READS} -k tests_only_needs_no_control",
        _READS,
        "tests_only_needs_no_control",
    ),
    _one(f"{_B} {_Q} {_HAND} -k control", _HAND, "control"),
    # OMN-27752
    _one(
        f"{_B} {_Q} {_SHAPE} -k refusal_names_verifier_cause",
        _SHAPE,
        "refusal_names_verifier_cause",
    ),
    _one(f"{_B} {_Q} {_SHAPE} -k gate_pass_rule", _SHAPE, "gate_pass_rule"),
    _one(f"{_B} {_Q} {_SHAPE} -k gate_inputs_read", _SHAPE, "gate_inputs_read"),
    _one(f"{_B} {_Q} {_SHAPE}", _SHAPE),
    _one(
        f"{_B} {_Q} {_READS} -k 'no_gate_replay_remains or hosted_gate_red'",
        _READS,
        "no_gate_replay_remains or hosted_gate_red",
    ),
    _one(
        f"{_B} {_Q} {_READS} -k hosted_gate_red_refuses_only_at_head",
        _READS,
        "hosted_gate_red_refuses_only_at_head",
    ),
    _one(
        f"{_B} {_Q} {_READS} -k hosted_gate_red_is_not_read",
        _READS,
        "hosted_gate_red_is_not_read",
    ),
    _one(
        f"{_B} {_Q} {_READS} -k no_gate_replay_remains",
        _READS,
        "no_gate_replay_remains",
    ),
    # OMN-22503
    _one(
        "uv run --frozen --python=3.12 pytest tests/nodes/node_remote_lane_stop_effect/test_ended_claim_release.py "
        "-q --no-cov -n 0 -p no:randomly",
        "tests/nodes/node_remote_lane_stop_effect/test_ended_claim_release.py",
    ),
)


def _check(command: str) -> ModelCheckResult:
    return ModelCheckResult(
        evidence_id="c1",
        status=EnumCheckStatus.PASS,
        binds=("AC1",),
        proof_class="behavior",
        test_commands=(command,),
    )


@pytest.mark.parametrize(("command", "selected"), _RECORDED)
def test_recorded_commands_are_read(
    command: str, selected: tuple[tuple[str, str], ...]
) -> None:
    asked = parse_falsifier("AC1", f"`{command}` fails at the merge base")
    assert asked.kind is EnumFalsifierKind.TEST_RUN, asked.reason
    assert tuple((t.path, t.keyword) for t in asked.targets) == selected
    ran = command_targets(command)
    assert tuple((t.path, t.keyword) for t in ran) == selected
    assert answering_checks(asked, (_check(command),)) == ("c1",)


_PLAIN = "uv run pytest tests/test_one.py -q"


def _with(options: str) -> str:
    return f"uv run {options} pytest tests/test_one.py -q"


@pytest.mark.parametrize(
    ("asked", "ran", "named"),
    [
        (
            _with("--with-requirements a.txt"),
            _with("--with-requirements b.txt"),
            "--with-requirements",
        ),
        (_PLAIN, _with("--with-requirements a.txt"), "--with-requirements"),
        (_with("--python 3.12"), _with("--python=3.13"), "--python"),
        (_PLAIN, _with("-p 3.13"), "--python"),
        (_with("--python=3.12"), _PLAIN, "--python"),
        (_PLAIN, _with("--no-project"), "--no-project"),
        (_with("--no-project"), _PLAIN, "--no-project"),
        (_PLAIN, _with("--all-extras"), "--all-extras"),
        (_PLAIN, _with("--extra metadata"), "--extra"),
        (_PLAIN, _with("--with pytest-asyncio"), "--with"),
        (_PLAIN, _with("--directory services"), "--directory"),
    ],
)
def test_options_are_compared_and_named(asked: str, ran: str, named: str) -> None:
    falsifier = parse_falsifier("AC1", asked)
    assert falsifier.kind is EnumFalsifierKind.TEST_RUN, falsifier.reason
    assert answering_checks(falsifier, (_check(ran),)) is None
    assert judge_wrapping(asked, ran, IGNORED_SETTINGS) == (f"option_differs:{named}",)


@pytest.mark.parametrize(
    ("asked", "ran"),
    [
        (_with("--python=3.12"), _with("--python 3.12")),
        (_with("-p 3.12"), _with("--frozen --python=3.12 --offline")),
        (_PLAIN, "uv run --frozen --no-sync python -B -m pytest tests/test_one.py"),
        (
            _with("--no-project --with-requirements ./a.txt"),
            _with("--with-requirements a.txt --no-project"),
        ),
    ],
)
def test_options_are_compared_as_the_same_when_they_are(asked: str, ran: str) -> None:
    falsifier = parse_falsifier("AC1", asked)
    assert answering_checks(falsifier, (_check(ran),)) == ("c1",)
    assert judge_wrapping(asked, ran, IGNORED_SETTINGS) == ("same",)


@pytest.mark.parametrize(
    "command",
    [
        _with("--some-new-option"),
        "uv run python -O -m pytest tests/test_one.py -q",
        "python -X dev -m pytest tests/test_one.py -q",
    ],
)
def test_options_are_compared_only_when_understood(command: str) -> None:
    assert command_targets(command) == ()
    assert not is_test_command(command)
    assert parse_falsifier("AC1", command).kind is EnumFalsifierKind.UNDETERMINED
    assert answering_checks(parse_falsifier("AC1", _PLAIN), (_check(command),)) is None


def test_options_are_compared_and_the_ticket_says_which(tmp_path: Path) -> None:
    tracker = Linear(one_criterion(_PLAIN))
    outcome = run_closer(
        tracker, passing(_with("--no-project --with-requirements a.txt")), tmp_path
    )
    assert outcome.verdict is EnumCloserVerdict.LEAVE
    assert any(
        m.startswith("AC1 is open:")
        and "other options: --no-project, --with-requirements" in m
        for m in outcome.missing
    ), outcome.missing
    assert "transition" not in tracker.writes


def test_options_are_compared_and_a_failed_run_is_not_named(tmp_path: Path) -> None:
    state = passing(_with("--all-extras"))
    state["checks"][0]["status"] = "failed"
    tracker = Linear(one_criterion(_PLAIN))
    outcome = run_closer(tracker, state, tmp_path)
    named = [m for m in outcome.missing if m.startswith("AC1 is open:")]
    assert len(named) == 1, outcome.missing
    assert "other options" not in named[0]
    assert "transition" not in tracker.writes


def test_options_are_compared_and_another_tests_run_is_not_named(
    tmp_path: Path,
) -> None:
    tracker = Linear(one_criterion(_PLAIN))
    outcome = run_closer(
        tracker, passing("uv run --all-extras pytest tests/test_other.py -q"), tmp_path
    )
    named = [m for m in outcome.missing if m.startswith("AC1 is open:")]
    assert len(named) == 1, outcome.missing
    assert "other options" not in named[0]
    assert "transition" not in tracker.writes


# Why the check runner counts a bound check as a test run and the closer does not. Each is deliberate: the closer
# answers a criterion with a run, so it reads only a command whose exit status is that of pytest.
_PIPED = "the exit status is that of a pipeline, not of the test run"
_EARLIER_STEP = "a step other than a test run or a plain cd comes before the test run"
_NOT_PYTEST = "it runs the onex command line, not pytest"


def _difference_reason(command: str) -> str | None:
    text = " ".join(command.split())
    if " | " in text:
        return _PIPED
    if "pytest" in text and "&& " in text.partition("pytest")[0]:
        return _EARLIER_STEP
    if text.startswith("uv run onex ") and "pytest" not in text:
        return _NOT_PYTEST
    return None


def _bound_checks() -> list[tuple[str, dict[str, object]]]:
    found: list[tuple[str, dict[str, object]]] = []
    for path in sorted(_CONTRACTS.glob("*.yaml")):
        contract = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.CSafeLoader)
        if not isinstance(contract, dict):
            continue
        for item in contract.get("dod_evidence") or []:
            if item.get("binds_ac") or item.get("ac_bindings"):
                found.extend((path.name, check) for check in item.get("checks") or [])
    return found


def test_both_readers_agree_on_every_bound_check_of_the_merged_contracts() -> None:
    checks = _bound_checks()
    assert len(checks) > 1000  # positive control: the scan found the contracts
    listed: list[str] = []
    unexplained: list[str] = []
    agreed_tests = 0
    for name, check in checks:
        command = check.get("check_value") or check.get("command")
        if not isinstance(command, str):
            continue
        runner = classify_check(check) is EnumCheckProofClass.BEHAVIOR
        closer = check.get("check_type") != "file_exists" and is_test_command(command)
        if runner == closer:
            agreed_tests += runner
            continue
        reason = _difference_reason(command) if runner else None
        if reason is None:
            unexplained.append(f"{name}: runner={runner} closer={closer}: {command!r}")
        else:
            listed.append(f"{name}: {reason}")
    print("\n".join(listed))
    assert agreed_tests > 1000  # positive control: both readers say yes often
    assert not unexplained, "\n".join(unexplained)
