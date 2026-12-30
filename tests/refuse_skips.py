# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""``--refuse-skips``: a run in which a test did not execute is a failed run (OMN-19987).

A proof that needs a database skips when the database is absent, and pytest
exits 0 for a run in which every test skipped. An evidence check that runs such
a proof therefore passes with nothing proven. A check that adds
``--refuse-skips`` exits 1 unless every selected test ran and passed: a skip, a
module skipped at import and an expected failure are each refused, and the run
says which test did not run and why.

A database check that could not get a database skips with a reason that starts
``NO_DATABASE_REASON``. The other tests run and report, and a run that would
otherwise pass exits ``NO_DATABASE_EXIT_CODE``, which the DoD verifier records
as not run (OMN-21217). This holds with or without the option. With it, any
other test that did not run still exits 1.

Without the option nothing else here changes a run. The hooks are loaded for
every run by ``tests/conftest.py``.
"""

from __future__ import annotations

import pytest

_OPTION = "refuse_skips"
# Outcomes the terminal reporter files a test under when it proved nothing.
_REFUSED_OUTCOMES = ("skipped", "xfailed")
# The exit code the DoD verifier reads as "not run" (node_dod_verify contract.yaml).
NO_DATABASE_EXIT_CODE = 86
NO_DATABASE_REASON = "no database:"


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--refuse-skips",
        action="store_true",
        default=False,
        dest=_OPTION,
        help=(
            "Exit 1 when any test is skipped or is an expected failure. For "
            "evidence checks, where a skipped proof must not pass."
        ),
    )


def _refused(config: pytest.Config) -> list[str] | None:
    """The tests that did not run, one line each; None when the reporter is absent."""
    reporter = config.pluginmanager.get_plugin("terminalreporter")
    if reporter is None:
        return None
    lines: list[str] = []
    for outcome in _REFUSED_OUTCOMES:
        for report in reporter.stats.get(outcome, []):
            longrepr = getattr(report, "longrepr", None)
            if isinstance(longrepr, tuple) and len(longrepr) == 3:
                reason = str(longrepr[2])
            else:
                reason = str(getattr(report, "wasxfail", "") or longrepr or "")
            nodeid = getattr(report, "nodeid", "") or "<collection>"
            lines.append(f"{outcome}: {nodeid}: {reason}".rstrip(": "))
    return lines


def _is_no_database(line: str) -> bool:
    # "Skipped: " is pytest's own word for a skip; an expected failure has none.
    return f"Skipped: {NO_DATABASE_REASON}" in line


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    del exitstatus  # the hook's signature; the session carries the value changed below
    if session.exitstatus != pytest.ExitCode.OK:
        return
    strict = session.config.getoption(_OPTION, False)
    refused = _refused(session.config)
    missing = [line for line in refused or [] if _is_no_database(line)]
    if missing and not (strict and len(missing) < len(refused or [])):
        session.exitstatus = NO_DATABASE_EXIT_CODE
    # No reporter means the outcomes cannot be read, which is not a pass either.
    elif strict and (refused is None or refused):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    if not config.getoption(_OPTION, False):
        return
    refused = _refused(config)
    if not refused:
        return
    terminalreporter.write_sep("=", "refuse-skips: tests that did not run", red=True)
    for line in refused:
        terminalreporter.write_line(line)
    terminalreporter.write_line(
        f"refuse-skips: {len(refused)} test(s) did not run, so this run is not a pass."
    )
