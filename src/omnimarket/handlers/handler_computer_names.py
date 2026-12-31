# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which names of a signed-in computer may go up to the cloud (OMN-28737 AC10).

A name shaped like a key, an address, a host or a file path may not. The models of
a report check every name with ``only_a_name``; onex takes ``model_to_send``.
``node_computer_providers_publish_effect`` declares the handler.
"""

from __future__ import annotations

import re

from omnimarket.handlers.provider_secret_scrubbing import scrub_key_values
from omnimarket.models.model_computer_model_name import (
    LONGEST_MODEL_NAME,
    ModelComputerModelName,
    ModelComputerModelNameToSend,
)

#: A scheme, a numeric address, this machine, or a host with a port, also a host
#: without a dot. A model id such as "qwen3:8b" or "vendor/model:free" is none of these.
_ADDRESS = re.compile(
    r"://|\blocalhost\b|(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}(?![\d.])"
    r"|\[[0-9a-f:.]*:[0-9a-f:.]*\]|[\w-]\.[a-z]{2,}:\d{2,5}\b|[\w-]:\d{4,5}\b",
    re.IGNORECASE,
)

#: An IPv6 address, with or without "::". "qwen3:8b" has one colon.
_IPV6 = re.compile(r"::|(?:\b[0-9a-f]{1,4}:){3,}[0-9a-f]{1,4}\b", re.IGNORECASE)
#: Where a path starts: at a root, a home folder, this folder or a drive.
_PATH = re.compile(r"^(?:[/~.\\]|[a-z]:[\\/])", re.IGNORECASE)
#: A model kept as a file. Its name has a dot and letters, as a host has.
_MODEL_FILE = re.compile(r"\.(?:gguf|ggml|safetensors|bin|onnx|pt|pth)$", re.IGNORECASE)
#: Labels with dots that end in letters only: "nas.local", not "llama3.3".
_HOST = re.compile(r"^(?:[\w-]+\.)+[a-z]{2,}\.?(?::\d+)?$", re.IGNORECASE)


def _is_a_path(text: str) -> bool:
    return bool(
        _PATH.search(text) or "\\" in text or ("/" in text and _MODEL_FILE.search(text))
    )


def _names_a_host(text: str) -> bool:
    return any(
        _HOST.search(part) and not _MODEL_FILE.search(part)
        for part in re.split(r"[\s/,;()]+", text)
    )


def only_a_name(value: str) -> str:
    """The name without spaces around it. A refusal never repeats the text."""
    text = value.strip()
    if not text or not text.isprintable():
        raise ValueError("must be a name on one line")
    if _is_a_path(text):
        raise ValueError("must be a name, not a file path")
    if "@" in text or any(
        found(text) for found in (_ADDRESS.search, _IPV6.search, _names_a_host)
    ):
        raise ValueError("must be a name, not an address")
    if scrub_key_values(text) != text:
        raise ValueError("must be a name, not a key")
    return text


def model_to_send(name: str) -> str | None:
    """What onex sends for a model: its name, or the last part of its path.

    None when it still may not go up. onex then leaves out this one model, so it
    never stops the list.
    """
    text = name.strip()
    if _is_a_path(text):
        text = re.split(r"[\\/]", text.rstrip("\\/"))[-1]
    if len(text) > LONGEST_MODEL_NAME:
        return None
    try:
        return only_a_name(text)
    except ValueError:
        return None


class HandlerComputerNames:
    """Gives the name to send for one model of the computer."""

    def handle(self, request: ModelComputerModelName) -> ModelComputerModelNameToSend:
        return ModelComputerModelNameToSend(name=model_to_send(request.name))
