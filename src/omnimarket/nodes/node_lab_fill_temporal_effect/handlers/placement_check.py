# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask the placement door's own program about each queue line, over facts read from this host (OMN-27841).

No placement rule lives here: the request carries the brief the runner will get and the open pull requests the PR watcher
holds, and the program's answer is returned unchanged. An answer that cannot be read stops the whole load."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_placement_check import (
    ModelPlacementCheckRequest,
    ModelPlacementCheckResult,
    ModelPlacementReply,
)

__all__ = ["HandlerPlacementCheck", "PlacementCheckError"]


class PlacementCheckError(Exception):
    """The whole load must stop."""


_FIX_SITE_RE = re.compile(
    r"^[ \t]*(?:[-*][ \t]+)?fix-site:[ \t]*([^\s@]+)@([^\s:]+):\S+",
    re.MULTILINE,
)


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
        # The runtime builds a routed handler with no arguments; that one has no program to ask, so it stops the load.
        self.argv = argv
        self.child_env = child_env or {}
        self.watcher_state = watcher_state
        self.clone_root = clone_root
        self.git_timeout_seconds = git_timeout_seconds
        self.time_limit_seconds = time_limit_seconds
        self.umbrella = umbrella
        self.now = now

    def handle(self, request: ModelPlacementCheckRequest) -> ModelPlacementCheckResult:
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
                "watcher state unreadable: last_tick is in the future"
            )
        state_age_s = int((now_dt - tick).total_seconds())
        as_of = now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        refused: dict[str, str] = {}
        unknown: dict[str, str] = {}
        pull_requests_cache: dict[str, list[dict[str, Any]]] = {}

        for line in request.lines:
            bases: list[str] = []
            seen_bases: set[str] = set()
            for match in _FIX_SITE_RE.finditer(line.brief):
                site_repo, base = match.groups()
                if site_repo != line.repo or base in seen_bases:
                    continue
                seen_bases.add(base)
                bases.append(base)

            if bases:
                revisions = bases
            elif line.repo in state["repos"]:
                try:
                    default_branch = state["repos"][line.repo]["default_branch"]
                    revision = state["branches"][f"{line.repo}@{default_branch}"]["sha"]
                except (KeyError, TypeError, AttributeError) as exc:
                    raise PlacementCheckError(
                        f"watcher state unreadable: {exc}"
                    ) from exc
                if not isinstance(revision, str):
                    raise PlacementCheckError(
                        "watcher state unreadable: default branch revision is not a string"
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

            refusal_messages: list[str] = []
            unknown_items: list[tuple[str, str]] = []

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
                    result = subprocess.run(
                        self.argv,
                        input=json.dumps(request_dict),
                        env=dict(self.child_env),
                        capture_output=True,
                        text=True,
                        timeout=self.time_limit_seconds,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    raise PlacementCheckError(
                        "placement check passed its time limit"
                    ) from None
                except OSError as exc:
                    raise PlacementCheckError(
                        f"placement check cannot start: {exc}"
                    ) from exc

                if result.returncode not in (0, 2, 3):
                    tail = (result.stderr or "").strip()
                    if len(tail) > 500:
                        tail = tail[-500:]
                    raise PlacementCheckError(
                        f"placement check answered exit {result.returncode}: {tail}"
                    )

                try:
                    reply = ModelPlacementReply.model_validate_json(result.stdout)
                except (ValueError, TypeError) as exc:
                    raise PlacementCheckError(
                        f"placement check answered an unreadable answer: {exc}"
                    ) from exc

                if not reply.agrees_with(result.returncode):
                    raise PlacementCheckError(
                        "placement check exit code and verdict disagree: "
                        f"exit {result.returncode} verdict {reply.verdict}"
                    )

                refusal_messages.extend(item.message for item in reply.refusals)
                unknown_items.extend(
                    (item.check, item.missing) for item in reply.unknowns
                )

            if refusal_messages:
                refused[line.lane] = "; ".join(dict.fromkeys(refusal_messages))
            elif unknown_items:
                formatted = [
                    f"PLACEMENT-UNKNOWN {check}: {missing}"
                    for check, missing in unknown_items
                ]
                unknown[line.lane] = "; ".join(dict.fromkeys(formatted))

        return ModelPlacementCheckResult(refused=refused, unknown=unknown)

    def _load_state(self) -> tuple[dict[str, Any], datetime]:
        try:
            state = json.loads(self.watcher_state.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, ValueError) as exc:
            raise PlacementCheckError(f"watcher state unreadable: {exc}") from exc
        if not isinstance(state, dict):
            raise PlacementCheckError(
                "watcher state unreadable: state is not an object"
            )
        for key in ("last_tick", "repos", "branches", "prs"):
            if key not in state:
                raise PlacementCheckError(f"watcher state unreadable: missing {key}")
        if not all(
            isinstance(state[key], dict) for key in ("repos", "branches", "prs")
        ):
            raise PlacementCheckError(
                "watcher state unreadable: repos, branches and prs must be objects"
            )
        try:
            tick = datetime.fromisoformat(state["last_tick"])
        except (TypeError, ValueError) as exc:
            raise PlacementCheckError(f"watcher state unreadable: {exc}") from exc
        if tick.tzinfo is None:
            raise PlacementCheckError("watcher state unreadable: last_tick is naive")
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
            raise PlacementCheckError(f"watcher state unreadable: {exc}") from exc
        return prs
