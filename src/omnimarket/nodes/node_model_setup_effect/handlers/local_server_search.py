# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The model servers that answer on this computer (OMN-26620 AC190).

Someone who runs Ollama, LM Studio, llama.cpp or vLLM should not have to know its address.
onex asks each one's usual port on this computer for its model list and names what
answers. Which servers, where and for how long is data in configs/model_catalog.yaml.

No other computer is asked: the address is a number, so nothing is looked up, a proxy
setting is not used and a redirect is not followed. The question carries no key, and
nothing is stored here; adding a server stays the person's own step.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterable, Mapping, Sequence
from functools import lru_cache
from typing import Any, Final
from urllib.parse import urlsplit

from omnimarket.handlers.model_catalog import catalog_config
from omnimarket.models.model_local_server import (
    ModelFoundServer,
    ModelLocalServerKind,
)
from omnimarket.nodes.node_llm_delegation_call_effect.handlers.transport import (
    get_provider_json,
)

__all__ = [
    "find_local_servers",
    "known_servers",
    "not_added",
    "server_kinds",
    "typed_server",
]

#: A server that speaks the OpenAI API and does not say what it is.
_UNNAMED: Final = "Model server"


def _look() -> Mapping[str, Any]:
    """Where and how long to look, and for which servers."""
    settings: Mapping[str, Any] = catalog_config()["local_servers"]["on_this_computer"]
    return settings


@lru_cache(maxsize=1)
def server_kinds() -> tuple[ModelLocalServerKind, ...]:
    """The kinds of server onex knows, in the file's order."""
    return tuple(ModelLocalServerKind.model_validate(row) for row in _look()["servers"])


def known_servers() -> tuple[ModelLocalServerKind, ...]:
    """The servers to ask for. A test puts its own ports here."""
    return server_kinds()


def typed_server(word: str) -> ModelLocalServerKind | None:
    """The kind of server a person means by ``word``: ``ollama``, ``lm-studio``."""
    wanted = word.strip().lower()
    return next((s for s in server_kinds() if wanted in s.typed), None)


def find_local_servers(*, only: str | None = None) -> tuple[ModelFoundServer, ...]:
    """The servers that answer on this computer now, in the file's order.

    ``only`` keeps the ones of that name, whichever port they answer on.
    """
    asked = known_servers()
    lists: dict[int, Sequence[Mapping[str, Any]]] = {}

    def ask(port: int) -> None:
        rows = _model_rows(port)
        if rows is not None:
            lists[port] = rows

    # Daemon threads: a program that takes the call and never ends its answer
    # keeps neither this search nor onex's own exit waiting.
    threads = [
        threading.Thread(target=ask, args=(server.port,), daemon=True)
        for server in asked
    ]
    ends = time.monotonic() + float(_look()["answer_within_seconds"])
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0.0, ends - time.monotonic()))
    answered = dict(lists)
    found = (
        _found(server, answered[server.port])
        for server in asked
        if server.port in answered
    )
    return tuple(s for s in found if s is not None and only in (None, s.name))


def not_added(
    found: Iterable[ModelFoundServer], urls: Iterable[str | None]
) -> tuple[ModelFoundServer, ...]:
    """``found`` without the servers already set up at one of ``urls``."""
    taken = {_port_here(url) for url in urls if url}
    return tuple(server for server in found if _port_here(server.base_url) not in taken)


def _port_here(url: str) -> int | None:
    """The port of an address on this computer, or None for any other address."""
    try:
        parts = urlsplit(url)
        if parts.hostname not in (_look()["address"], *_look()["also_called"]):
            return None
        return parts.port or (80 if parts.scheme == "http" else None)
    except ValueError:
        return None


def _found(
    server: ModelLocalServerKind, rows: Sequence[Mapping[str, Any]]
) -> ModelFoundServer | None:
    """The server whose list this is, or None when it is no model server's."""
    ids = tuple(
        model
        for row in rows
        if isinstance(model := row.get("id"), str) and model and model.isprintable()
    )
    name = _name(server, rows)
    # Rows that name no model, or an empty list from a program that is not known.
    if not ids and (rows or name == _UNNAMED):
        return None
    return ModelFoundServer(name=name, base_url=_address(server.port), models=ids)


def _address(port: int) -> str:
    return f"http://{_look()['address']}:{port}"


def _name(server: ModelLocalServerKind, rows: Sequence[Mapping[str, Any]]) -> str:
    """What the list says it is; else the port's own server, where no other uses it."""
    for kind in server_kinds():
        named = [row.get("owned_by") == kind.owned_by for row in rows]
        if kind.owned_by and named and all(named):
            return kind.name
    return server.name if server.own_port else _UNNAMED


def _model_rows(port: int) -> Sequence[Mapping[str, Any]] | None:
    """The rows of the model list at ``port``, or None when nothing there has one."""
    try:
        listed = get_provider_json(
            url=f"{_address(port)}/v1/models",
            timeout_seconds=float(_look()["answer_within_seconds"]),
            trust_env=False,
            max_bytes=int(_look()["longest_list_bytes"]),
        )
    except Exception:  # whatever went wrong, this is no model server to offer
        return None
    if not isinstance(listed, dict) or listed.get("object") != "list":
        return None
    rows = listed.get("data", ())
    if rows is None:  # Ollama before its first model
        return []
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    return rows
