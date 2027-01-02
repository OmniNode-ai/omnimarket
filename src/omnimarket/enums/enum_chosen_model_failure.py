# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Why one of the customer's chosen models gave no answer (OMN-28736)."""

from __future__ import annotations

from enum import StrEnum, unique

# The scored rule that names, on an answered task, the chosen models without an answer.
CHOSEN_MODELS_WITHOUT_ANSWER_RULE = "chosen_models_without_answer"


@unique
class EnumChosenModelFailure(StrEnum):
    """What the customer is told about one model they chose."""

    NOT_OFFERED = "not_offered"
    BUSY = "busy"
    OVER_ITS_LIMIT = "over_its_limit"
    NO_ANSWER_IN_TIME = "no_answer_in_time"
    TASK_TOO_LONG = "task_too_long"
    ANSWER_CUT = "answer_cut"
    REQUEST_REFUSED = "request_refused"
    KEY_REFUSED = "key_refused"
    ACCOUNT_REFUSED = "account_refused"
    NO_BALANCE = "no_balance"
    NO_USABLE_ANSWER = "no_usable_answer"
