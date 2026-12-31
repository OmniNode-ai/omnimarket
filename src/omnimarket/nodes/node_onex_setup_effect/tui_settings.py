# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Settings, Themes and Resume pages of the onex TUI."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import cast

from rich.cells import cell_len, set_cell_size
from rich.console import Group
from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.color import Color
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option, OptionDoesNotExist

from omnimarket.handlers.shown_values import shown_money
from omnimarket.handlers.update_record import Choice, chosen, keep
from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
    cloud_key_page,
    cloud_ready,
    team_run,
)
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard import onex_root
from omnimarket.nodes.node_onex_setup_effect.cli_feedback import NotificationStore
from omnimarket.nodes.node_onex_setup_effect.cli_history import (
    HistoryUnreadableError,
    PastTask,
    read_history,
    search,
)
from omnimarket.nodes.node_onex_setup_effect.cli_selection import (
    INDENT,
    SELECT,
    TINT,
    RowBar,
    SelectList,
)
from omnimarket.nodes.node_onex_setup_effect.cli_shell import (
    FULL_WIDTH,
    Panel,
    SettingRow,
    set_button_words,
    setting_column,
)
from omnimarket.nodes.node_onex_setup_effect.cli_state_names import STATE_OFF, STATE_ON
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.cli_theme import theme_label
from omnimarket.nodes.node_onex_setup_effect.cli_welcome_motion import MotionSwitch
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_settings_page import (
    drew,
    followed,
    waits_for_task,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_settings_page import (
    ModelSetupSettingsRead,
    ModelSetupSettingsSeen,
    SignInShown,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _LOG,
    ModelTuiSelection,
    ProtocolTuiRunner,
    _environment_badge,
    _printable,
    _say,
    _summary,
    _tab_hint,
    apply_theme,
    settings_view,
)
from omnimarket.nodes.node_onex_setup_effect.tui_output import (
    AnswerMarkdown,
    _code_colours,
)
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import (
    KeysScreen,
    SignInScreen,
    _TabbedScreen,
    mount_shell,
)


class ThemePickScreen(ModalScreen[None]):
    """Themes from ctrl+p: each highlighted theme is shown at once (a live
    preview), Enter keeps it and remembers it, Esc puts the old one back."""

    DEFAULT_CSS = """
    ThemePickScreen { align: center middle; }
    ThemePickScreen > OptionList { width: 40; height: auto; max-height: 20; }
    """
    # ? works in every window (A23 item 1; OMN-26620 amendment 25, AC166).
    BINDINGS = [
        Binding("escape", "cancel", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="themes"))

    def __init__(self) -> None:
        super().__init__()
        self._before = ""

    def compose(self) -> ComposeResult:
        yield SelectList(id="themes")

    def on_mount(self) -> None:
        self._before = str(self.app.theme)
        themes = self.query_one("#themes", SelectList)
        names = sorted(self.app.available_themes)
        themes.set_labels({name: name for name in names})
        themes.border_title = tui_design().palette.themes_title
        themes.highlighted = names.index(self._before) if self._before in names else 0
        themes.focus()

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        if event.option.id:
            self.app.theme = event.option.id

    async def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        if event.option.id:
            await apply_theme(self.app, event.option.id)
        self.dismiss()

    def action_cancel(self) -> None:
        self.app.theme = self._before
        self.dismiss()


class CloudSetupScreen(ModalScreen[bool]):
    """Set up cloud work with one API key (OMN-27629, operator 2026-12-15: the onex
    TUI never sends anyone to a terminal command). The key goes to
    ``onex cloud login --api-key-stdin`` on stdin, never on a command line; the
    gateway says whose key it is. Esc or Cancel saves nothing."""

    CSS = """
    CloudSetupScreen { align: center middle; background: $background 60%; }
    #cs-box { width: 72; max-width: 90%; height: auto; border: round $primary; border-title-color: $primary; border-title-style: bold; padding: 1 2; background: $background; }
    #cs-about { height: auto; color: $text-muted; }
    #cs-field { margin-top: 1; border: round $border; background: transparent; }
    #cs-field:focus { border: round $primary; }
    #cs-said { height: auto; margin-top: 1; }
    #cs-buttons { height: 1; margin-top: 1; align-horizontal: right; }
    #cs-buttons Button { height: 1; min-width: 10; border: none; margin: 0 0 0 2; }
    """
    BINDINGS = [
        Binding("escape", "close", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="config"))

    def __init__(self, runner: ProtocolTuiRunner) -> None:
        super().__init__()
        self._runner = runner
        self._busy = False

    def compose(self) -> ComposeResult:
        with Vertical(id="cs-box") as box:
            box.border_title = _say("cloud_setup_title")
            yield Static(
                _say(
                    "cloud_setup_about",
                    where=_environment_badge() or "OmniNode",
                    page=cloud_key_page(),
                ),
                id="cs-about",
            )
            yield Input(
                placeholder=_say("cloud_setup_placeholder"),
                password=True,
                id="cs-field",
            )
            yield Static("", id="cs-said")
            with Horizontal(id="cs-buttons"):
                yield Button(_say("cloud_setup_cancel"), id="cs-cancel")
                yield Button(_say("cloud_setup_save"), id="cs-save", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#cs-field", Input).focus()

    def _say_here(self, words: str, role: str) -> None:
        self.query_one("#cs-said", Static).update(Text(_say(words), style=_style(role)))

    def action_close(self) -> None:
        if not self._busy:
            self.dismiss(False)

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        await self._save()

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "cs-cancel":
            self.action_close()
        elif event.button.id == "cs-save":
            await self._save()

    async def _save(self) -> None:
        if self._busy:
            return
        key = self.query_one("#cs-field", Input).value.strip()
        if not key:
            self._say_here("cloud_setup_empty", "warning")
            return
        self._busy = True
        self._say_here("cloud_setup_checking", "muted")
        try:
            code, _out, err = await self._runner.capture(
                ("cloud", "login", "--api-key-stdin"), stdin=key
            )
        except Exception:  # anything uncaught here closes the app with a traceback
            _LOG.debug("cloud setup failed to run", exc_info=True)
            code, err = 1, ""
        self._busy = False
        if code == 0:
            self.dismiss(True)
            return
        _LOG.debug("cloud setup refused (exit %s): %r", code, err.strip())
        self._say_here("cloud_setup_failed", "error")


class UpdatesSwitch(Vertical):
    """Settings' Updates row: what onex does about new versions, and the button that goes on
    to the next of the three (OMN-26620 AC234)."""

    DEFAULT_CSS = """
    UpdatesSwitch { height: auto; margin-top: 1; }
    """
    _NEXT: Mapping[Choice, Choice] = {"tell": "load", "load": "off", "off": "tell"}

    def compose(self) -> ComposeResult:
        yield SettingRow(id="supdates", classes="srow")
        yield Button("", id="settings-updates")

    def on_mount(self) -> None:
        self.show()

    def show(self) -> None:
        now = chosen(onex_root()) or "tell"
        state = _say(f"settings_updates_{now}")
        self.query_one("#supdates", SettingRow).update(
            _say("settings_updates", state=state)
        )
        button = self.query_one("#settings-updates", Button)
        button.label = _say(f"settings_updates_turn_{self._NEXT[now]}")
        button.refresh(layout=True)  # it keeps the width of the words before

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        app = cast("OnexApp", self.app)
        wanted = self._NEXT[chosen(onex_root()) or "tell"]
        if not keep(onex_root(), updates=wanted):
            app.toast(_say("settings_updates_unsaved"), "error")
            return
        self.show()
        app.updates_chosen(wanted)
        if wanted == "off":
            app.toast(_say("settings_updates_still"), "info")


class SettingsScreen(ModalScreen[None]):
    """/settings: the account, the environment with a switch, the dashboard and the
    theme (OMN-25070 AC12). Every value is read by the sign-in node's own
    ``settings_view``, the function ``onex settings`` prints; a switch signs out of
    the old environment first, as the CLI does."""

    CSS = """
    SettingsScreen { align: center middle; }
    #sboard { width: 80; max-width: 96%; height: auto; border: round $primary; padding: 0 2; background: $panel; }
    /* A long value wraps in its own column; none is cut (f35, item 5). */
    .srow { height: auto; }
    /* Account and Look side by side, to the row above the key line; real
       buttons drawn as the tabs are, a rounded box, blue with the keyboard
       (Amendment 23, item 38). */
    SettingsScreen.-shelled #sboard { padding: 1 0 1 1; }
    /* Fitted to their content, ending on one row (screen review R1-13). */
    #spanels { layout: grid; grid-size: 2; grid-columns: 1fr 1fr; grid-rows: auto; grid-gutter: 0 1; height: auto; }
    #spanels Panel { width: 100%; height: 100%; padding: 1 1; }
    #senvs { height: auto; margin-top: 1; }
    #saccount-buttons { height: auto; }
    #saccount-buttons Button { margin-right: 1; }
    #settings-cloud { width: auto; min-width: 12; height: 3; border: round $border; padding: 0 1; background: transparent; color: $foreground; text-style: none; }
    #settings-cloud:focus { border: round $primary; color: $primary; text-style: bold; background: transparent; }
    #settings-cloud:hover { border: round $accent; background: transparent; }
    #senvs Static { margin: 1 0 0 0; }
    #saccount { text-style: bold; }
    #sdashboard, #senvironment { margin-top: 1; }
    #snotify { margin-top: 1; }
    #settings-theme, #settings-notify, #settings-motion, #settings-updates, #settings-signout, #senvs Button { width: auto; min-width: 12; height: 3; border: round $border; padding: 0 1; background: transparent; color: $foreground; text-style: none; }
    #settings-theme:focus, #settings-notify:focus, #settings-motion:focus, #settings-updates:focus, #settings-signout:focus, #senvs Button:focus { border: round $primary; color: $primary; text-style: bold; background: transparent; }
    #settings-theme:hover, #settings-notify:hover, #settings-motion:hover, #settings-updates:hover, #settings-signout:hover, #senvs Button:hover { border: round $accent; background: transparent; }
    /* Three rows are left below the account in a low window. */
    SettingsScreen.-short #settings-updates { border: none; height: 1; padding: 0; min-width: 1; text-style: underline; }
    #snote, #swaits { height: auto; display: none; margin-bottom: 1; }
    """
    BINDINGS = [
        Binding("escape", "cancel", _say("button_cancel")),
        Binding("question_mark", "keys", _say("keys_title"), show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="settings"))

    def compose(self) -> ComposeResult:
        # One title: the page's own, in the shell (Amendment 23, item 38).
        with Vertical(id="sboard"):
            yield Static("", id="snote")
            yield Static(_say("settings_waits_for_task"), id="swaits")
            with Horizontal(id="spanels"):
                with Panel(_say("settings_account_title"), id="saccount-panel"):
                    yield Static(
                        _say("settings_reading"), id="saccount", classes="srow"
                    )
                    environment = SettingRow(id="senvironment", classes="srow")
                    environment.display = False  # only with a choice (item 38)
                    yield environment
                    yield SettingRow(id="sdashboard", classes="srow")
                    # OMN-27629: what needs a sign-in, said plainly.
                    yield SettingRow(id="slocal", classes="srow")
                    yield SettingRow(id="scloud", classes="srow")
                    yield Horizontal(id="senvs")
                    with Horizontal(id="saccount-buttons"):
                        yield Button(_say("settings_sign_out"), id="settings-signout")
                        cloud = Button(
                            _say("settings_cloud_button"), id="settings-cloud"
                        )
                        cloud.display = False  # only while cloud is not ready
                        yield cloud
                    yield UpdatesSwitch()
                with Panel(_say("settings_look_title"), id="slook"):
                    yield SettingRow(id="stheme", classes="srow")
                    yield Button(_say("settings_theme_button"), id="settings-theme")
                    yield SettingRow(id="snotify", classes="srow")
                    yield Button("", id="settings-notify")
                    yield MotionSwitch()

    def on_mount(self) -> None:
        mount_shell(self, "settings")
        self.on_resize()
        self._show_notifications()
        self.run_worker(self._read(None), exclusive=True, group="settings")
        self.set_interval(0.5, self._show_waits)

    _seen = ModelSetupSettingsSeen()

    def _show_waits(self) -> None:
        """Say so while a task keeps the header on another environment than the page's."""
        self.query_one("#swaits").display = waits_for_task(
            self._seen, cast("OnexApp", self.app).kept_by_task()
        )

    def follow(self, now: SignInShown) -> None:
        """Read the page again when another window changed the environment or account
        it shows (OMN-27629 AC13); a read or switch under way ends first."""
        if any(
            w.group == "settings" and w.node is self and not w.is_finished
            for w in self.workers
        ):
            return
        self._seen, read_again = followed(self._seen, now)
        if read_again:
            self.run_worker(self._read(None), exclusive=True, group="settings")

    def on_resize(self) -> None:
        """Below 30 rows no blank row around the title (item 40), and the
        Local work line gives way to the Cloud work line (OMN-27629)."""
        short = self.app.size.height < _TabbedScreen.SHORT_HEIGHT
        self.set_class(short, "-short")
        self.query_one("#slocal", SettingRow).display = not short

    def _show_notifications(self) -> None:
        """The desktop notification switch (AC28): this machine's own, so it
        shows whether or not the account can be read."""
        on = cast("OnexApp", self.app).desktop_notifications
        state = _say(f"settings_notifications_{STATE_ON if on else STATE_OFF}")
        self.query_one("#snotify", SettingRow).update(
            _say("settings_notifications", state=state)
        )
        set_button_words(
            self.query_one("#settings-notify", Button),
            _say(f"settings_notifications_turn_{STATE_OFF if on else STATE_ON}"),
        )

    def shown_text(self) -> str:
        """What the person can read on this screen, for the tests and the log."""
        parts = [str(w.render()) for w in self.query(Static)]
        parts += [str(b.label) for b in self.query(Button)]
        return "\n".join(parts)

    async def _read(self, environment: str | None) -> None:
        """Read the account, or switch, and show it. Esc or closing onex can take the
        page away at any wait (OMN-28699): Textual turns ``display`` off as the
        removal starts, before the widgets go (``is_mounted`` stays on)."""
        app = cast("OnexApp", self.app)
        said: list[str] = []
        try:
            view = await asyncio.to_thread(settings_view, environment, said.append)
        except Exception:  # anything uncaught here closes the app with a traceback
            _LOG.debug("settings failed after saying %s", said, exc_info=True)
            if not self.display:
                return
            words = "settings_switch_failed"
            if environment is None:
                self.query_one("#saccount", Static).update("")
                self._seen = drew(self._seen, None)
                self._show_waits()
                words = "settings_read_failed"
                if app.sign_command_failed("settings"):
                    words += "_again"
            self._settings_note(Text(_say(words), style=_style("warning")))
            return
        if self.display:
            app.sign_command_worked("settings")
            await self._show(view, said, environment is not None)
        if environment is not None and app.is_running:
            app.refresh_status_soon()

    def _settings_note(self, text: Text) -> None:
        """A note above the panels, taking no row when there is none (item 38)."""
        note = self.query_one("#snote", Static)
        note.update(text)
        note.display = bool(text.plain.strip())

    async def _show(
        self, view: Mapping[str, object], said: list[str], here: bool
    ) -> None:
        page = cast("OnexApp", self.app).settings_page.handle(
            ModelSetupSettingsRead(
                view=view, said=tuple(said), team_run=team_run(), switched_here=here
            )
        )
        self.query_one("#saccount", Static).update(
            _say("settings_email", account=page.account or _say("header_signed_out"))
        )
        ready = cloud_ready()
        for row, words in (
            (
                "#senvironment",
                _say("settings_environment", environment=page.environment_shown),
            ),
            (
                "#sdashboard",
                _say("settings_dashboard", dashboard=view.get("dashboard") or ""),
            ),
            ("#slocal", _say("settings_local")),
            (
                "#scloud",
                _say("settings_cloud_ready" if ready else "settings_cloud_setup"),
            ),
            ("#stheme", _say("settings_theme", theme=theme_label(self.app.theme))),
        ):
            self.query_one(row, SettingRow).update(words)
        self.query_one("#settings-cloud", Button).display = not ready
        self._seen = drew(self._seen, page)
        self._show_waits()
        # Signed out, the button signs in; signed in, it signs out.
        self._signed_out = not page.account
        set_button_words(
            self.query_one("#settings-signout", Button),
            _say("settings_sign_in" if self._signed_out else "settings_sign_out"),
        )
        self._settings_note(Text("\n".join(page.notes)))
        envs = self.query_one("#senvs", Horizontal)
        await envs.remove_children()
        if not self.display:
            return
        self.query_one("#senvironment", SettingRow).display = page.environment_listed
        if page.others:
            switch = Static(_say("settings_switch"))
            switch.styles.width = setting_column()  # buttons in the values' column
            await envs.mount(switch)
            await envs.mount_all(Button(name, id=f"env-{name}") for name in page.others)

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        app = cast("OnexApp", self.app)
        button = event.button.id or ""
        if button == "settings-notify":
            wanted = not app.desktop_notifications
            if NotificationStore.save(wanted):
                app.desktop_notifications = wanted
                self._show_notifications()
            else:
                app.toast(_say("settings_notifications_unsaved"), "error")
        elif button == "settings-theme":
            await app.open_tab("themes")
        elif button == "settings-cloud":
            self.app.push_screen(
                CloudSetupScreen(app.runner_for_screens()),
                self._cloud_set_up,
            )
        elif button == "settings-signout" and getattr(self, "_signed_out", False):
            self.dismiss(None)
            app.push_screen(SignInScreen(again=True, replaces=False))
        elif button == "settings-signout":
            self.dismiss(None)
            await app.sign_out()
        elif button.startswith("env-"):
            self.run_worker(
                self._read(button.removeprefix("env-")),
                exclusive=True,
                group="settings",
            )

    def _cloud_set_up(self, saved: bool | None) -> None:
        """Back from Set up cloud: read the page again so Cloud says Ready."""
        if saved:
            cast("OnexApp", self.app).toast(_say("cloud_setup_done"), "success")
            self.run_worker(self._read(None), exclusive=True, group="settings")

    def on_screen_resume(self) -> None:
        """Back from /theme: show the theme just chosen."""
        self.query_one("#stheme", SettingRow).update(
            _say("settings_theme", theme=theme_label(self.app.theme))
        )

    def action_cancel(self) -> None:
        self.dismiss(None)


class _ThemeList(RowBar, OptionList):
    """The themes, onex's own first, then the terminal's, then the others A-Z,
    each group under its name (Amendment 23, item 44)."""

    def fill(self, names: list[str]) -> None:
        ours: list[str] = [n for n in ("onex-dark", "onex-light") if n in names]
        ours += sorted(n for n in names if n.startswith("onex-") and n not in ours)
        terminal = sorted(n for n in names if n.startswith("ansi-"))
        others = sorted(n for n in names if n not in ours and n not in terminal)
        self.clear_options()
        for heading, group in (
            ("themes_group_onex", ours),
            ("themes_group_terminal", terminal),
            ("themes_group_others", others),
        ):
            if not group:
                continue
            self.add_option(
                Option(
                    Text(" " + _say(heading), _style("muted", "bold")), disabled=True
                )
            )
            self.add_options(Option(Text(f"{INDENT}{name}"), id=name) for name in group)

    def show(self, name: str) -> None:
        """Highlight ``name``, or the first theme when it is not listed."""
        try:
            self.highlighted = self.get_option_index(name)
        except OptionDoesNotExist:
            self.highlighted = next(
                at
                for at in range(self.option_count)
                if not self.get_option_at_index(at).disabled
            )


class ThemeScreen(_TabbedScreen[None]):
    """/theme as a full screen: every theme, a live preview and its colour swatches."""

    TAB = "themes"
    NOTE = "#tnote"
    NOTE_FOLDS = True

    def action_tab(self, step: int) -> None:
        """Not one of the tabs: Tab and Shift+Tab move between this screen's parts."""
        if step > 0:
            self.focus_next()
        else:
            self.focus_previous()

    PROBLEM = "problem_themes"

    CSS = """
    ThemeScreen { align: center middle; }
    #tboard { width: 92%; max-width: 160; height: 92%; border: round $primary; padding: 0 2; background: $panel; }
    ThemeScreen.-shelled #tboard { padding: 1 0 1 1; }
    #tboard .summary { display: none; }
    #thead { height: 1; }
    ThemeScreen.-shelled #thead { display: none; }
    #ttitle { width: 1fr; text-style: bold; color: $primary; }
    #tbody { height: 1fr; margin-top: 1; }
    ThemeScreen.-shelled #tbody { margin-top: 0; }
    #tlist { width: 34; height: 1fr; border: round $border; }
    #tlist > .option-list--option-disabled { color: $muted; }
    ThemeScreen.-narrow #tlist { width: 28; }
    #tpreview { width: 1fr; height: 1fr; border: round $primary; padding: 1 2; margin-left: 1; overflow-y: auto; }
    #tnote { height: 1; margin-top: 1; }
    """
    BINDINGS = [Binding("escape", "cancel", _say("button_cancel"))]

    _SWATCHES = ("primary", "secondary", "accent", "success", "warning", "error")

    def __init__(self, selection: ModelTuiSelection) -> None:
        super().__init__()
        self._selection = selection
        self._before = ""

    def compose(self) -> ComposeResult:
        with Vertical(id="tboard"):
            yield _summary(self._selection)
            with Horizontal(id="thead"):
                yield Static(Text(_say("themes_title")), id="ttitle")
            with Horizontal(id="tbody"):
                yield _ThemeList(id="tlist", classes=SELECT)
                yield Static("", id="tpreview")
            note = Static("", id="tnote")
            note.display = False
            yield note

    def on_mount(self) -> None:
        self.set_class(self.app.size.width < FULL_WIDTH, "-narrow")
        self._before = str(self.app.theme)
        themes = self.query_one("#tlist", _ThemeList)
        themes.fill(list(self.app.available_themes))
        themes.border_title = _say("themes_list_title")
        self.query_one("#tpreview", Static).border_title = _say("themes_preview_title")
        themes.show(self._before)
        themes.focus()
        self._preview(self._before)

    def on_resize(self) -> None:
        super().on_resize()
        self.set_class(self.app.size.width < FULL_WIDTH, "-narrow")

    def _preview(self, name: str) -> None:
        theme = self.app.available_themes.get(name)
        if theme is None:
            return
        text = Text()
        text.append(f"{name}\n\n", _style("primary", "bold"))
        text.append(_say("themes_sample_heading") + "\n", _style("foreground", "bold"))
        text.append(_say("themes_sample_text") + "\n\n", _style("muted"))
        # Rows as the pages draw them (Amendment 23, item 44): the selected
        # model, Ready; one Not working; and a key line.
        text.append(_say("themes_sample_header") + "\n", _style("muted"))
        text.append_text(self._sample_row(1, True))
        text.append("\n")
        text.append_text(self._sample_row(2, False))
        text.append("\n\n")
        text.append_text(_tab_hint("hint_themes"))
        text.append("\n\n")
        for role in self._SWATCHES:
            colour = getattr(theme, role, None) or theme.primary
            # A theme names colours the Textual way (ansi_blue): Rich takes
            # them converted, or the preview ends onex (T1).
            swatch = Style(color=Color.parse(str(colour)).rich_color)
            text.append(tui_design().drawing.swatch[:3] + " ", swatch)
        self.query_one("#tpreview", Static).update(text)

    def _sample_row(self, place: int, ready: bool) -> Text:
        """One row of the Models table, drawn in the theme on screen."""
        model = _say(
            "themes_sample_model_ready" if ready else "themes_sample_model_failed"
        )
        status = _say("model_row_ready" if ready else "model_row_failed")
        cells = f"{place}  {set_cell_size(model, 22)} "
        mark = f"{_say('strip_dot')} {status}"
        tint = self.app.theme_variables.get(TINT, "")
        bar = tui_design().selection.bar
        if not ready:
            row = Text(f" {cells}")
            row.append(mark, _style("error"))
            return row
        if tint.startswith("ansi"):  # an ANSI theme: reverse video (item 43)
            row = Text(
                bar,
                Style(color=Color.parse(self.app.theme_variables["accent"]).rich_color),
            )
            row.append(f"{cells}{mark}", Style(bold=True, reverse=True))
            return row
        ground = (
            Style(bgcolor=Color.parse(tint).rich_color, bold=True)
            if tint
            else Style(bold=True)
        )
        row = Text(bar, ground + Style.parse(_style("accent")))
        row.append(cells, ground)
        row.append(mark, ground + Style.parse(_style("success")))
        return row

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        if event.option.id:
            self.app.theme = event.option.id
            self._preview(event.option.id)

    async def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        if event.option.id:
            kept = await apply_theme(self.app, event.option.id)
            # Chosen: Esc no longer puts the old one back.
            self._before = event.option.id
            said = "themes_kept" if kept else "themes_not_kept"
            self._note(
                Text(
                    _say(said, theme=event.option.id),
                    style=_style("success" if kept else "warning"),
                )
            )

    def restyle(self) -> None:
        """The theme changed: the key line is drawn again in its colours."""
        self.show_hint()

    def action_cancel(self) -> None:
        self.app.theme = self._before
        self._close()


def _task_row(task: PastTask, width: int) -> Text:
    """One past task in ``width`` cells: when, its first line, and, with room,
    its model and saving. The mark is green when done, red when not."""
    when = (
        task.at.astimezone().strftime(_say("resume_when")) if task.at else ""
    ).ljust(12)
    glyphs = tui_design().glyphs
    mark = glyphs.done if task.ok else glyphs.failed
    wide = width >= 80
    saved = "" if task.saved_usd is None else shown_money(task.saved_usd, 2)
    tail = f"{set_cell_size(task.model, 24)}  {mark}  {saved:>7}" if wide else mark
    room = max(width - cell_len(when) - cell_len(tail) - 4, 8)
    title = task.title
    if cell_len(title) > room:
        title = set_cell_size(title, room - 1).rstrip() + _say("resume_cut")
    colour = _style("success" if task.ok else "error")
    row = Text(f"{when}  {set_cell_size(title, room)}  ")
    if wide:
        row.append(f"{set_cell_size(task.model, 24)}  ")
    row.append(mark, colour)
    if wide:
        row.append(f"  {saved:>7}")
    return row


class _ResumeSearch(Input):
    """? on the empty search is the page's keys key; typed, it is a letter."""

    def check_consume_key(self, key: str, character: str | None) -> bool:
        if key == "question_mark" and not self.value:
            return False
        return super().check_consume_key(key, character)


class ResumeScreen(_TabbedScreen[None]):
    """/resume (OMN-26620 AC32): past tasks, newest first, searched as you type.
    Enter shows a task and its answer; nothing is run again."""

    CSS = """
    ResumeScreen { background: $background; }
    #rpage { height: 1fr; padding: 1 1; }
    #rpanel { height: 1fr; border: round $accent; border-title-color: $accent; border-title-style: bold; padding: 1 2; }
    #resume-search { height: 1; border: none; padding: 0; background: $surface; margin-bottom: 1; }
    #resume-list { height: 1fr; border: none; padding: 0; background: $background; scrollbar-size-vertical: 0; }
    #resume-card { height: 1fr; display: none; }
    #resume-card Static { height: auto; }
    #resume-none { height: auto; color: $muted; }
    #rnote { height: auto; margin-top: 1; }
    """
    TAB = "resume"
    #: The search takes the keyboard only once it shows (Amendment 23, item
    #: 41): a hidden search must not swallow typed letters ("" and not None:
    #: None means the app's own choice).
    AUTO_FOCUS = ""
    #: Past tasks are Delegation's history: its tab shows as open (2026-12-05).
    SHELL_TAB = "delegation"
    NOTE = "#rnote"
    NOTE_FOLDS = True
    PROBLEM = "problem_resume"
    BINDINGS = [
        Binding("escape", "cancel", _say("button_cancel")),
        Binding("question_mark", "keys_or_type", priority=True, show=False),
    ]

    def action_keys_or_type(self) -> None:
        """? opens the keys, as the page's footer says; in typed words it is
        a letter, as at the task prompt (2026-12-05)."""
        search = self.query_one("#resume-search", Input)
        if self.focused is search and search.value:
            search.insert_text_at_cursor("?")
        else:
            self.action_keys()

    def hint_key(self) -> str:
        cards = self.query("#resume-card")
        if cards and cards.first().display:  # a task is open (review R2-7)
            return "hint_resume_open"
        return "hint_resume" if self._shown_tasks else "hint_resume_empty"

    def __init__(self, selection: ModelTuiSelection) -> None:
        super().__init__()
        self._selection = selection
        self._tasks: tuple[PastTask, ...] = ()
        self._shown_tasks: tuple[PastTask, ...] = ()

    def compose(self) -> ComposeResult:
        with Vertical(id="rpage"):
            with Vertical(id="rpanel", classes="dp-panel"):
                # Amendment 23, item 41: no search until there is something
                # to search; an empty history is said inside the panel.
                search = _ResumeSearch(
                    placeholder=_say("resume_search"), id="resume-search"
                )
                search.display = False
                yield search
                none = Static(_say("resume_empty"), id="resume-none")
                none.display = False
                yield none
                yield SelectList(id="resume-list")
                with VerticalScroll(id="resume-card"):
                    yield Static(id="resume-text")
            note = Static("", id="rnote")
            note.display = False
            yield note

    def on_mount(self) -> None:
        self.query_one("#rpanel").border_title = _say("resume_title")
        self.run_worker(self._read(), group="history", exclusive=True)

    async def _read(self) -> None:
        try:
            self._tasks = await asyncio.to_thread(read_history)
        except HistoryUnreadableError as error:
            _LOG.warning("the task history could not be read: %r", error)
            # Said inside the panel, where an empty history is (item 41).
            none = self.query_one("#resume-none", Static)
            none.update(Text(_say(self.PROBLEM), style=_style("warning")))
            none.display = True
            return
        self.query_one("#resume-none").display = not self._tasks
        search = self.query_one("#resume-search", Input)
        search.display = bool(self._tasks)
        if self._tasks:
            search.focus()
        self._fill()

    def _fill(self) -> None:
        typed = self.query_one("#resume-search", Input).value
        self._shown_tasks = search(self._tasks, typed)
        rows = self.query_one("#resume-list", SelectList)
        # Inside the list: less the row's indent and the scrollbar.
        width = (rows.size.width or self.app.size.width - 28) - 4
        rows.set_labels(
            {str(i): _task_row(t, width) for i, t in enumerate(self._shown_tasks)}
        )
        if self._shown_tasks:
            rows.highlighted = 0
        self.show_hint()

    def on_resize(self) -> None:
        super().on_resize()
        if self.query("#resume-list"):
            self.call_after_refresh(self._fill)

    def on_input_changed(self, event: Input.Changed) -> None:
        event.stop()
        self._fill()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self._open(self.query_one("#resume-list", SelectList).highlighted)

    def on_key(self, event: events.Key) -> None:
        """The arrows move the list while the search line keeps the keyboard."""
        if event.key in ("up", "down") and self.focused is not None:
            if self.query_one("#resume-card", VerticalScroll).display:
                return  # an open task: the arrows scroll it
            rows = self.query_one("#resume-list", SelectList)
            event.stop()
            event.prevent_default()
            if event.key == "up":
                rows.action_cursor_up()
            else:
                rows.action_cursor_down()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self._open(event.option_index)

    def action_field(self, step: int) -> None:
        self.on_key(events.Key("down" if step > 0 else "up", None))

    def action_tab(self, step: int) -> None:
        """Not one of the pages Tab cycles: Tab moves between this page's parts."""
        if step > 0:
            self.focus_next()
        else:
            self.focus_previous()

    def _open(self, at: int | None) -> None:
        if at is None or at >= len(self._shown_tasks):
            return
        task = self._shown_tasks[at]
        text = Text()
        when = task.at.astimezone().strftime(_say("resume_when")) if task.at else ""
        saved = (
            _say("resume_not_measured")
            if task.saved_usd is None
            else _say("resume_saved", saved=shown_money(task.saved_usd, 2))
        )
        outcome = _say("resume_ok" if task.ok else "resume_failed")
        text.append(
            _say("hint_separator").join(
                p for p in (when, task.model, outcome, saved) if p
            )
            + "\n\n",
            _style("muted"),
        )
        text.append(task.asked + "\n", _style("foreground", "bold"))
        answer = task.answer.strip()
        self.query_one("#resume-text", Static).update(
            Group(
                text,
                AnswerMarkdown(_printable(answer), code_theme=_code_colours())
                if answer
                else Text("\n" + _say("resume_no_answer")),
            )
        )
        self.query_one("#resume-search").display = False
        self.query_one("#resume-list").display = False
        card = self.query_one("#resume-card", VerticalScroll)
        card.display = True
        card.focus()
        self.show_hint()

    def action_cancel(self) -> None:
        card = self.query_one("#resume-card", VerticalScroll)
        if not card.display:
            self._close()
            return
        card.display = False
        self.query_one("#resume-search").display = bool(self._tasks)
        self.query_one("#resume-list").display = True
        self.query_one("#resume-search").focus()
        self.show_hint()

    def _show_selection(self) -> None:
        """The setup does not change the history: the rows are drawn again."""
        if self.query("#resume-list"):
            self._fill()
