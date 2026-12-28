# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler that verifies system health before building.

This is an EFFECT handler — performs external I/O (health checks).
Uses ProtocolHealthChecker for pluggable check implementations.

Related:
    - OMN-7581: migrate node_verify_effect to omnimarket
    - OMN-7575: Build loop migration epic
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Literal, Protocol, runtime_checkable
from uuid import UUID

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

logger = logging.getLogger(__name__)

# Local Literal types replacing omnibase_infra enums
HandlerType = Literal["NODE_HANDLER", "INFRA_HANDLER", "PROJECTION_HANDLER"]
HandlerCategory = Literal["EFFECT", "COMPUTE", "NONDETERMINISTIC_COMPUTE"]


@runtime_checkable
class ProtocolHealthChecker(Protocol):
    """Protocol for pluggable health check implementations.

    Implementations perform a single named health check and return a
    ModelVerifyCheck with the result. They declare ``name`` and ``critical``
    beside ``check``, so a checker that raises still counts under its own name
    with its own criticality. A returned check that differs from the
    declaration is an ERROR.
    """

    name: str
    critical: bool

    async def check(self, correlation_id: UUID) -> ModelVerifyCheck:
        """Execute a single health check.

        Args:
            correlation_id: Build loop cycle correlation ID.

        Returns:
            ModelVerifyCheck with state, criticality, and message.
        """
        ...


# The three checks every answer names, with their criticality. No reader is
# wired for any of them, so each is NOT_CHECKED unless a checker is given.
_DECLARED_CHECKS: tuple[tuple[str, bool], ...] = (
    ("dashboard_health", False),
    ("runtime_health", True),
    ("data_flow", False),
)


def all_critical_passed(checks: Sequence[ModelVerifyCheck]) -> bool:
    """Return True only when the checks carry a claim of a healthy system.

    True only if there is exactly one check named ``runtime_health``, it is
    critical and its state is PASSED, no name stands twice, and every other
    critical check has state PASSED. Nothing else gives True.
    """
    seen: set[str] = set()
    runtime_health_count: int = 0
    for check in checks:
        if check.name in seen:
            return False
        seen.add(check.name)
        if check.name == "runtime_health":
            runtime_health_count += 1
            if not check.critical or check.state is not EnumVerifyCheckState.PASSED:
                return False
        elif check.critical and check.state is not EnumVerifyCheckState.PASSED:
            return False
    return runtime_health_count == 1


def _unread(name: str, critical: bool, message: str) -> ModelVerifyCheck:
    return ModelVerifyCheck(
        name=name,
        passed=False,
        critical=critical,
        message=message,
        state=EnumVerifyCheckState.NOT_CHECKED,
    )


def _errored(name: str, critical: bool, message: str) -> ModelVerifyCheck:
    return ModelVerifyCheck(
        name=name,
        passed=False,
        critical=critical,
        message=message,
        state=EnumVerifyCheckState.ERROR,
    )


async def _run_checker(
    checker: ProtocolHealthChecker, correlation_id: UUID
) -> ModelVerifyCheck:
    name, critical = checker.name, checker.critical
    try:
        result: object = await checker.check(correlation_id)
    except Exception as exc:
        return _errored(name, critical, f"Health check failed: {exc}")
    if (
        not isinstance(result, ModelVerifyCheck)
        or result.name != name
        or result.critical != critical
    ):
        return _errored(
            name, True, f"Health check {name} returned a result it did not declare"
        )
    return result


class HandlerVerify:
    """Verifies system health: dashboard, runtime, data flow.

    A check with no reader answers NOT_CHECKED, never passed. The verdict over
    the checks is ``all_critical_passed``, for a fresh and a stored result.

    Accepts optional ``checkers`` list for dependency injection of
    ProtocolHealthChecker implementations. An empty list is the same as none.
    """

    def __init__(
        self,
        checkers: list[ProtocolHealthChecker] | None = None,
    ) -> None:
        self._checkers: list[ProtocolHealthChecker] = list(checkers or [])

    @property
    def handler_type(self) -> HandlerType:
        return "NODE_HANDLER"

    @property
    def handler_category(self) -> HandlerCategory:
        return "EFFECT"

    async def handle(self, request: ModelVerifyInput) -> ModelVerifyResult:
        """Execute verification checks.

        Checks are supplied via ProtocolHealthChecker implementations. Every
        declared check without a given checker is NOT_CHECKED.

        Args:
            request: Cycle correlation ID and the dry-run flag (no checker runs;
                every declared check answers NOT_CHECKED).

        Returns:
            ModelVerifyResult with check outcomes.
        """
        correlation_id = request.correlation_id
        dry_run = request.dry_run
        logger.info(
            "Verify phase started (correlation_id=%s, dry_run=%s)",
            correlation_id,
            dry_run,
        )

        if dry_run:
            return ModelVerifyResult(
                correlation_id=correlation_id,
                all_critical_passed=False,
                checks=tuple(
                    _unread(name, critical, "dry_run")
                    for name, critical in _DECLARED_CHECKS
                ),
                warnings=("dry_run: no actual checks executed",),
            )

        checks = [
            await _run_checker(checker, correlation_id) for checker in self._checkers
        ]
        given = {c.name for c in checks}
        checks.extend(
            _unread(name, critical, "no reader is wired")
            for name, critical in _DECLARED_CHECKS
            if name not in given
        )
        warnings = [
            f"{c.name}: {c.message}"
            for c in checks
            if c.state is EnumVerifyCheckState.ERROR
            or (not c.passed and not c.critical)
        ]

        passed = all_critical_passed(checks)

        logger.info(
            "Verify complete: all_critical_passed=%s, checks=%d, warnings=%d",
            passed,
            len(checks),
            len(warnings),
        )

        return ModelVerifyResult(
            correlation_id=correlation_id,
            all_critical_passed=passed,
            checks=tuple(checks),
            warnings=tuple(warnings),
        )
