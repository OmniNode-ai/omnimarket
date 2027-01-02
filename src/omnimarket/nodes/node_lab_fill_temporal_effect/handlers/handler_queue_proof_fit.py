# SPDX-FileCopyrightText: 2027 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Distinguish unreadable, missing and unknown proves labels without reading a live ticket."""

from __future__ import annotations

import re

from omnimarket.nodes.node_lab_fill_temporal_effect.models.model_queue_proof_fit import (
    ModelQueueProofFit,
    ModelQueueProofFitRequest,
)

_PROVES_OPEN = re.compile(
    r"^[ \t]*[-*]?[ \t]*proves:",
    re.MULTILINE | re.IGNORECASE,
)


class HandlerQueueProofFit:
    def handle(self, request: ModelQueueProofFitRequest) -> ModelQueueProofFit:
        named, known, quote = request.named, request.known, request.quote
        if not named:
            own = request.own_lines
            unreadable = [
                line.strip()
                for line in own.splitlines()
                if _PROVES_OPEN.match(line) and not request.proves_line.match(line)
            ]
            if unreadable:
                quoted = ", ".join(f"`{line}`" for line in unreadable)
                why = (
                    f"{quoted} could not be read (only labels follow the colon, separated by commas or spaces, "
                    f"as `proves: AC1, AC2`), and it carries no `appends-criterion:` line with the verb named"
                )
            else:
                why = "it carries no `proves:` line and no `appends-criterion:` line with the verb named"
        elif stray := [label for label in dict.fromkeys(named) if label not in known]:
            why = f"`proves:` names {', '.join(stray)}, not a label of the quote ({', '.join(quote) or 'none'})"
        else:
            return ModelQueueProofFit()
        return ModelQueueProofFit(
            refusal=(
                f"CRITERIA-FIT {request.ticket} lists no criterion this change is shown to prove: {why}; fix: add `proves: AC<n>` "
                f"with a quoted label this change proves, or order the first step `{request.append_verb} {request.ticket} --label ACn "
                "--line-file <f>` for the criterion this change proves and declare `appends-criterion: ACn`, or choose a "
                "ticket that lists one"
            )
        )
