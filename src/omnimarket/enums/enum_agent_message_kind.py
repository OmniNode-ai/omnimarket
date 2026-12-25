# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The closed set of agent message kinds."""

from __future__ import annotations

from enum import StrEnum


class EnumAgentMessageKind(StrEnum):
    """What a message is: a plain message, a question that wants an answer, the answer, or a notice that wants none.

    ``retract`` and ``upvote`` reference a target message id: a retract hides the target from readers (only the
    target's own sender may retract), an upvote adds one vote from its sender to the target.
    """

    MESSAGE = "message"
    QUESTION = "question"
    ANSWER = "answer"
    NOTICE = "notice"
    RETRACT = "retract"
    UPVOTE = "upvote"


#: The kinds that reference another message through ``target_message_id``.
TARGETED_KINDS: frozenset[EnumAgentMessageKind] = frozenset(
    {EnumAgentMessageKind.RETRACT, EnumAgentMessageKind.UPVOTE}
)
