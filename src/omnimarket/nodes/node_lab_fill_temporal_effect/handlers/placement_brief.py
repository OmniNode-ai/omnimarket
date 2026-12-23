# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Send each eligible queue brief to the placement checker with pinned PR facts."""

from __future__ import annotations

import json
import re
import shlex
import subprocess
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import named_prs
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.lane_queue import (
    ModelLaneQueueLine,
)
from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.queue_intake import (
    WATCHER_STATE_ENV,
    OpenChanges,
    open_changes_from_snapshot,
)

PlacementCheck = Callable[[ModelLaneQueueLine], tuple[str, ...]]
_UNREAD = "placement check unavailable; fix: refresh the watcher and check the configured placement reader"


class PlacementInputError(Exception):
    """A reader outage stops the batch before any line can be charged a refusal."""


class ModelPlacementRefusal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    check: str = Field(min_length=1)
    message: str = Field(min_length=1)


class ModelPlacementUnknown(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    check: str = Field(min_length=1)
    missing: str = Field(min_length=1)


class ModelPlacementReply(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    verdict: Literal["clear", "refused", "unknown"]
    refusals: tuple[ModelPlacementRefusal, ...]
    unknowns: tuple[ModelPlacementUnknown, ...]
    warnings: tuple[str, ...] = ()

    def problems(self, code: int) -> tuple[str, ...]:
        if self.refusals:
            if (code, self.verdict) == (2, "refused"):
                return tuple(item.message for item in self.refusals)
        elif self.unknowns:
            if (code, self.verdict) == (3, "unknown"):
                return tuple(
                    f"placement {item.check} unresolved; fix: supply {item.missing}"
                    for item in self.unknowns
                )
        elif (code, self.verdict) == (0, "clear"):
            return ()
        raise PlacementInputError(_UNREAD)


def _files(clone: Path, base: str, head: str, timeout: int) -> list[str] | None:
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


def _snapshot(
    state: Mapping[str, Any], repo: str, root: Path, timeout: int
) -> dict[str, Any]:
    if not re.fullmatch(r"[\w-][\w.-]*", repo):
        raise ValueError("invalid repository")
    branch = state["repos"][repo]["default_branch"]
    revision = state["branches"][f"{repo}@{branch}"]["sha"]
    if not re.fullmatch("[0-9a-f]{40}", revision):
        raise ValueError("missing revision")
    prs = []
    for key, record in state["prs"].items():
        if not key.startswith(repo + "#"):
            continue
        facts = record["facts"]
        if facts["repo"] != repo or facts["state"] not in {"OPEN", "CLOSED", "MERGED"}:
            raise ValueError("inconsistent watcher facts")
        if facts["state"] != "OPEN":
            continue
        base = state["branches"].get(f"{repo}@{facts['base']}", {}).get("sha", "")
        paths = _files(root / repo, base, facts["head_sha"], timeout)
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
    return {
        "repository": repo,
        "roots": [str(root)],
        "revision": revision,
        "pull_requests": prs,
    }


def queue_load_readers(
    config: Mapping[str, Any],
    env: Mapping[str, str],
    now: Callable[[], datetime],
    *,
    defer_unknown: bool = False,
) -> tuple[OpenChanges, PlacementCheck]:
    """Resolve the watcher once for the local PR check and the placement provider."""
    route = config["placement_check"]
    pr = config["pr_state"]
    command_env = str(route["command_env"])
    try:
        argv = shlex.split(env.get(command_env, ""))
        if not argv:
            raise PlacementInputError(
                f"placement check unavailable; fix: configure {command_env}"
            )
        state = json.loads(
            Path(
                env.get(WATCHER_STATE_ENV, "").strip() or pr["watcher_state"]
            ).read_text()
        )
        tick = datetime.fromisoformat(state["last_tick"])
        if not isinstance(state.get("operator"), str) or not state["operator"].strip():
            raise PlacementInputError(_UNREAD)
        if tick.tzinfo is None or any(
            not isinstance(state.get(key), dict) for key in ("repos", "branches", "prs")
        ):
            raise PlacementInputError(_UNREAD)
        if any(
            not isinstance(record, dict) or not isinstance(record.get("facts"), dict)
            for record in state["prs"].values()
        ):
            raise PlacementInputError(_UNREAD)
    except (KeyError, OSError, TypeError, ValueError):
        raise PlacementInputError(_UNREAD) from None

    @cache
    def snapshot(repo: str) -> dict[str, Any]:
        return _snapshot(
            state, repo, Path(pr["clone_root"]), int(pr["git_timeout_seconds"])
        )

    def check(line: ModelLaneQueueLine) -> tuple[str, ...]:
        try:
            facts = snapshot(line.repo)
            as_of = now().astimezone(UTC)
            age = (as_of - tick).total_seconds()
            if age < 0:
                raise PlacementInputError(_UNREAD)
            request = dict(
                **facts,
                ticket=line.ticket,
                brief=line.brief,
                claim_prs=named_prs(line.pr, ""),
                as_of=as_of.strftime("%Y-%m-%dT%H:%M:%SZ"),
                state_age_s=int(age),
            )
        except (AttributeError, KeyError, TypeError, ValueError):
            if defer_unknown:
                raise PlacementInputError(_UNREAD) from None
            return (_UNREAD,)
        try:
            result = subprocess.run(
                argv,
                input=json.dumps(request),
                capture_output=True,
                text=True,
                check=False,
                timeout=int(route["timeout_seconds"]),
            )
            reply = ModelPlacementReply.model_validate_json(result.stdout)
        except (OSError, ValueError, subprocess.SubprocessError):
            raise PlacementInputError(_UNREAD) from None
        problems = reply.problems(result.returncode)
        # Generated follow-ups are settled even on refusal. Missing facts must remain retryable.
        if defer_unknown and reply.verdict == "unknown":
            raise PlacementInputError("; ".join(problems))
        return problems

    return open_changes_from_snapshot(state), check
