# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One timer tick of the ready limit (OMN-27100), run by the host installer's landing-ready-limit unit.

``--shadow`` decides and prints with no write; ``--settings <file>`` does the same with a settings document that is not
in the store yet. ``--probe`` exits 0 with one status line and reads nothing. Exit 0: the pass was decided and every
write was done. Exit 3: a read failed and nothing changed. Exit 1: a write was refused, and the next tick decides again.

Install step, once, after the settings record says ``act``: ``--label-draft <repository>#<number>``, repeated, gives the
label to drafts of ours that were made by hand, so the passes that follow bring them back by rank. It runs no pass.
Exit 1 then also means a named change was left without the label; the output says why.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from uuid import uuid4

from omnimarket.handlers.process_environment import process_environment
from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)
from omnimarket.models.landing_priority import ModelLandingPriority
from omnimarket.nodes.node_landing_ready_limit_effect.container.container_ready_limit import (
    LiveReadyLimitPorts,
    build_container,
)
from omnimarket.nodes.node_landing_ready_limit_effect.handlers.handler_landing_ready_limit import (
    HandlerLandingReadyLimit,
)
from omnimarket.nodes.node_landing_ready_limit_effect.models.model_ready_limit import (
    ModelReadyLimitRequest,
    ModelReadyLimitResult,
)


def exit_code(result: ModelReadyLimitResult, *, named: bool = False) -> int:
    if result.unread:
        return 3
    if named and any(plan.moved("leave") for plan in result.plans):
        return 1
    return 0 if all(write.done for write in result.writes) else 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_landing_ready_limit_effect", description=__doc__
    )
    parser.add_argument("--probe", action="store_true")
    parser.add_argument("--shadow", action="store_true")
    parser.add_argument("--settings", type=Path)
    parser.add_argument(
        "--label-draft",
        action="append",
        default=[],
        metavar="REPOSITORY#NUMBER",
        help="install step: give the label once to this draft of ours; runs no pass",
    )
    add_tick_arguments(parser)
    args = parser.parse_args(sys.argv[1:] if argv is None else argv)
    if args.probe:
        sys.stdout.write(json.dumps({"status": "probe_ok"}) + "\n")
        return 0
    settings = (
        ModelLandingPriority.model_validate_json(
            args.settings.read_text(encoding="utf-8")
        )
        if args.settings
        else None
    )
    handler = build_container(LiveReadyLimitPorts(process_environment())).get_service(
        HandlerLandingReadyLimit
    )
    result = handler.handle(
        ModelReadyLimitRequest(
            correlation_id=uuid4(),
            settings=settings,
            shadow=args.shadow,
            label_drafts=tuple(args.label_draft),
        )
    )
    code = exit_code(result, named=bool(args.label_draft))
    line = result.model_dump(mode="json")
    if not args.label_draft:
        write_tick_heartbeat(args.state_dir, code=code, line=line)
    sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
