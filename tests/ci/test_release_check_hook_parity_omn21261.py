# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-21261 AC9: the release check's hook-vs-`onex cloud delegate` parity judge.

AC9 (Amendment 2026-12-19b, d): the same prompt sent through the Claude Code hook and
through `onex cloud delegate` records the same task type and gate set; the hook adds
no --criteria, --criteria-mode, --max-tokens or --task-type of its own; and a run of
up to 240 s is answered, not cut off. Failure modes, one test or more each:

  J1  the hook adds a flag the person's command does not (the "Auto" task type of
      2026-12-19 was one), so the cloud runs it differently;
  J2  the two runs record different task types;
  J3  the two runs record different gate sets (rule names), or one records none;
  J4  either run did not complete, so there is nothing to compare;
  J5  the hook waits less than the AC9 bound for a cloud run;
  J6  the hook's command is read from a stand-in instead of the candidate's own code.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from omnimarket.handlers.operating_limits import LimitsUnreadError
from tests.ci import release_check_hook_parity as parity
from tests.helpers.operating_limits import LimitsStore

pytestmark = pytest.mark.unit

_PROMPT = "Summarize in one sentence: onex sends your prompt to a model you choose."


def _doc(**fields: object) -> dict[str, object]:
    return {
        "workflow_id": "w-1",
        "status": "completed",
        "task_type": "summarization",
    } | fields


def _run(*rules: str) -> dict[str, object]:
    return {"rule_evaluations": [{"rule": r, "passed": True} for r in rules]}


def _hook_args(*extra: str, wait: int = 240) -> list[str]:
    return [
        "cloud",
        "delegate",
        _PROMPT,
        "--json",
        "--output-dir",
        "/x",
        "--timeout",
        str(wait),
        *extra,
    ]


def _judge(
    *,
    hook_args: list[str] | None = None,
    hook_doc: dict[str, object] | None = None,
    hook_run: dict[str, object] | None = None,
    direct_doc: dict[str, object] | None = None,
    direct_run: dict[str, object] | None = None,
    hook_limit_s: float = 240.0,
) -> list[str]:
    return parity.judge(
        hook_args=_hook_args() if hook_args is None else hook_args,
        hook_doc=_doc() if hook_doc is None else hook_doc,
        hook_run=_run("length", "grounded") if hook_run is None else hook_run,
        direct_doc=_doc() if direct_doc is None else direct_doc,
        direct_run=_run("grounded", "length") if direct_run is None else direct_run,
        hook_limit_s=hook_limit_s,
    )


def test_matching_runs_pass() -> None:
    assert _judge() == []


@pytest.mark.parametrize(
    "flag", ["--task-type", "--criteria", "--criteria-mode", "--max-tokens"]
)
def test_j1_a_flag_of_the_hooks_own_is_refused(flag: str) -> None:
    refusals = _judge(hook_args=_hook_args(flag, "x"))
    assert any(flag in r for r in refusals), refusals


def test_j2_different_task_types_are_refused() -> None:
    refusals = _judge(hook_doc=_doc(task_type="refactor"))
    assert any("task type" in r for r in refusals), refusals


def test_j3_different_gate_sets_are_refused() -> None:
    refusals = _judge(hook_run=_run("length"))
    assert any("gate set" in r for r in refusals), refusals


def test_j3_no_gates_recorded_is_refused_even_when_both_are_empty() -> None:
    refusals = _judge(hook_run=_run(), direct_run=_run())
    assert any("no gate" in r for r in refusals), refusals


@pytest.mark.parametrize("side", ["hook_doc", "direct_doc"])
def test_j4_a_run_that_did_not_complete_is_refused(side: str) -> None:
    failed = _doc(status="failed")
    refusals = (
        _judge(hook_doc=failed) if side == "hook_doc" else _judge(direct_doc=failed)
    )
    assert any("did not complete" in r for r in refusals), refusals


def test_j5_a_wait_below_the_bound_is_refused() -> None:
    refusals = _judge(hook_args=_hook_args(wait=220))
    assert any("240" in r for r in refusals), refusals


def test_j5_a_missing_wait_is_refused() -> None:
    args = [a for a in _hook_args() if a not in {"--timeout", "240"}]
    refusals = _judge(hook_args=args)
    assert any("--timeout" in r for r in refusals), refusals


def test_j6_the_hook_call_comes_from_the_candidates_cloud_route() -> None:
    args, limit = parity.hook_cloud_call(_PROMPT)
    assert args[:3] == ["cloud", "delegate", _PROMPT]
    assert "--json" in args
    assert limit > 0


def test_command_limits_from_store_the_judge_waits_the_stored_hook_limit(
    operating_limits_store: LimitsStore,
) -> None:
    operating_limits_store.records["delegation_hook_limits"] = {
        "timeout_s": 17.0,
        "grace_s": 1.0,
    }
    assert parity.hook_cloud_call(_PROMPT)[1] == 17.0
    del operating_limits_store.records["delegation_hook_limits"]
    with pytest.raises(LimitsUnreadError, match="delegation_hook_limits"):
        parity.hook_cloud_call(_PROMPT)


def test_read_run_reads_run_json_from_the_documents_run_dir(tmp_path: Path) -> None:
    (tmp_path / "w-1").mkdir()
    (tmp_path / "w-1" / "run.json").write_text(json.dumps(_run("length")))
    assert parity.read_run({"run_dir": str(tmp_path / "w-1")}) == _run("length")


def test_read_run_without_a_run_dir_is_empty() -> None:
    assert parity.read_run({}) == {}


@pytest.mark.parametrize(
    "extra", [["--model", "x"], ["--criteria=x"], ["--task-type=auto"]]
)
def test_j9_any_flag_beyond_the_hooks_transport_is_refused(extra: list[str]) -> None:
    refusals = _judge(hook_args=_hook_args(*extra))
    assert any(extra[0].split("=")[0] in r for r in refusals), refusals


def test_j8_no_task_type_on_either_run_is_refused() -> None:
    refusals = _judge(hook_doc=_doc(task_type=None), direct_doc=_doc(task_type=None))
    assert any("no task type" in r for r in refusals), refusals


def test_j10_the_hooks_own_limit_below_the_bound_is_refused() -> None:
    refusals = _judge(hook_limit_s=120.0)
    assert any("gives up after 120 s" in r for r in refusals), refusals


@pytest.mark.parametrize(("wait", "refused"), [(240, False), (239, True)])
def test_j11_the_240_second_boundary(wait: int, refused: bool) -> None:
    refusals = _judge(hook_args=_hook_args(wait=wait))
    assert any("240" in r for r in refusals) is refused, refusals


def test_j11_the_equals_form_of_timeout_is_read() -> None:
    args = [a for a in _hook_args() if a not in {"--timeout", "240"}] + [
        "--timeout=240"
    ]
    assert _judge(hook_args=args) == []


def test_j7_the_hook_module_is_left_as_it_was() -> None:
    from omnimarket.nodes.node_hook_delegate_effect.handlers import cloud_route

    route: Any = cloud_route
    saved, blocker = route.cloud_saved, route.cloud_blocker
    parity.hook_cloud_call(_PROMPT)
    assert route.cloud_saved is saved
    assert route.cloud_blocker is blocker


def test_j12_a_pretty_printed_document_is_parsed() -> None:
    pretty = json.dumps({"status": "completed", "task_type": "summarization"}, indent=2)
    want = {"status": "completed", "task_type": "summarization"}
    assert parity.parse_document(pretty) == want
    assert parity.parse_document("progress line\n" + pretty) == want
    assert parity.parse_document('noise\n{"status": "completed"}') == {
        "status": "completed"
    }
    assert parity.parse_document("no json here") is None
