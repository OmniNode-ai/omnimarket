# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the milestone a standup leads with: one JSON request on stdin, one JSON result on stdout.

The request is a ModelStandupMilestoneRequest (overlay path, board probe states, the ledger reading, the merged changes
by ticket, the pull request readings). The host's overlay roots and Linear key are taken from the environment unless the
request's ``env`` names them. Exit 0 with the result, or 2 for a request that is not valid JSON or not that shape.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

from pydantic import ValidationError

from omnimarket.nodes.node_standup_milestone_effect.container.container_standup_milestone_effect import (
    create_handler_standup_milestone,
)
from omnimarket.nodes.node_standup_milestone_effect.models import (
    ModelStandupMilestoneRequest,
)

ENV_KEYS = (
    "ONEX_SKILL_OVERLAY_ROOTS",
    "ONEX_STANDUP_MILESTONE_OVERLAY",
    "LINEAR_API_KEY",
)


def main(argv: list[str] | None = None) -> int:
    """Read the request from stdin, read the milestone, print the result as JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args(argv)
    try:
        raw = json.loads(sys.stdin.buffer.read().decode("utf-8") or "{}")
        given = ModelStandupMilestoneRequest.model_validate(raw)
    except (OSError, UnicodeError, ValueError, ValidationError) as error:
        sys.stderr.write(f"STANDUP-MILESTONE ERROR: cannot read the request: {error}\n")
        return 2
    env = {k: os.environ[k] for k in ENV_KEYS if k in os.environ} | given.env
    request = given.model_copy(update={"env": env})
    result = create_handler_standup_milestone().handle(request)
    sys.stdout.write(json.dumps(result.model_dump(mode="json")) + "\n")
    return 0
