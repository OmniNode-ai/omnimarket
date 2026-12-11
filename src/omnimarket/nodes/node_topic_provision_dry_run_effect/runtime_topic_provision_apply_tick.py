# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Registry module tick main for the topic provision apply (OMN-19998).

    python -m omnimarket.nodes.node_topic_provision_dry_run_effect.runtime_topic_provision_apply_tick --omni-home <root> --state-dir <dir>

The host installer renders every ``registry_module_tick`` unit as that command. One pass runs the node's own ``--apply`` (it
creates each declared topic the broker does not hold; an existing topic is accepted, so a second pass creates nothing), so a new
contract topic appears on the lane with no hand run. ``--probe`` exits 0 after one status line without an overlay read, a broker
call or a file write. Exit 0: the apply ran. 3: the apply raised (a broker refusal among them); the heartbeat names the error.
"""

from __future__ import annotations

import argparse
import json
import sys

from omnimarket.handlers.tick_unit_arguments import (
    add_tick_arguments,
    write_tick_heartbeat,
)

PROBE_FLAG = "--probe"
PROBE_STATUS = "probe_ok"
EXIT_OK, EXIT_UNDONE = 0, 3


def run_apply(argv: list[str]) -> int:
    """The node's own entry point; imported here so the probe loads no broker client."""
    from omnimarket.nodes.node_topic_provision_dry_run_effect.runtime_topic_provision_dry_run import (
        main as apply_main,
    )

    return apply_main(argv)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="omnimarket.nodes.node_topic_provision_dry_run_effect.runtime_topic_provision_apply_tick",
        description="One pass of the topic provision apply",
    )
    parser.add_argument(
        PROBE_FLAG,
        action="store_true",
        help="Start check: exit 0 and print one status line without an overlay read or a write",
    )
    add_tick_arguments(parser)
    args = parser.parse_args(argv)
    if args.probe:
        sys.stdout.write(json.dumps({"status": PROBE_STATUS}, sort_keys=True) + "\n")
        return EXIT_OK
    try:
        run_apply(["--apply"])
    except Exception as exc:  # the heartbeat must record any refusal the apply raises
        line: dict[str, object] = {
            "status": "undone",
            "error": f"{type(exc).__name__}: {exc}",
        }
        write_tick_heartbeat(args.state_dir, code=EXIT_UNDONE, line=line)
        sys.stdout.write(json.dumps(line, sort_keys=True) + "\n")
        return EXIT_UNDONE
    write_tick_heartbeat(args.state_dir, code=EXIT_OK, line={"status": "ok"})
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
