# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""One scheduled pass of the host drift check over this host's declared limit units (OMN-28045).

The registry unit passes ``--omni-home`` and ``--state-dir`` and names this host in the variable
the node's contract declares at ``runtime.host_env``. The
pass reports limit findings only; clones and units are not declared here and are not judged. Exit 0 means the limits were
read, drifted or not (DRIFT lines in the unit's log and in ``last-run.json``). Exit 2 means something was not read, or the
host has no declaration.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path

import yaml

from omnimarket.handlers.handler_host_shell import HandlerHostShell
from omnimarket.models.model_host_profile import (
    EnumDriftKind,
    ModelHostDriftCheckRequest,
    ModelHostProfile,
)
from omnimarket.nodes.node_host_drift_check_effect.handlers.handler_host_drift_check import (
    HandlerHostDriftCheck,
)
from omnimarket.nodes.node_host_drift_check_effect.overlay import load_limit_units

CONTRACT_PATH = Path(__file__).with_name("contract.yaml")
EXIT_UNREAD = 2
LIMIT_KINDS = (
    EnumDriftKind.UNIT_LIMIT_DIFFERS,
    EnumDriftKind.MEASUREMENT_UNAVAILABLE,
)


def host_env() -> str:
    """The variable that names this host, as the node's contract declares it."""
    contract = yaml.safe_load(CONTRACT_PATH.read_text(encoding="utf-8"))
    return str(contract["runtime"]["host_env"])


def main(
    check: HandlerHostDriftCheck,
    argv: list[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--omni-home", dest="registry_root", type=Path, required=True)
    parser.add_argument("--state-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    env = os.environ if environ is None else environ
    host = env.get(host_env(), "").strip()
    declared = load_limit_units(env).hosts.get(host)
    if declared is None:
        code = EXIT_UNREAD
        lines = [f"REFUSED {host or '(no host named)'}: no limit unit declaration"]
    elif not declared:
        code = 0
        lines = [f"VERDICT {host}: NO_LIMIT_UNITS declared=0"]
    else:
        # The profile carries the limit units only; the fields a limit read never uses hold placeholders.
        profile = ModelHostProfile(
            host=host,
            registry_root=str(args.registry_root),
            python="python3",
            git_remote_template="{repo}",
            clones=(),
            limit_units=declared,
        )
        result = check.handle(ModelHostDriftCheckRequest(profile=profile))
        findings = [f for f in result.findings if f.kind in LIMIT_KINDS]
        unread = any(f.kind is EnumDriftKind.MEASUREMENT_UNAVAILABLE for f in findings)
        code = EXIT_UNREAD if unread else 0
        lines = [f"DRIFT {host} {f.kind.value} {f.subject}" for f in findings]
        verdict = "UNREAD" if unread else "DRIFTED" if findings else "IN_SYNC"
        lines.append(f"VERDICT {host}: {verdict} limit_units={len(declared)}")
    sys.stdout.write("".join(f"{line}\n" for line in lines))
    args.state_dir.mkdir(parents=True, exist_ok=True)
    (args.state_dir / "last-run.json").write_text(
        json.dumps(
            {
                "host": host,
                "ran_at": datetime.now(UTC).isoformat(),
                "exit_code": code,
                "lines": lines,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return code


if __name__ == "__main__":
    sys.exit(main(HandlerHostDriftCheck(HandlerHostShell())))
