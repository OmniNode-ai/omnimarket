# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-28851 AC2: the fill plans no repair line for an old red answered by a later pending run.

The two shapes are the recorded ones of 2026-12-31 08:36Z: the checks' names and the reds' end
times are real, the pending runs' start times are made up (they were not stored yet), and no
other data of the records is taken in. Both sources of a repair line get the same rule from the
one decision, through each caller built from the fill's container as the running fill builds it: the
open-change backfill and the unworked line.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from omnibase_core.container import ModelONEXContainer

from omnimarket.handlers.handler_packaged_contract_loader import (
    load_packaged_contract_section,
)
from omnimarket.models.unworked_repair import (
    ModelUnworkedRepairPlanRequest,
    ModelUnworkedRepairSettings,
)
from omnimarket.nodes.node_lane_fill_tick_effect.handlers.handler_open_change_backfill import (
    HandlerOpenChangeBackfill,
)
from omnimarket.nodes.node_lane_fill_tick_effect.models.model_open_change_backfill import (
    ModelOpenChangePlanRequest,
)
from omnimarket.nodes.node_unworked_repair_line_compute.handlers.handler_unworked_repair_line import (
    HandlerUnworkedRepairLine,
)
from tests.helpers.red_answer_container import (
    build_container,
)
from tests.nodes.node_lane_fill_tick_effect import (
    test_open_change_lines_omn28003 as open_change_lines,
)
from tests.nodes.node_lane_fill_tick_effect.test_floor_backfill import _issue
from tests.nodes.node_lane_fill_tick_effect.test_unworked_repair_lines_omn28126 import (
    _notice,
    _NoticeLab,
)

pytestmark = pytest.mark.unit

# The fixture of a clone with an origin/dev.
home = open_change_lines.home

OLD_RED_END = "2026-12-31T05:38:54Z"  # recorded: CI Summary, failure
SIBLING_RED_END = (
    "2026-12-31T08:22:45Z"  # recorded: repo-evidence / dod-verify, failure
)
LATER_PENDING_START = "2026-12-31T08:32:00Z"  # made up: the run's start was not stored
SIBLING_PENDING_START = (
    "2026-12-31T08:21:30Z"  # made up; its higher run number decides nothing
)


def _change(number: int, red: list[Any], starts: list[str]) -> dict[str, Any]:
    return {
        "cls": "red",
        "facts": {
            "state": "OPEN",
            "draft": False,
            "author": "op-login",
            "author_is_bot": False,
            "repo": "omnimarket",
            "number": number,
            "base": "dev",
            "head_ref": f"omn-9001-change-{number}",
            "head_sha": f"{number:040d}",
            "title": "fix(OMN-9001): a change",
        },
        "ci": {
            "red_facts": [red],
            "pending_facts": [["lint", "9101"]],
            "pending_started_at": starts,
        },
        "review": {"merge_state": "BLOCKED"},
    }


def _old_red(number: int = 91) -> dict[str, Any]:
    return _change(
        number, ["CI Summary", "failure", "9100", OLD_RED_END], [LATER_PENDING_START]
    )


def _real_red(number: int = 92) -> dict[str, Any]:
    """The recorded sibling shape: a real red beside a pending run of the same push."""
    return _change(
        number,
        ["repo-evidence / dod-verify", "failure", "9100", SIBLING_RED_END],
        [SIBLING_PENDING_START],
    )


def _backfill_plan(
    changes: dict[str, dict[str, Any]], container: ModelONEXContainer | None = None
):
    return HandlerOpenChangeBackfill(container or build_container()).handle(
        ModelOpenChangePlanRequest(
            changes=changes,
            operator_login="op-login",
            operator_assignee="op-id",
            issues=(
                {
                    "id": "OMN-9001",
                    "statusType": "started",
                    "status": "In Progress",
                    "priority": "High",
                },
            ),
            order_terms=(("repair",),),
        )
    )


def test_fill_leaves_an_old_red_alone_and_plans_the_real_red_beside_it() -> None:
    plan = _backfill_plan({"omnimarket#91": _old_red(), "omnimarket#92": _real_red()})
    assert [change.ref for change in plan.candidates] == ["omnimarket#92"]
    assert plan.candidates[0].failing == ("repo-evidence / dod-verify",)


def test_fill_leaves_an_old_red_alone_with_no_pending_start_field_too() -> None:
    """Without ``pending_started_at`` the old red still gives a line, as it does today."""
    record = _old_red()
    del record["ci"]["pending_started_at"]
    plan = _backfill_plan({"omnimarket#91": record})
    assert [change.ref for change in plan.candidates] == ["omnimarket#91"]


NOTICE = (
    "2026-12-31T08:40:00Z | MSG | from=landing-controller"
    " | id=2026-12-31T08:40:00Z-landing-controller | to=orchestrator | ticket=OMN-9001"
    " | pr=omnimarket#91 | head={head} | gate=UNWORKED | handoff-lane=buildprov-1720"
    " | kind=gate | reason=external_blocker | age_min=65"
    " | omnimarket#91 at head {head} is held at gate UNWORKED"
)


def _unworked_plan(
    record: dict[str, Any],
    ref: str = "omnimarket#91",
    container: ModelONEXContainer | None = None,
):
    head = str((record.get("facts") or {}).get("head_sha") or "")
    return HandlerUnworkedRepairLine(container or build_container()).handle(
        ModelUnworkedRepairPlanRequest(
            notices=(
                NOTICE.format(head=head).replace("pr=omnimarket#91", f"pr={ref}"),
            ),
            changes={ref: record},
            operator_login="op-login",
            operator_assignee="op-id",
            issues=({"id": "OMN-9001", "statusType": "started"},),
            settings=ModelUnworkedRepairSettings.model_validate(
                load_packaged_contract_section(
                    "node_unworked_repair_line_compute", "unworked_repair"
                )
            ),
        )
    )


def test_fill_leaves_an_old_red_alone_in_the_unworked_line_too() -> None:
    plan = _unworked_plan(_old_red())
    assert plan.repairs == ()
    assert plan.skipped.get("no-refusing-check") == 1


def test_fill_leaves_an_old_red_alone_unworked_still_plans_the_real_red() -> None:
    plan = _unworked_plan(_real_red(91))
    assert [repair.ref for repair in plan.repairs] == ["omnimarket#91"]
    assert plan.repairs[0].failing == ("repo-evidence / dod-verify",)


def test_fill_leaves_an_old_red_alone_only_with_the_decision_registered() -> None:
    """A container without the decision stops each caller by name: never "no red", never "all red"."""
    with pytest.raises(Exception, match="ProtocolRedAnswer"):
        _backfill_plan({"omnimarket#91": _old_red()}, ModelONEXContainer())
    with pytest.raises(Exception, match="ProtocolRedAnswer"):
        _unworked_plan(_old_red(), container=ModelONEXContainer())


def test_fill_leaves_an_old_red_alone_through_one_tick_of_main(
    tmp_path: Path, home: Path
) -> None:
    """The CronJob's own entry, with the container it builds itself: both sources of a repair line."""
    head = open_change_lines._head(home, "OMN-9001")
    changes: dict[str, dict[str, Any]] = {}
    for number, shape, cls in (
        (1, _old_red(), "red"),
        (2, _real_red(), "red"),
        # Read "pending", so only the notice names it: the unworked line's road.
        (3, _old_red(), "pending"),
    ):
        ref, record = open_change_lines._change(
            number, head, ticket="OMN-9001", cls=cls
        )
        record["ci"] = shape["ci"]
        changes[ref] = record
    watcher = tmp_path / "watcher.json"
    watcher.write_text(
        json.dumps({"operator": "op-login", "prs": changes}), encoding="utf-8"
    )
    lab = _NoticeLab(tmp_path, [_issue(9001)], running=30)
    lab.environ = {
        "OMNI_HOME": str(home),
        "ONEX_PR_WATCHER_STATE": str(watcher),
        "ONEX_UMBRELLA_TICKETS": "OMN-17427",
    }
    lab.notices = (_notice("omnimarket#3", head),)

    code = lab.run()
    assert code == 0
    assert lab.lanes() == [f"q-pr-omnimarket-2-{head[:8]}"], lab.kept()["floor"]
