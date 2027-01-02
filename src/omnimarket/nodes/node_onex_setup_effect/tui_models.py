# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The Models page of the onex TUI, and adding models."""

from __future__ import annotations

import asyncio
import contextlib
from collections import Counter
from collections.abc import Sequence
from functools import partial
from typing import TYPE_CHECKING, ClassVar, cast
from urllib.parse import urlparse

from pydantic import SecretStr
from rich.cells import cell_len
from rich.console import RenderableType
from rich.table import Table
from rich.text import Text
from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, ScrollableContainer, Vertical, VerticalScroll
from textual.css.query import NoMatches
from textual.message import Message
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import Button, DataTable, Input, RadioSet, Static

from omnimarket.handlers.container.container_overlay_dependencies import (
    packaged_contract_value,
)
from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.nodes.node_onex_setup_effect import cli_config_page
from omnimarket.nodes.node_onex_setup_effect.cli_config_page import where_words
from omnimarket.nodes.node_onex_setup_effect.cli_model_page import ShownModel
from omnimarket.nodes.node_onex_setup_effect.cli_model_page import (
    details as model_details,
)
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import (
    ModelTable,
    ProviderModelTable,
    context_words,
    entry_key,
    model_title,
    price_pair,
    row_status,
)
from omnimarket.nodes.node_onex_setup_effect.cli_shell import HintLine, Panel
from omnimarket.nodes.node_onex_setup_effect.cli_theme import style as _style
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_cloud_key import (
    first_step,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_stored_status import (
    HandlerSetupStoredStatus,
)
from omnimarket.nodes.node_onex_setup_effect.handlers.handler_setup_undo_removal import (
    with_cloud_lines,
)
from omnimarket.nodes.node_onex_setup_effect.model_readiness import models_that_can_run
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    ModelSetupPickerProvider,
    setup_provider_traits,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_save_models import (
    ModelSetupModelsSaved,
    ModelSetupSaveModels,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import ModelTuiUsage
from omnimarket.nodes.node_onex_setup_effect.tui_app import OnexApp
from omnimarket.nodes.node_onex_setup_effect.tui_base import (
    _CATALOG,
    _KEYS,
    _LOG,
    _SAVED_KEY,
    _STACK_WIDTH,
    ListModels,
    LoadIndex,
    ModelTuiDelegationChoice,
    ModelTuiSelection,
    ModelTuiSetupChoice,
    ProtocolTuiRunner,
    ReadServer,
    StoredKey,
    TestedCatalog,
    _base,
    _default_index,
    _default_read_server,
    _discovered_models,
    _hint,
    _hint_text,
    _hosted,
    _is_route,
    _keyed_server,
    _label,
    _lazy,
    _list_and_remember_models,
    _listed_entry,
    _listing_problem,
    _on_server,
    _picker,
    _provider_labels,
    _removes_last_runnable,
    _safe_index,
    _safe_server,
    _say,
    _server_entry,
    _slow_job,
    _step_rail,
    _stored_key,
    _summary,
    _tab_hint,
    _tests_stamp,
    _when_words,
)
from omnimarket.nodes.node_onex_setup_effect.tui_tabs import (
    Choice,
    KeyScreen,
    KeysScreen,
    _TabbedScreen,
    _when_built,
)

if TYPE_CHECKING:
    from omnimarket.handlers.model_catalog import ModelsDevIndex


class RemoveProviderScreen(ModalScreen[bool]):
    """Asked before a provider is removed; Cancel is chosen until the user
    moves to Remove, so Enter on a slip keeps the key (Y6)."""

    CSS = """
    RemoveProviderScreen { align: center middle; background: $background 60%; }
    #rm-box { width: 60; max-width: 90%; height: auto; border: round $error; border-title-color: $error; border-title-style: bold; padding: 1 2; background: $background; }
    #rm-question { height: auto; }
    #rm-buttons { height: 1; margin-top: 1; align-horizontal: right; }
    #rm-buttons Button { height: 1; min-width: 10; border: none; margin: 0 0 0 2; }
    #rm-yes { color: $error; }
    RemoveProviderScreen.-last #rm-box { border: round $warning; border-title-color: $warning; }
    RemoveProviderScreen.-last #rm-question { color: $warning; }
    """
    BINDINGS = [
        Binding("escape", "keep", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="config"))

    def __init__(
        self, question: str, *, last: bool = False, title: str | None = None
    ) -> None:
        super().__init__()
        self._question = question
        self._title = title or _say("remove_title")
        #: The last provider tasks can use: said in amber, Keep it / Remove
        #: anyway (OMN-26620 amendment 15).
        self._last = last

    def compose(self) -> ComposeResult:
        with Vertical(id="rm-box"):
            yield Static(self._question, id="rm-question")
            with Horizontal(id="rm-buttons"):
                yield Button(
                    _say("button_keep_it" if self._last else "button_cancel"),
                    id="rm-cancel",
                )
                yield Button(
                    _say("button_remove_anyway" if self._last else "button_remove"),
                    id="rm-yes",
                )

    def on_mount(self) -> None:
        self.query_one("#rm-box").border_title = self._title
        if self._last:
            self.add_class("-last")
        self.query_one("#rm-cancel", Button).focus()

    def action_keep(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "rm-yes")


class SetupScreen(_TabbedScreen[None]):
    """Add models, on the Model tab: one provider's models, read with the key
    just entered on Config, its saved key or its server's URL; tick and save
    (operator 2026-11-26: "when we add api key models fetch in model tab"; then,
    on the first cut with a provider list and key box here, "after enter api
    why this"). Providers and keys are Config's; this screen is only models."""

    _stored_status = HandlerSetupStoredStatus()
    TAB = "model"
    HINT = "hint_add_models"
    NOTE = "#note"
    BODY = "#basket"

    CSS = """
    SetupScreen { align: center middle; }
    #form { width: 92%; max-width: 160; height: 92%; border: round $primary; padding: 0 2; background: $panel; }
    #form .summary { display: none; }
    #cfg-head { height: 1; }
    #cfg-title { width: 1fr; }
    #cfg-step { width: auto; color: $text-muted; }
    /* The provider, key and URL this screen reads with: chosen on Config. */
    #state { display: none; }
    #found { height: 1fr; min-height: 3; display: none; margin-top: 1; }
    /* 80x24: the search box takes one row, so the found models keep room. */
    SetupScreen.-short #found #mt-search { height: 1; border: none; padding: 0 1; margin-bottom: 0; }
    #note { color: $text-muted; height: auto; }
    #basket { color: $success; height: auto; }
    #basket.-empty { color: $text-muted; }
    """
    BINDINGS = [
        Binding("escape", "cancel", "Back"),
        Binding("ctrl+s", "save", _say("button_save"), priority=True),
    ]

    def __init__(
        self,
        runner: ProtocolTuiRunner,
        list_models: ListModels | None = None,
        load_index: LoadIndex | None = None,
        read_server: ReadServer | None = None,
        selection: ModelTuiSelection | None = None,
        *,
        provider: str | None = None,
        url: str | None = None,
        key: SecretStr | None = None,
        stored_key: StoredKey | None = None,
        tested: TestedCatalog | None = None,
    ) -> None:
        super().__init__()
        self._runner = runner
        self._selection = selection or ModelTuiSelection()
        self._list_models: ListModels = list_models or _list_and_remember_models
        self._load: LoadIndex = load_index or _default_index
        self._read_server: ReadServer = read_server or _default_read_server
        self._stored_key: StoredKey = stored_key or _stored_key
        self._basket: dict[tuple[str, str | None], ModelTuiSetupChoice] = {}
        self._find_timer: Timer | None = None
        self._loading = False
        # The provider and key or URL a list read is in flight for.
        self._reading: tuple[str, str] | None = None
        self._start = provider
        self._start_url = url
        self._start_key = key
        self._tested_catalog = tested
        # The provider and key or URL the shown model list was read for.
        self._listed: tuple[str, str] | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="form"):
            yield _summary(self._selection)
            with Horizontal(id="cfg-head"):
                yield Static("", id="cfg-title")
                yield Static("", id="cfg-step")
            choices = list(_picker())
            yield from self._state(choices)
            yield Static("", id="note")
            yield ModelTable(
                selectable=True,
                provider_labels=_provider_labels(choices),
                id="found",
                layout="found",
            )
            line = self._selected_line()
            yield Static(
                line, id="basket", classes="-empty" if self._is_empty(line) else ""
            )

    def _state(self, choices: list[ModelSetupPickerProvider]) -> ComposeResult:
        first = self._first(choices)
        with Horizontal(id="state"):
            yield Choice([(e.label, e.provider) for e in choices], first, id="provider")
            yield Input(
                value=(
                    self._start_key.get_secret_value()
                    if self._start_key and first == self._start
                    else ""
                ),
                password=True,
                id="key",
            )
            yield Input(
                value=self._start_url or self._stored_url(first) or "", id="url"
            )
            yield Static("", id="keymark")

    def _first(self, choices: list[ModelSetupPickerProvider]) -> str:
        """The provider asked for; else the first of yours with a saved key,
        whose models read at once; else the first listed."""
        ids = [e.provider for e in choices]
        if self._start is not None and self._start in ids:
            return self._start
        return next((p for p in ids if p in self._set_up() and _hosted(p)), ids[0])

    @staticmethod
    def _is_empty(line: object) -> bool:
        """Nothing set up or chosen yet: the line is muted, not a green success."""
        return str(line) == _say("basket_empty")

    def _paint_basket(self) -> None:
        line = self._basket_line()
        basket = self.query_one("#basket", Static)
        basket.update(line)
        basket.set_class(self._is_empty(line), "-empty")

    def _show_step(self) -> None:
        """How many models are ticked, beside the title; nothing before one is."""
        table = self.query_one("#found", ModelTable)
        count = len(table.ticked) + sum(len(p.models) for p in self._basket.values())
        self.query_one("#cfg-step", Static).update(
            _say("ticked_count", count=count) if count else ""
        )

    #: The key's or server's state from the last list read, for the title.
    _key_word: str | None = None

    def _show_title(self) -> None:
        """Provider · key state · model count, on one line (operator: "Yes")."""
        provider = self._provider()
        title = Text(_label(provider), style=_style("primary", "bold"))
        parts: list[tuple[str, str]] = []
        if self._key_word is not None:
            ok = self._key_word in ("key_valid", "url_valid")
            parts.append((_say(self._key_word), "success" if ok else "warning"))
        elif self._has_saved_key(provider) and not self._value("key"):
            parts.append((_say("saved_key_title"), "muted"))
        count = len(self.query_one("#found", ModelTable).entries)
        if count:
            parts.append((_say("title_models", count=count), "muted"))
        for words, colour in parts:
            title.append(_say("hint_separator"), style=_style("muted"))
            title.append(words, style=_style(colour))
        self.query_one("#cfg-title", Static).update(title)

    def _selected_line(self) -> str:
        """The models ticked or added, each with the model mark; or none yet."""
        chosen: list[str] = []
        for pick in self._basket.values():
            chosen.extend(pick.models)
        if self.is_mounted:
            chosen.extend(
                e.model_id for e in self.query_one("#found", ModelTable).ticked
            )
        names = list(dict.fromkeys(chosen))
        if not names:
            return _say("selected_none")
        mark = _say("model_glyph")
        return _say("selected", models="  ".join(f"{mark} {n}" for n in names))

    #: The page has said why its provider gets no key window (OMN-26688 AC7). A list
    #: read that ends later still fills the table, and leaves those words alone.
    _refused = False

    def _tell(self, text: str) -> None:
        """What this page says about its source: the key, the address, the list."""
        if not self._refused:
            self.query_one("#note", Static).update(text)

    def on_mount(self) -> None:
        self.query_one("#found").display = False
        self._show_fields()
        self._tell(self._source_hint())
        self._schedule_find()

    def _provider(self) -> str:
        return self.query_one("#provider", Choice).value

    def _set_up(self) -> set[str]:
        """The providers that already have models set up."""
        return {e.provider for e in self._selection.entries}

    def _has_saved_key(self, provider: str) -> bool:
        """A hosted provider of yours: its key is saved, so none is asked for."""
        return _hosted(provider) and provider in self._set_up()

    def _source_hint(self) -> str:
        provider = self._provider()
        if self._has_saved_key(provider) and not self._value("key"):
            return _say("saved_key_used", provider=_label(provider))
        return _hint(provider)

    def _stored_url(self, provider: str) -> str | None:
        """The server the user already runs ``provider``'s models on, if any."""
        return next(
            (
                e.server_url
                for e in self._selection.entries
                if e.provider == provider and e.server_url
            ),
            None,
        )

    def _current_line(self) -> str:
        """What is set up already, or that nothing is, before anything is ticked."""
        if not self._selection.entries:
            return _say("basket_empty")
        named = _say(
            "basket_current",
            models=", ".join(
                _on_server(e.model_id, e.server_url) for e in self._selection.entries
            ),
        )
        if len(named) <= tui_design().basket_names_max_chars:
            return named
        per_provider = Counter(e.provider for e in self._selection.entries)
        total = len(self._selection.entries)
        return _say(
            "basket_counted",
            count=f"{total} model{'' if total == 1 else 's'}",
            providers=_say("hint_separator").join(
                f"{_label(p)} {n}" for p, n in per_provider.items()
            ),
        )

    def _value(self, widget_id: str) -> str:
        return self.query_one(f"#{widget_id}", Input).value.strip()

    def _show_fields(self) -> None:
        provider = self._provider()
        # Held out of sight (#state); each still says which one is in use.
        self.query_one("#key").display = setup_provider_traits().needs_key(provider)
        self.query_one("#url").display = not _hosted(provider)
        self._mark_key(None)

    def _mark_key(self, word: str | None) -> None:
        """The key's state from the list read with it: valid or not accepted."""
        self._key_word = word
        mark = self.query_one("#keymark", Static)
        if word is None:
            mark.update("")
        else:
            colour = "success" if word in ("key_valid", "url_valid") else "warning"
            mark.update(Text(_say(word), style=_style(colour)))
        self._show_title()

    def on_radio_set_changed(self, event: RadioSet.Changed) -> None:
        # A key belongs to the provider it was typed for: never offer it to the next.
        self.query_one("#key", Input).value = ""
        self._show_fields()
        self._tell(self._source_hint())
        self._show_rows([])
        self._schedule_find()

    def _source(self) -> tuple[str, str]:
        """What a model list depends on: the provider and its key or URL; the
        saved key stands in while none is typed (T6)."""
        provider = self._provider()
        if _keyed_server(provider):
            return provider, self._value("url") + "\n" + self._value("key")
        if not _hosted(provider):
            return provider, self._value("url")
        typed = self._value("key")
        if not typed and self._has_saved_key(provider):
            return provider, _SAVED_KEY
        return provider, typed

    def _schedule_find(self) -> None:
        """Fetch the list on its own once the key or URL stops changing."""
        if self._find_timer is not None:
            self._find_timer.stop()
        self._find_timer = self.set_timer(
            tui_design().auto_find_seconds, self._auto_find
        )

    def _auto_find(self) -> None:
        provider, value = self._source()
        if not value or (
            _hosted(provider)
            and value != _SAVED_KEY
            and len(value) < tui_design().min_key_length
        ):
            return
        if (provider, value) in (self._listed, self._reading):
            return  # a late debounce: this list is shown or being read already
        self.run_worker(self._find(), exclusive=True, group="find")

    async def _find(self) -> None:
        provider = self._provider()
        wanted = self._source()
        self._tell(_say("loading", provider=_label(provider)))
        self._loading = True
        self._reading = wanted
        try:
            await self._fetch(provider, wanted)
        except NoMatches:  # the user left this tab while the list was loading
            return
        except Exception as error:  # a listing that raised: say so, calmly
            self._problem(error)
            self._mark_key(None)
        finally:
            self._loading = False
            self._reading = None

    async def _key_for(self, provider: str) -> str:
        """The typed key, or the saved one read now; never shown or logged."""
        typed = self._value("key")
        if typed or not self._has_saved_key(provider):
            return typed
        saved = await asyncio.to_thread(self._stored_key, provider)
        return saved.get_secret_value() if saved else ""

    async def _fetch(self, provider: str, wanted: tuple[str, str]) -> None:
        tested = self._tested_catalog
        if _hosted(provider):
            key = await self._key_for(provider)
            if not key:
                word = (
                    "saved_key_unread" if self._has_saved_key(provider) else "key_first"
                )
                self._tell(_say(word, provider=_label(provider)))
                return
            if tested is not None and not isinstance(tested, tuple):
                listing = tested
                index = await asyncio.to_thread(self._load_index)
                if self._list_models is _list_and_remember_models:
                    with contextlib.suppress(OSError):
                        await asyncio.to_thread(
                            _lazy(_CATALOG).remember_provider_listing, listing
                        )
            else:
                listing, index = await asyncio.gather(
                    asyncio.to_thread(self._list_models, provider, key),
                    asyncio.to_thread(self._load_index),
                )
            entries = [_listed_entry(provider, m, index) for m in listing.models]
            message = listing.message
            accepted = listing.outcome == "listed"
            rejected = listing.outcome == "rejected"
            problem = _listing_problem(listing, provider)
        else:
            problem = _say("add_server_unreachable")
            if isinstance(tested, tuple):
                code, message, found = 0, None, list(tested)
                index = await asyncio.to_thread(self._load_index)
            else:
                key = self._value("key") if _keyed_server(provider) else ""
                (code, out, err), index = await asyncio.gather(
                    self._runner.capture(
                        ("models", "discover", "--url", self._value("url"))
                        + (("--api-key",) if key else ())
                        + ("--json",),
                        stdin=key or None,
                    ),
                    asyncio.to_thread(self._load_index),
                )
                message, found = _discovered_models(out or err)
                if not code and not found:  # it answered, and lists nothing (T1-4)
                    problem = _say("add_server_empty")
            said = await asyncio.to_thread(
                _safe_server, self._read_server, self._value("url"), tuple(found)
            )
            entries = [
                _server_entry(provider, model, index, said.get(model))
                for model in found
            ]
            accepted, rejected = not code and bool(found), False
        if self._source() != wanted:  # the key, URL or provider changed meanwhile
            return
        self._tested_catalog = None
        kept, server = self._selection.entries, _base(wanted[1])
        entries = [self._stored_status.handle(e, kept, server) for e in entries]
        self._accepted = accepted
        if isinstance(self, ProviderModelsScreen) and not accepted:
            self._show_rows([])
            if not self._refused:
                self._note(
                    problem or _say("add_unreachable", provider=_label(provider)),
                    "warning",
                )
            return
        table = self.query_one("#found", ModelTable)
        # A late answer for the list already shown keeps the ticks made meanwhile.
        if self._listed != wanted or table.entries != tuple(entries):
            self._show_rows(entries)
            self._listed = wanted
            if entries:
                table.focus_rows()
            else:  # nothing to choose from: the reason belongs on Config
                self.set_focus(None)
        hosted = _hosted(provider)
        if accepted:
            self._mark_key("key_valid" if hosted else "url_valid")
        elif rejected:
            self._mark_key("key_rejected")
        if not entries:
            # A failed key says the plain words for its outcome, never the
            # provider's own text (OMN-26620 Amendment 23, item 5).
            failed_key = hosted and not accepted and problem
            say = failed_key or message or _say("none_found")
        elif len(entries) == 1:
            say = _say("models_found_one")
        else:
            say = _say("models_found", count=len(entries))
        if isinstance(self, ProviderModelsScreen):
            say = self.header_text()
        self._tell(say)
        self._show_step()

    def _load_index(self) -> ModelsDevIndex:
        return _safe_index(self._load)

    def _show_rows(self, entries: list[ModelCatalogEntry]) -> None:
        """New results: forget earlier ticks; the table shows only a read list."""
        # the caller that read the list says what it was for
        self._listed = None
        table = self.query_one("#found", ModelTable)
        table.set_ticked(())
        table.set_entries(entries)
        table.display = bool(entries)
        self._show_step()
        self._show_title()
        self._paint_basket()

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id in ("key", "url"):
            self._mark_key(None)
            self._schedule_find()

    @on(ModelTable.Ticked)
    def _ticked(self) -> None:
        self._paint_basket()
        self._show_step()

    def _add_current(self) -> bool:
        """Ticked models into the basket. A key typed here goes with them; one
        of yours uses its saved key, so only the models are added (T6)."""
        provider = self._provider()
        table = self.query_one("#found", ModelTable)
        chosen = [entry.model_id for entry in table.ticked]
        if not chosen:
            return False
        key = self._value("key")
        if (
            setup_provider_traits().needs_key(provider)
            and not key
            and not self._has_saved_key(provider)
        ):
            self._tell(_say("needs_key", provider=_label(provider)))
            return False
        url = None if _hosted(provider) else self._value("url") or None
        # Two servers of one provider are two choices: each keeps its own models.
        earlier = self._basket.get((provider, url))
        models = tuple(dict.fromkeys((*(earlier.models if earlier else ()), *chosen)))
        self._basket[(provider, url)] = ModelTuiSetupChoice(
            provider=provider,
            url=url,
            models=models,
            key=SecretStr(key) if key else None,
        )
        table.set_ticked(())
        self.query_one("#basket", Static).update(self._basket_line())
        self._show_step()
        return True

    def _basket_line(self) -> str:
        """What is added and not yet set up, or what is set up when nothing is."""
        return self._selected_line()

    def action_save(self) -> None:
        """Set up what is ticked or added, here, and stay; refuse with nothing chosen."""
        if self._busy:
            return
        self._add_current()
        if not self._basket:
            warning = tui_design().delegation.nothing_ticked
            # The refusal is the latest word: a find that is pending or still
            # running must not replace it with its own note a moment later.
            if self._find_timer is not None:
                self._find_timer.stop()
            self.workers.cancel_group(self, "find")
            self.query_one("#note", Static).update(
                Text(warning, style=_style("warning"))
            )
            self.app.notify(warning, severity="warning")
            return
        choices = tuple(self._basket.values())

        async def save(app: OnexApp) -> Text | str | None:
            line = await app.apply_setup(choices, progress=self._note)
            if app.setup_ok:  # a failed save keeps the choices for a retry
                self._basket = {}
                if not _hosted(self._provider()):  # ready for another server
                    self.query_one("#url", Input).value = ""
                    self._show_rows([])
            if app.setup_passed:  # a failed test stays in view, with its reason
                # Saved: on to your models, the outcome under them (operator
                # 2026-11-26: "Yes" to "then shows your model list").
                self._saved_outcome = line
                self.set_timer(0.05, self._to_your_models)
            return line

        self._run(save)

    #: What the page beneath says once this one is closed, for the toast goes.
    ended: Text | None = None
    #: What the save said, carried to your model list.
    _saved_outcome: Text | str | None = None

    def _to_your_models(self) -> None:
        if self._busy:  # the save's own read is still landing
            self.set_timer(0.05, self._to_your_models)
            return
        app = self.app
        if not isinstance(app, OnexApp):
            return
        outcome = self._saved_outcome

        async def go() -> None:
            await app.switch_tab("model")
            if outcome is not None and isinstance(app.screen, ModelPickScreen):
                app.screen.outcome(outcome)

        app.tab_pending = "model"
        app.change_page(go)

    def _first_read_shown(self) -> None:
        # What was ticked while the setup was read stays ticked.
        self.query_one("#basket", Static).update(self._basket_line())
        self._show_fields()
        self._schedule_find()  # one of yours now reads with its saved key

    def _show_selection(self) -> None:
        super()._show_selection()
        self.query_one("#found", ModelTable).set_ticked(())
        self.query_one("#basket", Static).update(self._basket_line())

    def action_cancel(self) -> None:
        """Esc: back to the providers on Config; nothing is stored."""
        if self._busy:
            self._note(_say("still_working"), "warning")
            return
        self._leave("config")


class ProviderModelsScreen(SetupScreen):
    """The models step over Providers. All edits are staged until Save."""

    TAB = ""
    HINT = "picker_hint"
    CSS = (
        SetupScreen.CSS
        + """
    /* Amendment 23, item 42: a flat dimmed margin, nothing of the page
       beneath shows through it (black stays black in onex-dark). */
    ProviderModelsScreen { align: center middle; background: $background-darken-1; }
    ProviderModelsScreen #form { width: 96%; max-width: 122; height: 92%; max-height: 34; padding: 1 2; }
    ProviderModelsScreen #picker-head { height: auto; margin-bottom: 1; }
    ProviderModelsScreen #cfg-title { height: 1; width: auto; margin-right: 2; }
    ProviderModelsScreen #picker-head #note { width: 1fr; }
    ProviderModelsScreen.-compact #picker-head { layout: vertical; margin-bottom: 0; }
    ProviderModelsScreen.-compact #picker-head #note { width: 100%; }
    ProviderModelsScreen #note { padding: 0; height: auto; }
    ProviderModelsScreen #note:focus { text-style: underline; }
    ProviderModelsScreen #basket-view { height: auto; max-height: 4; margin-top: 1; }
    ProviderModelsScreen #basket { height: auto; color: $text; }
    ProviderModelsScreen #basket.-empty { color: $text-muted; }
    ProviderModelsScreen #found { margin-top: 1; }
    ProviderModelsScreen.-short #found { margin-top: 0; }
    ProviderModelsScreen.-short #cfg-title { margin-bottom: 0; }
    #picker-buttons { align-horizontal: right; height: 1; margin-top: 1; }
    #picker-buttons Button { height: 1; min-width: 10; border: none; margin-left: 1; }
    """
    )
    BINDINGS = [
        Binding("ctrl+k", "change_key", priority=True, show=False),
        Binding("question_mark", "keys", priority=True, show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(picker=True))

    _accepted = False
    _shown_key: str = ""

    def compose(self) -> ComposeResult:
        provider = self._start
        assert provider is not None
        yield HintLine(_tab_hint(self.HINT))
        with Vertical(id="form") as box:
            box.border_title = (
                _label(provider)
                if provider in self._set_up()
                else _say("key_add_title", provider=_label(provider))
            )
            with Horizontal(id="picker-head"):
                yield Static(_step_rail(provider), id="cfg-title")
                key_line = Static("", id="note")
                key_line.can_focus = self._has_saved_key(provider)
                yield key_line
            yield from self._state(
                [ModelSetupPickerProvider(provider=provider, label=_label(provider))]
            )
            yield ProviderModelTable(local=not _hosted(provider))
            with VerticalScroll(id="basket-view"):
                yield Static("", id="basket")
            with Horizontal(id="picker-buttons"):
                yield Button(_say("button_cancel"), id="picker-cancel")
                yield Button(_say("button_save"), id="picker-save", variant="primary")

    def action_tab(self, step: int) -> None:
        if step > 0:
            self.focus_next()
        else:
            self.focus_previous()

    @on(events.Click, "#note")
    def _click_key_line(self, event: events.Click) -> None:
        key_line = self.query_one("#note", Static)
        if key_line.can_focus:
            event.stop()
            key_line.focus()
            self.action_change_key()

    def action_cancel(self) -> None:
        search = self.query_one("#mt-search", Input)
        if search.value:
            search.value = ""
            self.query_one("#found", ModelTable).focus_rows()
        else:
            self._close()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "picker-save":
            self.action_save()
        else:
            self._close()

    def _original(
        self, selection: ModelTuiSelection | None = None
    ) -> dict[str, ModelCatalogEntry]:
        provider = self._provider()
        url = _base(self._value("url")) if not _hosted(provider) else None
        return {
            entry.model_id: entry
            for entry in (
                selection if selection is not None else self._selection
            ).entries
            if entry.provider == provider
            and (not url or _base(entry.server_url or "") == url)
        }

    async def _key_for(self, provider: str) -> str:
        value = await super()._key_for(provider)
        self._shown_key = cli_config_page.key_hint(value) if value else ""
        return value

    def header_text(self) -> str:
        words = _say(
            "picker_total",
            count=len(self.query_one("#found", ModelTable).entries),
            yours=len(self._original()),
        )
        if self._has_saved_key(self._provider()) and self._shown_key:
            key = _say("add_saved_key", key=self._shown_key)
            return _say("picker_header", key=key, total=words)
        key = _say(
            "picker_key_works" if _hosted(self._provider()) else "picker_address_works"
        )
        return _say("picker_header", key=key, total=words)

    def _show_title(self) -> None:
        self.query_one("#cfg-title", Static).update(
            _step_rail(self._provider(), self._accepted)
        )

    def _paint_basket(self) -> None:
        original = self._original()
        chosen = self.query_one("#found", ModelTable).ticked
        new = [e.model_id for e in chosen if e.model_id not in original]
        retained = len(chosen) - len(new)
        basket = self.query_one("#basket", Static)
        basket.set_class(not chosen, "-empty")
        if new:
            count = _say(
                "picker_changes", yours=retained, count=len(new), names=", ".join(new)
            )
        elif chosen and retained != len(original):  # some were unticked
            count = _say("picker_yours", count=retained)
        elif chosen:  # nothing changed: the header already says how many
            count = ""
        elif original:  # every saved model unticked
            count = _say("picker_nothing")
        else:  # nothing saved, nothing ticked: no change yet (review F2)
            count = ""
        basket.update(Text(count))
        self.query_one("#basket-view").display = bool(count)

    def _show_step(self) -> None:
        self._paint_basket()

    def _show_rows(self, entries: list[ModelCatalogEntry]) -> None:
        table = self.query_one("#found", ProviderModelTable)
        original = self._original()
        by_id = {entry.model_id: entry for entry in entries}
        for model, entry in original.items():
            by_id.setdefault(model, entry)
        saved_keys = [entry_key(by_id[model]) for model in original]
        new_saved = [key for key in saved_keys if key not in table.saved]
        table.saved = set(saved_keys)
        table.set_entries(list(by_id.values()))
        # Discovery may finish after the operator has already unticked a saved row.
        if new_saved:
            table.set_ticked([*(entry_key(e) for e in table.ticked), *new_saved])
        elif len(by_id) == 1 and not original:  # there is nothing to choose
            table.set_ticked([entry_key(entry) for entry in entries])
        table.display = bool(by_id) or not _hosted(self._provider())
        self._paint_basket()
        self._show_title()

    def on_resize(self) -> None:
        self.set_class(self.app.size.width < 100, "-compact")

    def on_mount(self) -> None:
        # Amendment 23, item 42: a key known to work ticks its steps from
        # the first frame; the list read after it can still untick them.
        self._accepted = self._key_known_to_work()
        self._show_rows([])
        self.call_after_refresh(self._show_initial)

    def _key_known_to_work(self) -> bool:
        """The key window has just proved this key or address, or it is the
        saved one of a provider with a Ready model (its test passed)."""
        tested = self._tested_catalog
        if isinstance(tested, tuple):
            return bool(tested)
        if tested is not None:
            return tested.outcome == "listed"
        provider = self._provider()
        return (not _hosted(provider) or self._has_saved_key(provider)) and any(
            e.status == "ready" for e in self._original().values()
        )

    def _show_initial(self) -> None:
        table = self.query_one("#found", ModelTable)
        table.display = bool(table.entries) or not _hosted(self._provider())

    def _problem(self, error: BaseException) -> None:
        self._accepted = False
        self._listed = None
        if self._refused and self._reading:
            return
        provider = self._provider()
        self._note(
            _say(
                "add_unreachable" if _hosted(provider) else "add_server_unreachable",
                provider=_label(provider),
            ),
            "warning",
        )

    def action_change_key(self) -> None:
        if _hosted(self._provider()):
            self._ask_source()

    @on(ProviderModelTable.AddAnotherEndpointChosen)
    def _ask_source(self) -> None:
        if self._busy:
            return
        provider = self._provider()
        # The window sends a typed key before Save: refused here (OMN-26688 AC7).
        if words := _lazy(_KEYS).outside_provider_words(provider):
            self._refused = True
            self._note(words, "warning")
            return
        window = KeyScreen(
            provider,
            change=False,
            runner=self._runner,
            list_models=self._list_models,
        )

        def answered(value: str | None) -> None:
            if value:
                self._tested_catalog = window.tested_catalog
                self._accepted = False
                self._listed = None
                self.query_one(
                    "#key" if _hosted(provider) else "#url", Input
                ).value = value
                # Only the window for an address keeps a key of its own.
                if key := window.entered_key:
                    self.query_one("#key", Input).value = key.get_secret_value()
                self._show_rows([])
                self._schedule_find()

        self.app.push_screen(window, answered)

    def action_save(self) -> None:
        if self._busy:
            return
        original = self._original()
        chosen = tuple(e.model_id for e in self.query_one("#found", ModelTable).ticked)
        added = tuple(m for m in chosen if m not in original)
        removed = tuple(m for m in original if m not in chosen)
        if (added or self._value("key")) and (
            not self._accepted or self._listed != self._source()
        ):
            self._note(
                _say("add_save_changed" if self._accepted else "add_save_wait"),
                "warning",
            )
            return
        if not added and not removed and not (chosen and self._value("key")):
            self._close()
            return
        self._busy = True
        self._note(_say("add_saving"))
        slow = _slow_job(self, "job_saving", self._note_widget, chip=False)

        async def save_slowly() -> None:
            try:
                await self._prepare_save(added, removed)
            finally:
                slow.stop()

        self.run_worker(save_slowly())

    async def _prepare_save(
        self,
        added: tuple[str, ...],
        removed: tuple[str, ...],
        *,
        asked: str | None = None,
    ) -> None:
        """Apply only the operator's changes to the current saved selection.
        ``asked`` is the question already answered; a different one asks again."""
        app = self.app
        assert isinstance(app, OnexApp)
        try:
            selection = await app.load_selection()
        except Exception:
            self._busy = False
            self._note(_say("add_save_retry"), "warning")
            return
        current = self._original(selection)
        additions = tuple(m for m in added if m not in current)
        removals = tuple(m for m in removed if m in current)
        chosen = tuple(m for m in current if m not in removals) + additions
        ready = {entry_key(e) for e in selection.entries if e.status == "ready"}
        last = bool(ready) and ready.issubset({entry_key(current[m]) for m in removals})
        # AC87: unticking what can still run, with nothing new ticked, also
        # turns delegation off; its question comes before the AC71 one.
        stops = (
            not additions
            and app.delegation_on
            and _removes_last_runnable(
                selection.entries, tuple(current[m] for m in removals)
            )
        )
        question: str | None
        if stops:
            question = (
                _say("remove_last_model_and_stop", model=", ".join(removals))
                if chosen
                else _say("remove_last_and_stop", provider=_label(self._provider()))
            )
        else:
            question = _say("add_last_ready") if last else None
        if question and question != asked:

            def answer(allow: bool | None) -> None:
                if allow:
                    self.run_worker(self._prepare_save(added, removed, asked=question))
                else:
                    self._busy = False

            app.push_screen(RemoveProviderScreen(question, last=True), answer)
            return
        await self._save_changes(chosen, additions, removals, last or stops)

    async def _save_changes(
        self,
        chosen: tuple[str, ...],
        added: tuple[str, ...],
        removed: tuple[str, ...],
        last: bool,
    ) -> None:
        """Add before removing, so replacing the sole model can keep its key."""
        app = self.app
        assert isinstance(app, OnexApp)
        provider = self._provider()
        url = None if _hosted(provider) else self._value("url")
        key = self._value("key")
        models = chosen if key else added
        saved = ModelSetupModelsSaved()
        try:
            if models:
                choice = ModelTuiSetupChoice(
                    provider=provider,
                    url=url,
                    models=models,
                    key=SecretStr(key) if key else None,
                )
                self._note(_say("add_testing_save", models=", ".join(models)))
                saved = await app.save_models.handle(
                    ModelSetupSaveModels(
                        provider=provider,
                        label=_label(provider),
                        hosted=_hosted(provider),
                        argv=choice.models_argv(),
                        models=models,
                        key=choice.key,
                        url=url,
                    ),
                    self._runner,
                    app.cloud_end,
                )
                if saved.problem:
                    self._note(saved.problem, "warning")
                    if saved.refused:  # nothing was added, so nothing is removed either
                        self._accepted = False
                    return
            end = saved.in_cloud
            # Replacing a key writes the exact chosen list in one operation.
            if removed and not (key and chosen):
                flags: tuple[str, ...] = ("--url", url) if url else ()
                flag = "--model" if chosen or url else "--expect-model"
                flags += tuple(part for m in removed for part in (flag, m))
                if last:
                    flags += ("--allow-last",)
                code, _, err = await self._runner.capture(
                    ("models", "remove", provider, *flags)
                )
                if code:
                    self._note(
                        with_cloud_lines(
                            Text(_say("add_save_retry"), _style("warning")),
                            end.lines,
                        )
                    )
                    self._accepted = False
                    return
                end = app.cloud_end.handle(err, end)
            selection = await app.load_selection()
            if (
                removed
                and app.delegation_on
                and selection.complete
                and not models_that_can_run(selection.entries)
            ):
                await app.apply_delegation(
                    ModelTuiDelegationChoice(
                        on=False, commands=tui_design().delegation.disable
                    )
                )
            app.refresh_status_soon()
            app.read_usage_again()
            if saved.failures:
                ended = _say("add_failed_test", model=", ".join(saved.failures))
                app.notify(ended, severity="warning")
            else:
                changed = ", ".join((*models, *removed)) or provider
                ended = _say("key_saved", models=changed)
                app.toast(ended, "success")
            if end.lines:
                self.ended = with_cloud_lines(Text(ended), end.lines)
            in_cloud = tuple(map(Text, end.lines))
            if saved.for_cloud:  # the key that was typed here (OMN-27629 AC16)
                in_cloud += await app.offer_in_cloud((saved.for_cloud,), self._note)
            await app.computer_on_page()
            self.dismiss(None)
            if models and not saved.failures and app.kept_task is None:
                app.change_page(partial(self._on_to_models, app, in_cloud))
            elif (first := first_step()) in [t.plain for t in in_cloud]:
                app.toast(first, "info")  # no toast has said it yet
        except Exception:
            self._accepted = False
            self._note(_say("add_save_retry"), "warning")
        finally:
            self._busy = False

    @staticmethod
    async def _on_to_models(app: OnexApp, in_cloud: tuple[Text, ...]) -> None:
        """Your models, and under them what the cloud answered."""
        await app.switch_tab("model")
        if in_cloud and isinstance(app.screen, ModelPickScreen):
            app.screen.outcome(Text("\n").join(in_cloud))


class RemoveModelScreen(ModalScreen[bool]):
    """The one question before a model is removed (OMN-26620 AC75); Cancel
    holds the keyboard, so Enter on a slip keeps the model."""

    CSS = """
    RemoveModelScreen { align: center middle; background: $background 60%; }
    RemoveModelScreen #rm-box { width: 60; max-width: 90%; height: auto; border: round $warning; border-title-color: $warning; border-title-style: bold; padding: 1 2; background: $background; }
    RemoveModelScreen #rm-question { height: auto; }
    RemoveModelScreen #rm-buttons { height: 1; margin-top: 1; align-horizontal: right; }
    RemoveModelScreen #rm-buttons Button { height: 1; min-width: 10; border: none; margin: 0 0 0 2; }
    """
    BINDINGS = [
        Binding("escape", "keep", show=False),
        Binding("question_mark", "keys", show=False),
    ]

    def action_keys(self) -> None:
        self.app.push_screen(KeysScreen(page="model"))

    def __init__(self, question: str) -> None:
        super().__init__()
        self._question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="rm-box"):
            yield Static(self._question, id="rm-question")
            with Horizontal(id="rm-buttons"):
                yield Button(_say("button_cancel"), id="rm-cancel")
                yield Button(_say("button_remove"), id="rm-yes")

    def on_mount(self) -> None:
        self.query_one("#rm-box").border_title = _say("model_remove_title")
        self.query_one("#rm-cancel", Button).focus()

    def action_keep(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.dismiss(event.button.id == "rm-yes")


#: How often an open Models page looks at the saved test records, in seconds.
_TESTS_POLL_S = float(
    packaged_contract_value(
        "omnimarket.nodes.node_onex_setup_effect",
        "tui_bounds",
        "tests_poll_seconds",
    )
)


class _FoldedText(Static):
    """Text whose values are folded to its width. A width read before the
    layout settles is narrower than the one drawn, so a change of width is
    told to the screen, which folds the values again."""

    class Widened(Message):
        """The width changed, either way."""

    _width = 0

    def on_resize(self, event: events.Resize) -> None:
        if event.size.width != self._width:
            self._width = event.size.width
            self.post_message(self.Widened())


class ModelPickScreen(_TabbedScreen[None]):
    """/model (OMN-26620 AC73-AC75): your models in the order delegation tries
    them, the failing ones skipped, and the Details of the one under the cursor.
    Enter makes a Ready model 1st, T tests its provider, X removes it."""

    TAB = "model"
    NOTE = "#pnote"
    PAIR = "#pick"
    #: The table: the panel's border and padding, and the note's rows under it.
    #: The Details: the border and padding.
    PAIR_INNER: ClassVar[dict[str, int]] = {"#models DataTable": 6, "#model-scroll": 4}

    def _fit_pair(self) -> None:
        """The Details take 30% of the row, never under 39 columns."""
        super()._fit_pair()
        if not self.query(self.PAIR) or not self.query("#hint"):
            return
        row = self.query_one(self.PAIR)
        if not self.has_class("-stacked") and not self.has_class("-empty"):
            details = max(39, round(row.content_size.width * 0.3))
            row.styles.grid_columns = f"1fr {details}"
        # The Details fold their values to the width they now have.
        self.call_after_refresh(self._show_details)

    NOTE_FOLDS = True
    BODY = "#models"
    PROBLEM = "problem_model"

    # Space (AC79): a blank row and two columns inside each panel (the table's
    # own cell padding is one of the two), one column or row between panels.
    CSS = """
    /* Side by side, the two panels fit their content and end on one row (2026-12-05). */
    ModelPickScreen.-shelled #pick { layout: grid; grid-size: 2; grid-columns: 1fr 39; grid-rows: auto; grid-gutter: 0 1; height: auto; padding: 1 0 1 1; overflow: hidden hidden; }
    ModelPickScreen #models-panel { height: 100%; padding: 1 1; }
    ModelPickScreen #model-details { height: 100%; padding: 1 2; }
    ModelPickScreen.-empty #pick { grid-size: 1; grid-columns: 1fr; }
    ModelPickScreen.-stacked #pick { layout: vertical; height: 1fr; overflow: hidden auto; scrollbar-size-vertical: 0; }
    ModelPickScreen.-stacked #models-panel { width: 100%; height: auto; }
    ModelPickScreen.-stacked #model-details { width: 100%; height: auto; margin: 1 0 0 0; }
    ModelPickScreen #models { height: auto; }
    ModelPickScreen #models DataTable { height: auto; background: transparent; scrollbar-size-horizontal: 0; scrollbar-size-vertical: 1; }
    /* Column names are quiet, as every other table's: no band (2026-12-05). */
    ModelPickScreen #models DataTable > .datatable--header, ModelPickScreen #models DataTable > .datatable--header-hover { background: transparent; color: $text-muted; text-style: bold; }
    ModelPickScreen.-stacked #models, ModelPickScreen.-stacked #models DataTable { height: auto; }
    ModelPickScreen.-stacked.-short.-noted #models DataTable { max-height: 8; }
    #pnote { color: $muted; height: auto; padding: 0 1; margin-top: 1; }
    /* The empty state is one centred line (screen review R1-13). */
    ModelPickScreen.-empty #pnote { margin-top: 0; text-align: center; }
    ModelPickScreen.-empty #models, ModelPickScreen.-empty #model-details { display: none; }
    #model-scroll { height: auto; scrollbar-size-vertical: 1; }
    #model-text { height: auto; }
    ModelPickScreen.-stacked #model-scroll { height: auto; }
    /* A short, narrow window (Amendment 23, item 36): no blank rows in Order,
       and the selected model in one line while its Details are below. */
    ModelPickScreen.-stacked.-short #models-panel { padding: 0 1; }
    #model-summary { height: 1; padding: 0 1; margin-top: 1; display: none; }
    """
    BINDINGS = [
        Binding("u", "undo_removal", show=False),
        Binding("escape", "cancel", _say("button_cancel")),
        Binding("t", "test", show=False),
        Binding("x,delete", "remove", show=False),
        Binding("pagedown", "see_details", show=False, priority=True),
        Binding("pageup", "see_list", show=False, priority=True),
        Binding("d", "details", _say("config_details"), show=False),
    ]

    def __init__(
        self,
        selection: ModelTuiSelection,
        runner: ProtocolTuiRunner,
        list_models: ListModels | None = None,
    ) -> None:
        super().__init__()
        self._selection = selection
        self._runner = runner
        self._list_models: ListModels = list_models or _list_and_remember_models
        #: How many models are numbered in the list as drawn.
        self._numbered = 0
        #: The records version a read was last asked for, so one change is one read.
        self._asked_stamp: tuple[int, int, int] | None = None

    def _order(self) -> Sequence[str]:
        """Delegation's order as last read."""
        app = self.app
        return app.usage.order if isinstance(app, OnexApp) else ()

    def compose(self) -> ComposeResult:
        with ScrollableContainer(id="pick", can_focus=False):
            with Panel(_say("models_order"), id="models-panel"):
                yield ModelTable(
                    selectable=False,
                    provider_labels=_provider_labels(_picker()),
                    id="models",
                    layout="page",
                )
                yield Static("", id="model-summary")
                note = Static("", id="pnote")
                note.display = False
                yield note
            with (
                Panel("", id="model-details"),
                VerticalScroll(id="model-scroll", can_focus=False),
            ):
                yield _FoldedText("", id="model-text")

    @on(_FoldedText.Widened)
    def _fold_again(self) -> None:
        self._show_details()

    def _pick(self) -> ModelCatalogEntry | None:
        """The entry chosen to be tried first; a choice kept without its
        server's address names the first server that runs the model."""
        return self._selection.first_entry

    def _ordered(
        self,
    ) -> tuple[
        list[ModelCatalogEntry], list[ModelCatalogEntry], list[ModelCatalogEntry]
    ]:
        """(numbered, working but unnumbered, skipped as not working).

        The numbers are the pick, then delegation's own order
        (``selected_model_routes``). Nothing delegation does not name is
        numbered, so an unread order numbers only the pick. A failed model is
        never numbered: it is listed under Skipped (AC73, AC74), and routing
        leaves it out too (AC97).
        """
        entries = self._selection.entries
        # One of the settings file may be asked whatever its last test said (AC189),
        # so it is never under Skipped; its row still says it is not working.
        failed = [
            e
            for e in entries
            if e.status in ("failed", "unavailable") and not e.kept_in
        ]
        rest = [e for e in entries if e not in failed]
        order = list(self._routes())
        numbered: list[ModelCatalogEntry] = []

        def take(entry: ModelCatalogEntry) -> None:
            numbered.append(entry)
            rest.remove(entry)

        pick = self._pick()
        if pick is not None and pick in rest:
            at = next((r for r in order if _is_route(pick, r)), None)
            if at is not None:
                order.remove(at)
                take(pick)
            elif not order:
                take(pick)
        for route in order:
            found = next((e for e in rest if _is_route(e, route)), None)
            if found is not None:
                take(found)
        return numbered, rest, failed

    def _routes(self) -> tuple[tuple[str, str, str], ...]:
        """Delegation's routes; a reading that gives only ids matches by id."""
        app = self.app
        if isinstance(app, OnexApp) and app.usage.routes:
            return app.usage.routes
        return tuple(("", model, "") for model in self._order())

    def _order_line(self, numbered: Sequence[ModelCatalogEntry]) -> str:
        """Whose order the numbers are, in one line (AC73)."""
        if not numbered:
            kept = [e for e in self._selection.entries if e.kept_in]
            return _say("model_line_file") if len(kept) > 1 else ""
        if self._selection.first is None:
            return _say("model_line_auto")
        if numbered[0] != self._pick():
            return _say("model_line_pick_skipped")
        names = {1: "model_line_pick", 2: "model_line_pick_two"}
        names[3] = "model_line_pick_three"
        return _say(
            names.get(len(numbered), "model_line_pick_more"), last=len(numbered)
        )

    def on_mount(self) -> None:
        table = self.query_one("#models", ModelTable)
        self._stack()
        self._show_page()
        table.query_one("DataTable").focus()
        if not self.reading:
            self._empty_note()
        self.run_worker(self._recheck(), exclusive=True, group="recheck")
        self.set_interval(_TESTS_POLL_S, self._watch_tests)

    def _watch_tests(self) -> None:
        """A test saved since the shown setup was read: read and draw it again,
        as on opening (AC73, AC97). An action or the first read does its own."""
        if self.reading or self._busy or self.app.screen is not self:
            return
        stamp = _tests_stamp()
        if stamp in (self._selection.tests_stamp, self._asked_stamp):
            return
        self._asked_stamp = stamp
        self.refresh_selection()

    async def _recheck(self) -> None:
        """Opening the page asks about failed local models again, by routing's
        own check (AC97 point 7), and shows what changed."""
        app = self.app
        if not isinstance(app, OnexApp):
            return
        try:
            checked = await asyncio.to_thread(app.recheck_local)
            if not checked:
                return
            self._selection = await app.load_selection()
            self._show_selection()
            back = [c.model_id.rsplit("/", 1)[-1] for c in checked if c.back]
            if back and not self._busy:
                said = " ".join(_say("model_back_online", model=name) for name in back)
                self._note(said)
        except Exception as error:  # the page stands as it was read
            _LOG.warning("local models could not be checked again: %r", error)

    def on_resize(self) -> None:
        super().on_resize()
        if self._built:  # before that, on_mount does it
            self._stack()
            if self.query_one("#models", ModelTable).compact != self._compact():
                self._show_page()  # the blank rows come or go (item 36)

    def _stack(self) -> None:
        stacked = self.app.size.width < _STACK_WIDTH
        if stacked != self.has_class("-stacked"):
            self.set_class(stacked, "-stacked")
            self._show_details()

    def _first_read_shown(self) -> None:
        super()._first_read_shown()
        self._empty_note()

    def has_rows(self) -> bool:
        return bool(self._selection.entries)

    def hint_key(self) -> str:
        """No keys that act on rows while there are none (screen review R1-13)."""
        return super().hint_key() if self._selection.entries else "hint_model_none"

    def _empty_note(self) -> None:
        """With no models the page says where they come from, and draws no
        empty table or Details (AC75)."""
        empty = not self._selection.entries
        if empty != self.has_class("-empty"):
            # The pair's columns follow: one column when empty, else Details
            # at their share (review 2026-12-05).
            self.call_after_refresh(self._fit_pair)
        self.set_class(empty, "-empty")
        self.show_hint()
        if empty and self._kept_outcome is None:  # a save's outcome says more
            self._note(_say("model_none"))

    def _show_selection(self) -> None:
        # No summary line here: the rows and the Details say it.
        if not self.query("#models"):
            return  # a read landing as the tab is taken down
        if isinstance(self.app, OnexApp):
            self.app.read_usage_again()  # the order may have changed with it
        self._show_page()
        self._empty_note()

    def _show_page(self) -> None:
        if not self.query("#models"):
            return  # not composed yet, or taken down: nothing to show it in
        numbered, rest, failed = self._ordered()
        not_used = self._selection.not_used
        self._numbered = len(numbered)
        table = self.query_one("#models", ModelTable)
        table.compact = self._compact()
        table.set_page(
            [*numbered, *rest, *failed, *not_used],
            ranks={entry_key(e): n for n, e in enumerate(numbered, start=1)},
            below=[
                ("model_skipped", {entry_key(e) for e in failed}),
                ("model_not_used", {entry_key(e) for e in not_used}),
            ],
            line=self._order_line(numbered),
        )
        self._show_details()

    @_when_built
    def usage_read(self) -> None:
        if self.query("#models"):  # not once the tab is taken down
            self._show_page()  # the order is read with the usage

    def _shown_model(self, entry: ModelCatalogEntry) -> ShownModel:
        app = self.app
        usage = app.usage if isinstance(app, OnexApp) else ModelTuiUsage()
        test = usage.test_of(entry.provider, entry.model_id, entry.server_url)
        price_in, price_out = entry.input_usd_per_million, entry.output_usd_per_million
        if entry.deployment == "local":
            price = where_words([entry.server_url], "model_price_here", _say)
        elif price_in is None or price_out is None:
            price = price_pair(entry)
        else:
            price = _say(
                "model_price_each",
                input=f"${price_in:.2f}",
                output=f"${price_out:.2f}",
            )
        context = (
            _say("model_tokens", context=context_words(entry.context_tokens))
            if entry.context_tokens
            else None
        )
        dot, state, role = row_status(entry)
        tested = test.tested_at if test else None
        if tested is None and entry.status != "untested" and not entry.server_url:
            # Tested, with no record of this model's own: its provider's.
            tested = usage.tested_at.get(entry.provider)
        last = _when_words(tested)
        if last is None and entry.status != "untested":
            last = _say("model_test_unrecorded")
        return ShownModel(
            name=model_title(entry, self._selection.entries),
            provider=entry.provider_label or _label(entry.provider),
            server=urlparse(entry.server_url).netloc if entry.server_url else None,
            status=entry.status,
            reason=entry.status_reason,
            dot=dot,
            state=state,
            role=role,
            your_pick=entry == self._pick(),
            last_test=last,
            context=context,
            price=price,
            kept_in=entry.kept_in,
        )

    def _kept_in_file(self, entry: ModelCatalogEntry) -> bool:
        """Say where a model of the settings file is changed (AC189)."""
        if not entry.kept_in:
            return False
        said = _say("local_kept_edit", model=entry.model_id, file=entry.kept_in)
        self._note(said, "warning")
        return True

    def _compact(self) -> bool:
        """Narrow and short: the Details sit under the list, out of sight."""
        return self.has_class("-stacked") and self.app.size.height < self.SHORT_HEIGHT

    def _summary(self, entry: ModelCatalogEntry) -> RenderableType:
        """The selected model in one line, and that pgdn shows its Details."""
        model = self._shown_model(entry)
        separator = _say("hint_separator")
        more = Text(_say("model_details_more"), _style("muted"))
        summaries = self.query("#model-summary")
        width = (
            summaries.first().content_region.width if summaries else 0
        ) or self.app.size.width - 6
        parts = [_say("model_your_pick")] if model.your_pick else []
        parts += [price_pair(entry), context_words(entry.context_tokens)]
        # A name is never cut (W4): the parts after it go first, from the
        # least important, then the name's provider part.
        for name in (model.name, model.name.rsplit("/", 1)[-1]):
            for keep in range(len(parts), -1, -1):
                line = Text(name, _style("foreground", "bold"), no_wrap=True)
                line.append(separator, _style("muted"))
                line.append(f"{model.dot} {model.state}", _style(model.role))
                for part in parts[:keep]:
                    line.append(separator + part, _style("muted"))
                if line.cell_len + 2 + more.cell_len <= width:
                    row = Table.grid(expand=True, padding=(0, 2))
                    row.add_column(ratio=1, no_wrap=True)
                    row.add_column(justify="right", no_wrap=True)
                    row.add_row(line, more)
                    return row
        return Text(model.name.rsplit("/", 1)[-1], _style("foreground", "bold"))

    def _fit_summary(self) -> None:
        """The summary shows while the Details are cut off below (item 36)."""
        if not (self.query("#model-summary") and self.query("#pick")):
            return
        summary = self.query_one("#model-summary", Static)
        pick = self.query_one("#pick", ScrollableContainer)
        if not getattr(self, "_watching_pick", False):
            self._watching_pick = True  # pgdn details, then pgup list
            self.watch(pick, "scroll_y", lambda _y: self.show_hint(), init=False)
        below = pick.max_scroll_y - (1 if summary.display else 0)
        cut = self.has_class("-stacked") and (below > 0 or self._folded)
        if cut != summary.display:
            summary.display = cut
        self.call_after_refresh(self._fold_details)
        self.show_hint()

    #: The Details sit a whole window below the list (A23 f4, item 2).
    _folded: bool = False
    #: Down was pressed once past the last model of a folded list (A23 f12).
    _past_once: bool = False

    def _fold_details(self) -> None:
        """While the summary line shows, Order reaches the row above the key
        line and the Details start below the fold: no frame is cut, and pgdn
        shows the Details whole (A23 f4, item 2)."""
        if not (self.query("#model-summary") and self.query("#pick")):
            return
        pick = self.query_one("#pick", ScrollableContainer)
        order, details = (
            self.query_one("#models-panel"),
            self.query_one("#model-details"),
        )
        fold = self.query_one("#model-summary").display and self._compact()
        view = pick.scrollable_content_region.height
        if fold and view > 0:
            order.styles.min_height = view
            details.styles.min_height = view - details.styles.margin.top
        elif self._folded:
            order.styles.min_height = details.styles.min_height = None
        self._folded = bool(fold)

    def show_hint(self) -> None:
        sentence = _say(self.hint_key())
        summaries = self.query("#model-summary")
        if summaries and summaries.first().display:
            pick = self.query_one("#pick", ScrollableContainer)
            at_end = pick.scroll_y >= pick.max_scroll_y
            separator = _say("hint_separator")
            # pgdn shows the details here, so it stands where d details was.
            parts = [
                p for p in sentence.split(separator) if p != _say("model_d_details")
            ]
            parts.insert(
                -2, _say("model_list_more" if at_end else "model_details_more")
            )
            sentence = separator.join(parts)
        for line in self.query(HintLine):
            line.update(_hint_text(sentence))

    def _then(self) -> str:
        """What is tried when 1 fails; "" while the order is not read."""
        if not self._order():
            return ""
        names = ("model_then_none", "model_then_one", "model_then_two")
        return _say(names[self._numbered] if self._numbered < 3 else "model_then_three")

    def _show_details(self) -> None:
        if not self.query("#model-text"):
            return
        table = self.query_one("#models", ModelTable)
        shown = self.query_one("#model-text", Static)
        entry = table.current() if table.query("#mt-rows") else None
        if entry is None:
            shown.update("")
            return
        self.query_one("#model-summary", Static).update(self._summary(entry))
        self.call_after_refresh(self._fit_summary)
        model = self._shown_model(entry)
        # The cells the border has for a title: the panel less its corners.
        width = self.app.size.width - 2 if self.has_class("-stacked") else 39
        titled = cell_len(model.name) <= width - 6
        panel = self.query_one("#model-details", Panel)
        panel.border_title = model.name if titled else _say("config_details")
        shown.update(
            model_details(
                model,
                then=self._then(),
                say=_say,
                style=_style,
                named=not titled,
                width=shown.content_size.width,
            )
        )

    def action_test(self) -> None:
        """One real task to each model of the provider under the cursor."""
        entry = self.query_one("#models", ModelTable).current()
        if self._busy or entry is None:
            return
        if entry in self._selection.not_used and self._kept_in_file(entry):
            return
        provider, label = entry.provider, _label(entry.provider)

        # Said first: a test that ends at once writes its own line after this one.
        self._note(_say("model_testing", provider=label))
        self._run(
            lambda app: app.test_models_of(provider), job="job_testing", stoppable=True
        )

    @on(ModelTable.Chosen)
    def _chosen(self, event: ModelTable.Chosen) -> None:
        """Enter: only a Ready model can be 1st (AC74)."""
        entry = event.entry
        if self._kept_in_file(entry):
            return
        if entry.status != "ready":
            word = (
                "model_failing_first"
                if entry.status in ("failed", "unavailable")
                else "model_test_first"
            )
            name = model_title(entry, self._selection.entries)
            self._note(_say(word, model=name), "warning")
            return
        picked = (entry.provider, entry.model_id, entry.server_url or "")
        self._run(lambda app: app.apply_model(picked))

    def action_details(self) -> None:
        self.query_one("#models", ModelTable).action_details()

    @on(DataTable.RowHighlighted)
    def _moved(self) -> None:
        self._show_details()
        if self.has_class("-stacked"):
            # The page goes back to the list, as far as the cursor row stays in
            # sight: with the summary line (item 36) the list can be taller
            # than the window.
            self.call_after_refresh(self._follow_cursor)

    def _follow_cursor(self) -> None:
        if not (self.query("#pick") and self.query("#models DataTable")):
            return
        pick = self.query_one("#pick", ScrollableContainer)
        rows = self.query_one("#models DataTable", DataTable)
        head = rows.header_height if rows.show_header else 0
        above = sum(r.height for r in rows.ordered_rows[: rows.cursor_row])
        at = (
            rows.region.y
            - pick.region.y
            + int(pick.scroll_y)
            + head
            + above
            - int(rows.scroll_y)
        )
        view = pick.scrollable_content_region.height
        summary = self.query("#model-summary")
        if summary and summary.first().display:
            view -= 2  # the summary and its blank row stay in sight below
        pick.scroll_to(y=max(0, at + 1 - view), animate=False)

    def action_see_details(self) -> None:
        self.query_one("#pick", ScrollableContainer).scroll_end(animate=False)

    def action_see_list(self) -> None:
        self._past_once = False
        self.query_one("#pick", ScrollableContainer).scroll_home(animate=False)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action in ("see_details", "see_list"):
            return self.has_class("-stacked")  # side by side, the table pages
        return super().check_action(action, parameters)

    def _put_note(self, widget: Static, line: Text | str) -> None:
        super()._put_note(widget, line)
        # On a short window the list gives the note its rows, so what the page
        # says is never below the fold; the list scrolls to its cursor.
        self.set_class(bool(str(line)), "-noted")
        self.call_after_refresh(self._show_cursor)

    def _show_cursor(self) -> None:
        for rows in self.query("#mt-rows").results(DataTable):
            rows.move_cursor(row=rows.cursor_row, scroll=True)
            rows.scroll_to(y=max(rows.cursor_row - 3, 0), animate=False)

    def past_last_row(self) -> None:
        """Down on the last model of a short window shows the Details below, as
        far as the selected row and the column names stay on screen
        (2026-12-05: scrolled to the end, the whole list went off the top);
        down again shows the rest of them."""
        pick = self.query_one("#pick", ScrollableContainer)
        if self._folded:  # the Details are a whole window below
            # A23 f12: the list stays in view (2026-12-05); down again shows the
            # Details whole, as pgdn does, so no frame is cut part way.
            if self._past_once or pick.scroll_y > 0:
                pick.scroll_end(animate=False)
            self._past_once = True
            return
        rows = self.query_one("#models DataTable", DataTable)
        head = rows.header_height if rows.show_header else 0
        above = sum(r.height for r in rows.ordered_rows[: rows.cursor_row])
        at = (
            rows.region.y
            - pick.region.y
            + int(pick.scroll_y)
            + head
            + above
            - int(rows.scroll_y)
        )
        top = min(int(pick.max_scroll_y), max(0, at - head))
        if top > pick.scroll_y:
            pick.scroll_to(y=top, animate=False)
        else:  # down again: the rest of the Details, by keyboard alone (R8)
            pick.scroll_end(animate=False)

    def outcome(self, line: Text | str) -> None:
        """A save's outcome, from the add-models screen it came from; it
        stays until the next action says something."""
        self._kept_outcome = line
        self._note(line)

    _kept_outcome: Text | str | None = None

    def action_remove(self) -> None:
        """X asks once, Cancel or Remove (AC75). The CLI keeps no key without
        a model, so a key's only model goes with its provider, and the one
        question says so."""
        table = self.query_one("#models", ModelTable)
        entry = table.current()
        if self._busy or entry is None or self._kept_in_file(entry):
            return
        if cast("OnexApp", self.app).delegation_on and _removes_last_runnable(
            self._selection.entries, (entry,)
        ):
            self._confirm_last_model(entry)
            return
        name = model_title(entry, self._selection.entries)
        label = _label(entry.provider)
        kept = [
            e
            for e in self._selection.entries
            if e.provider == entry.provider and not e.server_url
        ]
        whole = not entry.server_url and _hosted(entry.provider) and len(kept) == 1
        app = self.app
        ready = {e.provider for e in self._selection.entries if e.status == "ready"}
        last = whole and (
            ready == {entry.provider}
            or (isinstance(app, OnexApp) and app.last_refused == entry.provider)
        )
        question = _say(
            "model_remove_whole" if whole else "model_remove_question",
            model=name,
            provider=label,
        )
        if last:
            question += " " + _say("model_remove_last")

        async def remove(app: OnexApp) -> Text | str | None:
            if app.delegation_on:
                # Read again: another session may have changed what can run.
                selection = await app.load_selection()
                if not selection.complete:
                    return _say("delegation_models_unread")
                if _removes_last_runnable(selection.entries, (entry,)):
                    self._selection = selection
                    self._confirm_last_model(entry)
                    return None
            return await app.remove_model(entry, whole=whole, last=last)

        def answered(yes: bool | None) -> None:
            if yes:
                self._run(remove, job="job_removing")
            else:
                table.focus_rows()

        self.app.push_screen(RemoveModelScreen(question), answered)

    def _confirm_last_model(self, entry: ModelCatalogEntry) -> None:
        provider = entry.provider
        provider_entries = [
            e for e in self._selection.entries if e.provider == provider
        ]
        # Removing the final model of a key requires removing the provider.
        # A single local model likewise removes only its own server.
        remove_provider = len(provider_entries) == 1 and not entry.connection_id
        if entry.connection_id:
            question = _say("remove_last_model_and_stop", model=entry.model_id)
        elif remove_provider:
            question = _say("remove_last_and_stop", provider=_label(provider))
        else:
            question = _say(
                "remove_last_model_and_stop",
                model=_on_server(entry.model_id, entry.server_url),
            )

        def answered(remove: bool | None) -> None:
            if remove:
                if remove_provider:
                    self._run(
                        lambda app: app.remove_provider(
                            provider,
                            entry.server_url,
                            allow_last=True,
                        )
                    )
                else:
                    self._run(lambda app: app.remove_model(entry))

        self.app.push_screen(
            RemoveProviderScreen(
                question,
                last=True,
                title=None if remove_provider else _say("remove_model_title"),
            ),
            answered,
        )

    def action_cancel(self) -> None:
        self._close()
