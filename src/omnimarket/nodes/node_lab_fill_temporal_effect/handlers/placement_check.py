# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask the placement door's own program about each queue line, over facts read from this host (OMN-27841).

No placement rule lives here: the request carries the brief the runner will get and the open pull requests the PR watcher
holds, and the program's answer is returned unchanged. The look is an early catch in front of the placement door, so
trouble of any kind makes that one line unknown, with its reason, and never refuses it or stops another line."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import (
    unfenced,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_placement_check import (
    ModelPlacementCheckLine,
    ModelPlacementCheckRequest,
    ModelPlacementCheckResult,
    ModelPlacementLineNote,
    ModelPlacementLook,
    ModelPlacementReply,
    ModelPlacementUnknown,
)

__all__ = ["HandlerPlacementCheck", "PlacementCheckError"]


class PlacementCheckError(Exception):
    """One fact of the check could not be had; the text is the missing fact, the detail what was seen of it."""

    def __init__(self, missing: str, detail: str = "") -> None:
        super().__init__(missing)
        self.detail = detail


#: A declared site: the line kinds, list marker and backtick the queue's own intake takes.
_SITE_RE = re.compile(
    r"^[ \t]*(?:[-*][ \t]+)?(?:fix-site|creates):[ \t]*`?([^\s@`]+)@([^\s:`]+):[^\s`]+",
    re.MULTILINE,
)
_PROGRAM = "program"


def _files(clone: Path, base: str, head: str, timeout: int | None) -> list[str] | None:
    """Diff local objects only. An unreadable tree is different from an empty change."""
    if not all(re.fullmatch("[0-9a-f]{40}", sha) for sha in (base, head)):
        return None
    try:
        result = subprocess.run(
            [
                "git",
                "--no-lazy-fetch",
                "-C",
                str(clone),
                "diff",
                "--no-ext-diff",
                "--name-only",
                "-z",
                f"{base}...{head}",
                "--",
            ],
            capture_output=True,
            check=True,
            timeout=timeout,
            text=True,
        )
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    return result.stdout.split("\0")[:-1]


def _unread_umbrella(_ticket: str) -> bool:
    raise PlacementCheckError("placement check unavailable: no ticket reader is bound")


def _trouble(exc: Exception) -> tuple[ModelPlacementUnknown, str]:
    """The missing fact of an error, and what more was seen of it."""
    if isinstance(exc, PlacementCheckError):
        return ModelPlacementUnknown(check=_PROGRAM, missing=str(exc)), exc.detail
    return (
        ModelPlacementUnknown(
            check=_PROGRAM, missing=f"the check failed ({type(exc).__name__})"
        ),
        str(exc),
    )


def _utc_now() -> datetime:
    return datetime.now(UTC)


class HandlerPlacementCheck:
    def __init__(
        self,
        *,
        argv: tuple[str, ...] = (),
        child_env: Mapping[str, str] | None = None,
        watcher_state: Path = Path(),
        clone_root: Path = Path(),
        git_timeout_seconds: int | None = None,
        time_limit_seconds: int | None = None,
        umbrella: Callable[[str], bool] = _unread_umbrella,
        now: Callable[[], datetime] = _utc_now,
    ) -> None:
        # The runtime builds a routed handler with no arguments; that one has no program to ask, so it knows nothing.
        self.argv = argv
        self.child_env = child_env or {}
        self.watcher_state = watcher_state
        self.clone_root = clone_root
        self.git_timeout_seconds = git_timeout_seconds
        self.time_limit_seconds = time_limit_seconds
        self.umbrella = umbrella
        self.now = now

    def handle(self, request: ModelPlacementCheckRequest) -> ModelPlacementCheckResult:
        refused: dict[str, str] = {}
        unknown: dict[str, tuple[ModelPlacementUnknown, ...]] = {}
        detail: dict[str, str] = {}
        try:
            facts = self._facts()
        except Exception as exc:
            missing, seen = _trouble(exc)
            for line in request.lines:
                unknown[line.lane], detail[line.lane] = (missing,), seen
            return ModelPlacementCheckResult(unknown=unknown, detail=detail)

        pull_requests_cache: dict[str, list[dict[str, Any]]] = {}
        for line in request.lines:
            refusals: list[str] = []
            missed: list[ModelPlacementUnknown] = []
            seen_of: list[str] = []
            try:
                self._judge(line, facts, pull_requests_cache, refusals, missed, seen_of)
            except Exception as exc:
                missing, seen = _trouble(exc)
                missed.append(missing)
                seen_of.append(seen)
            # A refusal already answered stands, whatever went wrong after it.
            if refusals:
                refused[line.lane] = "; ".join(dict.fromkeys(refusals))
            elif missed:
                unknown[line.lane] = tuple(dict.fromkeys(missed))
                detail[line.lane] = "; ".join(filter(None, dict.fromkeys(seen_of)))

        return ModelPlacementCheckResult(
            refused=refused, unknown=unknown, detail=detail
        )

    @staticmethod
    def look(looked: int, result: ModelPlacementCheckResult) -> ModelPlacementLook:
        """What the load's answer says of ``result`` over ``looked`` lines."""
        counts: dict[str, int] = {}
        notes: list[ModelPlacementLineNote] = []
        for lane, missed in result.unknown.items():
            for fact in dict.fromkeys(each.missing for each in missed):
                counts[fact] = counts.get(fact, 0) + 1
            reason = "; ".join(
                f"placement-unknown {each.check}: {each.missing}" for each in missed
            )
            if seen := result.detail.get(lane):
                reason = f"{reason} ({seen})"
            notes.append(ModelPlacementLineNote(lane=lane, reason=reason))
        return ModelPlacementLook(
            looked=looked, unknown=tuple(notes), unknown_by_missing=counts
        )

    def _facts(self) -> tuple[dict[str, Any], int, str]:
        """The watcher state, its age and the time of this load."""
        if (
            not self.argv
            or self.git_timeout_seconds is None
            or self.time_limit_seconds is None
        ):
            raise PlacementCheckError(
                "placement check unavailable: no program is bound to this handler"
            )
        state, tick = self._load_state()
        now_value = self.now()
        if now_value.tzinfo is None:
            now_dt = now_value.replace(tzinfo=UTC)
        else:
            now_dt = now_value.astimezone(UTC)
        if tick > now_dt:
            raise PlacementCheckError(
                "watcher state unreadable", "last_tick is in the future"
            )
        state_age_s = int((now_dt - tick).total_seconds())
        return state, state_age_s, now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    def _judge(
        self,
        line: ModelPlacementCheckLine,
        facts: tuple[dict[str, Any], int, str],
        pull_requests_cache: dict[str, list[dict[str, Any]]],
        refusals: list[str],
        missed: list[ModelPlacementUnknown],
        seen: list[str],
    ) -> None:
        """Ask the program once for each base ``line`` declares, adding to ``refusals`` and ``missed``."""
        state, state_age_s, as_of = facts
        bases = list(
            dict.fromkeys(
                base
                for repo, base in _SITE_RE.findall(unfenced(line.brief))
                if repo == line.repo
            )
        )
        if bases:
            revisions = bases
        elif line.repo in state["repos"]:
            try:
                default_branch = state["repos"][line.repo]["default_branch"]
                revision = state["branches"][f"{line.repo}@{default_branch}"]["sha"]
            except (KeyError, TypeError, AttributeError) as exc:
                raise PlacementCheckError("watcher state unreadable", str(exc)) from exc
            if not isinstance(revision, str):
                raise PlacementCheckError(
                    "watcher state unreadable",
                    "default branch revision is not a string",
                )
            revisions = [revision]
        else:
            revisions = [""]

        if line.repo not in state["repos"]:
            pull_requests: list[dict[str, Any]] | None = None
        else:
            if line.repo not in pull_requests_cache:
                pull_requests_cache[line.repo] = self._open_pull_requests(
                    state, line.repo
                )
            pull_requests = pull_requests_cache[line.repo]

        is_umbrella = self.umbrella(line.ticket)
        claim_prs = [line.pr] if line.pr != "-" else []

        for revision in revisions:
            request_dict: dict[str, Any] = {
                "brief": line.brief,
                "repository": line.repo,
                "revision": revision,
                "roots": [str(self.clone_root)],
                "ticket": line.ticket,
                "pull_requests": pull_requests,
                "ticket_is_umbrella": is_umbrella,
                "state_age_s": state_age_s,
                "claim_prs": claim_prs,
                "as_of": as_of,
            }
            try:
                reply = self._ask(request_dict)
            except PlacementCheckError as exc:
                missing, what = _trouble(exc)
                missed.append(missing)
                seen.append(what)
                continue
            refusals.extend(item.message for item in reply.refusals)
            missed.extend(reply.unknowns)

    def _ask(self, request: Mapping[str, Any]) -> ModelPlacementReply:
        """One run of the program; raises when it gives no verdict."""
        try:
            result = subprocess.run(
                self.argv,
                input=json.dumps(request),
                env=dict(self.child_env),
                capture_output=True,
                text=True,
                timeout=self.time_limit_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise PlacementCheckError("placement check passed its time limit") from None
        except OSError as exc:
            raise PlacementCheckError("placement check cannot start", str(exc)) from exc

        if result.returncode not in (0, 2, 3):
            raise PlacementCheckError(
                f"placement check answered exit {result.returncode}",
                (result.stderr or "").strip().rpartition("\n")[2],
            )

        try:
            reply = ModelPlacementReply.model_validate_json(result.stdout)
        except (ValueError, TypeError) as exc:
            raise PlacementCheckError(
                "placement check answered an unreadable answer", type(exc).__name__
            ) from exc

        if not reply.agrees_with(result.returncode):
            raise PlacementCheckError(
                "placement check exit code and verdict disagree",
                f"exit {result.returncode} verdict {reply.verdict}",
            )
        return reply

    def _load_state(self) -> tuple[dict[str, Any], datetime]:
        try:
            state = json.loads(self.watcher_state.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise PlacementCheckError("watcher state unreadable", str(exc)) from exc
        if not isinstance(state, dict):
            raise PlacementCheckError(
                "watcher state unreadable", "state is not an object"
            )
        for key in ("last_tick", "repos", "branches", "prs"):
            if key not in state:
                raise PlacementCheckError("watcher state unreadable", f"missing {key}")
        if not all(
            isinstance(state[key], dict) for key in ("repos", "branches", "prs")
        ):
            raise PlacementCheckError(
                "watcher state unreadable", "repos, branches and prs must be objects"
            )
        try:
            tick = datetime.fromisoformat(state["last_tick"])
        except (TypeError, ValueError) as exc:
            raise PlacementCheckError("watcher state unreadable", str(exc)) from exc
        if tick.tzinfo is None:
            raise PlacementCheckError("watcher state unreadable", "last_tick is naive")
        return state, tick

    def _open_pull_requests(
        self, state: Mapping[str, Any], repo: str
    ) -> list[dict[str, Any]]:
        prs: list[dict[str, Any]] = []
        try:
            for key, record in state["prs"].items():
                if not key.startswith(repo + "#"):
                    continue
                if not isinstance(record, dict):
                    raise ValueError("inconsistent watcher facts")
                facts = record["facts"]
                if not isinstance(facts, dict):
                    raise ValueError("inconsistent watcher facts")
                if facts["repo"] != repo or facts["state"] not in {
                    "OPEN",
                    "CLOSED",
                    "MERGED",
                }:
                    raise ValueError("inconsistent watcher facts")
                if facts["state"] != "OPEN":
                    continue
                base = (
                    state["branches"].get(f"{repo}@{facts['base']}", {}).get("sha", "")
                )
                paths = _files(
                    self.clone_root / repo,
                    base,
                    facts["head_sha"],
                    self.git_timeout_seconds,
                )
                prs.append(
                    {
                        "key": key,
                        "title": facts["title"],
                        "body": facts["body"],
                        "head_ref": facts["head_ref"],
                        "draft": facts["draft"],
                        "updated_at": facts["updated_at"],
                        "queued": record["queued"],
                        "queue_position": (record.get("queue") or {}).get("position"),
                        "files": paths,
                    }
                )
        except PlacementCheckError:
            raise
        except (KeyError, TypeError, AttributeError, ValueError) as exc:
            raise PlacementCheckError("watcher state unreadable", str(exc)) from exc
        return prs
