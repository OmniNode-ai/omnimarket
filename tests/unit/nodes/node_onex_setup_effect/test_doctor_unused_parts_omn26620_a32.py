# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The doctor page and the Docker page speak of what a person uses (OMN-26620 AC222, AC223).

Failure modes, listed before the code:

D1  the checks of parts that nobody uses here fill the page
D2  a failed check of such a part disappears into their number
D3  a part that works disappears, or is counted as not used
D4  the number is wrong, or stands there with nothing to count
D5  without an account onex asks the OmniNode cloud all the same
D6  with an account, or with a key for the cloud, its gateway is not asked any more
D7  the Docker page names a part that the stack has not got, or leaves one out
D8  it reads as if a task needed the stack, or left this computer without it
"""

from __future__ import annotations

from importlib.resources import files

import pytest
import yaml
from omnibase_core.enums.enum_health_status_value import EnumHealthStatusValue

from omnimarket.nodes.node_onex_setup_effect.doctor_check_cloud import (
    CheckCloudGateway,
)
from omnimarket.nodes.node_onex_setup_effect.doctor_page import render_doctor_page
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    app,
    offline,
    screen_text,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_doctor_checks_cloud_omn27629 import (
    _PROD,
    _save_key,
    probed,
)
from tests.unit.nodes.node_onex_setup_effect.test_tui_cloud_sign_in_omn27629 import (
    _sign_in,
)

pytestmark = pytest.mark.unit

__all__ = ["offline", "probed", "pytestmark"]

#: The parts that delegation does not need, as onex doctor names them.
APART = ("Kafka/Redpanda", "PostgreSQL", "Node.js version", "Dashboard")
SEE = "onex doctor --verbose"


def _page(width: int = 120, **states: str) -> list[str]:
    """The page after Python passed, with these states of the four parts."""
    checks = [{"name": "Python version", "status": "healthy", "message": "3.13"}]
    for name, state in zip(APART, states.values(), strict=False):
        checks.append({"name": name, "status": state, "message": f"about {name}"})
    return render_doctor_page({"checks": checks}, width=width)


def test_ac222_parts_nobody_uses_are_one_line() -> None:
    """D1, D4."""
    page = _page(a="unknown", b="unknown", c="unknown", d="unknown")
    assert page[-1].strip() == (
        f"4 more checks are for parts you do not use. See them: {SEE}"
    )
    said = "\n".join(page)
    assert not [name for name in APART if name in said]
    assert "Not needed" not in said
    assert _page(a="unknown")[-1].strip() == (
        f"1 more check is for a part you do not use. See it: {SEE}"
    )
    assert SEE not in "\n".join(_page())


@pytest.mark.parametrize("state", ["unhealthy", "degraded", "healthy"])
def test_ac222_a_part_that_fails_or_works_keeps_its_row(state: str) -> None:
    """D2, D3, D4."""
    page = _page(a="unknown", b=state, c="unknown", d="unknown")
    (row,) = [line for line in page if "PostgreSQL" in line]
    if state == "healthy":
        assert row.startswith("✓ ok")
        assert "Fix:" not in row
    else:
        assert row.startswith("! needs attention")
        assert "Fix:" in row
    assert page.index(row) == page.index("Not needed to delegate:") + 1
    assert page[-1].strip().startswith("3 more checks")
    assert "Kafka/Redpanda" not in "\n".join(page)


def test_ac222_the_line_fits_a_small_window() -> None:
    """D1: 74 columns are what a window of 80 leaves."""
    page = _page(width=74, a="unknown", b="unknown", c="unknown", d="unknown")
    assert max(map(len, page)) <= 74
    assert SEE in "\n".join(page)


def test_ac222_without_an_account_the_cloud_is_not_asked(probed: list[str]) -> None:
    """D5."""
    said = CheckCloudGateway().run()
    assert probed == []
    assert said.status is EnumHealthStatusValue.UNKNOWN
    assert said.message == "Not asked: you do not use OmniNode Cloud."


@pytest.mark.parametrize("way", ["signed in", "a key"])
def test_ac222_who_uses_the_cloud_learns_whether_it_answers(
    probed: list[str], tmp_path: object, way: str
) -> None:
    """D6."""
    if way == "a key":
        _save_key(_PROD)
    else:
        _sign_in(tmp_path, "prod")
    assert CheckCloudGateway().run().status is EnumHealthStatusValue.HEALTHY
    assert probed == [_PROD]


#: What each service of the stack is, in a person's words.
SERVICES = {"redpanda": "a message server", "postgres": "a database"}


async def test_ac223_the_docker_page_says_what_the_stack_is() -> None:
    """D7, D8."""
    stack = files("omnimarket.nodes.node_onex_setup_effect.stack") / "compose.yaml"
    services = yaml.safe_load(stack.read_text(encoding="utf-8"))["services"]
    assert set(services) == set(SERVICES), "say on the page what the new service is"
    about = " ".join(str(tui_design().words["docker_about"]).split())
    for words in SERVICES.values():
        assert words in about
    assert "on this computer" in about
    assert "Your tasks work the same without it." in about
    for untrue in ("history", "events", "cloud"):
        assert untrue not in about.lower(), about
    the_app = app()
    async with the_app.run_test(size=(80, 24)) as pilot:
        await start(pilot)
        the_app.push_screen(await the_app.tab_screen("docker"))
        await settle(pilot, 10)
        page = " ".join(screen_text(the_app).replace("│", " ").split())
        assert "Your tasks work the same without it." in page, page
        assert "task history" not in page
