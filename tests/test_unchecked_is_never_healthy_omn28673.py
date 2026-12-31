# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""A health check that looks at nothing never reports the system as healthy.

OMN-28673 AC1. Every case here selects with ``-k unchecked_is_never_healthy``.
State values are compared as strings and checker stubs pass ``state`` only when
the model declares it, so that the cases fail by a named assertion, not by a
type or import error, against a version that lacks the state.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import UUID, uuid4

import pytest
from omnibase_core.event_bus.event_bus_inmemory import EventBusInmemory
from pydantic import ValidationError

from omnimarket.nodes.node_verify_effect.handlers.handler_verify import HandlerVerify
from omnimarket.nodes.node_verify_effect.models.model_verify_check import (
    ModelVerifyCheck,
)
from omnimarket.nodes.node_verify_effect.models.model_verify_input import (
    ModelVerifyInput,
)
from omnimarket.nodes.node_verify_effect.models.model_verify_result import (
    ModelVerifyResult,
)

pytestmark = pytest.mark.unit

REFUSAL = "not carried by its checks"


def _check(
    name: str, *, passed: bool, critical: bool, message: str = ""
) -> ModelVerifyCheck:
    fields: dict[str, Any] = {
        "name": name,
        "passed": passed,
        "critical": critical,
        "message": message,
    }
    if "state" in ModelVerifyCheck.model_fields:
        fields["state"] = "passed" if passed else "failed"
    return ModelVerifyCheck(**fields)


class _Stub:
    """A checker that declares its name and criticality and returns a check."""

    def __init__(
        self,
        name: str,
        *,
        critical: bool,
        passed: bool = True,
        returns: object = None,
        raises: BaseException | None = None,
    ) -> None:
        self.name = name
        self.critical = critical
        self._passed = passed
        self._returns = returns
        self._raises = raises
        self.calls = 0

    async def check(self, correlation_id: UUID) -> ModelVerifyCheck:
        self.calls += 1
        if self._raises is not None:
            raise self._raises
        if self._returns is not None:
            return self._returns  # returns the planted wrong value
        return _check(
            self.name,
            passed=self._passed,
            critical=self.critical,
            message="OK" if self._passed else "DOWN",
        )


def _runtime(**kwargs: Any) -> _Stub:
    return _Stub("runtime_health", critical=True, **kwargs)


def _run(*checkers: _Stub, dry_run: bool = False) -> ModelVerifyResult:
    handler = HandlerVerify(checkers=list(checkers) if checkers else None)
    return asyncio.run(
        handler.handle(ModelVerifyInput(correlation_id=uuid4(), dry_run=dry_run))
    )


def _by_name(result: ModelVerifyResult) -> dict[str, dict[str, Any]]:
    return {c.name: c.model_dump(mode="json") for c in result.checks}


def _stored(
    checks: list[dict[str, Any]], *, claim: bool = True
) -> ModelVerifyResult | str:
    """Read a stored result; return the refusal text when it is refused."""
    payload = {
        "correlation_id": str(uuid4()),
        "all_critical_passed": claim,
        "checks": checks,
    }
    try:
        return ModelVerifyResult.model_validate_json(json.dumps(payload))
    except ValidationError as exc:
        return str(exc)


def _new(name: str, state: str, *, critical: bool) -> dict[str, Any]:
    return {
        "name": name,
        "passed": state == "passed",
        "critical": critical,
        "state": state,
    }


def _old(name: str, *, passed: bool, critical: bool) -> dict[str, Any]:
    return {"name": name, "passed": passed, "critical": critical, "message": "OK"}


def _assert_refused(read: ModelVerifyResult | str) -> None:
    assert isinstance(read, str), "a stored success claim was accepted"
    assert REFUSAL in read, f"refused for another reason: {read}"


# --- defaults and dry run ---------------------------------------------------


@pytest.mark.parametrize("given", [None, []], ids=["none-given", "empty-list"])
def test_unchecked_is_never_healthy_without_a_reader(given: list[Any] | None) -> None:
    result = asyncio.run(
        HandlerVerify(checkers=given).handle(ModelVerifyInput(correlation_id=uuid4()))
    )
    assert result.all_critical_passed is False, "a node with no reader said healthy"
    checks = _by_name(result)
    assert sorted(checks) == ["dashboard_health", "data_flow", "runtime_health"]
    for name, check in checks.items():
        assert check.get("state") == "not_checked", f"{name} is not NOT_CHECKED"
        assert check["passed"] is False, f"{name} passed without a reader"
        assert check["message"] == "no reader is wired"
        assert check["critical"] is (name == "runtime_health")


def test_unchecked_is_never_healthy_in_a_dry_run() -> None:
    result = _run(dry_run=True)
    assert result.all_critical_passed is False, "a dry run said healthy"
    assert result.warnings == ("dry_run: no actual checks executed",)
    for name, check in _by_name(result).items():
        assert check.get("state") == "not_checked", f"{name} is not NOT_CHECKED"
        assert check["passed"] is False
    assert len(result.checks) == 3


def test_unchecked_is_never_healthy_dry_run_runs_no_reader() -> None:
    reader = _runtime(raises=RuntimeError("must not be called"))
    result = _run(reader, dry_run=True)
    assert reader.calls == 0, "a dry run called a reader"
    assert result.all_critical_passed is False


def test_unchecked_is_never_healthy_custom_pass_without_runtime() -> None:
    result = _run(_Stub("custom", critical=True))
    assert result.all_critical_passed is False, "passed without a runtime check"
    assert _by_name(result)["runtime_health"].get("state") == "not_checked"


def test_unchecked_is_never_healthy_runtime_pass_is_the_only_road() -> None:
    result = _run(_runtime())
    assert result.all_critical_passed is True
    checks = _by_name(result)
    assert checks["runtime_health"].get("state") == "passed"
    assert checks["dashboard_health"].get("state") == "not_checked"
    assert checks["data_flow"].get("state") == "not_checked"


def test_unchecked_is_never_healthy_other_critical_failure_blocks() -> None:
    result = _run(_runtime(), _Stub("db", critical=True, passed=False))
    assert result.all_critical_passed is False


def test_unchecked_is_never_healthy_runtime_declared_not_critical() -> None:
    result = _run(
        _Stub("runtime_health", critical=False), _Stub("custom", critical=True)
    )
    assert result.all_critical_passed is False, (
        "runtime_health declared not critical was taken as health"
    )


@pytest.mark.parametrize(
    "passes", [(True, False), (True, True)], ids=["mixed", "identical"]
)
def test_unchecked_is_never_healthy_duplicate_name(passes: tuple[bool, bool]) -> None:
    result = _run(*(_runtime(passed=p) for p in passes))
    assert result.all_critical_passed is False, "a name stood twice and passed"


def test_unchecked_is_never_healthy_duplicate_of_another_name() -> None:
    result = _run(
        _runtime(), _Stub("probe", critical=True), _Stub("probe", critical=True)
    )
    assert result.all_critical_passed is False, "another name stood twice and passed"


# --- raising and wrong-shaped checkers ---------------------------------------


def test_unchecked_is_never_healthy_raising_critical_checker() -> None:
    result = _run(_runtime(raises=ConnectionError("refused")))
    check = _by_name(result)["runtime_health"]
    assert check.get("state") == "error", "a raising checker is not ERROR"
    assert check["critical"] is True, "a raising critical checker lost criticality"
    assert result.all_critical_passed is False
    assert any("refused" in w for w in result.warnings)


def test_unchecked_is_never_healthy_raising_optional_checker() -> None:
    result = _run(
        _runtime(), _Stub("optional_probe", critical=False, raises=OSError("boom"))
    )
    checks = _by_name(result)
    assert "optional_probe" in checks, "the raising checker lost its declared name"
    assert checks["optional_probe"].get("state") == "error"
    assert checks["optional_probe"]["critical"] is False
    assert any("boom" in w for w in result.warnings)
    assert result.all_critical_passed is True


@pytest.mark.parametrize(
    "returned",
    [None, "OK", _check("other", passed=True, critical=False)],
    ids=["none", "other-type", "other-name"],
)
def test_unchecked_is_never_healthy_wrong_return(returned: object) -> None:
    checker = _Stub("probe", critical=False, returns=returned)
    if returned is None:

        async def _nothing(correlation_id: UUID) -> Any:
            return None

        checker.check = _nothing  # planted wrong return
    try:
        result = _run(_runtime(), checker)
    except Exception as exc:
        pytest.fail(f"a wrong return crashed the node: {exc!r}")
    check = _by_name(result).get("probe")
    assert check is not None, "the declared name was not kept"
    assert check.get("state") == "error", "a wrong return was accepted"
    assert check["critical"] is True
    assert result.all_critical_passed is False


def test_unchecked_is_never_healthy_returned_criticality_differs() -> None:
    lying = _Stub(
        "probe", critical=True, returns=_check("probe", passed=True, critical=False)
    )
    result = _run(_runtime(), lying)
    check = _by_name(result)["probe"]
    assert check.get("state") == "error", "criticality mismatch accepted"
    assert check["critical"] is True
    assert result.all_critical_passed is False


def test_unchecked_is_never_healthy_cancelled_check_is_not_swallowed() -> None:
    with pytest.raises(asyncio.CancelledError):
        _run(_runtime(raises=asyncio.CancelledError()))


# --- check and result field rules --------------------------------------------


@pytest.mark.parametrize(
    ("passed", "state"),
    [(True, "not_checked"), (True, "failed"), (True, "error"), (False, "passed")],
)
def test_unchecked_is_never_healthy_state_and_passed_agree(
    passed: bool, state: str
) -> None:
    fields = {"name": "x", "passed": passed, "critical": True, "state": state}
    with pytest.raises(ValidationError) as caught:
        ModelVerifyCheck.model_validate(fields)
    assert "passed must equal" in str(caught.value), "refused for another reason"


def test_unchecked_is_never_healthy_old_stored_check_reads() -> None:
    passed = ModelVerifyCheck.model_validate(_old("a", passed=True, critical=True))
    failed = ModelVerifyCheck.model_validate(_old("b", passed=False, critical=True))
    assert passed.passed is False, "an old stored positive was read as passed"
    assert passed.model_dump(mode="json").get("state") == "not_checked"
    assert failed.model_dump(mode="json").get("state") == "failed"


@pytest.mark.parametrize(
    "checks",
    [
        [_old("runtime_health", passed=True, critical=True)],
        [
            _old("runtime_health", passed=True, critical=True),
            _new("custom", "passed", critical=True),
        ],
    ],
    ids=["old-positive", "old-runtime-beside-new-pass"],
)
def test_unchecked_is_never_healthy_old_stored_result(
    checks: list[dict[str, Any]],
) -> None:
    read = _stored(checks)
    assert isinstance(read, ModelVerifyResult), f"an old result was refused: {read}"
    assert read.all_critical_passed is False, "an old stored positive read as health"


@pytest.mark.parametrize(
    "checks",
    [
        [],
        [_new("runtime_health", "failed", critical=True)],
        [_new("custom", "passed", critical=True)],
        [
            _new("runtime_health", "not_checked", critical=False),
            _new("custom", "passed", critical=True),
        ],
        [
            _new("runtime_health", "passed", critical=False),
            _new("custom", "passed", critical=True),
        ],
        [
            _new("runtime_health", "passed", critical=True),
            _new("runtime_health", "passed", critical=True),
        ],
    ],
    ids=[
        "empty",
        "failed",
        "no-runtime",
        "unchecked-optional-runtime",
        "optional-runtime",
        "duplicate",
    ],
)
def test_unchecked_is_never_healthy_stored_claim_is_refused(
    checks: list[dict[str, Any]],
) -> None:
    _assert_refused(_stored(checks))


def test_unchecked_is_never_healthy_stored_true_claim_that_holds() -> None:
    read = _stored(
        [
            _new("runtime_health", "passed", critical=True),
            _new("data_flow", "not_checked", critical=False),
        ]
    )
    assert isinstance(read, ModelVerifyResult), read
    assert read.all_critical_passed is True


# --- the node through its contract's dispatch --------------------------------


def test_unchecked_is_never_healthy_through_contract_dispatch(tmp_path: Any) -> None:
    from pathlib import Path

    from tests.runtime_local_compat import RuntimeLocal

    contract = (
        Path(__file__).resolve().parents[1]
        / "src/omnimarket/nodes/node_verify_effect/contract.yaml"
    )
    seen: list[ModelVerifyResult] = []
    original = HandlerVerify.handle

    async def _recording(
        self: HandlerVerify, request: ModelVerifyInput
    ) -> ModelVerifyResult:
        result = await original(self, request)
        seen.append(result)
        return result

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(HandlerVerify, "handle", _recording)
        RuntimeLocal(
            workflow_path=contract, state_root=tmp_path / "state", timeout=30
        ).run()

    assert seen, "the contract dispatch did not reach the handler"
    assert seen[-1].all_critical_passed is False, "dispatch answered healthy"
    assert all(c.passed is False for c in seen[-1].checks)


# --- both callers, real default verifier -------------------------------------


def _build_loop(bus: Any, verify: Any = None) -> Any:
    from omnimarket.nodes.node_build_loop_orchestrator.handlers.handler_build_loop_orchestrator import (
        HandlerBuildLoopOrchestrator,
    )

    loop = HandlerBuildLoopOrchestrator(event_bus=bus, verify=verify)
    loop._ensure_sub_handlers()
    return loop


def test_unchecked_is_never_healthy_build_loop_answers_failed(
    caplog: pytest.LogCaptureFixture,
) -> None:
    loop = _build_loop(None)
    success, error, _ = asyncio.run(loop._run_overseer_verify(uuid4(), False))
    assert success is False, "the build loop passed a check nobody made"
    assert error == "Critical verification checks failed"
    assert any("runtime_health" in r.getMessage() for r in caplog.records), (
        "no log line names the failing check"
    )


def test_unchecked_is_never_healthy_build_loop_dry_run_goes_on() -> None:
    loop = _build_loop(EventBusInmemory())
    seen: list[Any] = []
    original = loop._verify.handle

    async def _recording(request: Any) -> Any:
        result = await original(request)
        seen.append(result)
        return result

    loop._verify.handle = _recording
    success, _error, _ = asyncio.run(loop._run_overseer_verify(uuid4(), True))
    assert success is True, "a dry run did not go on by its own flag"
    assert seen[-1].all_critical_passed is False, "a dry run said healthy"


def test_unchecked_is_never_healthy_build_loop_injected_failure_kept() -> None:
    from omnimarket.nodes.node_build_loop_orchestrator.protocols.protocol_sub_handlers import (
        VerifyResult,
    )

    class _Failing:
        async def handle(self, request: Any) -> VerifyResult:
            return VerifyResult(all_critical_passed=False)

    loop = _build_loop(EventBusInmemory(), verify=_Failing())
    try:
        success, error, _ = asyncio.run(loop._run_overseer_verify(uuid4(), False))
    except AttributeError as exc:
        pytest.fail(f"the log line read checks the result does not have: {exc}")
    assert success is False
    assert error == "Critical verification checks failed"


def test_unchecked_is_never_healthy_sweep_blocks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A changed projection takes the verify-node road of the sweep and is held."""
    from omnimarket.nodes.node_pr_lifecycle_orchestrator.handlers.handler_pr_lifecycle_orchestrator import (
        HandlerPrLifecycleOrchestrator,
    )
    from tests.unit.nodes.node_pr_lifecycle_orchestrator import (
        test_verifying_phase_dispatch as harness,
    )

    class _Sweep(HandlerPrLifecycleOrchestrator):
        def _enumerate_repos(self) -> tuple[str, ...]:
            return (harness._REPO,)

        def _enumerate_open_pr_numbers(self, repo: str) -> tuple[int, ...]:
            return (701,)

        def _write_result_file(self, run_id: str, result: Any) -> None:
            return None

        def _write_occ_dependency_edges_file(self, run_id: str, edges: Any) -> None:
            return None

        def _pr_changed_files(self, repo: str, pr_number: int) -> list[str]:
            return ["src/omnimarket/projection/changed_projection.py"]

    pr = harness.PrRecord(
        pr_number=701,
        repo=harness._REPO,
        checks_status="success",
        **harness._ARM_READY_FACTS,
    )
    merge = harness._MockMerge()
    bus = harness._RecordingBus()
    sweep = _Sweep(
        inventory=harness._MockInventory((pr,)),
        triage=harness._MockTriage(
            (
                harness.TriageRecord(
                    pr_number=701,
                    repo=harness._REPO,
                    category=harness.EnumPrCategory.GREEN,
                ),
            )
        ),
        reducer=harness._MockReducer(
            (
                harness.ReducerIntent(
                    pr_number=701,
                    repo=harness._REPO,
                    intent=harness.EnumReducerIntent.MERGE,
                ),
            )
        ),
        merge=merge,
        fix=harness._MockFix(),
        event_bus=bus,
        pr_evidence_readback=harness._VerifiedPrEvidenceReadback(),
    )
    result = asyncio.run(
        sweep.handle(
            harness.ModelPrLifecycleStartCommand(
                correlation_id=uuid4(),
                run_id="unchecked-sweep",
                merge_only=True,
                verify=True,
                **harness._ENFORCE_KWARGS,
            )
        )
    )

    published = [
        json.loads(p["value"])
        for p in bus.published
        if "verification-completed" in p["topic"]
    ]
    assert [p["outcome"] for p in published] == ["VERIFICATION_FAILED"], (
        "the sweep passed a PR nobody verified"
    )
    assert published[0]["target"] == "PROJECTION_ROW_CHECK"
    assert merge.merged_pr_numbers == [], "an unverified PR was merged"
    assert result.prs_verification_blocked == 1
    assert any("runtime_health" in r.getMessage() for r in caplog.records), (
        "no log line names the failing check"
    )
