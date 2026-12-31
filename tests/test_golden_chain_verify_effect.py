# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Golden chain tests for node_verify_effect.

Verifies the effect node: health checks with critical vs non-critical
distinction, dry_run path, ProtocolHealthChecker injection, and
EventBusInmemory wiring.

Related:
    - OMN-7581: migrate node_verify_effect to omnimarket
    - OMN-7575: Build loop migration epic
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from omnimarket.nodes.node_verify_effect.handlers.handler_verify import (
    HandlerVerify,
    ProtocolHealthChecker,
)
from omnimarket.nodes.node_verify_effect.models.enum_verify_check_state import (
    EnumVerifyCheckState,
)
from omnimarket.nodes.node_verify_effect.models.model_verify_check import (
    ModelVerifyCheck,
)
from omnimarket.nodes.node_verify_effect.models.model_verify_input import (
    ModelVerifyInput,
)
from omnimarket.nodes.node_verify_effect.models.model_verify_result import (
    ModelVerifyResult,
)


class _FailingCriticalChecker:
    """A critical checker that always fails."""

    name = "critical_service"
    critical = True

    async def check(self, correlation_id: UUID) -> ModelVerifyCheck:
        return ModelVerifyCheck(
            name=self.name,
            passed=False,
            critical=self.critical,
            message="Service unreachable",
            state=EnumVerifyCheckState.FAILED,
        )


class _FailingNonCriticalChecker:
    """A non-critical checker that always fails."""

    name = "optional_service"
    critical = False

    async def check(self, correlation_id: UUID) -> ModelVerifyCheck:
        return ModelVerifyCheck(
            name=self.name,
            passed=False,
            critical=self.critical,
            message="Service degraded",
            state=EnumVerifyCheckState.FAILED,
        )


class _PassingChecker:
    """A checker that always passes."""

    name = "healthy_service"
    critical = True

    async def check(self, correlation_id: UUID) -> ModelVerifyCheck:
        return ModelVerifyCheck(
            name=self.name,
            passed=True,
            critical=self.critical,
            message="OK",
            state=EnumVerifyCheckState.PASSED,
        )


class _ExplodingChecker:
    """A non-critical checker that raises an exception."""

    name = "exploding_service"
    critical = False

    async def check(self, correlation_id: UUID) -> ModelVerifyCheck:
        msg = "Connection refused"
        raise ConnectionError(msg)


class _RuntimeChecker(_PassingChecker):
    """A runtime check that passes; only this can carry a healthy answer."""

    name = "runtime_health"


@pytest.mark.unit
class TestVerifyEffectGoldenChain:
    """Golden chain: verify checks -> result with critical/non-critical distinction."""

    async def test_default_checks_are_not_checked(self) -> None:
        """With no reader wired, nothing says passed (OMN-28673).

        Changed: the three default checkers looked at nothing and passed.
        """
        handler = HandlerVerify()
        cid = uuid4()

        result = await handler.handle(ModelVerifyInput(correlation_id=cid))

        assert isinstance(result, ModelVerifyResult)
        assert result.correlation_id == cid
        assert result.all_critical_passed is False
        assert [c.state for c in result.checks] == [
            EnumVerifyCheckState.NOT_CHECKED
        ] * 3
        assert len(result.warnings) == 2

    async def test_dry_run_checks_nothing(self) -> None:
        """dry_run runs no checker and so does not say healthy.

        Changed: the dry run answered passed without looking (OMN-28673).
        """
        handler = HandlerVerify()
        cid = uuid4()

        result = await handler.handle(
            ModelVerifyInput(correlation_id=cid, dry_run=True)
        )

        assert result.all_critical_passed is False
        assert len(result.checks) == 3
        assert result.warnings == ("dry_run: no actual checks executed",)
        for check in result.checks:
            assert check.message == "dry_run"
            assert check.state is EnumVerifyCheckState.NOT_CHECKED

    async def test_critical_failure_blocks(self) -> None:
        """A critical check failure sets all_critical_passed=False.

        Changed: a passing runtime check is given, so the failure is what blocks.
        """
        handler = HandlerVerify(checkers=[_RuntimeChecker(), _FailingCriticalChecker()])
        cid = uuid4()

        result = await handler.handle(ModelVerifyInput(correlation_id=cid))

        assert result.all_critical_passed is False
        assert len(result.checks) == 4
        failed = [c for c in result.checks if c.critical and not c.passed]
        assert [c.name for c in failed] == ["critical_service"]

    async def test_non_critical_failure_warns_but_passes(self) -> None:
        """A non-critical check failure adds a warning but all_critical_passed=True.

        Changed: the success needs a runtime check, and the two checks with no
        reader warn too.
        """
        handler = HandlerVerify(
            checkers=[_RuntimeChecker(), _FailingNonCriticalChecker()]
        )
        cid = uuid4()

        result = await handler.handle(ModelVerifyInput(correlation_id=cid))

        assert result.all_critical_passed is True
        assert len(result.warnings) == 3
        assert "Service degraded" in result.warnings[0]

    async def test_optional_checker_exception_is_an_error_warning(self) -> None:
        """A non-critical checker that raises is an ERROR under its own name.

        Changed: the raising checker was recorded under its class name as failed.
        """
        handler = HandlerVerify(checkers=[_RuntimeChecker(), _ExplodingChecker()])
        cid = uuid4()

        result = await handler.handle(ModelVerifyInput(correlation_id=cid))

        assert result.all_critical_passed is True
        assert any("Connection refused" in w for w in result.warnings)
        exploded = next(c for c in result.checks if c.name == "exploding_service")
        assert exploded.state is EnumVerifyCheckState.ERROR
        assert exploded.critical is False

    async def test_protocol_health_checker_is_runtime_checkable(self) -> None:
        """ProtocolHealthChecker is runtime_checkable."""
        assert isinstance(_PassingChecker(), ProtocolHealthChecker)
        assert isinstance(_FailingCriticalChecker(), ProtocolHealthChecker)

    async def test_handler_type_and_category(self) -> None:
        """Handler reports correct type and category."""
        handler = HandlerVerify()
        assert handler.handler_type == "NODE_HANDLER"
        assert handler.handler_category == "EFFECT"

    async def test_all_critical_no_non_critical(self) -> None:
        """When the runtime and another critical check pass, the answer is healthy.

        Changed: the same name given twice is no longer healthy, and the two
        checks with no reader are named.
        """
        handler = HandlerVerify(checkers=[_RuntimeChecker(), _PassingChecker()])
        cid = uuid4()

        result = await handler.handle(ModelVerifyInput(correlation_id=cid))

        assert result.all_critical_passed is True
        assert len(result.checks) == 4
        assert len(result.warnings) == 2

    async def test_no_checkers_arg_uses_no_reader(self) -> None:
        """Passing None (or omitting) wires no reader.

        Changed: the default checkers passed without looking (OMN-28673).
        """
        handler = HandlerVerify(checkers=None)
        cid = uuid4()

        result = await handler.handle(ModelVerifyInput(correlation_id=cid))

        assert result.all_critical_passed is False
        assert len(result.checks) == 3
