# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28118 AC22: pool-run records a declared node's substitute receipt from the run's own focused tests."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_changed_path_live import (
    HandlerChangedPathLive,
)
from omnimarket.nodes.node_lab_proof_judge_compute.handlers.handler_pool_run import (
    HandlerPoolRun,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_changed_path_live import (
    ModelChangedPathLiveResult,
    ModelSubstituteReceipt,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_contract_surface import (
    ModelSurfaceSubstituteProof,
)
from omnimarket.nodes.node_lab_proof_judge_compute.models.model_pool_run import (
    ModelPoolFocusedRun,
    ModelPoolRunRequest,
)
from omnimarket.nodes.node_lab_proof_judge_compute.overlay import (
    load_example_overlay,
)
from omnimarket.nodes.node_lab_proof_judge_compute.runtime_lab_proof_judge import main

HEAD = "c" * 40
NODE = "node_lane_fill_tick_effect"
OTHER = "node_board_probe_effect"
REPO = "OmniNode-ai/omnimarket"
READING = "one fill-tick pass read from its pod log"
TEST = f"tests/nodes/{NODE}/test_places.py"
DONE_AT = "2026-12-29T20:01:02Z"


def _block(**proof: Any) -> str:
    return json.dumps(
        {
            "runs_by": "schedule",
            "reason": "A scheduled job runs the node; it subscribes to no topic.",
            "substitute_proof": {
                "how": "The node's own tests at the head, then a reading",
                "host_classes": ["lab"],
                **proof,
            },
        }
    )


OPTED = {"focused_tests": True, "after_deploy": READING}


def _clone(*nodes: str) -> str:
    lines = [
        f"pr-subject omnimarket#9639 head={HEAD} base={'a' * 40} merge-base={'a' * 40} diff-digest=sha256:{'0' * 64}"
    ]
    lines += [
        f"pr-changed omnimarket#9639 src/omnimarket/nodes/{n}/contract.yaml"
        for n in nodes
    ]
    return "\n".join(lines) + "\n"


def _probe(nodes: tuple[str, ...], proof: dict[str, Any]) -> str:
    lines = [f"    runtime mentions [.]{n}[.]: 0" for n in nodes]
    lines += [f"live-grep declared: {n} {_block(**proof)}" for n in nodes]
    return "\n".join(lines) + "\n"


def _tests(
    rc: int = 0,
    summary: str = "3 passed in 0.50s",
    kind: str = "focused",
    commit: str = HEAD,
) -> str:
    return (
        f"== omnimarket at {commit} sync 2026-12-29T20:00:00Z\n"
        f"{summary}\nomnimarket {kind} rc={rc} {DONE_AT}\n"
    )


def _run(**changes: Any) -> dict[str, Any]:
    return {
        "tests": _tests(),
        "test_files": [f"omnimarket:{TEST}"],
        "host": "labhost",
        "host_class": "lab",
        "log_path": "/scratch/run.log",
        **changes,
    }


class _Store:
    def __init__(self, stored: tuple[ModelSubstituteReceipt, ...]) -> None:
        self.stored = stored
        self.written: list[ModelSubstituteReceipt] = []

    def read(self, repo: str, node: str) -> tuple[ModelSubstituteReceipt, ...]:
        return self.stored

    def read_for_head(self, repo: str, head: str) -> tuple[ModelSubstituteReceipt, ...]:
        return self.stored

    def write(self, receipt: ModelSubstituteReceipt) -> str:
        self.written.append(receipt)
        return "written"


def _judge(
    run: dict[str, Any] | None,
    *,
    nodes: tuple[str, ...] = (NODE,),
    proof: dict[str, Any] | None = None,
    stored: tuple[ModelSubstituteReceipt, ...] = (),
) -> tuple[ModelChangedPathLiveResult, list[ModelSubstituteReceipt]]:
    store = _Store(stored)
    handler = HandlerPoolRun(HandlerChangedPathLive(load_example_overlay()), store)
    request = ModelPoolRunRequest.model_validate(
        {
            "clone": _clone(*nodes),
            "probe": _probe(nodes, OPTED if proof is None else proof),
            **({} if run is None else {"focused_run": run}),
        }
    )
    return handler.handle(request), store.written


def test_passing_focused_tests_record_the_receipt_and_the_reading_stays_owed() -> None:
    result, recorded = _judge(_run())

    assert result.verdict.value == "NOT_APPLICABLE"
    assert result.ok is True
    (receipt,) = recorded
    assert (receipt.repo, receipt.node, receipt.head) == (REPO, NODE, HEAD)
    assert (receipt.host, receipt.host_class, receipt.exit_code) == (
        "labhost",
        "lab",
        0,
    )
    assert (
        receipt.command == f"uv run --frozen pytest {TEST} -q -rf -p no:cacheprovider"
    )
    assert receipt.finished_at.isoformat() == "2026-12-29T20:01:02+00:00"
    assert receipt.log_path == "/scratch/run.log"
    assert result.substitute_proofs[0].receipt_id == receipt.receipt_id
    assert result.owed_after_deploy == (f"{NODE}: {READING}",)
    assert READING in result.evidence
    assert any(READING in note and "owed" in note for note in result.notes)


def test_a_declaration_with_no_later_reading_owes_nothing() -> None:
    result, _ = _judge(_run(), proof={"focused_tests": True})

    assert result.verdict.value == "NOT_APPLICABLE"
    assert result.owed_after_deploy == ()
    assert "owed" not in result.evidence


@pytest.mark.parametrize(
    ("run", "proof", "why"),
    [
        (_run(), {}, "does not say its focused tests are the proof"),
        (_run(), {"after_deploy": READING}, "does not say its focused tests"),
        (_run(tests=_tests(rc=1)), OPTED, "did not exit 0"),
        (_run(tests=_tests(kind="suite")), OPTED, "no single focused-tests exit line"),
        (_run(tests="no-focused-tests: none\n"), OPTED, "no single focused-tests"),
        (_run(tests=_tests(summary="3 skipped in 0.1s")), OPTED, "no passed test"),
        (_run(tests=_tests(commit=HEAD[:-1] + "d")), OPTED, "pull request head"),
        (_run(tests=_tests(commit=HEAD + "d")), OPTED, "pull request head"),
        (_run(tests=_tests().partition("\n")[2]), OPTED, "pull request head"),
        (_run(tests="log: " + _tests()), OPTED, "pull request head"),
        (
            _run(tests=_tests().replace("== omnimarket", "== other")),
            OPTED,
            "pull request head",
        ),
        (
            _run(
                tests=_tests(summary="2 passed, 3 skipped in 0.5s"),
                test_files=[
                    f"omnimarket:{TEST}",
                    f"omnimarket:tests/{OTHER}/test_x.py",
                ],
            ),
            OPTED,
            "skipped",
        ),
        (
            _run(test_files=[f"omnimarket:tests/nodes/{OTHER}/test_x.py"]),
            OPTED,
            "ran no test of the node",
        ),
        (
            _run(test_files=[f"omnimarket:{TEST}::test_one"]),
            OPTED,
            "ran no test of the node",
        ),
        (
            _run(test_files=[f"omnibase_infra:{TEST}"]),
            OPTED,
            "ran no test of the node",
        ),
        (_run(host_class="laptop"), OPTED, "host class"),
        *[
            (
                _run(
                    tests=_tests(summary=f"2 passed, 3 {left} in 0.5s"),
                    test_files=[
                        f"omnimarket:{TEST}",
                        f"omnimarket:tests/{OTHER}/test_x.py",
                    ],
                ),
                OPTED,
                "cannot attribute a pass",
            )
            for left in ("xfailed", "deselected")
        ],
        (
            _run(test_files=[f"omnimarket:scripts/{NODE}/test_places.py"]),
            OPTED,
            "ran no test of the node",
        ),
        (
            _run(test_files=[f"omnimarket:tests/nodes/{NODE}/conftest.py"]),
            OPTED,
            "ran no test of the node",
        ),
        (_run(tests=_tests(summary="0 passed in 0.1s")), OPTED, "no passed test"),
        (
            _run(tests=_tests() + f"omnimarket focused rc=1 {DONE_AT}\n"),
            OPTED,
            "no single focused-tests exit line",
        ),
        (
            _run(tests=_tests().replace(DONE_AT, f"{DONE_AT} cut off")),
            OPTED,
            "no single focused-tests exit line",
        ),
        (
            _run(
                tests=_tests().replace("omnimarket focused", "echo omnimarket focused")
            ),
            OPTED,
            "no single focused-tests exit line",
        ),
        (
            _run(tests=_tests(summary="3 skipped") + "3 passed in 0.5s\n"),
            OPTED,
            "no passed test",
        ),
    ],
)
def test_a_run_that_does_not_prove_the_node_records_nothing(
    run: dict[str, Any], proof: dict[str, Any], why: str
) -> None:
    result, recorded = _judge(run, proof=proof)

    assert result.verdict.value == "FAIL"
    assert result.missing_proof_nodes == (NODE,)
    assert recorded == []
    assert result.substitute_proofs == ()
    assert any(why in note and NODE in note for note in result.notes)


@pytest.mark.parametrize(
    ("other_node", "summary"),
    [
        (NODE, "2 passed, 3 skipped in 0.5s"),
        (OTHER, "3 passed in 0.5s"),
        (OTHER, "3 passed, 0 skipped in 0.5s"),
    ],
)
def test_mixed_files_count_when_the_node_has_a_pass(
    other_node: str, summary: str
) -> None:
    earlier = _tests(commit="d" * 40, summary="3 skipped").replace(
        "omnimarket", "other"
    )
    result, recorded = _judge(
        _run(
            tests=earlier + _tests(summary=summary),
            test_files=[
                f"omnimarket:{TEST}",
                f"omnimarket:tests/{other_node}/test_x.py",
            ],
        )
    )

    assert result.verdict.value == "NOT_APPLICABLE"
    assert [receipt.node for receipt in recorded] == [NODE]


def test_a_pass_in_another_section_does_not_count() -> None:
    earlier = _tests().replace("omnimarket", "other")
    result, recorded = _judge(_run(tests=earlier + _tests(summary="3 skipped")))

    assert result.missing_proof_nodes == (NODE,)
    assert recorded == []


@pytest.mark.parametrize("pathless", ["omnimarket", "omnimarket:"])
def test_an_entry_with_no_path_is_not_a_test_file(pathless: str) -> None:
    result, recorded = _judge(
        _run(
            tests=_tests(summary="2 passed, 3 skipped in 0.5s"),
            test_files=[pathless, f"omnimarket:{TEST}"],
        )
    )

    assert result.verdict.value == "NOT_APPLICABLE"
    (receipt,) = recorded
    assert (
        receipt.command == f"uv run --frozen pytest {TEST} -q -rf -p no:cacheprovider"
    )


@pytest.mark.parametrize(
    "bad",
    [
        {"host": ""},
        {"host_class": ""},
        {"log_path": ""},
        {"unknown_key": "x"},
    ],
)
def test_a_focused_run_that_is_not_whole_is_refused(bad: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        ModelPoolFocusedRun.model_validate(_run(**bad))


def test_a_focused_run_that_names_no_test_files_is_refused() -> None:
    run = _run()
    del run["test_files"]

    with pytest.raises(ValidationError):
        ModelPoolFocusedRun.model_validate(run)


def test_an_empty_reading_after_deploy_is_refused() -> None:
    with pytest.raises(ValidationError):
        ModelSurfaceSubstituteProof(how="x", host_classes=("lab",), after_deploy="")


def test_a_request_with_no_focused_run_is_judged_as_before() -> None:
    result, recorded = _judge(None)

    assert result.verdict.value == "FAIL"
    assert result.missing_proof_nodes == (NODE,)
    assert recorded == []


def test_one_proven_node_does_not_cover_another() -> None:
    result, recorded = _judge(_run(), nodes=(NODE, OTHER))

    assert result.verdict.value == "FAIL"
    assert result.missing_proof_nodes == (OTHER,)
    assert [r.node for r in recorded] == [NODE]


def _stored(node: str) -> ModelSubstituteReceipt:
    return ModelSubstituteReceipt(
        receipt_id="by-hand",
        repo=REPO,
        node=node,
        head=HEAD,
        host="labhost",
        host_class="lab",
        command="pytest",
        exit_code=0,
        finished_at="2026-12-29T19:00:00+00:00",
        log_path="/scratch/hand.log",
    )


def test_only_the_unproven_node_gets_a_receipt_beside_a_stored_one() -> None:
    files = [f"omnimarket:{TEST}", f"omnimarket:tests/{OTHER}/test_x.py"]
    result, recorded = _judge(
        _run(test_files=files), nodes=(NODE, OTHER), stored=(_stored(OTHER),)
    )

    assert result.verdict.value == "NOT_APPLICABLE"
    assert [receipt.node for receipt in recorded] == [NODE]


def test_a_stored_receipt_is_used_and_nothing_is_written_over_it() -> None:
    result, recorded = _judge(_run(), stored=(_stored(NODE),))

    assert result.verdict.value == "NOT_APPLICABLE"
    assert result.substitute_proofs[0].receipt_id == "by-hand"
    assert recorded == []
    assert result.owed_after_deploy == (f"{NODE}: {READING}",)


def test_the_pool_run_command_writes_the_receipt_to_the_store(
    deployed: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    request = {"clone": _clone(NODE), "probe": _probe((NODE,), OPTED)}
    monkeypatch.setattr(
        "sys.stdin", io.StringIO(json.dumps({**request, "focused_run": _run()}))
    )
    assert main(["pool-run"]) == 0
    assert json.loads(capsys.readouterr().out)["verdict"] == "NOT_APPLICABLE"
    (written,) = deployed.glob(f"*/{NODE}/*.receipt.json")
    assert json.loads(written.read_text())["head"] == HEAD

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request)))
    assert main(["pool-run"]) == 0
    again = json.loads(capsys.readouterr().out)
    assert again["verdict"] == "NOT_APPLICABLE"
    assert again["owed_after_deploy"] == [f"{NODE}: {READING}"]
