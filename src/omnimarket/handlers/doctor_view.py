# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""onex's own ``doctor`` and ``health`` (OMN-26620 AC195).

Both run omnibase_core's command and read its ``--json``, so the checks, and the JSON and
exit code of ``onex doctor``, stay the command's own. The page says what needs fixing,
then what works; the checks with no result are one line until ``--verbose``.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import shutil
import sys
from collections.abc import Iterable, Mapping
from typing import Any, Final

import click

from omnimarket.handlers.cli_failure import say

__all__ = ["with_own_checks"]

_FAILING: Final = ("unhealthy", "degraded")
_NEVER_CUT: Final = 10_000


def with_own_checks(core: click.Group) -> click.Group:
    """omnibase_core's commands, with onex's own ``doctor`` and ``health`` among them.

    Other programs share ``core``, so it stays as it was: a command that this group
    loads moves between tables of its own.
    """
    group = copy.copy(core)
    for name, value in vars(core).items():
        if isinstance(value, dict):
            setattr(group, name, dict(value))
    group.add_command(_doctor)
    group.add_command(_health)
    return group


def _run(command: click.Command, *args: str, verbose: bool = False) -> int:
    """Run one of omnibase_core's commands as it is; its exit code."""
    ended = command.main(
        list(args),
        prog_name=f"onex {command.name}",
        standalone_mode=False,
        obj={"verbose": verbose},
    )
    return int(ended or 0)


def _report(command: click.Command, *args: str) -> tuple[int, dict[str, Any]]:
    """Its exit code, and what it reports with ``--json``."""
    with contextlib.redirect_stdout(io.StringIO()) as said:
        code = _run(command, "--json", *args)
    report: dict[str, Any] = json.loads(said.getvalue())
    return code, report


@click.command("doctor")
@click.option(
    "-v", "--verbose", is_flag=True, help="List every check, and why one has no result."
)
@click.option("--json", "as_json", is_flag=True, help="Print every check as JSON.")
@click.pass_context
def _doctor(ctx: click.Context, verbose: bool, as_json: bool) -> None:
    """Check this computer and say what needs fixing."""
    from omnibase_core.cli.cli_doctor import doctor

    if as_json:
        ctx.exit(_run(doctor, "--json"))
    if verbose or ctx.obj["verbose"]:
        ctx.exit(_run(doctor))
    try:
        code, report = _report(doctor)
    except ValueError:  # a check printed a line of its own: the list as it is
        ctx.exit(_run(doctor))
    click.echo(_page(report["checks"]))
    ctx.exit(code)


def _page(checks: list[Mapping[str, str]]) -> str:
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    design = tui_design().doctor_page
    fixing = [check for check in checks if check["status"] in _FAILING]
    waits: list[str] = []
    if any(check["name"] == design.model_check for check in fixing):
        # Adding a model makes what these look for, so there is nothing to do yet.
        names = [check["name"] for check in fixing]
        waits = [name for name in names if name in design.wait_for_model]
        fixing = [check for check in fixing if check["name"] not in waits]
    working = [check for check in checks if check["status"] == "healthy"]
    left = len(checks) - len(fixing) - len(waits) - len(working)
    parts = [say("doctor_nothing")]
    if fixing:
        head = say("doctor_fixing", count=len(fixing))
        parts = ["\n".join([head, *_rows("✗", "error", fixing)])]
    if working:
        head = say("doctor_working", count=len(working))
        parts.append("\n".join([head, *_rows("✓", "success", working)]))
    if waits:
        parts.append(say("doctor_waits", checks=", ".join(waits)))
    if left:
        parts.append(
            say("doctor_left_one") if left == 1 else say("doctor_left", count=left)
        )
    return "\n\n".join(parts)


def _painted(text: str, role: str) -> str:
    """``text`` in the terminal's own colour for this role of the design (AC10)."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        tui_design,
    )

    colour = str(tui_design().terminal_tokens[role]).removeprefix("ansi_")
    return click.style(text, fg=colour)


def _rows(mark: str, role: str, checks: Iterable[Mapping[str, str]]) -> list[str]:
    """One line a check; in a terminal a long one goes on under its own words."""
    width = shutil.get_terminal_size().columns if sys.stdout.isatty() else _NEVER_CUT
    rows = []
    for check in checks:
        said = " — ".join(filter(None, (check["name"], check["message"])))
        row = click.wrap_text(said, width, f"  {mark} ", " " * 4)
        rows.append(row.replace(mark, _painted(mark, role), 1))
    return rows


@click.command("health")
@click.option(
    "-c",
    "--component",
    metavar="WORD",
    help="Check only the parts with this word in their name.",
)
@click.option("--json", "as_json", is_flag=True, help="Print the result as JSON.")
@click.pass_context
def _health(ctx: click.Context, component: str | None, as_json: bool) -> None:
    """Check that onex works and that a model is set up."""
    from omnibase_core.cli.cli_commands import health
    from omnibase_infra.doctor.checks.check_delegation_local_model import (
        CheckDelegationLocalModel,
    )

    verbose = bool(ctx.obj["verbose"])
    only = ("--component", component) if component else ()
    if (
        component
        and component.lower() not in CheckDelegationLocalModel.check_name.lower()
    ):
        json_flag = ("--json",) if as_json else ()
        ctx.exit(_run(health, *only, *json_flag, verbose=verbose))
    _, report = _report(health, *only)
    models = CheckDelegationLocalModel().run()
    checks = [
        *report.get("checks", ()),
        {
            "name": models.name,
            "healthy": models.status.value not in _FAILING,
            "message": models.message,
        },
    ]
    well = all(check["healthy"] for check in checks)
    if as_json:
        overall = "healthy" if well else "unhealthy"
        click.echo(json.dumps({"overall": overall, "checks": checks}, indent=2))
    else:
        click.echo(_health_page(checks, well=well, verbose=verbose))
    ctx.exit(0 if well else 1)


def _health_page(checks: list[dict[str, Any]], *, well: bool, verbose: bool) -> str:
    """The page as omnibase_core draws it, with the models among the checks."""
    line = "-" * 40
    rows = ["ONEX Health Check", line]
    for check in checks:
        mark, role = ("OK", "success") if check["healthy"] else ("FAIL", "error")
        rows.append(f"  [{_painted(mark, role)}] {check['name']}")
        if verbose or not check["healthy"] or "skipped" in check["message"]:
            rows.append(f"       {check['message']}")
    end = "All health checks passed!" if well else "Some health checks failed."
    return "\n".join([*rows, line, _painted(end, "success" if well else "error")])
