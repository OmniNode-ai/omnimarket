"""Every key in the onex TUI, one standard format, and every named key works
(OMN-26620, operator 2026-12-05: "check all keys in onex and make sure we use
them in standard format"; fixes 1-7 approved).

Failure modes, from the 2026-12-05 audit of 80 bindings, 30 hints, 7 ? lists:
  K1  one key, several spellings ("pageup", "pagedown", "pgdn pgup"), or two
      keys on one ? row; a ? list row that starts in capitals.
  K2  one action, several words: "esc close", "esc cancels" beside "esc back".
  K3  a key a hint names does nothing on its page (the Resume page's "?"
      typed into the search; its "enter open" with nothing to open).
  K4  a ? list names a key no screen binds.
  K5  the same job on different keys: change key (k here, ctrl+k there),
      details (d, i).
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_stack, cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_shell import HintLine
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect import tui_parts

__all__ = ["offline"]
offline = sup.offline
pytestmark = [pytest.mark.unit, pytest.mark.timeout(180)]

_FOLDER = Path(cli_tui.__file__).parent
#: The one spelling of each key (K1).
_NAMED = {"esc", "enter", "space", "tab", "↑↓", "pgup", "pgdn", "/", "?", "type"}
# Amended 2026-12-06 (OMN-26620 Amendment 23, item 35): every bound key is
# now listed, so the Dashboard's home and end and the prompt's alt+up/down
# (one spelling each) are standard names too.
_NAMED |= {"home", "end", "alt+↑↓"}
# Amended 2026-12-06 (OMN-26620 Amendment 23, item 30): shift+tab is a real
# binding (previous page, cli_tui.py) with one spelling, so it is a standard name.
_NAMED |= {"shift+tab"}
# Amended 2026-12-08 (OMN-26620 Amendment 24, the operator's choice): delete is a real
# binding (remove, on the model lists and on Docker) with one spelling.
_NAMED |= {"delete"}
# Amended 2026-12-08 (OMN-19998): f2 is the one spelling of the debug drawer's
# toggle (cli_tui.py), so it is a standard name.
_NAMED |= {"f2"}
# Amended 2026-12-23 (OMN-26620 AC202, the operator's choice): @ chooses a file for the
# task being typed, with one spelling.
_NAMED |= {"@"}
# Amended 2026-12-24 (OMN-26620 AC201, the operator's choice): + starts a follow-up,
# with one spelling.
_NAMED |= {"+"}
# Amended 2026-12-25 (OMN-26620 AC232, the operator's choice): ←→ moves between the
# buttons of the update window, with one spelling.
_NAMED |= {"←→"}
_KEY = re.compile(r"^(?:ctrl\+[a-z]|[a-z])$")
#: How a hint's key is pressed.
_PRESS = {
    "esc": "escape",
    "?": "question_mark",
    "/": "slash",
    "↑↓": "down",
    "←→": "right",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "type": "a",
}
_PAGES = (
    "config",
    "model",
    "delegation",
    "dashboard",
    "docker",
    "settings",
    "theme",
    "resume",
)


def _standard(key: str) -> bool:
    return key in _NAMED or bool(_KEY.match(key))


def _hints() -> dict[str, str]:
    """Every footer line the words hold: parts are 'key action', split by ' · '."""
    words = tui_design().words
    return {"activity.line": tui_design().activity.line} | {
        name: value
        for name, value in words.items()
        if (
            isinstance(value, str)
            and (name.startswith("hint_") or name.endswith(("_hint", "_keys", "_foot")))
            and name not in ("hint_separator",)
        )
        or name in ("add_saved_key", "status_working", "dash_keys_running")
    }


def _parts(sentence: str) -> list[tuple[str, str]]:
    out = []
    for part in sentence.split(" · "):
        key, _, action = part.strip().partition(" ")
        if "{" not in part:  # "Key {key} ● works", "{frame} {verb}…"
            out.append((key, action))
    return out


def test_one_spelling_per_key() -> None:
    """K1, K2: hints and ? lists."""
    wrong = []
    for name, sentence in _hints().items():
        for key, action in _parts(sentence):
            if key in ("working", "{seconds}s"):
                continue
            if not _standard(key):
                wrong.append(f"{name}: {key!r}")
            if key == "esc" and action not in ("back", "cancel"):
                wrong.append(f"{name}: esc {action!r}")
    design = tui_design()
    for group in (design.picker_keys, *design.keys):
        for key, words in group.rows:
            if not (_standard(key) or (key.startswith("/") and key[1:].isalpha())):
                wrong.append(f"{group.title}: {key!r}")
            if words[:1] != words[:1].lower():
                wrong.append(f"{group.title}: {words!r}")
    assert not wrong, wrong


def _bound() -> set[str]:
    keys = set()
    for path in {*_FOLDER.glob("cli_*.py"), *tui_parts.FILES}:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Binding":
                first = node.args[0]
                if isinstance(first, ast.Constant):
                    keys.update(first.value.split(","))
            # Amended 2026-12-06 (OMN-26620 Amendment 23, item 35): the ? list
            # now names every key, including c on a moved-to answer, which an
            # on_key handler takes (event.key == "c") rather than a Binding.
            if (
                isinstance(node, ast.Compare)
                and isinstance(node.left, ast.Attribute)
                and node.left.attr == "key"
                and isinstance(node.ops[0], ast.Eq)
                and isinstance(node.comparators[0], ast.Constant)
                and isinstance(node.comparators[0].value, str)
            ):
                keys.add(node.comparators[0].value)
    if cli_tui.OnexTui.ENABLE_COMMAND_PALETTE:  # Textual's own palette key
        keys.add(cli_tui.OnexTui.COMMAND_PALETTE_BINDING)
    return keys


def test_every_listed_key_is_bound() -> None:
    """K4: a letter or ctrl key a ? list names is bound by some screen."""
    bound = _bound()
    design = tui_design()
    missing = [
        f"{group.title}: {key}"
        for group in (design.picker_keys, *design.keys)
        for key, _ in group.rows
        if _KEY.match(key) and key not in bound
    ]
    assert not missing, missing


def _with_a_past_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """Amended 2026-12-06 (OMN-26620 Amendment 23, item 41): the Resume page has its search
    and its list only when there are past tasks."""
    from datetime import UTC, datetime

    from omnimarket.nodes.node_onex_setup_effect.cli_history import PastTask

    task = PastTask(
        at=datetime(2026, 12, 4, 9, 0, tzinfo=UTC),
        prompt="explain a regex",
        answer="done",
        model="Qwen3.8-27B",
        ok=True,
        saved_usd=None,
    )
    monkeypatch.setattr(cli_tui, "read_history", lambda: (task,))


@pytest.mark.parametrize("page", [*_PAGES, "privacy"])
async def test_every_key_listed_for_a_page_is_bound_there(
    page: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K4: the ? page named four keys to scroll the Dashboard, which has no more to scroll."""
    _with_a_past_task(monkeypatch)
    listed = [
        pressed
        for group in tui_design().keys
        if group.page == {"theme": "themes"}.get(page, page)
        for key, _ in group.rows
        for pressed in (("up", "down") if key == "↑↓" else (_PRESS.get(key, key),))
    ]
    app = sup.app()
    async with app.run_test(size=(140, 44)) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, page)
        await sup.settle(pilot, 12)
        assert len(app.screen_stack) > 1, page
        bound = set(app.screen.active_bindings)
    assert listed
    assert not [key for key in listed if key not in bound]


def _state(app) -> tuple:
    focused = app.screen.focused
    return (
        type(app.screen).__name__,
        getattr(focused, "id", None),
        sup.screen_text(app),
        len(app.screen_stack),
    )


async def _hint_keys(page: str) -> list[str]:
    app = sup.app()
    async with app.run_test(size=(140, 44)) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, page)
        hints = [str(h.render()) for h in app.screen.query(HintLine)]
    assert hints, page
    return [key for key, _ in _parts(hints[0])]


@pytest.mark.parametrize("page", _PAGES)
async def test_every_hinted_key_does_something(
    page: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """K3: each key the page's footer names changes what is on screen, or
    (r on the Dashboard, whose figures are the same) reads again."""
    reads: list[str] = []
    real = cli_tui.OnexTui.read_usage_again

    def counted(self, *args, **kwargs):
        reads.append("usage")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(cli_tui.OnexTui, "read_usage_again", counted)
    # Amended 2026-12-06 (OMN-26620 Amendment 23, item 35): Docker's footer
    # now names r refresh; like the Dashboard's r it reads again, and the
    # stack it reads is the same.
    real_docker = cli_tui.OnexTui.docker_state

    async def counted_docker(self, *args, **kwargs):
        reads.append("docker")
        return await real_docker(self, *args, **kwargs)

    monkeypatch.setattr(cli_tui.OnexTui, "docker_state", counted_docker)

    # Docker's footer names s, and pressing it runs the real `onex stack start`:
    # compose is faked so the run never starts the stack on this machine.
    async def compose(_cmd: list[str]) -> tuple[int, str, str]:
        return 0, "", ""

    monkeypatch.setattr(cli_stack, "run_compose", compose)
    idle = []
    for key in await _hint_keys(page):
        app = sup.app()
        async with app.run_test(size=(140, 44)) as pilot:
            await sup.start(pilot)
            await sup.command(pilot, page)
            before, read = _state(app), len(reads)
            await sup.settle(pilot, 12)
            assert _state(app) == before, (page, key, "changed with no key")
            await pilot.press(_PRESS.get(key, key))
            await sup.settle(pilot, 12)
            if _state(app) == before and len(reads) == read:
                idle.append(key)
    assert not idle, (page, idle)


async def test_question_mark_on_the_resume_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """K3: ? on an empty search opens the keys; in typed words it is a letter."""
    _with_a_past_task(monkeypatch)
    app = sup.app()
    async with app.run_test(size=(140, 44)) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "resume")
        search = app.screen.query_one("#resume-search")
        assert app.screen.focused is search
        await pilot.press("question_mark")
        await sup.settle(pilot)
        assert type(app.screen).__name__ == "KeysScreen"
        await pilot.press("escape")
        await sup.settle(pilot)
        await pilot.press("a", "b", "question_mark")
        await sup.settle(pilot)
        assert type(app.screen).__name__ == "ResumeScreen"
        assert search.value == "ab?"


async def test_change_key_is_ctrl_k_on_providers_too() -> None:
    """K5: the Providers page says ctrl+k, and both ctrl+k and k work."""
    for key in ("ctrl+k", "k"):
        app = sup.app()
        async with app.run_test(size=(140, 44)) as pilot:
            await sup.start(pilot)
            await sup.command(pilot, "config")
            hint = str(app.screen.query(HintLine).first().render())
            assert "ctrl+k change key" in hint, hint
            await pilot.press(key)
            await sup.settle(pilot)
            assert type(app.screen).__name__ == "KeyScreen", key


async def test_details_open_and_close_on_d() -> None:
    """K5: d opens a model's details and closes them again."""
    app = sup.app()
    async with app.run_test(size=(140, 44)) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "model")
        await pilot.press("d")
        await sup.settle(pilot)
        assert type(app.screen).__name__ == "ModelDetailsScreen"
        await pilot.press("d")
        await sup.settle(pilot)
        assert type(app.screen).__name__ == "ModelPickScreen"


def _strings(value) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v)]
    return []


def test_no_capital_key_in_any_sentence() -> None:
    """Operator 2026-12-06: key names lowercase in sentences too, as in the
    footers and ? lists ("press space", "esc cancel", "ctrl+s")."""
    import re

    capital = re.compile(r"\b(Esc|Enter|Space|Ctrl\+\w|Shift\+\w|PageUp|PageDown)\b")
    said = _strings(tui_design().model_dump())
    wrong = sorted({s for s in said if capital.search(s)})
    assert not wrong, wrong
