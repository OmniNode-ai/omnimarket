"""The Delegation page and `onex delegation` in plain onex plugin words (OMN-26620).

Operator report 2026-12-06, two pictures of a developer setup whose switch
failed: "just write plugin as we are using onex plugin; make the language clear
to users". The same day's screen review (R1-03 to R1-06) added four more.

Failure modes, each with a test below that fails on it:

  W1-a  a Delegation word in tui_design.yaml names an internal: a hook, the
        developer profile, the delegate skill, the mask or its variable.
  W1-b  a sentence `onex delegation` prints (a fix, a refusal, an option's or a
        command's help) names one.
  W1-c  a setup step's own fix that names one (the shell mask override) is
        passed through `onex delegation` as it is.
  W1-d  a developer setup shows other words than a customer one (the
        "Automatic hook" line, the off line, the toasts).
  W2-a  the plugin installer that does not know --developer-hooks (exit 2,
        "unknown argument") is reported as a generic failure.
  W2-b  another exit 2, or those words with another exit code, is called an
        out-of-date plugin.
  W2-c  any other failure shows a sentence the user cannot act on, and its
        real cause is written nowhere.
  W2-d  the cause written to the log carries a secret or the home folder.
  W2-e  the sentences name an onex command that does not exist.
  W3-a  the failure is said twice: in the card and again in the toast.
  W3-b  the failure in the card is amber, not the error colour.
  W5-a  a step after the failed one stays as if it were still to come.
  R1-03 the command's own error output ("the provider refused it") reaches
        the page instead of the plain sentence.
  R1-04 a switch the command made, but the read after it did not see, leaves
        the switch off beside words saying it was turned on.
  R1-05 with no model the hint offers space, and space shows nothing new.
  R1-06 an unread state says "not read yet (not read)", and its next line is
        cut at the panel's edge.
  E2E-2 after an upgrade from onex 0.0.2, Claude Code still holds the older
        onex plugin (no prompt hook) and the old onex-delegation plugin; on
        tells a current onex to update itself, or leaves two plugins behind.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from click.testing import CliRunner
from rich.color import Color as RichColor
from rich.color_triplet import ColorTriplet

from omnimarket.nodes.node_onex_setup_effect import cli_delegation, cli_tui
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_claude import (
    SWITCH_OVERRIDE_FIX,
    HandlerSetupClaude,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_command_result import (
    ModelSetupCommandResult,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.protocols.protocol_setup_step import (
    SetupStepRefusedError,
)
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_cli_delegation import (
    _Claude,
    _obs,
    _run,
)
from tests.unit.nodes.node_onex_setup_effect.test_delegation_plugin_omn26620 import (
    CUSTOMER,
    LEGACY,
    machine,
)

__all__ = ["machine"]  # a fixture the E2E-2 tests use

OUT_OF_DATE = (
    "Your onex plugin is out of date. Run onex update, then turn delegation on again."
)
# Amended 2026-12-06 (OMN-26620, integration: onex doctor now says why a switch
# failed, so the message sends the person there to see why)
NOT_ON = (
    "onex could not turn on the onex plugin in Claude Code. "
    "Run onex doctor to see why, then try again."
)
# Amended 2026-12-06 (OMN-26620, integration: onex doctor now says why a switch
# failed, so the message sends the person there to see why)
NOT_OFF = (
    "onex could not turn off the onex plugin in Claude Code. "
    "Run onex doctor to see why, then try again."
)
ON_LINE = "Claude Code sends tasks to your models through the onex plugin."
OFF_LINE = "Claude Code does the work itself. Turn it on to send tasks to your models."
#: Internals no customer reads (operator 2026-12-06).
BANNED = re.compile(
    r"(?i)\bhooks?\b|\bdeveloper\b|\bskills?\b|POST_SKILL|ENFORCER|HOOKS_MASK|\bmask\b"
)
_NOT_WORDS = {"enable", "disable", "claude_check", "pause_flag", "switch", "key"}
_WORD_KEY = re.compile(r"deleg|^hook_|^claude_|^toggle_")


def _strings(node: Any, path: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(node, str):
        yield path, node
    elif isinstance(node, dict):
        for key, value in node.items():
            if key not in _NOT_WORDS:
                yield from _strings(value, f"{path}.{key}")
    elif isinstance(node, list | tuple):
        for at, value in enumerate(node):
            yield from _strings(value, f"{path}[{at}]")


def test_every_delegation_word_names_only_the_onex_plugin() -> None:
    """W1-a."""
    design = tui_design()
    words = dict(_strings(design.delegation.model_dump(), "delegation"))
    words.update({k: v for k, v in design.words.items() if _WORD_KEY.search(k)})
    assert len(words) > 60, len(words)  # the scan reads the real sections
    bad = {k: v for k, v in words.items() if BANNED.search(v)}
    assert not bad, bad


def _shown_by_cli(source: str) -> list[str]:
    """The sentences `onex delegation` can print, read from its source."""
    tree = ast.parse(source)
    found: list[str] = []

    def take(node: ast.AST | None) -> None:
        if node is None:  # a bare annotation holds no sentence
            return
        found.extend(
            sub.value
            for sub in ast.walk(node)
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str)
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in ("fix", "help"):
            take(node.value)
        elif isinstance(node, ast.Call):
            name = getattr(node.func, "id", getattr(node.func, "attr", ""))
            if name in ("SetupStepRefusedError", "ClickException", "echo"):
                for arg in node.args:  # a JSON document's keys are not words
                    if isinstance(arg, ast.Constant | ast.JoinedStr | ast.Name):
                        take(arg)
        elif isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {t.id for t in targets if isinstance(t, ast.Name)}
            if names & {"fix", "_USER_STEP", "_RESTART"} or any(
                n.endswith(("_FIX", "_WORDS")) for n in names
            ):
                take(node.value)
        elif isinstance(node, ast.FunctionDef) and node.decorator_list:
            doc = ast.get_docstring(node)
            if doc:
                found.append(doc)
    return found


def test_every_sentence_onex_delegation_prints_names_only_the_onex_plugin() -> None:
    """W1-b."""
    said = _shown_by_cli(Path(cli_delegation.__file__).read_text(encoding="utf-8"))
    assert len(said) > 20, said  # the scan reads the real messages
    bad = [s for s in said if BANNED.search(s)]
    assert not bad, bad


def _fixes(doc: dict[str, Any]) -> list[str]:
    fixes = [doc.get("fix")]
    fixes += [o.get("fix") for o in doc.get("observations") or []]
    return [f for f in fixes if isinstance(f, str)]


def test_a_shell_override_is_said_in_plain_words(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """W1-c: the refusal names the variable; the user reads plain words."""
    assert BANNED.search(SWITCH_OVERRIDE_FIX)  # the setup step's own words
    monkeypatch.setenv("ONEX_HOOKS_MASK", "0")
    monkeypatch.setattr(cli_delegation, "delegation_switch_enabled", lambda: False)
    claude = _Claude([_obs("claude-plugin", "success")], [])
    code, doc, _ = _run(monkeypatch, tmp_path, claude, "on")
    assert code == 1, doc
    assert doc["fix"], doc
    assert not [f for f in _fixes(doc) if BANNED.search(f)], doc


class _Raising:
    """A setup step whose ``apply`` raises; everything else is the step's own."""

    def __init__(self, step: object, error: BaseException) -> None:
        self._step = step
        self._error = error

    def apply(self, _plan: object) -> None:
        raise self._error

    def __getattr__(self, name: str) -> object:
        return getattr(self._step, name)


class _Failing(_Claude):
    """A developer setup whose plugin step raises ``error`` when turned on."""

    def __init__(self, error: BaseException) -> None:
        super().__init__(
            [_obs("claude-plugin", "success")], [_obs("claude-hooks", "unavailable")]
        )
        self.developer = True
        self.error = error

    def make(self, *, name: str, replace: bool = False) -> object:
        step = super().make(name=name, replace=replace)
        if name == "claude-hooks":
            error = self.error

            return _Raising(step, error)
        return step


_OLD_INSTALLER = (
    "\x1b[31m[ERR ]\x1b[0m unknown argument: --developer-hooks\n"
    "Usage:\n  install-delegation.sh [--apply | --pause | --uninstall]\n"
)
_ARGV = (
    "/bin/bash",
    "/opt/plugin/scripts/install-delegation.sh",
    "--apply",
    "--developer-hooks",
    "--skip-pip",
    "--python",
    "/usr/bin/python3",
)


def _installer(
    monkeypatch: pytest.MonkeyPatch, code: int, stderr: str
) -> HandlerSetupClaude:
    step = HandlerSetupClaude(name="claude-hooks")

    def handle(request: Any) -> ModelSetupCommandResult:
        return ModelSetupCommandResult(
            argv=request.argv, returncode=code, stdout="", stderr=stderr
        )

    monkeypatch.setattr(step._commands, "handle", handle)
    return step


def test_an_installer_without_the_developer_option_is_an_out_of_date_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W2-a: omninode-claude 0.28.0's installer, as seen on 2026-12-06."""
    step = _installer(monkeypatch, 2, _OLD_INSTALLER)
    with pytest.raises(SetupStepRefusedError) as caught:
        step._run(_ARGV)
    assert str(caught.value) == OUT_OF_DATE


@pytest.mark.parametrize(
    ("code", "stderr", "argv"),
    [
        (2, "[ERR ] unknown argument: --frobnicate\nUsage:\n", _ARGV),
        (1, _OLD_INSTALLER, _ARGV),
        (2, _OLD_INSTALLER, tuple(a for a in _ARGV if a != "--developer-hooks")),
    ],
)
def test_other_installer_failures_are_not_called_out_of_date(
    monkeypatch: pytest.MonkeyPatch, code: int, stderr: str, argv: tuple[str, ...]
) -> None:
    """W2-b."""
    step = _installer(monkeypatch, code, stderr)
    with pytest.raises(RuntimeError):
        step._run(argv)


def test_onex_delegation_on_names_the_out_of_date_plugin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """W2-a, through the command the Delegation page runs."""
    from omnimarket.nodes.node_onex_setup_effect.handlers import handler_setup_claude

    error = handler_setup_claude.PluginOutOfDateError()
    code, doc, _ = _run(monkeypatch, tmp_path, _Failing(error), "on")
    assert code == 1, doc
    assert doc["fix"] == OUT_OF_DATE, doc


_SECRET = "sk-" + "a1b2c3d4e5f6g7h8i9j0k1l2"


def test_any_other_failure_says_a_next_step_and_logs_its_cause(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """W2-c, W2-d."""
    home = tmp_path / "home"
    error = RuntimeError(f"claude stopped in {home}/.claude with api_key={_SECRET}")
    code, doc, _ = _run(monkeypatch, tmp_path, _Failing(error), "on")
    assert code == 1, doc
    assert doc["fix"] == NOT_ON, doc
    log = cli_delegation.diagnostics_log()
    assert log.is_relative_to(home), log
    said = log.read_text(encoding="utf-8")
    assert "RuntimeError" in said, said
    assert "claude stopped in" in said, said
    assert _SECRET not in said, said
    assert str(home) not in said, said
    assert oct(log.stat().st_mode & 0o777) == oct(0o600)


@pytest.mark.parametrize("command", [["doctor", "--help"], ["update", "--help"]])
def test_the_sentences_name_onex_commands_that_exist(
    monkeypatch: pytest.MonkeyPatch, command: list[str]
) -> None:
    """W2-e: `onex doctor` and `onex update` run."""
    from omnibase_core.cli.cli_commands import cli

    monkeypatch.setenv("ONEX_CLI_SHOW_ALL_COMMANDS", "1")
    assert f"onex {command[0]}" in NOT_ON + NOT_OFF + OUT_OF_DATE
    result = CliRunner().invoke(cli, command)
    assert result.exit_code == 0, result.output


# The onex TUI.

_SIZES = [(120, 40), (80, 24)]


def _panel(the_app: cli_tui.OnexTui) -> str:
    """The words the Claude Code card draws beside and under its switch, as
    the screen shows them (a line cut at the edge stays cut)."""
    parts = [
        sup.text_in(the_app, widget)
        for selector in ("#dsays", "#dnote-box", "#deleg-route")
        for widget in the_app.screen.query(selector)
        if widget.display and widget.region.area
    ]
    return " ".join(" ".join(parts).replace("│", " ").split())


def _with_profile(
    monkeypatch: pytest.MonkeyPatch,
    made: cli_tui.OnexTui,
    profile: str,
    *,
    plugin: str,
) -> None:
    fixture = made._load_status

    async def read() -> Any:
        hooks = {
            "prompt_hook": "installed",
            "plugin": plugin,
            "skill": "enabled",
            "profile": profile,
        }
        return (await fixture()).model_copy(update={"hooks": hooks})

    monkeypatch.setattr(made, "_load_status", read)


async def _open(pilot: Any) -> None:
    await sup.start(pilot)
    await sup.command(pilot, "delegation")
    await sup.settle(pilot, 12)


@pytest.mark.parametrize("profile", ["developer", "customer"])
@pytest.mark.parametrize(
    ("state", "head", "line"),
    [("hook", "Delegation is on", ON_LINE), ("off", "Delegation is off", OFF_LINE)],
)
async def test_developer_and_customer_read_the_same_words(
    profile: str,
    state: str,
    head: str,
    line: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W1-d."""
    made = sup.app(delegation=state)
    # A developer's plugin stays on while delegation is off; a customer's
    # plugin is the switch.
    plugin = "on" if profile == "developer" or state == "hook" else "off"
    _with_profile(monkeypatch, made, profile, plugin=plugin)
    async with made.run_test(size=(120, 40)) as pilot:
        await _open(pilot)
        said = _panel(made)
        components = made.screen.query_one("#deleg-components")
        # Read while the page is up: a closed app's widgets forget it.
        shown, plugin_line = components.display, str(components.render())
    assert head in said, said
    assert line in said, said
    assert not shown, plugin_line
    assert not BANNED.search(said), said


def _hex_of(colour: RichColor) -> str:
    """The #rrggbb a drawn colour resolves to (a truecolor one always has it)."""
    return cast(ColorTriplet, colour.triplet).hex


def _cells(the_app: cli_tui.OnexTui, words: str) -> set[str]:
    """The colours the screen draws ``words`` in, where it draws them."""
    colours: set[str] = set()
    for strip in the_app.screen._compositor.render_strips():
        for segment in strip:
            if words in segment.text and segment.style and segment.style.color:
                colours.add(_hex_of(segment.style.color))
    return colours


def _colour(the_app: cli_tui.OnexTui, name: str) -> str:
    """The theme colour onex paints its own words in (the dark theme's)."""
    assert the_app.theme == "onex-dark"
    return str(getattr(tui_design().theme, name)).lower()


def _steps(the_app: cli_tui.OnexTui) -> list[str]:
    steps = the_app.screen.query_one("#dsteps")
    if not steps.display:
        return []
    return [s.strip() for s in str(steps.render()).splitlines() if s.strip()]


@pytest.mark.parametrize("size", _SIZES)
async def test_a_failed_switch_says_why_once_in_red_and_drops_later_steps(
    size: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """W3-a, W3-b, W5-a, R1-03."""
    made = sup.app(sup.Backend(fail=(("delegation", "on"),)), delegation="off")
    toasts: list[str] = []
    monkeypatch.setattr(
        made, "notify", lambda message, **_kw: toasts.append(" ".join(message.split()))
    )
    async with made.run_test(size=size) as pilot:
        await _open(pilot)
        await pilot.press("space")
        await sup.settle(pilot, 30)
        said = _panel(made)
        shown = sup.screen_text(made)
        red = _colour(made, "error")
        amber = _colour(made, "warning")
        colours = _cells(made, "onex could not")
        steps = _steps(made)
        head = str(made.screen.query_one("#dsays-head").render()).strip()
        look = cast(cli_tui.DelegationScreen, made.screen)._claude_look()[0]
    assert said.count(NOT_ON) == 1, said  # R1-03: the plain sentence, once
    assert "the provider refused it" not in shown, shown
    assert "was not switched" not in shown, shown
    assert toasts, shown
    assert any("Delegation was not turned on" in t for t in toasts), toasts
    assert not any("onex doctor" in t or "onex could not" in t for t in toasts), toasts
    assert colours == {red}, (colours, red)  # W3-b
    assert red != amber
    glyphs = tui_design().glyphs
    assert steps == [
        f"{glyphs.done} Checking Claude Code",
        f"{glyphs.failed} Turning on the onex plugin",
    ], steps  # W5-a
    assert head == "Delegation is off", head
    assert look is False


@pytest.mark.parametrize("size", _SIZES)
async def test_a_failed_switch_draws_nothing_amber_on_the_page(
    size: tuple[int, int],
) -> None:
    """W3-b: no amber on the Delegation page after a failed switch."""
    made = sup.app(sup.Backend(fail=(("delegation", "on"),)), delegation="off")
    async with made.run_test(size=size) as pilot:
        await _open(pilot)
        await pilot.press("space")
        await sup.settle(pilot, 30)
        amber = _colour(made, "warning")
        panel = made.screen.query_one("#claude-panel").region
        drawn: set[str] = set()
        for y, strip in enumerate(made.screen._compositor.render_strips()):
            if not panel.y <= y < panel.bottom:
                continue
            x = 0
            for segment in strip:
                width = len(segment.text)
                inside = panel.x <= x < panel.right
                if (
                    inside
                    and segment.text.strip()
                    and segment.style
                    and segment.style.color is not None
                ):
                    drawn.add(_hex_of(segment.style.color))
                x += width
    assert amber not in drawn, (amber, drawn)


@pytest.mark.parametrize("size", _SIZES)
async def test_a_switch_the_read_did_not_see_shows_on_and_asks_for_a_restart(
    size: tuple[int, int],
) -> None:
    """R1-04: the command turned it on; the read still says off."""
    made = sup.app(delegation="off")  # the stub's read stays off
    async with made.run_test(size=size) as pilot:
        await _open(pilot)
        await pilot.press("space")
        await sup.settle(pilot, 30)
        said = _panel(made)
        look = cast(cli_tui.DelegationScreen, made.screen)._claude_look()[0]
        steps = _steps(made)
    assert look is True, said
    assert "Delegation is on. Restart Claude Code to start using it." in said, said
    assert "still reports" not in said, said
    assert "Delegation is off" not in said, said
    failed = tui_design().glyphs.failed
    assert not [s for s in steps if s.startswith(failed)], steps


@pytest.mark.parametrize("size", _SIZES)
async def test_with_no_model_space_is_not_offered_and_says_what_to_do(
    size: tuple[int, int],
) -> None:
    """R1-05."""
    made = sup.app(delegation="off", chosen=cli_tui.ModelTuiSelection)
    async with made.run_test(size=size) as pilot:
        await _open(pilot)
        before = sup.screen_text(made)
        await pilot.press("space")
        await sup.settle(pilot, 12)
        after = " ".join(sup.screen_text(made).replace("│", " ").split())
    assert "space turn on" not in before, before
    assert "Add a model first with /config" in after, after


@pytest.mark.parametrize("size", _SIZES)
async def test_an_unread_state_is_said_once_and_whole(size: tuple[int, int]) -> None:
    """R1-06."""
    made = sup.app(delegation="unknown")
    async with made.run_test(size=size) as pilot:
        await _open(pilot)
        said = _panel(made)
    sentence = "onex could not read the delegation state. Reopen this tab to try again."
    assert said.count(sentence) == 1, said
    assert "(not read)" not in said, said
    assert "not read yet" not in said, said
    assert "could not be read" not in said, said


def test_a_failed_toast_is_two_short_lines() -> None:
    """W3-a: the toast says only that delegation was not turned on or off."""
    words = tui_design().words
    for key in ("delegation_toast_not_on", "delegation_toast_not_off"):
        assert len(words[key]) <= 40, words[key]
        assert "\n" not in words[key]


def test_switch_steps_say_the_onex_plugin() -> None:
    """W1: the steps the switch shows."""
    words = tui_design().words
    assert words["deleg_step_check"] == "Checking Claude Code"
    assert words["deleg_step_run_on"] == "Turning on the onex plugin"
    assert words["deleg_step_run_off"] == "Turning off the onex plugin"
    assert words["deleg_step_read"] == "Checking it worked"
    assert json.dumps(words).count("Automatic hook") == 0


# Amended 2026-12-06 (OMN-26620, integration: onex doctor now says why a switch
# failed, so the message sends the person there to see why)
NOT_UPDATED = (
    "onex could not update the onex plugin in Claude Code. "
    "Run onex doctor to see why, then try again."
)


def _upgraded_from_002(env: Any) -> Path:
    """Claude Code as onex 0.0.2 left it: the onex plugin at 0.3.3 without the
    prompt hook, enabled, beside the old onex-delegation plugin; a
    `plugin update` that keeps the old copy, as seen on 2026-12-06."""
    env.configure({CUSTOMER: True, LEGACY: True}, stale_update=True)
    old = env.root / "old-package/.claude-plugin"
    old.mkdir(parents=True)
    (old / "plugin.json").write_text(json.dumps({"name": "onex", "version": "0.3.3"}))
    registry = env.root / "plugins/installed_plugins.json"
    data = json.loads(registry.read_text())
    data["plugins"][CUSTOMER][0].update(installPath=str(old.parent), version="0.3.3")
    registry.write_text(json.dumps(data))
    return registry


def test_an_upgrade_from_the_old_plugins_ends_with_the_onex_plugin_alone(
    machine: Any,
) -> None:
    """E2E-2: a current onex updates the older plugin itself."""
    registry = _upgraded_from_002(machine)
    code, doc = machine.run("on")
    assert code == 0, doc
    assert machine.plugins() == {CUSTOMER: True}
    assert set(json.loads(registry.read_text())["plugins"]) == {CUSTOMER}
    assert machine.mask
    assert "Update onex" not in json.dumps(doc)


def test_a_plugin_update_that_fails_names_it_and_keeps_the_working_setup(
    machine: Any,
) -> None:
    """E2E-2: the update cannot bring the hook. The sentence names the update;
    the old plugin stays until the onex plugin works (the rule of
    test_skill_only_install_must_gain_hook_before_migration, kept)."""
    registry = _upgraded_from_002(machine)
    (machine.root / "package/hooks/hooks.json").unlink()
    code, doc = machine.run("on")
    assert code == 1, doc
    assert doc["fix"] == NOT_UPDATED, doc
    assert set(json.loads(registry.read_text())["plugins"]) == {CUSTOMER, LEGACY}
