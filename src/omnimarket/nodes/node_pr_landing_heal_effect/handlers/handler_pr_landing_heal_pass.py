# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``python -m omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal_pass <verb>``: the heal's step of
the landing pass (OMN-27684).

* ``heal-step``: a step command of the landing pass. It starts one detached ``heal-run`` under the controller tick's
  environment and answers at once, so a repair with its hooks never holds up the next tick. While a run holds the lock
  it starts nothing: one repair at a time.
* ``heal-run``: the child. It picks the targets from the PR watcher state, our logins (settings record
  ``landing_priority``) and the ledger's claims and holds, runs the contract heal node and appends one record. A read
  that fails pushes nothing.

The backoff memory and the records live in the contract's state directory on the host the pass runs on.
"""

from __future__ import annotations

import argparse
import asyncio
import fcntl
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import yaml

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.handlers.controller_tick_environment import controller_tick_environment
from omnimarket.handlers.process_environment import process_environment
from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal import (
    HandlerPrLandingHeal,
)
from omnimarket.nodes.node_pr_landing_heal_effect.handlers.handler_pr_landing_heal_targets import (
    HandlerPrLandingHealTargets,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal import (
    ModelHealState,
    ModelPrLandingHealRequest,
)
from omnimarket.nodes.node_pr_landing_heal_effect.models.model_pr_landing_heal_targets import (
    ModelHealChange,
    ModelHealPassAnswer,
    ModelHealPassRecord,
    ModelHealPassRequest,
    ModelHealPassSettings,
    ModelHealPassTickCommand,
    ModelPrLandingHealTargetsRequest,
)
from omnimarket.nodes.node_pr_landing_heal_effect.runtime_pr_landing_heal import (
    NODE_PACKAGE,
    heal_container,
)
from omnimarket.protocols.protocol_ledger_rows_reader import ProtocolLedgerRowsReader

MODULE = f"{NODE_PACKAGE}.handlers.handler_pr_landing_heal_pass"


class HandlerPrLandingHealPass:
    """EFFECT: start one detached repair run, or be that run."""

    def handle(self, request: ModelHealPassRequest) -> ModelHealPassAnswer:
        if request.verb == "heal-step":
            return self.heal_step(request.environ, tick=request.tick)
        record = self.heal_run(request.environ, tick=request.tick)
        return ModelHealPassAnswer(status=record.status, record=record)

    @staticmethod
    def pass_settings() -> ModelHealPassSettings:
        text = (
            resources.files(NODE_PACKAGE).joinpath("contract.yaml").read_text("utf-8")
        )
        return ModelHealPassSettings.model_validate(
            yaml.safe_load(text)["landing_pass_step"]
        )

    @staticmethod
    def watcher_changes(
        path: Path, *, now: datetime, max_age_s: int
    ) -> tuple[ModelHealChange, ...]:
        """The open changes of the PR watcher's state file; raises past its age or when it cannot be read."""
        state = json.loads(path.read_text(encoding="utf-8"))
        age = (now - datetime.fromisoformat(state["last_tick"])).total_seconds()
        if age > max_age_s:
            raise ValueError(
                f"the PR watcher state is {age:.0f}s old, over {max_age_s}s"
            )
        found: list[ModelHealChange] = []
        for subject, record in state["prs"].items():
            facts = record["facts"]
            if facts["state"] != "OPEN":
                continue
            checks = record.get("ci") or {}
            found.append(
                ModelHealChange(
                    subject=subject,
                    head_sha=facts["head_sha"],
                    head_ref=facts.get("head_ref") or "",
                    base=facts.get("base") or "",
                    author=facts.get("author") or "",
                    title=facts.get("title") or "",
                    draft=facts["draft"],
                    queued=bool(record.get("queued")),
                    merge_state=(record.get("review") or {}).get("merge_state") or "",
                    checks_sha=checks.get("sha") or "",
                    red_checks=len(checks.get("red") or ()),
                    total_checks=checks.get("total") or 0,
                )
            )
        return tuple(found)

    @staticmethod
    def store_priority(environ: Mapping[str, str]) -> ModelLandingPriority:
        """The settings record ``landing_priority``: whose changes are ours and in which repositories."""
        from omnimarket.handlers.overlay_store.customer_path_settings import (
            load_store_setting,
        )
        from omnimarket.handlers.overlay_store.declared_source import (
            resolve_lane_overlay_store,
        )

        lane = resolve_lane_overlay_store(environ)
        return load_store_setting(
            "landing_priority",
            ModelLandingPriority,
            environ,
            store=None if lane is None else lane.store,
        )

    @staticmethod
    def heal_once(
        settings: ModelHealPassSettings,
        *,
        watcher_path: Path,
        priority: Callable[[], ModelLandingPriority],
        ledger: ProtocolLedgerRowsReader,
        handler: Callable[[], HandlerPrLandingHeal],
        state_file: Path,
        now: datetime,
        tick: int,
    ) -> ModelHealPassRecord:
        """Pick the targets and heal them one after another, within the heal node's budget."""
        at = now.isoformat(timespec="seconds")
        try:
            record = priority()
            changes = HandlerPrLandingHealPass.watcher_changes(
                watcher_path, now=now, max_age_s=record.state_max_age_seconds
            )
            claims = ledger.rows(
                reader=settings.ledger_reader,
                window_hours=record.hold_window_hours,
                kinds=("CLAIM", "TERMINAL"),
            )
            holds = ledger.rows(
                reader=settings.ledger_reader,
                window_hours=record.hold_window_hours,
                kinds=("HOLD", "RELEASE"),
            )
        except Exception as exc:  # an unread input is never an empty one
            return ModelHealPassRecord(
                status="unread", at=at, detail=f"{type(exc).__name__}: {exc}"[:300]
            )
        picked = HandlerPrLandingHealTargets().handle(
            ModelPrLandingHealTargetsRequest(
                changes=changes,
                authors=record.authors,
                repositories=tuple(record.repositories),
                claim_rows=claims,
                hold_rows=holds,
            )
        )
        state = (
            ModelHealState.model_validate_json(state_file.read_text(encoding="utf-8"))
            if state_file.is_file()
            else ModelHealState()
        )
        result = handler().handle(
            ModelPrLandingHealRequest(
                operation="contract_heal",
                tick=tick,
                targets=picked.targets,
                head_refs=picked.head_refs,
                bases=picked.bases,
                holds=picked.holds,
                state=state,
            )
        )
        state_file.parent.mkdir(parents=True, exist_ok=True)
        partial = state_file.with_suffix(".partial")
        partial.write_text(result.state.model_dump_json() + "\n", encoding="utf-8")
        partial.replace(state_file)
        return ModelHealPassRecord(
            status="error" if result.terminal_failure_cause else "ran",
            at=at,
            detail=result.terminal_failure_cause or "",
            targets=len(picked.targets),
            held=len(picked.holds),
            skipped=picked.skipped,
            rows=tuple((o.subject, o.outcome, o.detail) for o in result.outcomes),
        )

    @staticmethod
    def _state_dir(settings: ModelHealPassSettings, environ: Mapping[str, str]) -> Path:
        return Path(environ["HOME"]) / settings.state_directory

    @staticmethod
    def heal_run(environ: Mapping[str, str], *, tick: int) -> ModelHealPassRecord:
        from omnimarket.handlers.scm.handler_scm_local_state import (
            default_watcher_state_path,
        )

        settings = HandlerPrLandingHealPass.pass_settings()
        state_dir = HandlerPrLandingHealPass._state_dir(settings, environ)
        now = datetime.now(UTC)
        watcher = default_watcher_state_path()
        repos_root = environ.get("OMNI_HOME", "")
        if watcher is None or not repos_root:
            record = ModelHealPassRecord(
                status="unread",
                at=now.isoformat(timespec="seconds"),
                detail="no PR watcher state or registry root is declared",
            )
        else:
            record = HandlerPrLandingHealPass.heal_once(
                settings,
                watcher_path=watcher,
                priority=lambda: HandlerPrLandingHealPass.store_priority(environ),
                ledger=SubprocessLedgerRowsReader(environ),
                handler=lambda: HandlerPrLandingHeal(
                    asyncio.run(heal_container(Path(repos_root)))
                ),
                state_file=state_dir / "state.json",
                now=now,
                tick=tick,
            )
        state_dir.mkdir(parents=True, exist_ok=True)
        with (state_dir / "records.jsonl").open("a", encoding="utf-8") as out:
            out.write(record.model_dump_json() + "\n")
        return record

    @staticmethod
    def heal_step(environ: Mapping[str, str], *, tick: int) -> ModelHealPassAnswer:
        """Start one detached repair run, unless one is running; answer at once."""
        settings = HandlerPrLandingHealPass.pass_settings()
        override = environ.get(settings.tick_command_env, "").strip()
        path = (
            Path(override)
            if override
            else Path(environ["HOME"]) / settings.tick_command
        )
        try:
            command = ModelHealPassTickCommand.model_validate_json(
                path.read_text(encoding="utf-8")
            )
        except (OSError, ValueError) as exc:
            return ModelHealPassAnswer(
                status="not_run", detail=f"no tick command read: {type(exc).__name__}"
            )
        state_dir = HandlerPrLandingHealPass._state_dir(settings, environ)
        scratch = state_dir / "tmp"
        scratch.mkdir(parents=True, exist_ok=True)
        with (state_dir / "lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return ModelHealPassAnswer(
                    status="running", detail="a repair run holds the lock"
                )
            # The child inherits the lock's descriptor, so the lock is held until the child ends.
            with (state_dir / "run.log").open("a", encoding="utf-8") as log:
                subprocess.Popen(
                    [sys.executable, "-m", MODULE, "heal-run", "--tick", str(tick)],
                    env={
                        **environ,
                        **controller_tick_environment(command.env_files, command.env),
                        "HOME": environ["HOME"],
                        "TMPDIR": str(scratch),
                    },
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                    pass_fds=(lock.fileno(),),
                    cwd=state_dir,
                )
        records = state_dir / "records.jsonl"
        last = records.read_text("utf-8").splitlines()[-1:] if records.is_file() else []
        return ModelHealPassAnswer(
            status="started",
            record=ModelHealPassRecord.model_validate_json(last[0]) if last else None,
        )

    @staticmethod
    def main(argv: Sequence[str] | None = None) -> int:
        parser = argparse.ArgumentParser(prog="onex-pr-landing-heal-pass")
        parser.add_argument("verb", choices=("heal-step", "heal-run"))
        parser.add_argument("--tick", type=int, default=0, help="heal-run: the tick")
        args = parser.parse_args(argv)
        environ = process_environment()
        tick = args.tick
        if args.verb == "heal-step":
            tick = int(json.loads(sys.stdin.read()).get("tick") or 0)
        else:
            os.umask(0o077)
        answer = HandlerPrLandingHealPass().handle(
            ModelHealPassRequest(verb=args.verb, tick=tick, environ=dict(environ))
        )
        sys.stdout.write(answer.model_dump_json() + "\n")
        return 0


if __name__ == "__main__":
    raise SystemExit(HandlerPrLandingHealPass.main())
