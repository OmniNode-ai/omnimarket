# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Run the declared landing passes once per slot, in one long running process (OMN-28101).

    python -m omnimarket.nodes.node_pr_landing_snapshot_effect.handlers.handler_landing_repeat --state-dir <dir>

A slot starts at ``slot_offset_seconds`` into every ``slot_interval_seconds``, counted from the Unix
epoch. The first slot runs at once. A slot that goes by while an earlier one is still running, or while
no process was up, never runs: it is counted and named on the next slot's report. The last slot run is
read back from this loop's own heartbeat, so a restart does not hide a gap.

Every limit is read once, at the start, from the settings store's record the contract names. With a key
absent or invalid nothing runs and the refusal names it.

Exit 0: stopped by a termination signal. Exit 3: a limit was not read; nothing ran.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
import sys
import time
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path

import yaml

from omnimarket.handlers.cycle_interrupt import CycleInterrupted, interruptible
from omnimarket.handlers.operating_limits import LimitsUnreadError, read_limits
from omnimarket.handlers.tick_unit_arguments import (
    HEARTBEAT_FILE,
    write_tick_heartbeat,
)
from omnimarket.nodes.node_pr_landing_snapshot_effect.models.model_landing_repeat import (
    EnumLandingRepeatStatus,
    ModelLandingPassOutcome,
    ModelLandingRepeatDeclaration,
    ModelLandingRepeatLimits,
    ModelLandingRepeatRequest,
    ModelLandingRepeatResult,
    ModelLandingSlotReport,
)


class HandlerLandingRepeat:
    """One slot after another until ``max_slots``, or until the process is stopped."""

    def now(self) -> datetime:
        return datetime.now(UTC)

    def wait(self, seconds: float) -> None:
        time.sleep(seconds)

    def emit(self, line: str) -> None:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()

    def last_slot(self, state: Path) -> datetime | None:
        """The slot the heartbeat names; None when there is no heartbeat that names one."""
        try:
            beat = json.loads((state / HEARTBEAT_FILE).read_text(encoding="utf-8"))
            return datetime.fromisoformat(beat["result"]["slot"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def declaration(self) -> ModelLandingRepeatDeclaration:
        """The ``repeat`` block of this node's contract."""
        text = (
            files("omnimarket.nodes.node_pr_landing_snapshot_effect") / "contract.yaml"
        ).read_text(encoding="utf-8")
        return ModelLandingRepeatDeclaration.model_validate(
            yaml.safe_load(text)["repeat"]
        )

    def argv(self, name: str, state_dir: str) -> tuple[str, ...]:
        """The declared pass's command line; a name the contract lacks is refused."""
        item = {one.name: one for one in self.declaration().passes}[name]
        return (
            sys.executable,
            "-m",
            item.module,
            "--state-dir",
            str(Path(state_dir) / item.state_name),
        )

    def run_pass(
        self, name: str, state_dir: str, limit_seconds: int, grace_seconds: int
    ) -> ModelLandingPassOutcome:
        """One pass as its own program, its limit counted from the start of that program.

        A pass over it is asked to end, so it can report a typed failure, and is killed when it does not.
        """
        process = subprocess.Popen(self.argv(name, state_dir))
        over_limit = False
        try:
            process.wait(timeout=limit_seconds)
        except subprocess.TimeoutExpired:
            over_limit = True
            self.stop(process, grace_seconds)
        except BaseException:
            # This program is being stopped (CycleInterrupted): no pass is left behind it.
            self.stop(process, grace_seconds)
            raise
        return ModelLandingPassOutcome(
            name=name, exit_code=process.returncode, over_limit=over_limit
        )

    def stop(self, process: subprocess.Popen[bytes], grace_seconds: int) -> None:
        process.terminate()
        try:
            process.wait(timeout=grace_seconds)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def handle(self, request: ModelLandingRepeatRequest) -> ModelLandingRepeatResult:
        declaration = self.declaration()
        try:
            limits = read_limits(declaration.limits_record, ModelLandingRepeatLimits)
        except LimitsUnreadError as exc:
            return ModelLandingRepeatResult(
                status=EnumLandingRepeatStatus.REFUSED, detail=str(exc)
            )
        interval = limits.slot_interval_seconds
        offset = limits.slot_offset_seconds

        def start(index: int) -> datetime:
            return datetime.fromtimestamp(offset + index * interval, UTC)

        def index_of(moment: datetime) -> int:
            return math.floor((moment.timestamp() - offset) / interval)

        state = Path(request.state_dir) / declaration.state_name
        last = self.last_slot(state)
        previous = None if last is None else index_of(last)
        ran = 0
        gaps = 0
        while request.max_slots is None or ran < request.max_slots:
            moment = self.now()
            current = index_of(moment)
            if previous is not None and previous > current:
                previous = (
                    None  # a last slot ahead of the clock says nothing about a gap
                )
            if previous == current:
                self.wait(start(current + 1).timestamp() - moment.timestamp())
                continue
            gap = 0 if previous is None else current - previous - 1
            # Every declared pass in order; one that fails does not hold back the next.
            outcomes = tuple(
                self.run_pass(
                    item.name,
                    request.state_dir,
                    getattr(limits, item.limit_key),
                    limits.stop_grace_seconds,
                )
                for item in declaration.passes
            )
            report = ModelLandingSlotReport(
                slot=start(current),
                missed_count=gap,
                first_missed=start(current - gap) if gap else None,
                last_missed=start(current - 1) if gap else None,
                passes=outcomes,
            )
            self.emit(report.model_dump_json())
            clean = gap == 0 and all(item.exit_code == 0 for item in outcomes)
            write_tick_heartbeat(
                state, code=0 if clean else 1, line=report.model_dump(mode="json")
            )
            previous = current
            ran += 1
            gaps += gap
        return ModelLandingRepeatResult(
            status=EnumLandingRepeatStatus.COMPLETED, completed=ran, missed=gaps
        )

    @classmethod
    def main(cls, argv: list[str]) -> int:
        parser = argparse.ArgumentParser(
            prog="handler_landing_repeat",
            description="Run the contract's declared landing passes once per slot",
        )
        parser.add_argument(
            "--state-dir",
            required=True,
            help="the directory holding each pass's and the loop's evidence",
        )
        args = parser.parse_args(argv)
        loop = cls()
        try:
            with interruptible(0):
                result = loop.handle(
                    ModelLandingRepeatRequest(state_dir=args.state_dir)
                )
        except CycleInterrupted as exc:  # a termination signal is the normal stop
            loop.emit(json.dumps({"status": exc.code, "detail": exc.detail}))
            return 0
        loop.emit(result.model_dump_json())
        return 3 if result.status is EnumLandingRepeatStatus.REFUSED else 0


__all__: list[str] = ["HandlerLandingRepeat"]

if __name__ == "__main__":
    raise SystemExit(HandlerLandingRepeat.main(sys.argv[1:]))
