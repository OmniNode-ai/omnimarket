"""CLI for ``node_dod_verify rebind-criteria`` (OMN-17372)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def rebind_criteria_main(argv: list[str]) -> int:
    """Rewrite a contract's acceptance ids from the live ticket's criteria (OMN-17372).

    Prints the edit; touches the file only with ``--write``. The ticket body is read
    through the tracker, or from ``--description-file`` for a recorded body.
    """
    import yaml

    from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
        rebind_contract,
    )
    from omnimarket.occ_contract_pin import criteria_by_label

    parser = argparse.ArgumentParser(
        prog=f"{sys.argv[0]} rebind-criteria",
        description="Rewrite a contract's acceptance ids from the live ticket.",
    )
    parser.add_argument("--ticket-id", required=True)
    parser.add_argument("--contract-path", type=Path, required=True)
    parser.add_argument("--description-file", type=Path, default=None)
    parser.add_argument("--write", action="store_true", default=False)
    args = parser.parse_args(argv)
    if args.description_file is not None:
        description: str = args.description_file.read_text(encoding="utf-8")
    else:
        from omnimarket.nodes.node_dod_verify.services.criteria_ticket_read import (
            TrackerCriteriaReader,
        )
        from omnimarket.nodes.node_dod_verify.services.evidence_collector import (
            _CONTRACT_PATH,
        )
        from omnimarket.nodes.node_dod_verify.services.linear_criteria_tracker import (
            linear_project_tracker,
        )

        read = TrackerCriteriaReader(
            lambda: linear_project_tracker(_CONTRACT_PATH)
        ).read(args.ticket_id)
        if read.description is None:
            sys.stderr.write(
                f"rebind-criteria: {args.ticket_id} unreadable: "
                f"{read.unavailable_reason}\n"
            )
            return 1
        description = read.description
    live = list(criteria_by_label(description))
    if not live:
        sys.stderr.write(
            f"rebind-criteria: {args.ticket_id} carries no labelled criteria; "
            "the contract is left as it is\n"
        )
        return 1
    contract = yaml.safe_load(args.contract_path.read_text(encoding="utf-8"))
    if not isinstance(contract, dict):
        sys.stderr.write("rebind-criteria: the contract is not a mapping\n")
        return 1
    rebound = rebind_contract(contract, description)
    sys.stdout.write(f"live ticket AC ids: {', '.join(live)}\n")
    if rebound == contract:
        sys.stdout.write("contract already carries the live ids\n")
        return 0
    if args.write:
        args.contract_path.write_text(
            yaml.safe_dump(rebound, sort_keys=False), encoding="utf-8"
        )
        sys.stdout.write(f"rewrote {args.contract_path}\n")
    else:
        sys.stdout.write(
            yaml.safe_dump(rebound.get("requirements"), sort_keys=False)
            + "rerun with --write to apply\n"
        )
    return 0
