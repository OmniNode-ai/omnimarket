# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Ask a model server how large a request it takes and how many tokens a prompt is (OMN-23885).

No server is named here and no window is held here: the server is the one the
resolved backend's endpoint names. The window is the server's own statement per
place (llama.cpp ``/props``, one place per slot), else what its model list states
(``max_model_len`` or ``meta.n_ctx``). The token count is the server's own
tokenizer. Paths, field names, the read timeout and how long a reading is
remembered are data in ``configs/model_catalog.yaml`` (``local_servers``).

Nothing here raises: a server that does not answer is reported unreadable with
the reason, and a server that answers but states nothing is reported with no
window.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import httpx

from omnimarket.handlers.local_model_details import (
    GetJson,
    PostJson,
    _field,
    _get_json,
    _positive,
    _post_json,
)
from omnimarket.handlers.model_catalog import catalog_config
from omnimarket.handlers.routing.vllm_input_token_meter import _CHAT_SUFFIX
from omnimarket.models.delegation.model_served_window import ModelServedWindow


class ServedWindowReader:
    """Window and token count of a served model, each remembered for a short time."""

    def __init__(
        self,
        get_json: GetJson | None = None,
        post_json: PostJson | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._get: GetJson = get_json if get_json is not None else _get_json
        self._post: PostJson = post_json if post_json is not None else _post_json
        self._clock = clock
        self._remembered: dict[tuple[str, ...], tuple[float, Any]] = {}

    def window(self, endpoint_url: str) -> ModelServedWindow:
        """The server's stated window per place, or why it could not be read."""
        if not endpoint_url.endswith(_CHAT_SUFFIX):
            return ModelServedWindow()
        base = endpoint_url.removesuffix(_CHAT_SUFFIX)
        found: ModelServedWindow = self._remember(
            ("window", base), lambda: self._read_window(base)
        )
        return found

    def count(self, endpoint_url: str, model: str, prompt: str) -> int | None:
        """The server's own token count of ``prompt``, or ``None`` when it gives none."""
        if not endpoint_url.endswith(_CHAT_SUFFIX):
            return None
        base = endpoint_url.removesuffix(_CHAT_SUFFIX)
        found: int | None = self._remember(
            ("count", base, model, prompt),
            lambda: self._read_count(base, model, prompt),
        )
        return found

    def _remember(self, key: tuple[str, ...], read: Callable[[], Any]) -> Any:
        now = self._clock()
        held = self._remembered.get(key)
        if held is not None and held[0] > now:
            return held[1]
        self._remembered = {k: v for k, v in self._remembered.items() if v[0] > now}
        value = read()
        rules = catalog_config()["local_servers"]["served_window"]
        self._remembered[key] = (now + float(rules["remember_seconds"]), value)
        return value

    def _read_window(self, base: str) -> ModelServedWindow:
        servers = catalog_config()["local_servers"]
        timeout = float(servers["timeout_seconds"])
        listed = servers["openai_models"]
        per_place = servers["served_window"]["per_place"]
        document: Any = None
        try:
            document = self._get(base + str(listed["models_path"]), timeout)
        except (httpx.TransportError, OSError) as exc:
            return ModelServedWindow(unreadable_reason=f"{type(exc).__name__}: {exc}")
        except Exception:  # the server answered, with no model list
            pass
        try:
            page = self._get(base + str(per_place["path"]), timeout)
        except Exception:  # only some servers have the page
            page = None
        window = _positive(_field(page, str(per_place["field"])))
        rows = document.get("data") if isinstance(document, dict) else None
        if window is None and isinstance(rows, list) and rows:
            window = next(
                (
                    stated
                    for name in listed["context_fields"]
                    if (stated := _positive(_field(rows[0], str(name)))) is not None
                ),
                None,
            )
        return ModelServedWindow(window_per_place=window)

    def _read_count(self, base: str, model: str, prompt: str) -> int | None:
        servers = catalog_config()["local_servers"]
        timeout = float(servers["timeout_seconds"])
        body = {"model": model, "messages": [{"role": "user", "content": prompt}]}
        for route in servers["served_window"]["token_counts"]:
            try:
                reply = self._post(base + str(route["path"]), body, timeout)
            except Exception:  # this server has no such route
                continue
            count = _positive(_field(reply, str(route["field"])))
            if count is not None:
                return count
        return None


_DEFAULT_READER = ServedWindowReader()


def default_served_window_reader() -> ServedWindowReader:
    """The process's reader, so one reading serves every routing step of a run."""
    return _DEFAULT_READER


__all__ = ["ServedWindowReader", "default_served_window_reader"]
