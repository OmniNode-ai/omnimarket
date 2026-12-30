# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The one act a queued order's ``allows: <act> on <target>`` line names as an exception to its rules (OMN-22990).

``ModelQueueAllowedAct.model_validate(brief)`` reads the order's own words: not a fenced example, not a quoted line and
not the paragraph an earlier lane's end left. What may never be excepted is a limit of the field, so it does not read.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, model_validator

from omnimarket.nodes.node_lab_fill_temporal_effect.handlers.gone_pr import unfenced

_ALLOWS_LINE = re.compile(r"^[ \t]*allows:(.*)$", re.MULTILINE)
_ALLOWS_FORM = re.compile(r"\S.*?[ \t]+on[ \t]+\S.*")
#: What no order may except: production, staging, cloud, a merge, a check (hook, gate, guard) or a secret.
_NEVER_ALLOWED = re.compile(
    r"(?<![a-z])(?:prod|production|prd|staging|stage|stg|cloud|aws|(?:auto)?merg(?:e|es|ed|ing)|arm(?:s|ed|ing)?"
    r"|check(?:s|ed|ing)?|hooks?|gates?|guards?|secrets?|credentials?|tokens?|passwords?)(?![a-z])",
    re.IGNORECASE,
)
#: The words the queue store opens an earlier lane's end paragraph with.
_EARLIER_END = "\n\nPrevious end of this lane"


class ModelQueueAllowedAct(BaseModel):
    """``<act> on <target>`` of an order's ``allows:`` line; empty for an order with none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    act: str = ""

    @model_validator(mode="before")
    @classmethod
    def _read_the_order(cls, brief: object) -> object:
        own = unfenced(str(brief).partition(_EARLIER_END)[0])
        said = [found.strip() for found in _ALLOWS_LINE.findall(own)]
        if len(said) > 1:
            raise ValueError(
                f"ALLOWS-REFUSED the order carries {len(said)} allows: lines and takes one; fix: keep one"
            )
        for line in said:
            if never := _NEVER_ALLOWED.search(line):
                raise ValueError(
                    f"ALLOWS-REFUSED `allows: {line}` names {never[0]}: production, staging, cloud, a merge, a check "
                    "and a secret are never an exception; fix: take the allows: line off"
                )
            if not _ALLOWS_FORM.fullmatch(line):
                raise ValueError(
                    f"ALLOWS-REFUSED `allows: {line}` is not `allows: <act> on <target>`; fix: name both"
                )
        return {"act": said[0] if said else ""}


__all__ = ["ModelQueueAllowedAct"]
