# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Whether a refused call is worth asking again without what onex added to it.

onex adds the file tools, and the wish for an answer in parts. A server that cannot take
one of them can still answer without it. One that refuses the key, the model or the
balance gives the same refusal again (OMN-28736).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from omnimarket.handlers.provider_refusal_classification import provider_refusal_kind
from omnimarket.nodes.node_llm_delegation_call_effect.protocols.protocol_ask_again_without import (
    Added,
)

#: The statuses a server answers a request it cannot take with. 500 is llama.cpp's for
#: parts together with tools. Not every server says what it is that it cannot take.
_CANNOT_TAKE: Mapping[Added, tuple[int, ...]] = {
    "tools": (400, 404, 422),
    "parts": (400, 404, 405, 415, 422, 500, 501),
}
#: How a 404 says that what onex added is the reason.
_NAMES_IT: Mapping[Added, re.Pattern[str]] = {
    "tools": re.compile(r"(?<![a-z])tools?(?![a-z])|function[ _-]?call", re.IGNORECASE),
    "parts": re.compile(r"(?<![a-z])stream(?:s|ed|ing)?(?![a-z])", re.IGNORECASE),
}
#: How a 400 or 422 says in plain words that there is no such model.
_NO_SUCH_MODEL = re.compile(
    r"\bmodel not exist|\b(?:invalid|unknown) model\b|not a valid model"
    r"|\bmodel\b[^.\n]{0,120}\b(?:does not exist|not found)",
    re.IGNORECASE,
)


class HandlerAskAgainWithout:
    """Tells a refusal of what onex added from one of the key, the model or the balance."""

    def handle(self, refused: object, payload: Mapping[str, Any], added: Added) -> bool:
        """Whether ``payload`` without ``added`` can get another answer.

        ``refused`` is the server's reply, or the error that carries it.
        A 404 must name it, because that is also how a provider refuses a model. The
        model's own name does not count: it can have "tool" in it.
        """
        reply = getattr(refused, "response", refused)
        status = getattr(reply, "status_code", None)
        if status not in _CANNOT_TAKE[added]:
            return False
        said = getattr(reply, "text", None) or ""
        # A 422 is read as the 400 that most providers send for the same thing.
        kind = provider_refusal_kind(400 if status == 422 else status, said)
        if kind in ("bad_key", "not_offered", "billing"):
            return False
        model = str(payload.get("model") or "")
        short = model.rsplit("/", 1)[-1]
        for name in (model, short, short.partition(":")[0]):
            if name:
                said = re.sub(re.escape(name), "", said, flags=re.IGNORECASE)
        if _NAMES_IT[added].search(said):
            return True
        if status == 404:
            return False
        return not (status in (400, 422) and _NO_SUCH_MODEL.search(said))


__all__ = ["HandlerAskAgainWithout"]
