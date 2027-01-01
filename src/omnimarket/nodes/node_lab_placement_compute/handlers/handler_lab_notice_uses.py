# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Handler of the operation notice_uses of node_lab_placement_compute."""

from __future__ import annotations

from omnimarket.models.model_lab_notice_uses import (
    ModelLabNotice,
    ModelLabNoticeUsesAnswer,
    ModelLabNoticeUsesRequest,
    ModelLabNoticeUsesResult,
)


class HandlerLabNoticeUses:
    """Handler of the node."""

    def handle(
        self,
        request: ModelLabNoticeUsesRequest,
    ) -> ModelLabNoticeUsesResult:
        notice_uses_value = notice_uses(
            own_lane=request.own_lane,
            wait_asked=request.wait_asked,
            notices=request.notices,
        )
        return ModelLabNoticeUsesResult(
            notice_uses=notice_uses_value,
        )


def notice_uses(
    own_lane: str | None,
    wait_asked: bool,
    notices: tuple[ModelLabNotice, ...],
) -> ModelLabNoticeUsesAnswer:
    """Which capacity notices a lab caller may use, and whether it may wait. own_lane is the bus lane of the caller, or None. notices are given in any order; uses holds exactly one value per notice, in the same order. When own_lane is None, or is the empty text, or holds only spaces: every value of uses is True, whatever the notices say, and wait_allowed is False. The rules below hold for every other own_lane. The bus-lane words of a notice are the words of its tools that begin with "bus-lane:". A notice is OWN when it has exactly one bus-lane word and that word is "bus-lane:" followed by own_lane and nothing more. A notice is FOREIGN when it is not OWN and has at least one bus-lane word. A notice is UNMARKED when it has no bus-lane word. wait_allowed is True exactly when wait_asked is True and at least one notice of notices is OWN. The value of uses for a notice is: True for an OWN notice; False for a FOREIGN notice; for an UNMARKED notice True only when wait_allowed is False and no OWN notice of notices has the same host, and False otherwise. The order of the notices and the order of the words inside tools change nothing."""
    if own_lane is None or not own_lane.strip():
        return ModelLabNoticeUsesAnswer(
            uses=tuple(True for _ in notices),
            wait_allowed=False,
        )
    target = f"bus-lane:{own_lane}"
    classifications = []
    for notice in notices:
        bus_lane_words = [tool for tool in notice.tools if tool.startswith("bus-lane:")]
        is_own = len(bus_lane_words) == 1 and bus_lane_words[0] == target
        classifications.append((is_own, len(bus_lane_words) > 0))
    has_own = any(is_own for is_own, _ in classifications)
    wait_allowed = bool(wait_asked and has_own)
    own_hosts = {
        notice.host
        for notice, (is_own, _) in zip(notices, classifications, strict=False)
        if is_own
    }
    uses = []
    for notice, (is_own, has_bus_lane) in zip(notices, classifications, strict=False):
        if is_own:
            uses.append(True)
        elif has_bus_lane:
            uses.append(False)
        else:
            uses.append(not wait_allowed and notice.host not in own_hosts)
    return ModelLabNoticeUsesAnswer(
        uses=tuple(uses),
        wait_allowed=wait_allowed,
    )
