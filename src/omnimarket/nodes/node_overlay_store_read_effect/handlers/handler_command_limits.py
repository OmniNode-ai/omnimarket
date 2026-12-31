# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Resolve command options at invocation time, before dispatch.

The settings store is the only source of defaults. Explicit arguments belong
to one invocation. In particular a zero wait can mean publish without waiting.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

import click
from pydantic import BaseModel

from omnimarket.handlers.bus_connect.errors import LabRunBusError
from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.models.model_operating_limits import (
    ModelCommandTimeout,
    ModelCommandTimeoutRequest,
    ModelCommandTimeoutSeconds,
    ModelLabWorkCommandLimits,
    ModelPrStateCommandLimits,
    ModelScmCommandLimits,
    ModelStackCommandLimits,
    ModelTestLoopCommandLimits,
    ModelTicketCommandLimits,
    ModelWorkLedgerCommandLimits,
)


@contextmanager
def cli_refusal() -> Iterator[None]:
    """Keep the record and field names in the CLI's error channel."""
    try:
        yield
    except LimitsUnreadError as exc:
        raise click.ClickException(str(exc)) from exc


class HandlerCommandLimits:
    """Bind a command's options to its typed record without reading at import time."""

    @staticmethod
    def handle(request: ModelCommandTimeoutRequest) -> ModelCommandTimeout:
        if request.timeout_s is not None:
            return ModelCommandTimeout(timeout_s=request.timeout_s)
        return read_limits(request.record, ModelCommandTimeout)

    @staticmethod
    def timeout(record: str, supplied: float | None = None) -> float:
        with cli_refusal():
            return HandlerCommandLimits.handle(
                ModelCommandTimeoutRequest(record=record, timeout_s=supplied)
            ).timeout_s

    @staticmethod
    @contextmanager
    def runtime_input(
        request: BaseModel, record: str, prefix: str
    ) -> Iterator[tuple[Path, int]]:
        """Prepare the input and wall limit for one local runtime dispatch."""
        timeout_s = read_limits(record, ModelCommandTimeoutSeconds).timeout_s
        with TemporaryDirectory(prefix=prefix) as scratch:
            path = Path(scratch) / "request.json"
            path.write_text(request.model_dump_json(), encoding="utf-8")
            yield path, timeout_s

    @staticmethod
    def ticket(operation: str) -> Callable[[], float]:
        """Click calls the default only when the caller omitted the option."""

        def wait() -> float:
            with cli_refusal():
                limits = read_limits("ticket_command_limits", ModelTicketCommandLimits)
                return float(getattr(limits, f"{operation}_s"))

        return wait

    @staticmethod
    def scm_read(supplied: float | None) -> float:
        if supplied is not None:
            return supplied
        with cli_refusal():
            return read_limits("scm_command_limits", ModelScmCommandLimits).read_s

    @staticmethod
    def scm_write(supplied: float | None) -> tuple[float, float]:
        if supplied is not None:
            return supplied, supplied
        with cli_refusal():
            limits = read_limits("scm_command_limits", ModelScmCommandLimits)
            return limits.write_s, limits.duplicate_check_s

    @staticmethod
    def duplicate(supplied: float | None = None) -> float:
        if supplied is not None:
            return supplied
        with cli_refusal():
            return read_limits(
                "scm_command_limits", ModelScmCommandLimits
            ).duplicate_check_s

    @staticmethod
    def credential(supplied: float | None) -> float:
        if supplied is not None:
            return supplied
        with cli_refusal():
            return read_limits(
                "scm_command_limits", ModelScmCommandLimits
            ).git_credential_s

    @staticmethod
    def ledger_append(supplied: float | None = None) -> float:
        if supplied is not None:
            return supplied
        return read_limits(
            "work_ledger_command_limits", ModelWorkLedgerCommandLimits
        ).append_s

    @staticmethod
    def runtime_append() -> float:
        with cli_refusal():
            return read_limits(
                "work_ledger_command_limits", ModelWorkLedgerCommandLimits
            ).runtime_append_s

    @staticmethod
    def ledger_replay() -> float:
        with cli_refusal():
            return read_limits(
                "work_ledger_command_limits", ModelWorkLedgerCommandLimits
            ).replay_s

    @staticmethod
    def handoff(wait: float | None, settle: float | None) -> tuple[float, float]:
        if wait == 0:
            return wait, wait
        if wait is not None and settle is not None:
            return wait, settle
        with cli_refusal():
            limits = read_limits(
                "work_ledger_command_limits", ModelWorkLedgerCommandLimits
            )
        return (
            limits.handoff_wait_s if wait is None else wait,
            limits.handoff_settle_s if settle is None else settle,
        )

    @staticmethod
    def lab_work() -> ModelLabWorkCommandLimits:
        with cli_refusal():
            return read_limits("lab_work_command_limits", ModelLabWorkCommandLimits)

    @staticmethod
    def lab_wait(timeout: int, slack: int | None) -> int:
        if slack is None:
            slack = read_limits(
                "lab_work_command_limits", ModelLabWorkCommandLimits
            ).wait_slack_s
        return timeout + slack

    @staticmethod
    def test_loop() -> ModelTestLoopCommandLimits:
        with cli_refusal():
            return read_limits("test_loop_command_limits", ModelTestLoopCommandLimits)

    @staticmethod
    def bridge(
        limits: ModelTestLoopCommandLimits | None, slack: int | None
    ) -> tuple[ModelTestLoopCommandLimits, int]:
        if limits is None:
            limits = read_limits("test_loop_command_limits", ModelTestLoopCommandLimits)
        return limits, limits.wait_slack_s if slack is None else slack

    @staticmethod
    def wait_for_bridge(ready: Event, timeout_s: float) -> None:
        if not ready.wait(timeout_s):
            raise LabRunBusError(f"the bus was not ready within {timeout_s:g}s")

    @staticmethod
    def test_slack(supplied: int | None) -> int:
        if supplied is not None:
            return supplied
        return read_limits(
            "test_loop_command_limits", ModelTestLoopCommandLimits
        ).wait_slack_s

    @staticmethod
    def pr_state() -> ModelPrStateCommandLimits:
        with cli_refusal():
            return read_limits("pr_state_command_limits", ModelPrStateCommandLimits)

    @staticmethod
    def stack() -> ModelStackCommandLimits:
        with cli_refusal():
            return read_limits("stack_command_limits", ModelStackCommandLimits)

    @staticmethod
    def engine(supplied: int | None) -> int:
        return HandlerCommandLimits.stack().engine_s if supplied is None else supplied


# A Click default must be a callable, so command discovery never reads the store.
checkout_timeout = partial(HandlerCommandLimits.timeout, "ci_checkout_command_limits")
clone_refresh_timeout = partial(
    HandlerCommandLimits.timeout, "clone_refresh_command_limits"
)
mcp_timeout = partial(HandlerCommandLimits.timeout, "mcp_adapter_command_limits")
