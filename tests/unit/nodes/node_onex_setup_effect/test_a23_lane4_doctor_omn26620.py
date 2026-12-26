# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23 item 25 (AC137): /doctor rows are true.

Failure modes this catches: the Dashboard row says ok whether or not a dashboard
runs; no row says how each provider's last test went; "Delegation identity"
needs attention on a computer with no model yet; optional checks (Kafka,
PostgreSQL, Node.js, the hosted gateway) are counted with the ones delegation
needs, so the header reads as if delegation were broken; a row with no known
fix sends a person to "onex doctor" in a terminal.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.doctor_check_dashboard import (
    CheckDashboard,
)
from omnimarket.nodes.node_onex_setup_effect.doctor_page import render_doctor_page
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_dashboard import (
    HandlerSetupDashboard,
)
from tests.unit.nodes.node_onex_setup_effect import dplus_support as d

pytestmark = pytest.mark.unit


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    (tmp_path / ".onex").mkdir()
    return tmp_path


def test_the_dashboard_check_says_not_running_when_nothing_runs(home: Path) -> None:
    found = CheckDashboard().run()
    assert found.status.value != "healthy", found
    assert found.message.startswith("Not running."), found.message
    assert "/dashboard" not in found.message  # the onex CLI names no TUI page


def test_the_dashboard_check_says_where_it_runs(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = SimpleNamespace(url="http://127.0.0.1:8790")
    monkeypatch.setattr(HandlerSetupDashboard, "_read", lambda _self: record)
    monkeypatch.setattr(HandlerSetupDashboard, "_ready", lambda _self, _r: True)
    found = CheckDashboard().run()
    assert found.status.value == "healthy", found
    assert found.message == "Running at http://127.0.0.1:8790", found.message


def _fresh(dashboard: dict[str, object]) -> dict[str, object]:
    """`onex doctor --json` on a fresh home, as seen 2026-12-06."""
    checks = [
        {
            "name": "Kafka/Redpanda",
            "status": "unknown",
            "message": "Skipped: no Kafka address set",
        },
        {
            "name": "PostgreSQL",
            "status": "unknown",
            "message": "Skipped: no PostgreSQL address is set",
        },
        {"name": "Python version", "status": "healthy", "message": "3.12"},
        {
            "name": "Node.js version",
            "status": "unknown",
            "message": "Node.js is not installed. Fix: Install Node.js.",
        },
        dashboard,
        {
            "name": "Delegation gateway",
            "status": "unknown",
            "message": "Delegation gateway was not judged because no delegation identity exists on this machine yet (run: onex local init).",
        },
        {
            "name": "Delegation identity",
            "status": "unhealthy",
            "message": "No delegation tenant identity is configured on this machine. Fix: onex local init",
        },
        {
            "name": "Delegation API key",
            "status": "unknown",
            "message": "Delegation API key was not judged because no delegation identity exists on this machine yet (run: onex local init).",
        },
        {
            "name": "Delegation local model",
            "status": "unhealthy",
            "message": "No model is set up, local or hosted. Fix: Run `onex` and open /config to add a provider or a Local Model.",
        },
        {
            "name": "Delegation quota",
            "status": "unknown",
            "message": "Delegation quota was not judged because no delegation identity exists on this machine yet (run: onex local init).",
        },
    ]
    return {"total": 10, "passed": 2, "failed": 2, "skipped": 6, "checks": checks}


def _not_running() -> dict[str, object]:
    return {
        "name": "Dashboard",
        "status": "unknown",
        "message": "Not running. Start it with onex dashboard start.",
    }


def _row(lines: list[str], name: str) -> str:
    return next(line for line in lines if f"  {name}  " in f"  {line}  ")


def test_optional_checks_are_listed_apart_and_not_counted() -> None:
    """Amended 2026-12-24 (OMN-26620 AC222): only a check that found something has a row there;
    those with nothing to say are one line, with their number."""
    running = {**_not_running(), "status": "healthy", "message": "Running."}
    lines = render_doctor_page(_fresh(running), width=120, models=())
    shown = "\n".join(lines)
    # Amended 2026-12-06 (OMN-26620, screen review R1-20)
    assert "1 needs attention · 1 passed" in lines[0], shown
    apart = lines.index("Not needed to delegate:")
    assert lines.index(_row(lines, "Dashboard")) > apart, shown
    for name in (
        "Kafka/Redpanda",
        "PostgreSQL",
        "Node.js version",
        "Delegation gateway",
        "Delegation quota",
    ):
        assert name not in shown, (name, shown)
    assert re.search(r"\d+ more checks are for parts you do not use", shown), shown
    for name in ("Python version", "Delegation local model"):
        assert lines.index(_row(lines, name)) < apart, (name, shown)


def test_the_identity_row_waits_for_a_model() -> None:
    none = "\n".join(render_doctor_page(_fresh(_not_running()), width=120, models=()))
    assert "Delegation identity" not in none, none
    some = render_doctor_page(
        _fresh(_not_running()), width=120, models=(d.model_entry("m1"),)
    )
    assert "Delegation identity" in "\n".join(some)


def test_each_provider_has_a_row_from_its_last_test_with_a_fix() -> None:
    models = (
        d.model_entry("m1", provider="openrouter"),
        d.model_entry("m2", provider="openai", status="failed"),
        d.model_entry("m3", provider="anthropic", status="untested"),
    )
    lines = render_doctor_page(
        _fresh(_not_running()), width=140, models=models, label=cli_tui._label
    )
    shown = "\n".join(lines)
    assert "Ready" in _row(lines, "OpenRouter"), shown
    # Amended 2026-12-06 (OMN-26620, screen review R1-20)
    assert "Fix:" not in _row(lines, "OpenRouter"), shown
    failed = _row(lines, "OpenAI")
    assert failed.startswith("!"), shown
    assert "1 of 1 not working" in failed, shown
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
    # Amended 2026-12-06 (OMN-26620, screen review R1-20)
    assert "Fix: run /model." in failed, shown
    untested = _row(lines, "Anthropic")
    assert "not tested" in untested, shown
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the command is /config or /model; /providers and /models are no longer commands.
    # Amended 2026-12-06 (OMN-26620, screen review R1-20)
    assert "Fix: run /model." in untested, shown
    # identity and local model (this fixture has no identity) plus two providers
    # Amended 2026-12-06 (OMN-26620, screen review R1-20)
    assert "4 need attention · 2 passed" in lines[0], shown


def test_every_problem_has_a_fix_and_none_sends_you_to_onex_doctor() -> None:
    report = _fresh(_not_running())
    checks = report["checks"]
    assert isinstance(checks, list)
    checks.append(
        {
            "name": "Some new check",
            "status": "unhealthy",
            "message": "[a_code] at /x: 3",
        }
    )
    lines = render_doctor_page(report, width=140, models=(d.model_entry("m1"),))
    # The last line only says where the unused checks stand (AC222).
    assert "more checks" in lines[-1], lines
    shown = "\n".join(lines[:-1])
    assert "onex doctor" not in shown, shown
    for line in lines:
        if line.startswith("!"):
            # Amended 2026-12-06 (OMN-26620, screen review R1-20)
            assert "Fix:" in line, line


@pytest.mark.parametrize("size", [(80, 24), (120, 34)])
async def test_the_doctor_page_on_screen(
    home: Path, monkeypatch: pytest.MonkeyPatch, size: tuple[int, int]
) -> None:
    dashboard = CheckDashboard().run().model_dump(mode="json")
    replies = d.replies()
    replies[("doctor", "--json")] = json.dumps(_fresh(dashboard))
    replies[("doctor",)] = replies[("doctor", "--json")]
    the_app = d.app(d.Backend(by_command=replies))
    async with the_app.run_test(size=size) as pilot:
        await d.start(pilot)
        await the_app.load_selection()
        await d.command(pilot, "doctor")
        output = the_app.screen_stack[0].query_one("#output")
        shown = "\n".join(strip.text for strip in output.lines)
    # Amended 2026-12-24 (OMN-26620 AC222): the checks of parts that are not used are one line.
    said = " ".join(shown.split())
    assert "more checks are for parts you do not use." in said, shown
    assert "Not running" not in shown, shown
    assert "OpenRouter" in shown, shown
    assert "Local" in shown, shown
    assert "not judged" not in shown, shown
    assert said.count("onex doctor") == 1, shown
