# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What a new lane start passes to the pool's ``resolve`` when account steering is switched on (OMN-23636).

The lane start draws its engine login from the host's token pool. With the overlay's ``steering.enabled``
off (how it ships) this handler answers ``None`` and the draw is what it was. Switched on, it

* asks the usage verdict for the labels close to their limit, by running the command the overlay names
  (``steering.verdict_argv``), which prints the verdict node's result as JSON, and reading that result's
  ``drain_labels``;
* counts the lanes running under each label from the open CLAIM rows of the ledger that name their login
  (a ``login=<label>`` cell) and are no older than the overlay's bound.

The pool's own ``resolve`` also reads the usage notices the workers on its host received (OMN-23607):
each file under ``steering.notice_stream_globs`` changed within the verdict's reading age, the label from
the pool status line that opens it and the ``rate_limit_event`` lines the engine printed. The verdict
node judges them, and ``resolve`` stays off a label judged drain or limited while another is usable.

A verdict that cannot be had (the command fails, times out or prints something else) steers nothing: the
start goes ahead with an empty drain list and says why. A missing verdict never blocks a lane; the lane cap,
which the pool holds the counts against, is what refuses one. Labels only pass through here, never a token.

The count is a reading, not a reservation: two starts that count at the same moment both see the same
number, so the cap can be passed by the number of starts that draw together, and a lane that outlives the
age bound without a closing row is no longer counted. The cap bounds a pile-up; it is not an exact limit.
"""

from __future__ import annotations

import glob
import json
import os
import re
import subprocess
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from omnimarket.handlers.ledger_rows_via_node import (
    read_ledger_rows_range_via_node,
)
from omnimarket.handlers.node_overlay_reader import (
    NodeOverlayError,
    find_node_overlay,
    load_structured_overlay,
)
from omnimarket.models.engine_login import (
    LABEL_PATTERN,
    ModelEngineLoginLaneCount,
    ModelEngineLoginStayOff,
    ModelEngineLoginSteer,
    ModelEngineLoginUsageNotice,
    ModelEngineLoginUsageNoticeQuery,
    ModelEngineLoginUsageNoticeSet,
)
from omnimarket.nodes.node_claude_token_pool_effect.models.model_claude_token_rotation import (
    ModelRotationOverlay,
    ModelRotationSteering,
)
from omnimarket.nodes.node_claude_token_pool_effect.protocols.protocol_pool_usage_notices import (
    ProtocolPoolNoticeVerdict,
)

NODE_NAME = "node_claude_token_pool_effect"
_LABEL = re.compile(LABEL_PATTERN)
_ROW_TIME = "%Y-%m-%dT%H:%M:%SZ"
#: The pool's status line a lane start writes at the head of its worker's stream.
_DRAWN = re.compile(r"^claude-pool .*\slabel=(" + LABEL_PATTERN[1:-1] + r")(?:\s|$)")
_NOTICE_PREFIX = '{"type":"rate_limit_event"'
_WINDOWS = ("five_hour", "seven_day")

#: Runs the verdict command: the argv and its deadline in, the exit code and stdout back.
VerdictRunner = Callable[[Sequence[str], float], tuple[int, str]]


class ModelPoolDrainAnswer(BaseModel):
    """The one field this side reads from the usage verdict node's result.

    The name and the element type are the verdict node's ``ModelPoolUsageResult.drain_labels``; the
    seam test fails when either side moves. Every other field of the result is the verdict's own.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    drain_labels: tuple[str, ...]


class _ModelNoticeWindow(BaseModel):
    """One window of the engine's ``rate_limit_info``; only the fields read here."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    status: str = ""
    utilization: float | None = None
    resets_at: float | None = Field(default=None, alias="resetsAt")


class _ModelNoticeInfo(_ModelNoticeWindow):
    window: str = Field(default="", alias="rateLimitType")
    windows: dict[str, _ModelNoticeWindow] = Field(
        default_factory=dict, alias="unifiedWindows"
    )


class _ModelNoticeEvent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")

    info: _ModelNoticeInfo = Field(alias="rate_limit_info")
    written_at: AwareDatetime


def _notices_of(label: str, line: str) -> list[ModelEngineLoginUsageNotice]:
    """The windows one stream line reports; a line that is not a whole notice reports none."""
    try:
        event = _ModelNoticeEvent.model_validate_json(line)
    except ValidationError:
        return []
    windows: dict[str, _ModelNoticeWindow] = dict(event.info.windows)
    windows.setdefault(event.info.window, event.info)
    found: list[ModelEngineLoginUsageNotice] = []
    for name in _WINDOWS:
        reading = windows.get(name)
        if reading is None:
            continue
        # A rejected window is at its limit whether or not the engine printed how much is used.
        used = 1.0 if reading.status == "rejected" else reading.utilization
        if used is None:
            continue
        try:
            found.append(
                ModelEngineLoginUsageNotice(
                    label=label,
                    window=name,
                    utilization=used,
                    resets_at=None
                    if reading.resets_at is None
                    else datetime.fromtimestamp(reading.resets_at, UTC),
                    written_at=event.written_at,
                )
            )
        except (ValueError, OverflowError, OSError):
            continue
    return found


def read_usage_notices(
    stream_globs: Sequence[str], *, changed_since: datetime
) -> tuple[ModelEngineLoginUsageNotice, ...]:
    """The notices in the worker streams changed since then. Only the label and the usage numbers are kept."""
    found: list[ModelEngineLoginUsageNotice] = []
    for pattern in stream_globs:
        for path in glob.glob(pattern):
            try:
                if os.path.getmtime(path) < changed_since.timestamp():
                    continue
                with open(path, encoding="utf-8", errors="replace") as stream:
                    label = ""
                    for line in stream:
                        if not label:
                            # The status line precedes the first event; none before it, none drawn.
                            if line.startswith("{"):
                                break
                            drawn = _DRAWN.match(line)
                            label = drawn.group(1) if drawn else ""
                        elif line.startswith(_NOTICE_PREFIX):
                            found.extend(_notices_of(label, line))
            except OSError:
                continue
    return tuple(found)


def run_verdict_command(argv: Sequence[str], timeout: float) -> tuple[int, str]:
    """Run the overlay's verdict command; a command that cannot run or does not end answers a failure."""
    try:
        done = subprocess.run(
            list(argv), capture_output=True, text=True, timeout=timeout, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as failed:
        return 127, type(failed).__name__
    return done.returncode, done.stdout


def count_open_lanes(
    ledger_text: str, *, now: datetime, max_age_seconds: int
) -> tuple[ModelEngineLoginLaneCount, ...]:
    """The lanes running under each label: open CLAIM rows that name a login and are within the bound.

    A lane is open while its latest CLAIM has no TERMINAL after it. A CLAIM with no ``login=`` cell, or
    ``login=none``, started on no pool label and counts under none. A CLAIM older than the bound is a
    lane that ended without its closing row, and is not counted.
    """
    open_logins: dict[str, tuple[str, str]] = {}
    for line in ledger_text.splitlines():
        cells = [cell.strip() for cell in line.split("|")]
        if len(cells) < 3 or cells[1] not in ("CLAIM", "TERMINAL"):
            continue
        lane = next((c[5:] for c in cells[2:] if c.startswith("lane=")), "")
        if not lane:
            continue
        if cells[1] == "TERMINAL":
            open_logins.pop(lane, None)
            continue
        login = next((c[6:] for c in cells[2:] if c.startswith("login=")), "")
        open_logins[lane] = (cells[0], login)
    counts: Counter[str] = Counter()
    for stamp, login in open_logins.values():
        if not _LABEL.match(login) or login == "none":
            continue
        try:
            claimed = datetime.strptime(stamp, _ROW_TIME).replace(tzinfo=UTC)
        except ValueError:
            continue
        if (now - claimed).total_seconds() <= max_age_seconds:
            counts[login] += 1
    return tuple(
        ModelEngineLoginLaneCount(label=label, lanes=lanes)
        for label, lanes in sorted(counts.items())
    )


class HandlerPoolSteering:
    """Answer the steer of one lane start, or ``None`` when steering is off."""

    def __init__(
        self,
        *,
        steering: ModelRotationSteering | None = None,
        rows_reader: Callable[..., tuple[str, ...]] | None = None,
        run: VerdictRunner = run_verdict_command,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._steering = steering
        self._rows_reader = rows_reader or read_ledger_rows_range_via_node
        self._run = run
        self._now = now

    def handle(self) -> ModelEngineLoginSteer | None:
        steering = self._steering
        if steering is None or not steering.enabled:
            return None
        # The runtime boot builds this handler with no arguments (the contract binds it to the node), so an
        # instance with no ledger is steering off, never a guess at a ledger.
        # The overlay model refuses an enabled block without these; the checks keep the types honest.
        if (
            steering.verdict_timeout_seconds is None
            or steering.open_claim_max_age_seconds is None
        ):
            return None
        drain, detail = self._drain_labels(
            steering.verdict_argv, steering.verdict_timeout_seconds
        )
        moment = self._now()
        # A reader that does not answer raises LedgerRowsUnreadableError (OMN-28261).
        ledger_text = "\n".join(
            self._rows_reader(
                "claude-pool-steering",
                moment - timedelta(seconds=steering.open_claim_max_age_seconds),
                kinds=("CLAIM", "TERMINAL"),
            )
        )
        return ModelEngineLoginSteer(
            drain_labels=drain,
            lane_counts=count_open_lanes(
                ledger_text,
                now=self._now(),
                max_age_seconds=steering.open_claim_max_age_seconds,
            ),
            detail=detail,
        )

    def _drain_labels(
        self, argv: Sequence[str], timeout: float
    ) -> tuple[tuple[str, ...], str]:
        code, out = self._run(argv, timeout)
        if code != 0:
            return (), f"verdict unavailable: the verdict command ended {code}"
        try:
            answer = ModelPoolDrainAnswer.model_validate(json.loads(out))
        except (ValueError, ValidationError) as bad:
            return (), f"verdict unavailable: {type(bad).__name__} reading its result"
        strangers = [label for label in answer.drain_labels if not _LABEL.match(label)]
        if strangers:
            return (
                (),
                f"verdict unavailable: {len(strangers)} drain label(s) are not pool labels",
            )
        return answer.drain_labels, ""


class HandlerPoolUsageNotices:
    """The labels ``resolve`` stays off because a worker on this host was warned about them (OMN-23607).

    Off unless ``steering.enabled`` is true and names the stream files.
    """

    def __init__(
        self,
        *,
        verdict: ProtocolPoolNoticeVerdict,
        steering: ModelRotationSteering | None = None,
    ) -> None:
        self._verdict = verdict
        self._steering = steering

    def _declared_steering(self) -> ModelRotationSteering | None:
        if self._steering is not None:
            return self._steering
        try:
            if find_node_overlay(NODE_NAME) is None:
                return None
            return load_structured_overlay(NODE_NAME, ModelRotationOverlay).steering
        except (NodeOverlayError, ValidationError, OSError):
            return None

    def handle(
        self, request: ModelEngineLoginUsageNoticeQuery
    ) -> ModelEngineLoginStayOff:
        verdict = self._verdict
        steering = self._declared_steering()
        if steering is None or not steering.enabled or not steering.notice_stream_globs:
            return ModelEngineLoginStayOff()
        age = verdict.reading_age_seconds()
        if age is None:
            return ModelEngineLoginStayOff()
        notices = read_usage_notices(
            steering.notice_stream_globs,
            changed_since=request.now - timedelta(seconds=age),
        )
        return verdict.handle(
            ModelEngineLoginUsageNoticeSet(now=request.now, notices=notices)
        )


def read_lane_cap() -> tuple[int | None, bool]:
    """The overlay's lanes-per-label cap and whether the overlay holding it was read.

    A host with no readable pool overlay (none under its roots, or one that does not validate) answers
    ``(None, False)``: ``resolve`` then refuses a caller that passed lane counts to be capped
    (``lane_cap_unread``), and serves a caller that passed none as it always has. A cap is never guessed.
    """
    try:
        if find_node_overlay(NODE_NAME) is None:
            return None, False
        steering = load_structured_overlay(NODE_NAME, ModelRotationOverlay).steering
    except (NodeOverlayError, ValidationError, OSError):
        return None, False
    return (steering.max_lanes_per_label if steering is not None else None), True


def lane_start_steer() -> Callable[[], ModelEngineLoginSteer | None]:
    """The steer the lane start asks at its login draw, read from the deployed overlay at each ask.

    No pool overlay under the roots, or one that does not validate, is steering off: the draw is what
    it was before this block existed. The overlays repository's own check loads the overlay through the
    model, so a malformed one is refused there and never here in the middle of a lane start.
    """

    def steer() -> ModelEngineLoginSteer | None:
        try:
            if find_node_overlay(NODE_NAME) is None:
                return None
            overlay = load_structured_overlay(NODE_NAME, ModelRotationOverlay)
        except (NodeOverlayError, ValidationError, OSError):
            return None
        return HandlerPoolSteering(steering=overlay.steering).handle()

    return steer


__all__ = [
    "HandlerPoolSteering",
    "HandlerPoolUsageNotices",
    "ModelPoolDrainAnswer",
    "VerdictRunner",
    "count_open_lanes",
    "lane_start_steer",
    "read_lane_cap",
    "read_usage_notices",
    "run_verdict_command",
]
