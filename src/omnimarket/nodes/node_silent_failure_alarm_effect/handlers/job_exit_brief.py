# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The job-exit brief, completed through the lane-brief assembly and checked (OMN-18603).

onex-remote-lane refuses a brief that has no passing ``lane_brief.py check`` (REMOTE-LANE-BRIEF-UNCHECKED). The
alarm wrote a plain header and so no lane ever started. This is the same assembly the brief writers in
the plugin repo's idle-slot fill node runs (its ``prepare_brief``): the committed rules block, the ticket text
and a fresh section 3a, written to the brief path, then ``lane_brief.py check --recompute --lab``. The result is
None when the check passed, else the typed reason the row carries.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path

from omnimarket.handlers.ledger_row_grammar import GOVERNED_LEDGER_NAMES as LEDGER_NAMES
from omnimarket.handlers.ledger_rows_unreadable_error import LedgerRowsUnreadableError

from ..models.model_silent_failure_alarm_options import PLUGIN_UNDER_HOME

UNCHECKED = "REMOTE-LANE-BRIEF-UNCHECKED"
LANE_BRIEF_SCRIPT = Path("skills/lane-brief/scripts/lane_brief.py")
RULES_BLOCK_SCRIPT = Path("scripts/lane_rules_block.py")
LANDING_LANE = "landing-controller"
LANDING_RULING_LANE = "orchestrator-83"
LANDING_RULING_TS = "2026-09-29T06:34:17Z"
OUT_OF_SCOPE = (
    "merging, arming or polling CI; prod or dev-lane deploys; any change to lane_brief.py "
    "or the remote-lane runner"
)
# The band the policy gives a high-effort lane on its default Claude model (the fill node's DEFAULT_DIMS).
ROUTE = ("B3", "S2A1R1V2N1C1J1")
ASSEMBLE_TIMEOUT_S = 120
# The window of ledger rows the brief's inbox, holds and rulings readers see: a day, as the alarm's own tick reads.
LEDGER_WINDOW_HOURS = 24
# ``lane_brief.py check`` queues for one of two check slots for up to 900 s before it runs; its own bound is that wait
# plus a margin, where the other assembly steps keep ASSEMBLE_TIMEOUT_S (OMN-23280).
CHECK_QUEUE_WAIT_S = 900
CHECK_TIMEOUT_S = CHECK_QUEUE_WAIT_S + 60
_REFUSED = re.compile(r"^REFUSED (.+)$", re.MULTILINE)
_REASON_CUT = 600


def _tail(text: str) -> str:
    return " ".join(text.split())[-_REASON_CUT:]


def _run(
    argv: list[str], env: Mapping[str, str], timeout_s: int | None = None
) -> tuple[int, str, str]:
    bound = ASSEMBLE_TIMEOUT_S if timeout_s is None else timeout_s
    try:
        done = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            check=False,
            timeout=bound,
            stdin=subprocess.DEVNULL,
            env=dict(env),
        )
    except subprocess.TimeoutExpired:
        return -2, "", f"timed out after {bound} s"
    except OSError as exc:
        return -1, "", str(exc)
    return done.returncode, done.stdout, done.stderr


def skill_root(declared: Path | None, env: Mapping[str, str]) -> Path | None:
    candidates = [declared] if declared else []
    if env.get("OMNI_PLUGIN_ROOT"):
        candidates.append(Path(env["OMNI_PLUGIN_ROOT"]))
    # An install older than the unit's OMNI_PLUGIN_ROOT still has the marketplace copy (OMN-23280).
    candidates.append(Path.home() / PLUGIN_UNDER_HOME)
    return next(
        (
            c
            for c in candidates
            if (c / LANE_BRIEF_SCRIPT).is_file() and (c / RULES_BLOCK_SCRIPT).is_file()
        ),
        None,
    )


def prepare_job_brief(
    body: str,
    *,
    lane: str,
    ticket: str,
    model: str,
    brief_path: Path,
    root: Path | None,
    env: Mapping[str, str] | None = None,
    ledger_rows: Callable[[int], str],
    ledger_range: Callable[[datetime, datetime, str], str],
) -> str | None:
    """Write ``body`` completed by the lane-brief skill to ``brief_path`` and check it.

    None when ``lane_brief.py check`` passed; else the reason, starting REMOTE-LANE-BRIEF-UNCHECKED.

    The lane-brief readers take their ledger as a file. The alarm unit declares none and nothing new may
    depend on one, so the window of rows is read over the bus through ``ledger_rows`` (the work-ledger
    reader node, the landing RULING by its stamp), written as ``<brief>.ledger/<ledger name>`` (the lab check unit's name for its rebuilt ledger) and handed to the readers as ``--ledger``. An unread window is a refusal.
    """
    run_env = {**os.environ, **(env or {})}
    skills = skill_root(root, run_env)
    if skills is None:
        return (
            f"{UNCHECKED}: the lane-brief skill is not found (set lane_brief_root "
            "or OMNI_PLUGIN_ROOT)"
        )
    lane_brief = [sys.executable, "-B", str(skills / LANE_BRIEF_SCRIPT)]
    try:
        landing = datetime.strptime(LANDING_RULING_TS, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=UTC
        )
        # The landing RULING the constraints cite is months old: read it by its stamp, not by the window.
        rows = (
            ledger_rows(LEDGER_WINDOW_HOURS).rstrip("\n")
            + "\n"
            + ledger_range(landing, landing, "RULING")
        )
        snap = brief_path.with_name(brief_path.name + ".ledger") / min(LEDGER_NAMES)
        snap.parent.mkdir(parents=True, exist_ok=True)
        snap.write_text(rows.rstrip("\n") + "\n", encoding="utf-8")
    except LedgerRowsUnreadableError as exc:
        return f"{UNCHECKED}: ledger window not read over the bus: {_tail(str(exc))}"
    except OSError as exc:
        return f"{UNCHECKED}: ledger window not written: {_tail(str(exc))}"
    # --ledger is the script's own option, before the subcommand.
    lane_brief += ["--ledger", str(snap)]
    band, dims = ROUTE
    score = str(sum(int(d) for d in dims[1::2]))
    steps = {
        "rules": [sys.executable, "-B", str(skills / RULES_BLOCK_SCRIPT)],
        "ticket-text": [*lane_brief, "ticket-text", "--ticket", ticket],
        "constraints": [
            *lane_brief,
            "constraints",
            "--lane",
            lane,
            "--parent",
            "orchestrator",
            "--landing-lane",
            LANDING_LANE,
            "--landing-ruling-lane",
            LANDING_RULING_LANE,
            "--landing-ruling",
            LANDING_RULING_TS,
            "--ticket",
            ticket,
            "--model",
            model,
            "--effort",
            "high",
            "--repo",
            "none",
            "--out-of-scope",
            OUT_OF_SCOPE,
            "--band",
            band,
            "--score",
            score,
            "--dims",
            dims,
        ],
    }
    out: dict[str, str] = {}
    for name, argv in steps.items():
        rc, stdout, stderr = _run(argv, run_env)
        if rc != 0:
            return f"{UNCHECKED}: {name} exited {rc}: {_tail(stderr + ' ' + stdout)}"
        out[name] = stdout.strip()
    route = re.search(r"^ROUTE: band=.*$", out["constraints"], re.MULTILINE)
    text = (
        f"{body.rstrip()}\n\n"
        + (f"{route.group(0)}\n\n" if route else "")
        + f"## 3. Rules (committed standing block, verbatim)\n\n{out['rules']}\n\n"
        f"{out['ticket-text']}\n\n{out['constraints']}\n"
    )
    try:
        brief_path.parent.mkdir(parents=True, exist_ok=True)
        brief_path.write_text(text, encoding="utf-8")
    except OSError as exc:
        return f"{UNCHECKED}: brief not written: {_tail(str(exc))}"
    rc, stdout, stderr = _run(
        [
            *lane_brief,
            "check",
            str(brief_path),
            "--recompute",
            "--lab",
            "--where",
            run_env.get("LANE_BRIEF_CHECK_WHERE", "lab"),
        ],
        run_env,
        CHECK_TIMEOUT_S,
    )
    if rc == 0:
        return None
    refusals = _REFUSED.findall(stdout) or [_tail(stderr + " " + stdout)]
    return (
        f"{UNCHECKED}: lane_brief.py check exited {rc}: " + "; ".join(refusals)[:1500]
    )
