# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Typed input and output of the blocked-green-head classes (OMN-19998).

Frozen dataclasses, not pydantic: the controller that calls the handler also runs in the offline suites, where only
the standard library is installed.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ModelLandingBlockedHeadRequest:
    ci: Mapping[
        str, Any
    ]  # the PR watcher's CI record (sha, verdict, red, pending, runs, cancelled, detail)
    head: str  # the PR's live head
    required: (
        tuple[str, ...] | None
    )  # the base's required contexts; None: unread, so nothing is named
    merge_state: str = ""  # GitHub's mergeStateStatus of the head; ``absent`` needs BLOCKED, ``unrequired`` UNSTABLE
    now: str = ""  # the tick's stamp, %Y-%m-%dT%H:%M:%SZ; ``absent`` needs the head settled before it


@dataclass(frozen=True)
class ModelLandingBlockedHeadResult:
    absent: tuple[
        str, ...
    ] = ()  # required contexts with no copy on the settled head, sorted
    cancelled: tuple[
        str, ...
    ] = ()  # job ids of required contexts whose only copy was cancelled
    unrequired: tuple[
        str, ...
    ] = ()  # cancelled names no required context is, on an UNSTABLE green head, sorted
