# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The local adapters of the lab-fill effect ports (OMN-20668).

They reach what the lab-fill workflow reached, the same way: the remote-lane
runner's pool read and launcher (loaded from the installed omni plugin's skills
directory, ``ONEX_OMNI_SKILLS_DIR`` or the newest installed copy), the rolling
ledger (through the bus work ledger reader node), the approved-work list, Linear (through node_ticket_query, the key from the secret store), the PR watcher's
state file and ``onex-triage-fences``. Each failure is a ``LabFillPortError`` that
names what failed; a reading that cannot be made is never an empty answer.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from importlib import resources
from pathlib import Path
from types import ModuleType

import yaml

from omnimarket.handlers.adapter_work_ledger_rows_reader import (
    SubprocessLedgerRowsReader,
)
from omnimarket.handlers.rules_lab_fill_closer import (
    built_reports_from_ledger,
    terminal_rows_from_ledger,
)
from omnimarket.models.lab_fill.model_lab_fill_closer import (
    ModelLabFillBuiltReport,
    ModelLabFillTerminalRow,
)
from omnimarket.models.ticket_query.model_ticket_credential_refusal import (
    TicketQueryCredentialRefusedError,
)
from omnimarket.models.ticket_query.model_ticket_facts import (
    ModelTicketFactsInput,
    ModelTicketFactsOutput,
)
from omnimarket.models.work_ledger_append import (
    ModelWorkLedgerAppendReceipt,
    ModelWorkLedgerAppendRequest,
)
from omnimarket.models.work_state_projection import (
    EnumWorkItemKind,
    ModelWorkStateResult,
)
from omnimarket.nodes.node_lab_fill_effect.models.model_lab_fill_approved_work_file import (
    ApprovedWorkFileError,
    parse_approved_work_file,
)
from omnimarket.nodes.node_secret_store_effect.handlers.handler_secret_store import (
    HandlerSecretStore,
)
from omnimarket.nodes.node_ticket_query.handlers.handler_ticket_facts import (
    HandlerTicketFacts,
)
from omnimarket.nodes.node_ticket_query.handlers.store_resolved_tracker import (
    ProtocolGraphQLPoster,
    ProtocolSecretResolve,
    resolve_linear_tracker,
)
from omnimarket.protocols.protocol_ledger_rows_reader import (
    LedgerReadError,
    ProtocolLedgerOpenClaimsReader,
    ProtocolLedgerRowsReader,
)

from .local_lab_fill_merged_history import LocalMergedHistory
from .protocol_lab_fill_effect import (
    LabFillClaimFacts,
    LabFillCommandOutcome,
    LabFillPortError,
    ProtocolLabFillStatusAppender,
    ProtocolLabFillTicketFacts,
)

SKILLS_ENV = "ONEX_OMNI_SKILLS_DIR"
LEDGER_BUS_LANE_ENV = "ONEX_LAB_FILL_LEDGER_BUS_LANE"
#: The work ledger reader node's moved reader that answers this tick's STATUS, host=cloud CLAIM and TERMINAL reads,
#: and the node's 30 day window (the reader's longest). The reader overlay must list it, or each read is unread.
LAB_FILL_PORTS_READER = "lab-fill-ports"
LAB_FILL_PORTS_WINDOW_HOURS = 720
WORKSPACE_ROOT_ENV = "OMNIBASE_PATH"
APPROVED_KINDS = ("process-fix", "partial-node", "wiring")
_REQUIRED = (
    "remote-lane/scripts/onex_remote_lane.py",
    "merge-drain/scripts/landing_placement.py",
)
_VERSION = re.compile(r"\d+")


def _version_key(path: Path) -> tuple[int, ...]:
    return tuple(int(n) for n in _VERSION.findall(path.parent.name))


def resolve_skills_dir(env: Mapping[str, str] | None = None) -> Path:
    """The installed omni plugin's skills directory that holds the remote-lane runner."""
    env = os.environ if env is None else env
    declared = env.get(SKILLS_ENV, "").strip()
    if declared:
        found = [Path(os.path.expandvars(declared))]
    else:
        base = Path(env.get("HOME", str(Path.home())))
        found = sorted(
            base.glob(".claude/plugins/cache/omninode-internal/omni/*/skills"),
            key=_version_key,
            reverse=True,
        )
    for skills in found:
        if all((skills / rel).is_file() for rel in _REQUIRED):
            return skills
    raise LabFillPortError(
        f"no omni plugin skills directory with the remote-lane runner (set {SKILLS_ENV})"
    )


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _load(skills: Path, name: str, rel: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, skills / rel)
    if spec is None or spec.loader is None:
        raise LabFillPortError(f"cannot load {rel}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise LabFillPortError(
            f"cannot load {rel}: {type(exc).__name__}: {exc}"
        ) from exc
    return module


class LocalPlacementReader:
    """The remote-lane runner's own pool read: hosts, admission, lane slots, running lanes."""

    def __init__(self, skills_dir: Path | None = None) -> None:
        self._skills = skills_dir

    def _dir(self) -> Path:
        return self._skills if self._skills is not None else resolve_skills_dir()

    def read_pool(self) -> Sequence[Mapping[str, object]]:
        skills = self._dir()
        try:
            lp = _load(
                skills, "landing_placement", "merge-drain/scripts/landing_placement.py"
            )
            cp = _load(
                skills, "codex_placement", "merge-drain/scripts/codex_placement.py"
            )
            pdir = lp.placement_dir()
            limited = lp.limited_hosts(pdir)
            readings = lp.read_pool(
                lp.load_pool(),
                placed=lp.placed_counts(pdir),
                lane="lab-fill placement-read",
                limited=limited,
            )
            codex = cp.codex_hosts(os.environ)
            root = Path(
                os.environ.get("ONEX_REMOTE_LANE_DIR")
                or Path.home() / ".local/state/omni/remote-lanes"
            )
            running: dict[str, list[str]] = {}
            for receipt in root.glob("*/*.json"):
                try:
                    data = json.loads(receipt.read_text(encoding="utf-8"))
                    host = data.get("host")
                    if (
                        host
                        and not data.get("final")
                        and data.get("status") in ("preparing", "running")
                        and (not data.get("pid") or _pid_alive(int(data["pid"])))
                    ):
                        running.setdefault(host, []).append(
                            data.get("lane") or receipt.parent.name
                        )
                except (OSError, ValueError, TypeError):
                    continue
            return [
                {
                    "name": r.host.name,
                    "local": r.host.local,
                    "error": r.error,
                    "cores": r.cores,
                    "load1": r.load1,
                    "busy_cores": r.busy_cores,
                    "mem_avail_gb": round(r.mem_avail_gb, 1),
                    "placed": r.placed,
                    "lane_cap": r.lane_cap,
                    "runner_slots": r.lane_slots,
                    "refusal": r.lane_admission_refusal,
                    "login_claude": "claude" in r.host.engines,
                    "codex_ok": r.host.name in codex,
                    "limited": limited.get(r.host.name),
                    "running_lanes": running.get(r.host.name, []),
                    "describe": r.describe(),
                }
                for r in readings
            ]
        except LabFillPortError:
            raise
        except Exception as exc:
            raise LabFillPortError(
                f"pool read failed: {type(exc).__name__}: {exc}"
            ) from exc

    def limited_hosts(self) -> frozenset[str]:
        skills = self._dir()
        try:
            lp = _load(
                skills, "landing_placement", "merge-drain/scripts/landing_placement.py"
            )
            return frozenset(lp.limited_hosts(lp.placement_dir()))
        except LabFillPortError:
            raise
        except Exception as exc:
            raise LabFillPortError(
                f"limited markers: {type(exc).__name__}: {exc}"
            ) from exc


class LocalLedgerReader:
    """The rolling ledger through the bus work ledger reader node, never a file: this fire's STATUS row, if one is there."""

    def __init__(self, rows: ProtocolLedgerRowsReader | None = None) -> None:
        self._rows = (
            rows if rows is not None else SubprocessLedgerRowsReader(os.environ)
        )

    def _read(self, kinds: Sequence[str], lanes: Sequence[str] = ()) -> list[list[str]]:
        try:
            lines = self._rows.rows(
                reader=LAB_FILL_PORTS_READER,
                window_hours=LAB_FILL_PORTS_WINDOW_HOURS,
                kinds=kinds,
                lanes=lanes,
            )
        except LedgerReadError as exc:
            raise LabFillPortError(f"ledger unreadable: {exc}") from exc
        return [[c.strip() for c in line.split("|")] for line in lines]

    def status_row_time(self, run_key: str) -> str | None:
        for cells in self._read(("STATUS",), ("lab-fill",)):
            if (
                len(cells) > 2
                and cells[1] == "STATUS"
                and "lane=lab-fill" in cells
                and f"run={run_key}" in cells
            ):
                return cells[0]
        return None

    def newest_cloud_claim(self) -> str | None:
        """The timestamp of the newest CLAIM row carrying a ``host=cloud`` cell in the reader's window (OMN-21881)."""
        newest: str | None = None
        for cells in self._read(("CLAIM",)):
            if (
                len(cells) > 2
                and cells[1] == "CLAIM"
                and "host=cloud" in cells
                and (newest is None or cells[0] > newest)
            ):
                newest = cells[0]
        return newest


class LocalApprovedWork:
    """The declared approved-work list (version 1): its depth, every row, and one row by id."""

    @staticmethod
    def _load(path: str) -> dict[str, object]:
        file = Path(os.path.expandvars(path))
        try:
            return {
                "rows": list(
                    parse_approved_work_file(
                        file.read_text(encoding="utf-8"), file=str(file)
                    ).rows
                )
            }
        except OSError as exc:
            raise LabFillPortError(
                f"unreadable: {(str(exc).splitlines() or [type(exc).__name__])[0]}"
            ) from exc
        except ApprovedWorkFileError as exc:
            raise LabFillPortError(str(exc)) from exc

    def depth(self, path: str) -> int | None:
        try:
            rows = self._load(path)["rows"]
        except LabFillPortError:
            return None
        return len(rows) if isinstance(rows, list) else None

    def list_rows(self, path: str) -> Sequence[Mapping[str, object]]:
        rows = self._load(path)["rows"]
        return [
            r for r in (rows if isinstance(rows, list) else []) if isinstance(r, dict)
        ]

    def row(self, path: str, row_id: str) -> Mapping[str, object]:
        rows = self._load(path)["rows"]
        matches = [
            r
            for r in (rows if isinstance(rows, list) else [])
            if isinstance(r, dict) and r.get("id") == row_id
        ]
        if len(matches) != 1:
            raise LabFillPortError(f"APPROVED-ROW {row_id} missing or duplicate row")
        return matches[0]


class NodeTicketFactsReader:
    """Reads a ticket's state type and assignee id through node_ticket_query.

    The tracker key is resolved in process from the secret store by
    node_secret_store_effect (OMN-22418); the process environment is never read
    for it. A refusal of the store, or a read that cannot be made, is a
    ``LabFillPortError`` that names what failed.
    """

    def __init__(
        self,
        secret_node: ProtocolSecretResolve | None = None,
        tracker_factory: Callable[[str], ProtocolGraphQLPoster] | None = None,
    ) -> None:
        self._secret_node = secret_node
        self._tracker_factory = tracker_factory

    def _handler(self) -> HandlerTicketFacts:
        secret_node = self._secret_node or HandlerSecretStore()
        factory = self._tracker_factory

        async def provider() -> ProtocolGraphQLPoster:
            if factory is None:
                return await resolve_linear_tracker(secret_node)
            return await resolve_linear_tracker(secret_node, factory)

        return HandlerTicketFacts(tracker_provider=provider)

    def read(self, ticket: str) -> ModelTicketFactsOutput:
        handler = self._handler()
        request = ModelTicketFactsInput(identifier=ticket)
        box: list[ModelTicketFactsOutput | BaseException] = []

        def run() -> None:
            try:
                box.append(asyncio.run(handler.handle(request)))
            except BaseException as exc:
                box.append(exc)

        worker = threading.Thread(target=run, name="lab-fill-ticket-facts")
        worker.start()
        worker.join()
        outcome = box[0]
        if isinstance(outcome, TicketQueryCredentialRefusedError):
            raise LabFillPortError(str(outcome)) from outcome
        if isinstance(outcome, LookupError):
            raise LabFillPortError(f"{ticket} not found in Linear") from outcome
        if isinstance(outcome, BaseException):
            raise LabFillPortError(
                f"Linear unreadable: {type(outcome).__name__}"
            ) from outcome
        return outcome


def _work_state_path() -> Path:
    declared = os.environ.get("ONEX_WORK_STATE_PATH")
    if declared:
        return Path(declared)
    return Path(os.environ["OMNI_HOME"]) / ".onex_state/work-state/work-state.json"


def _watcher_path() -> Path:
    declared = os.environ.get("ONEX_PR_WATCHER_STATE")
    if declared:
        return Path(declared)
    return Path(os.environ["OMNI_HOME"]) / ".claude_scratch/pr-watcher/state.json"


class LocalLiveChecks:
    """Assignment, fences, PR hold labels and completion for one lane, read right before launch."""

    def __init__(self, facts: ProtocolLabFillTicketFacts | None = None) -> None:
        self._facts = facts if facts is not None else NodeTicketFactsReader()

    def skip_reason(
        self, *, ticket: str, kind: str, pr: str, operator_id: str, ledger_path: str
    ) -> tuple[str, str]:
        facts = self._facts.read(ticket)
        if facts.assignee_id and facts.assignee_id != operator_id:
            return "assigned-other", f"assignee {facts.assignee_id}"
        if kind in APPROVED_KINDS and facts.state_type in ("completed", "canceled"):
            return "done", f"state {facts.state_type}"
        try:
            fenced = self._fences(ledger_path)
        except LabFillPortError as exc:
            return "fences-unreadable", str(exc)[:200]
        if ticket in fenced:
            return "fenced", ticket
        if pr:
            return self._pr_hold(pr)
        return "", ""

    @staticmethod
    def _fences(ledger_path: str) -> set[str]:
        try:
            out = subprocess.run(
                ["onex-triage-fences", os.path.expandvars(ledger_path), "--open-prs"],
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
            return set(json.loads(out.stdout)["fenced_tickets"])
        except (
            OSError,
            subprocess.SubprocessError,
            ValueError,
            KeyError,
            TypeError,
        ) as exc:
            raise LabFillPortError(f"onex-triage-fences: {type(exc).__name__}") from exc

    @staticmethod
    def _pr_hold(pr: str) -> tuple[str, str]:
        repo, _, number = pr.partition("#")
        try:
            state = json.loads(_watcher_path().read_text(encoding="utf-8"))
            for record in state.get("prs", {}).values():
                facts = record.get("facts") or {}
                if (
                    str(facts.get("repo", "")).split("/")[-1] == repo
                    and str(facts.get("number")) == number
                ):
                    for label in facts.get("labels", []):
                        low = str(label).lower()
                        if low.startswith("hold:") and low != "hold:auto-merge":
                            return "held", str(label)
                    return "", ""
        except (OSError, ValueError, KeyError, AttributeError) as exc:
            return "pr-state-unreadable", type(exc).__name__
        return "pr-state-unreadable", f"{pr} not in the watcher state"


class LocalMergedWork:
    """Merged pull requests per ticket from the PR watcher's snapshot and the canonical clones, and a ticket's already-built reports (OMN-23277, OMN-23376)."""

    def __init__(
        self,
        reader: LocalOwnerReader | None = None,
        history: LocalMergedHistory | None = None,
        rows: ProtocolLedgerRowsReader | None = None,
    ) -> None:
        self._reader = reader if reader is not None else LocalOwnerReader()
        self._history = history
        self._rows = (
            rows if rows is not None else SubprocessLedgerRowsReader(os.environ)
        )

    def merged_prs(self, ticket: str, state_path: str) -> Sequence[str]:
        watcher_error: LabFillPortError | None = None
        try:
            watcher = tuple(self._reader.watcher_merged(state_path).get(ticket, ()))
        except LabFillPortError as exc:
            watcher, watcher_error = (), exc
        history_error: LabFillPortError | None = None
        history: tuple[str, ...] = ()
        try:
            if self._history is None:
                self._history = LocalMergedHistory()
            history = self._history.merged(ticket)
        except LabFillPortError as exc:
            history_error = exc
        merged = tuple(sorted(set(watcher) | set(history)))
        if merged:
            return merged
        # A merge is evidence whichever source holds it; nothing found is clear only when both sources were read.
        if watcher_error is not None:
            raise watcher_error
        if history_error is not None:
            raise history_error
        return ()

    def built_reports(self, ticket: str) -> Sequence[ModelLabFillBuiltReport]:
        try:
            rows = self._rows.rows(
                reader=LAB_FILL_PORTS_READER,
                window_hours=LAB_FILL_PORTS_WINDOW_HOURS,
                kinds=("TERMINAL",),
            )
        except LedgerReadError as exc:
            raise LabFillPortError(f"ledger unreadable: {exc}") from exc
        return built_reports_from_ledger([line for line in rows if ticket in line])

    def terminal_rows(self, ticket: str) -> Sequence[ModelLabFillTerminalRow]:
        try:
            rows = self._rows.rows(
                reader=LAB_FILL_PORTS_READER,
                window_hours=LAB_FILL_PORTS_WINDOW_HOURS,
                kinds=("TERMINAL",),
            )
        except LedgerReadError as exc:
            raise LabFillPortError(f"ledger unreadable: {exc}") from exc
        return tuple(
            row
            for row in terminal_rows_from_ledger(
                [line for line in rows if ticket in line]
            )
            if row.ticket == ticket
        )

    def repo_hook_ids(self, repo: str) -> Sequence[str]:
        if self._history is None:
            self._history = LocalMergedHistory()
        return self._history.hook_ids(repo)

    def merged_at(self, prs: Sequence[str], state_path: str) -> Mapping[str, str]:
        return self._reader.watcher_merged_at(state_path, prs)


class LocalBriefBlocks:
    """The committed standing rules, then lane-brief's delegation and lab blocks."""

    def __init__(self, skills_dir: Path | None = None) -> None:
        self._skills = skills_dir

    def blocks(self, *, ticket: str, brief_path: str) -> str:
        import argparse

        skills = self._skills if self._skills is not None else resolve_skills_dir()
        rules_script = skills.parent / "scripts" / "lane_rules_block.py"
        try:
            ran = subprocess.run(
                [sys.executable, str(rules_script)],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise LabFillPortError(
                f"lane_rules_block.py {rules_script}: {type(exc).__name__}: {exc}"
            ) from exc
        if ran.returncode != 0:
            # OMN-23025: the reader's own stderr names the rules file it could not read and why
            # (the resolved rules checkout, a missing block, an unreadable file); the
            # exception class alone left 22 skipped lanes with no cause to read.
            said = " / ".join(ran.stderr.strip().splitlines()[-3:]) or "no stderr"
            raise LabFillPortError(
                f"lane_rules_block.py exit {ran.returncode} ({rules_script}): {said}"
            )
        rules = ran.stdout
        sys.path.insert(0, str(skills / "lane-brief/scripts"))
        try:
            lb = _load(skills, "lane_brief", "lane-brief/scripts/lane_brief.py")
            brief = lb.unfenced_prose(
                Path(brief_path).read_text(encoding="utf-8") + "\n\n" + rules
            )
            section = re.search(
                r"^" + re.escape(lb.RULES_BLOCK_HEAD) + r"[^\n]*\n(.*?)(?=^#{1,2} |\Z)",
                brief,
                re.MULTILINE | re.DOTALL,
            )
            if section is None:
                raise LabFillPortError("brief standing rules heading is missing")
            paragraphs = re.split(r"\n\s*\n", section.group(1))
            for prefix, markers in lb.DISPATCH_RULES.items():
                paragraph = next((p for p in paragraphs if p.startswith(prefix)), "")
                for marker in markers:
                    if marker not in paragraph:
                        raise LabFillPortError(
                            f"brief standing rules lack {prefix} {marker}"
                        )
            args = argparse.Namespace(ticket=ticket, band=None)
            return f"{rules}\n{lb.delegation_block(args)}\n\n{lb.lab_block(args)}\n"
        except LabFillPortError:
            raise
        except Exception as exc:
            raise LabFillPortError(f"lane_brief: {type(exc).__name__}: {exc}") from exc
        finally:
            if sys.path and sys.path[0] == str(skills / "lane-brief/scripts"):
                sys.path.pop(0)


class LocalLaneLauncher:
    """``python3 onex_remote_lane.py <args>`` from OMNI_HOME, bounded by the lane's slice."""

    def __init__(self, skills_dir: Path | None = None) -> None:
        self._skills = skills_dir

    def run(
        self, args: Sequence[str], *, env: Mapping[str, str], timeout_s: float
    ) -> LabFillCommandOutcome:
        skills = self._skills if self._skills is not None else resolve_skills_dir()
        script = skills / "remote-lane/scripts/onex_remote_lane.py"
        cwd = os.environ.get("OMNI_HOME") or None
        try:
            done = subprocess.run(
                ["python3", str(script), *args],
                capture_output=True,
                text=True,
                timeout=max(1.0, timeout_s),
                cwd=cwd,
                env={**os.environ, **env},
            )
        except subprocess.TimeoutExpired:
            return LabFillCommandOutcome(124, "", "timed out")
        except OSError as exc:
            raise LabFillPortError(f"runner not started: {exc}") from exc
        return LabFillCommandOutcome(done.returncode, done.stdout, done.stderr)


class LocalReceiptReader:
    """One runner receipt file."""

    def read(self, path: str) -> Mapping[str, object] | None:
        try:
            value = json.loads(
                Path(os.path.expandvars(path)).read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            return None
        return value if isinstance(value, dict) else None


class LocalResultWriter:
    """The fire's result file, replaced atomically."""

    def write(self, path: str, value: Mapping[str, object]) -> None:
        target = Path(os.path.expandvars(path))
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            "w", encoding="utf-8", dir=target.parent, delete=False, suffix=".tmp"
        ) as handle:
            temporary = handle.name
            handle.write(json.dumps(value, indent=2, sort_keys=True) + "\n")
        os.replace(temporary, target)


class BusLaneLedgerAppender:
    """`onex work-ledger append`'s caller over a declared bus lane."""

    def __init__(self, lane: str, workspace_root: Path) -> None:
        self._lane = lane
        self._root = workspace_root

    async def append(
        self, request: ModelWorkLedgerAppendRequest, *, timeout_s: float
    ) -> ModelWorkLedgerAppendReceipt | None:
        from omnimarket.delegated_test_loop.lane_bus import (
            bound_lane_principal,
            open_lab_run_bus,
        )
        from omnimarket.work_ledger_bus.bus import WorkLedgerAppendCaller

        async with open_lab_run_bus(
            bus="kafka", lane=self._lane, kafka_bootstrap=None, omni_home=self._root
        ) as bus:
            caller = WorkLedgerAppendCaller(bus, principal=bound_lane_principal())
            try:
                return await caller.append(request, timeout_s=timeout_s)
            except TimeoutError:
                return None
            finally:
                await caller.stop()


def appender_from_environment() -> ProtocolLabFillStatusAppender | None:
    """The bus appender the deployment declares, or None when it declares none."""
    lane = os.environ.get(LEDGER_BUS_LANE_ENV, "").strip()
    root = os.environ.get(WORKSPACE_ROOT_ENV, "").strip()
    if not lane or not root:
        return None
    return BusLaneLedgerAppender(lane, Path(root))


#: How long an open claim stays live without a row of its lane: the claim index's staleness bound (12 hours, above the 95th percentile
#: of the gaps between one lane's rows on one ticket, measured 2026-09-13). A claim whose newest
#: row is older is a lane that died, so it no longer owns its ticket.
CLAIM_STALENESS_HOURS = 12.0
#: The claims window asked of the query node's ``open-claims`` read: a week of claims. A claim made before it with a row inside the
#: staleness bound is a lane working for more than a week, which no lab-fill lane does; the 30 day read took 25 s against 7.6 s.
LAB_FILL_CLAIMS_WINDOW_HOURS = 168
#: One line of the query node's ``open-claims`` answer (``work_ledger_state_answer._claim_lines``): the cells this port reads.
_OPEN_CLAIM = re.compile(
    r"^OPEN-CLAIM lane=(?P<lane>\S+) claim=\S+ db:\S+ ticket=(?P<ticket>\S+) "
    r"pr=(?P<pr>\S+) plan=\S+ newest-row=(?P<newest>\S+)"
)
_TICKET = re.compile(r"OMN-[0-9]+")
_PR = re.compile(r"[A-Za-z0-9_./-]+#[0-9]+")
_STAMP = "%Y-%m-%dT%H:%M:%SZ"


def _pr_key(value: str) -> str:
    return value.strip().lower().split("/")[-1]


def claim_facts_from_open_claims(
    lines: Sequence[str], tickets: Sequence[str], now: datetime
) -> LabFillClaimFacts:
    """The ownership facts of the query node's ``open-claims`` answer.

    ``open_claims`` lists every open claim's lane and each ticket or pull request it names, with the lane's newest row as ``when``.
    ``index`` names, for each asked ticket, the lane whose open claim names it and whose newest row is inside the staleness bound.
    An answer with no heading line, or an ``OPEN-CLAIM`` line this port cannot read, is a ``LabFillPortError``: a reading that cannot
    be made is never an empty answer.
    """
    if not lines or not lines[0].startswith("open-claims "):
        raise LabFillPortError("open-claims answer has no heading line")
    asked = set(tickets)
    claims: list[dict[str, str]] = []
    newest_by_ticket: dict[str, tuple[datetime, str]] = {}
    for line in lines[1:]:
        if not line.startswith("OPEN-CLAIM "):
            continue
        found = _OPEN_CLAIM.match(line)
        if found is None:
            raise LabFillPortError(f"open-claims line unreadable: {line[:120]}")
        try:
            when = datetime.strptime(found["newest"], _STAMP).replace(tzinfo=UTC)
        except ValueError as exc:
            raise LabFillPortError(
                f"open-claims newest-row unreadable: {found['newest']}"
            ) from exc
        lane = found["lane"]
        subjects = set(_TICKET.findall(found["ticket"])) | {
            _pr_key(m) for m in _PR.findall(found["pr"])
        }
        for subject in sorted(subjects):
            claims.append({"lane": lane, "subject": subject, "when": found["newest"]})
            if subject in asked and (
                subject not in newest_by_ticket or when > newest_by_ticket[subject][0]
            ):
                newest_by_ticket[subject] = (when, lane)
    bound = timedelta(hours=CLAIM_STALENESS_HOURS)
    index = {
        ticket: {"lane": lane, "state": "held"}
        for ticket, (when, lane) in newest_by_ticket.items()
        if now - when <= bound
    }
    return LabFillClaimFacts(
        index=index,
        open_claims=sorted(claims, key=lambda c: (c["lane"], c["subject"])),
        staleness_hours=CLAIM_STALENESS_HOURS,
    )


_REGISTRY_LINE = re.compile(r"\s*(\S+#[0-9]+)\s*[|]\s*lane:\s*([^|]*[^|\s])")


def _open_claims_read_timeout_seconds() -> float:
    """``open_claims.read_timeout_seconds`` of this node's contract.yaml; a missing or non-positive bound is refused."""
    text = (
        resources.files("omnimarket.nodes.node_lab_fill_effect")
        .joinpath("contract.yaml")
        .read_text()
    )
    block = (yaml.safe_load(text) or {}).get("open_claims") or {}
    value = block.get("read_timeout_seconds")
    if not isinstance(value, int | float) or value <= 0:
        raise LabFillPortError(
            "node_lab_fill_effect contract.yaml has no positive open_claims.read_timeout_seconds"
        )
    return float(value)


# Read once at import: building the claims port opens no file.
LAB_FILL_CLAIMS_READ_TIMEOUT_S = _open_claims_read_timeout_seconds()


class LocalOwnerReader:
    """The open claims (through the bus work ledger reader), the PR claim registry CLI and the watcher's state file."""

    def __init__(
        self,
        claims: ProtocolLedgerOpenClaimsReader | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._claims = (
            claims
            if claims is not None
            else SubprocessLedgerRowsReader.from_process_environment(
                timeout_seconds=LAB_FILL_CLAIMS_READ_TIMEOUT_S
            )
        )
        self._clock = clock

    def claims(self, ledger_path: str, tickets: Sequence[str]) -> LabFillClaimFacts:
        """The ownership facts of the query node's open-claims answer; ``ledger_path`` is not read (the file is the node's export)."""
        try:
            lines = self._claims.open_claims(
                reader=LAB_FILL_PORTS_READER, window_hours=LAB_FILL_CLAIMS_WINDOW_HOURS
            )
        except LedgerReadError as exc:
            raise LabFillPortError(f"open claims unreadable: {exc}") from exc
        return claim_facts_from_open_claims(lines, tickets, self._clock())

    def pr_claims(self, cli_path: str) -> Mapping[str, str]:
        try:
            done = subprocess.run(
                ["python3", os.path.expandvars(cli_path), "list"],
                capture_output=True,
                text=True,
                timeout=20,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise LabFillPortError(f"pr claim registry: {type(exc).__name__}") from exc
        if done.returncode != 0:
            raise LabFillPortError(
                f"exit {done.returncode} {done.stderr.strip()[-80:]}"
            )
        found: dict[str, str] = {}
        for line in done.stdout.splitlines():
            match = _REGISTRY_LINE.match(line)
            if match:
                found[_pr_key(match.group(1))] = match.group(2)
        return found

    def _watcher_records(self, state_path: str) -> list[Mapping[str, object]]:
        path = (
            state_path
            or os.environ.get("ONEX_PR_WATCHER_STATE")
            or str(_watcher_path())
        )
        try:
            state = json.loads(Path(path).read_text(encoding="utf-8"))
            tick = datetime.fromisoformat(
                str(state["last_tick"]).replace("Z", "+00:00")
            )
            age_min = (datetime.now(UTC) - tick).total_seconds() / 60
            if state.get("schema") != 1 or not 0 <= age_min <= 8:
                raise LabFillPortError("unreadable-from-snapshot")
            return [r.get("facts") or {} for r in state.get("prs", {}).values()] + list(
                state.get("merges", {}).values()
            )
        except LabFillPortError:
            raise
        except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
            raise LabFillPortError(f"{type(exc).__name__}") from exc

    def watcher_merged_at(
        self, state_path: str, prs: Sequence[str]
    ) -> Mapping[str, str]:
        """The merge time of each named ``repo#number`` the watcher state holds as merged (OMN-27371)."""
        wanted = set(prs)
        found: dict[str, str] = {}
        for facts in self._watcher_records(state_path):
            repo = str(facts.get("repo", "")).split("/")[-1].lower()
            name = f"{repo}#{facts.get('number', '')}"
            if name in wanted and facts.get("merged_at"):
                found[name] = str(facts["merged_at"])
        return found

    def watcher_merged(self, state_path: str) -> Mapping[str, Sequence[str]]:
        records = self._watcher_records(state_path)
        merged: dict[str, set[str]] = {}
        for facts in records:
            repo = str(facts.get("repo", "")).split("/")[-1].lower()
            title = str(facts.get("title", ""))
            is_merged = facts.get("state") == "MERGED" or facts.get("merged_at")
            if (
                not is_merged
                or repo == "onex_change_control"
                or title.lower().startswith("evidence(")
            ):
                continue
            for ticket in re.findall("OMN-[0-9]+", title):
                merged.setdefault(ticket, set()).add(
                    f"{repo}#{facts.get('number', '')}"
                )
        return {t: sorted(names) for t, names in merged.items()}

    def ended_lanes(self, ticket: str) -> Sequence[str]:
        return sorted({t.lane for t in LocalMergedWork().terminal_rows(ticket)})

    def ticket_state(self, ticket: str) -> str:
        return NodeTicketFactsReader().read(ticket).state_type

    def work_state_owners(
        self, state_path: str, max_age_s: float
    ) -> Mapping[str, Sequence[str]] | None:
        path = Path(state_path) if state_path else _work_state_path()
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise LabFillPortError(f"work-state {type(exc).__name__}") from exc
        try:
            projection = ModelWorkStateResult.model_validate_json(raw)
        except ValueError as exc:
            raise LabFillPortError("work-state projection is not readable") from exc
        age_s = (datetime.now(UTC) - projection.as_of).total_seconds()
        if not 0 <= age_s <= max_age_s:
            raise LabFillPortError("work-state projection is stale")
        owners: dict[str, list[str]] = {}
        for item in projection.items:
            if (
                item.ticket
                and item.live_lane
                and item.kind is not EnumWorkItemKind.LANE
            ):
                owners.setdefault(item.ticket, []).append(item.live_lane)
        return {t: sorted(set(lanes)) for t, lanes in owners.items()}
