# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the milestone a standup leads with: one JSON request on stdin, one JSON result on stdout.

The request is a ModelStandupMilestoneRequest (overlay path, board probe states, the ledger reading, the merged changes
by ticket, the pull request readings). The host's overlay roots and Linear key are taken from the environment unless the
request's ``env`` names them, and so are the settings store's ``ONEX_SETTINGS_STORE_*`` inputs, so a process that names
its store by inputs alone reads the P0 list from it. Exit 0 with the result, or 2 for a request that is not valid JSON or not that shape.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping

from pydantic import ValidationError

from omnimarket.handlers.process_environment import process_environment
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
# Every store kind declares its own inputs and secrets under this prefix, so the prefix is passed, not a list of them.
STORE_INPUT_PREFIX = "ONEX_SETTINGS_STORE_"


def inherited_env(environ: Mapping[str, str]) -> dict[str, str]:
    """The variables of ``environ`` the milestone read takes from its process."""
    return {
        name: value
        for name, value in environ.items()
        if name in ENV_KEYS or name.startswith(STORE_INPUT_PREFIX)
    }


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
    env = inherited_env(process_environment()) | given.env
    request = given.model_copy(update={"env": env})
    result = create_handler_standup_milestone().handle(request)
    sys.stdout.write(json.dumps(result.model_dump(mode="json")) + "\n")
    return 0
