# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""What the page /privacy tells, read from the setup as it is (OMN-26620 AC220).

A company reads that page before it lets anybody work with onex. So each fact comes from
the place that decides it, and what could not be read is never made up.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import NamedTuple
from urllib.parse import urlparse

from omnimarket.handlers.adapter_terminal_environment import terminal_environment
from omnimarket.handlers.cli_failure import shown_path
from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.nodes.node_onex_setup_effect.handlers.text_place import Place, places_of
from omnimarket.nodes.node_onex_setup_effect.models.model_setup_provider_traits import (
    setup_provider_traits,
)

__all__ = ["HistoryPlaces", "TaskPlace", "history_places", "task_servers"]


class TaskPlace(NamedTuple):
    """A server that a task can be sent to."""

    #: Its name for people: the provider or, for any other server, its host.
    name: str
    place: Place
    #: It runs a model of the person's own: the rule for own models lets it through.
    own: bool


class HistoryPlaces(NamedTuple):
    """Where past tasks and their answers are."""

    #: The folders on this computer, readable by their owner only.
    folders: tuple[str, ...]
    #: The folder of each task's events when somebody chose it, with whatever rights it
    #: has; "" while it is one of ``folders``.
    chosen_folder: str
    #: The message server that gets each task's events as well; "" without one.
    message_server: str
    #: Tasks were sent to OmniNode Cloud from here, and it keeps them.
    cloud: bool


def task_servers(
    entries: Iterable[ModelCatalogEntry], *, provider_at: Callable[[str], str]
) -> tuple[TaskPlace, ...]:
    """The servers that a task can be sent to, in the order they are asked.

    Those of the models added in onex, also of one that failed its last test, for it is
    asked again; without any, those of the settings file. ``provider_at`` names the
    provider whose address a host is.
    """
    # Loaded on use: the onex TUI starts without it.
    from omnimarket.handlers.openai_compatible_endpoint import stored_base_url

    asks_a_key = setup_provider_traits().needs_key
    #: The address, or the provider's name where only onex knows it; and whether it is own:
    #: for the rule, a server that wants a key is none.
    asked = [
        (
            entry.server_url or stored_base_url(entry.provider) or "",
            entry.provider_label,
            not asks_a_key(entry.provider),
        )
        for entry in entries
        if not entry.kept_in
    ] or [(address, "", own) for address, own in _of_the_settings_file()]
    hosts = [(urlparse(address).hostname or address).lower() for address, _, _ in asked]
    known = {host: provider_at(host) for host in hosts if host}
    places = places_of(host for host, name in known.items() if not name)
    servers = (
        TaskPlace(
            name=(known[host] or host) if host else label,
            place=places.get(host, "outside"),
            own=own,
        )
        for host, (_, label, own) in zip(hosts, asked, strict=True)
    )
    return tuple(dict.fromkeys(servers))


def _of_the_settings_file() -> list[tuple[str, bool]]:
    from omnimarket.handlers.routing.hand_written_models import asked_without_a_choice
    from omnimarket.inference.delegation_config_provenance import (
        resolve_bifrost_path_binding,
    )
    from omnimarket.inference.local_byok_credential_adapter import (
        local_model_tests_path,
    )

    own_file = local_model_tests_path().with_name("bifrost_overrides.yaml")
    return asked_without_a_choice(
        resolve_bifrost_path_binding().overlay_path or own_file
    )


def history_places(
    events: Path, *, events_private: bool, message_server: str
) -> HistoryPlaces:
    """Where onex keeps past tasks: its store, the files of each run, each task's events
    and, once there is one, the folder of the tasks sent to OmniNode Cloud. The caller
    asks the program that stores the events for the first three."""
    # Loaded on use, as above.
    from omnimarket.inference.local_byok_credential_adapter import (
        local_model_tests_path,
    )
    from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import cloud_runs_dir

    cloud = cloud_runs_dir().is_dir()
    folders = [local_model_tests_path().parent, _runs_folder()]
    if events_private:
        folders.append(events)
    if cloud:
        folders.append(cloud_runs_dir())
    return HistoryPlaces(
        folders=tuple(_shown(folder) for folder in folders),
        chosen_folder="" if events_private else _shown(events),
        message_server=message_server,
        cloud=cloud,
    )


def _runs_folder() -> Path:
    """Where ``onex delegate`` keeps each task, its answer and its receipt.

    Its own ``resolve_state_root`` decides that. Loading it takes a second, so the rule
    is here once more, and the page's test holds the two together.
    """
    chosen = terminal_environment().get("ONEX_STATE_DIR")
    return Path(chosen or "~/.onex_state").expanduser()


def _shown(folder: Path) -> str:
    """``folder`` as a person writes it, from the home folder on where it is inside."""
    short = shown_path(folder)
    return short if short.startswith("~/") else str(folder)
