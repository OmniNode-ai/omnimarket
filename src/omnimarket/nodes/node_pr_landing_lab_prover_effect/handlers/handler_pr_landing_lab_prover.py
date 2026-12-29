# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The landing pass starts the per-repository lab prover and reaps it (OMN-27689).

A faithful port of the controller's ``controller_step`` / ``candidates`` / ``record_result`` (OMN-18893)
with the differences the ticket asks for: no files (the state is deep-copied from ``request.state`` and
returned as ``next_state``; the port persists it), a gone lease calls ``port.read_result`` then
``port.mark_released``, ``port.save_state`` is called with the state right *before* ``port.spawn``
(write-ahead), the ``not_run_streak`` fold is omitted, and the job dict carries ``ledger`` from
``request.ledger_path``.
"""

from __future__ import annotations

import contextlib
import copy
import json
import os
import re
import signal
import subprocess
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from omnibase_core.models.container.model_onex_container import ModelONEXContainer

from omnimarket.models.landing_decision import (
    EnumLandingDraftStep,
    ModelLandingDraftStep,
)
from omnimarket.nodes.node_pr_landing_lab_prover_effect.models.model_landing_lab_prover import (
    ModelLabOutcome,
    ModelLandingLabProverRequest,
    ModelLandingLabProverResult,
)

SCHEMA = "landing-lab-result/1"

PROVER_DEADLINE_S = 170 * 60  # the prover stops starting runs 25 minutes before this
KILL_GRACE_S = 10 * 60
FAIL_TTL_S = 6 * 3600
BACKOFF_S = 30 * 60

_SHA40 = re.compile(r"[0-9a-f]{40}")
_SHA_ANY = re.compile(r"[0-9a-f]{10,40}")


@runtime_checkable
class LabProverPort(Protocol):
    """The pool the node drives: probe, read, kill, release, persist and spawn."""

    def probe(self, lease_id: int) -> tuple[bool, bool]: ...

    def read_result(self, lease_id: int) -> Any: ...

    def kill(self, lease_id: int) -> dict[str, list[int]]: ...

    def mark_released(self, lease_id: int, now: str) -> None: ...

    def save_state(self, state: dict[str, Any]) -> None: ...

    def spawn(self, lease_id: int, repo: str, job: dict[str, Any]) -> int | None: ...


class DetachedLabProverPort:
    """``LabProverPort`` on the host that runs the landing pass: one detached prover per lease (OMN-27838).

    ``root/state.json`` is the lab state (the file the landing snapshot reads whole test runs from) and
    ``root/workers/<lease id>/`` holds job.json, lease.json, prover.log and the prover's result.json. The root and
    the prover program come from whoever builds the port, never from a bus command; the program is run with
    ``--job-dir <dir>`` in its own session, so it outlives the pass that started it.
    """

    def __init__(
        self, root: Path, prover_argv: Sequence[str], *, kill_wait_seconds: float
    ) -> None:
        self._kill_wait_seconds = kill_wait_seconds
        self._root = root
        self._argv = list(prover_argv)

    def load_state(self) -> dict[str, Any]:
        """The saved lab state; empty before the first save. A state that cannot be read raises."""
        path = self._root / "state.json"
        if not path.exists():
            return {}
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            raise ValueError(f"lab state is not an object: {path}")
        return state

    def save_state(self, state: dict[str, Any]) -> None:
        self._write(self._root / "state.json", state)

    @staticmethod
    def _write(path: Path, data: Mapping[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(f"{path.name}.{os.getpid()}.part")
        part.write_text(json.dumps(data), encoding="utf-8")
        part.replace(path)

    def _directory(self, lease_id: int) -> Path:
        return self._root / "workers" / f"{lease_id:06d}"

    def _group(self, lease_id: int) -> int | None:
        """The live process group of the lease's prover, or None. A reused process id is not the prover."""
        directory = self._directory(lease_id)
        try:
            pid = int(json.loads((directory / "lease.json").read_text("utf-8"))["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        # collect it when this process started it, so an ended prover is no zombie
        with contextlib.suppress(ChildProcessError):
            os.waitpid(pid, os.WNOHANG)
        try:
            command = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:  # no leader, or no /proc: the group signal below decides
            command = None
        if command and os.fsencode(str(directory)) not in command:
            return None
        try:
            os.killpg(pid, 0)
        except ProcessLookupError:
            return None
        except (
            PermissionError
        ):  # another user's group: never the prover this port started
            return None
        return pid

    def probe(self, lease_id: int) -> tuple[bool, bool]:
        alive = self._group(lease_id) is not None
        return alive, alive

    def read_result(self, lease_id: int) -> Any:
        try:
            return json.loads(
                (self._directory(lease_id) / "result.json").read_text("utf-8")
            )
        except (OSError, ValueError):
            return None

    def kill(self, lease_id: int) -> dict[str, list[int]]:
        pid = self._group(lease_id)
        if pid is None:
            return {"termed": [], "killed": []}
        os.killpg(pid, signal.SIGTERM)
        time.sleep(self._kill_wait_seconds)
        if self._group(lease_id) is None:
            return {"termed": [pid], "killed": []}
        os.killpg(pid, signal.SIGKILL)
        return {"termed": [pid], "killed": [pid]}

    def mark_released(self, lease_id: int, now: str) -> None:
        self._write(self._directory(lease_id) / "released.json", {"at": now})

    def spawn(self, lease_id: int, repo: str, job: dict[str, Any]) -> int | None:
        directory = self._directory(lease_id)
        self._write(directory / "job.json", job)
        argv = [*self._argv, "--job-dir", str(directory)]
        try:
            with (directory / "prover.log").open("ab") as log:
                process = subprocess.Popen(
                    argv,
                    cwd=directory,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError:
            return None
        self._write(
            directory / "lease.json",
            {"lease_id": lease_id, "repo": repo, "pid": process.pid, "argv": argv},
        )
        return process.pid


def _stamp(dt: datetime | None = None) -> str:
    return (
        (dt or datetime.now(UTC)).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def _parse(ts: str) -> datetime | None:
    try:
        return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except (TypeError, ValueError):
        return None


def key_of(short: str, head: str) -> str:
    return f"{short}@{head}"


def _expire(st: dict[str, Any], now: datetime) -> None:
    for k, v in list(st["fails"].items()):
        at = _parse(str((v or {}).get("at") or ""))
        if at is None or now - at >= timedelta(seconds=FAIL_TTL_S):
            del st["fails"][k]
    for k, v in list(st["backoff"].items()):
        until = _parse(str((v or {}).get("until") or ""))
        if until is None or until <= now:
            del st["backoff"][k]


def candidates(
    prs: Iterable[Mapping[str, Any]],
    repo: str,
    st: Mapping[str, Any],
    pending: Mapping[str, str] | None = None,
    queued: Collection[str] = (),
    passed: Mapping[str, Collection[str]] | None = None,
) -> list[dict[str, Any]]:
    """Green, clean, runtime PRs of ``repo`` held back by the lab gate alone, oldest first.

    A PR carrying any other suspension (a hold, an owner, a pause), a collaborator's PR, a PR in
    ``queued`` (the merge queue's own ``gate``), and a PR@head with a PASS in ``pending``, ``passed``
    (RELEASE rows) or the reaped results, a recorded FAIL or a live backoff is not a candidate."""
    out: list[dict[str, Any]] = []
    for p in prs:
        short = str(p.get("pr", "")).split("/", 1)[-1]
        if short.partition("#")[0] != repo:
            continue
        head = str(p.get("head_sha") or "")
        if (
            (pending or {}).get(short) == head
            or short in queued
            or any(
                head.startswith(proven)
                for proven in (passed or {}).get(short, ())
                if _SHA_ANY.fullmatch(proven)
            )
        ):
            continue
        if not (
            p.get("state") == "open"
            and p.get("runtime")
            and p.get("ci") == "green"
            and p.get("merge_state") in ("clean", "behind")
            and list(p.get("suspensions") or ()) == ["gate"]
            and not p.get("collaborator")
            and _SHA40.fullmatch(head)
        ):
            continue
        k = key_of(short, head)
        if k in st["fails"] or k in st["backoff"] or k in st.get("passes", {}):
            continue
        out.append(
            {
                "pr": int(short.partition("#")[2]),
                "short": short,
                "head": head,
                "created_at": str(p.get("created_at") or ""),
            }
        )
    out.sort(key=lambda c: (c["created_at"], c["pr"]))
    return out


def draft_candidates(
    steps: Iterable[ModelLandingDraftStep],
    repo: str,
    st: Mapping[str, Any],
    passed: Mapping[str, Collection[str]] | None = None,
) -> list[dict[str, Any]]:
    """The accepted drafts of ``repo`` owed a whole test run or a Lab line (OMN-27838).

    A recorded FAIL or a live backoff holds either step; a recorded PASS holds the test run only, since the Lab
    line is what follows it. A conflicting join is the heal node's and is never a candidate here."""
    out: list[dict[str, Any]] = []
    for s in steps:
        short = s.pr.partition("/")[2]
        if short.partition("#")[0] != repo or s.step is EnumLandingDraftStep.JOIN_BASE:
            continue
        k = key_of(short, s.head_sha)
        if k in st["fails"] or k in st["backoff"]:
            continue
        if s.step is EnumLandingDraftStep.WHOLE_TESTS and (
            k in st.get("passes", {})
            or any(s.head_sha.startswith(x) for x in (passed or {}).get(short, ()))
        ):
            continue
        out.append(
            {
                "pr": int(short.partition("#")[2]),
                "short": short,
                "head": s.head_sha,
                "created_at": "",
                "step": s.step.value,
            }
        )
    out.sort(key=lambda c: c["pr"])
    return out


def record_result(
    st: dict[str, Any], lease: Mapping[str, Any], res: Any, now: datetime
) -> dict[str, Any]:
    """Fold a finished prover's result into the controller state. A missing or unreadable result (the
    prover crashed or was killed) backs every member off, so a crash is never a hot loop."""
    counts: dict[str, int] = {}
    failed: list[str] = []
    members = [(str(s), str(h)) for s, h in lease.get("members") or ()]
    until = _stamp(now + timedelta(seconds=BACKOFF_S))
    if (
        not isinstance(res, dict)
        or res.get("schema") != SCHEMA
        or not isinstance(res.get("verdicts"), dict)
    ):
        for s, h in members:
            st["backoff"][key_of(s, h)] = {
                "until": until,
                "why": "no result (prover crashed or was killed)",
            }
        counts["no_result"] = len(members)
        outcome = "no-result"
    else:
        for s, h in members:
            v = res["verdicts"].get(s) or {}
            verdict = str(v.get("verdict") or "not_run")
            counts[verdict] = counts.get(verdict, 0) + 1
            vh = str(v.get("head") or h)
            if verdict == "PASS" and vh == h and _SHA40.fullmatch(h):
                # A run can finish after this tick read the ledger: remember its exact PASS before
                # selecting candidates again, with no TTL (OMN-19998).
                st.setdefault("passes", {})[key_of(s, h)] = {"at": _stamp(now)}
            elif verdict == "FAIL":
                st["fails"][key_of(s, vh)] = {
                    "at": _stamp(now),
                    "note": str(v.get("note") or "")[:300],
                }
                failed.append(s)
            elif verdict in ("INCONCLUSIVE", "error"):
                st["backoff"][key_of(s, vh)] = {"until": until, "why": verdict}
        outcome = "recorded"
    entry: dict[str, Any] = {
        "at": _stamp(now),
        "repo": lease.get("repo"),
        "lease_id": lease.get("lease_id"),
        "outcome": outcome,
        "counts": counts,
        "failed": failed,
        "runs": [
            {k: r.get(k) for k in ("members", "prefix", "rc", "verdict", "host")}
            for r in (res.get("runs") or [])
        ]
        if isinstance(res, dict)
        else [],
    }
    st["log"] = (st["log"] + [entry])[-40:]
    return entry


class HandlerPrLandingLabProver:
    """One tick's lab step over a :class:`LabProverPort`."""

    def __init__(self, container: ModelONEXContainer) -> None:
        self._container = container
        port_key: Any = LabProverPort
        self._port: LabProverPort = container.get_service(port_key)

    # ------------------------------------------------------------------ handle

    def handle(
        self, request: ModelLandingLabProverRequest
    ) -> ModelLandingLabProverResult:
        now_dt = _parse(request.now) or datetime.now(UTC)
        st = self._fresh_state(request.state)
        _expire(st, now_dt)
        outcomes: list[ModelLabOutcome] = []
        released: list[dict[str, Any]] = []
        live: list[str] = []
        skip = {str(r).split("/", 1)[-1] for r in (request.skip_repos or ())}
        pending = dict(request.pending or {})
        queued = request.queued or ()
        passed = request.passed or None
        labels = request.labels or None
        prs = [dict(p) for p in (request.prs or ())]

        # 1. every lease: alive, overdue (kill), or gone (record its result, then release)
        for repo, lease in list(st["leases"].items()):
            lid = int(lease["lease_id"])
            group_alive, tagged_alive = self._port.probe(lid)
            if group_alive or tagged_alive:
                deadline = _parse(str(lease.get("deadline_at") or ""))
                if deadline is not None and now_dt >= deadline + timedelta(
                    seconds=KILL_GRACE_S
                ):
                    k = self._port.kill(lid) or {}
                    outcomes.append(
                        ModelLabOutcome(
                            kind="lab_kill",
                            subject=repo,
                            lease_id=lid,
                            outcome="killed",
                            detail=(
                                f"termed={len(k.get('termed', []))} "
                                f"killed={len(k.get('killed', []))}"
                            ),
                        )
                    )
                live.append(repo)
                continue
            res = self._port.read_result(lid)
            summary = record_result(st, lease, res, now_dt)
            self._port.mark_released(lid, request.now)
            del st["leases"][repo]
            released.append(summary)
            outcomes.append(
                ModelLabOutcome(
                    kind="lab_release",
                    subject=repo,
                    lease_id=lid,
                    outcome=summary["outcome"],
                    detail=" ".join(
                        f"{k}={v}" for k, v in sorted(summary["counts"].items())
                    ),
                )
            )

        # 2. every repo with no lease: spawn one prover over its candidates (write-ahead lease first)
        for repo in request.lab_repos:
            if repo in st["leases"] or repo in skip:
                continue
            cands = [
                *candidates(prs, repo, st, pending, queued, passed),
                *draft_candidates(request.draft_steps, repo, st, passed),
            ]
            if not cands:
                continue
            for c in cands:  # the planner proves a risky or lab:solo PR alone
                c["labels"] = [str(x) for x in (labels or {}).get(c["short"], ())]
            lid = int(st["next_id"])
            st["next_id"] = lid + 1
            deadline_at = _stamp(now_dt + timedelta(seconds=PROVER_DEADLINE_S))
            pend: list[dict[str, Any]] = [
                {"pr": n, "short": s, "head": h}
                for n, s, h in sorted(
                    (int(s.partition("#")[2]), s, h)
                    for s, h in pending.items()
                    if s.partition("#")[0] == repo
                )
            ]
            job: dict[str, Any] = {
                "schema": "landing-lab-job/1",
                "repo": repo,
                "lease_id": lid,
                "candidates": cands,
                "pending": pend,
                "holder": f"landing-lab-{repo}-L{lid}",
                "deadline_at": deadline_at,
                "spawned_at": request.now,
                "ledger": str(request.ledger_path),
            }
            st["leases"][repo] = {
                "lease_id": lid,
                "repo": repo,
                "members": [[c["short"], c["head"]] for c in cands],
                "pending": [[c["short"], c["head"]] for c in pend],
                "spawned_at": request.now,
                "deadline_at": deadline_at,
            }
            self._port.save_state(
                copy.deepcopy(st)
            )  # write-ahead: a crash after this leaves a lease the next tick reaps
            pid = self._port.spawn(lid, repo, job)
            ok = bool(pid)
            outcomes.append(
                ModelLabOutcome(
                    kind="lab_spawn",
                    subject=repo,
                    lease_id=lid,
                    outcome="spawned" if ok else "spawn-failed",
                    detail=" ".join(c["short"] for c in cands)
                    + (f" prefix={len(pend)}" if pend else ""),
                )
            )
            live.append(repo)

        self._port.save_state(copy.deepcopy(st))
        error = "; ".join(r["alarm"] for r in released if r.get("alarm"))[:300]
        return ModelLandingLabProverResult(
            outcomes=outcomes,
            next_state=st,
            live=sorted(live),
            fails=len(st["fails"]),
            backoff=len(st["backoff"]),
            error=error,
        )

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _fresh_state(raw: Any) -> dict[str, Any]:
        """A deep copy of ``request.state`` with every section the controller folds into present."""
        st = copy.deepcopy(dict(raw or {}))
        st.setdefault("leases", {})
        st.setdefault("fails", {})
        st.setdefault("passes", {})
        st.setdefault("backoff", {})
        st.setdefault("log", [])
        st["next_id"] = int(st.get("next_id") or 1)
        return st


__all__ = [
    "BACKOFF_S",
    "FAIL_TTL_S",
    "KILL_GRACE_S",
    "PROVER_DEADLINE_S",
    "SCHEMA",
    "DetachedLabProverPort",
    "HandlerPrLandingLabProver",
    "LabProverPort",
    "candidates",
    "key_of",
    "record_result",
]
