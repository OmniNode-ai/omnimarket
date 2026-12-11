"""Subcommand dispatch for ``python -m omnimarket.nodes.node_dod_verify``."""

from __future__ import annotations


def run_subcommand(argv: list[str]) -> int | None:
    """Run the subcommand ``argv`` names; None when it names none."""
    if len(argv) < 2:
        return None
    if argv[1] == "occ-difference":
        from omnimarket.nodes.node_dod_verify.services.occ_difference_cli import (
            occ_difference_main,
        )

        occ_difference_main()
        return 0
    if argv[1] == "rebind-criteria":
        from omnimarket.nodes.node_dod_verify.services.rebind_criteria_cli import (
            rebind_criteria_main,
        )

        return rebind_criteria_main(argv[2:])
    return None
