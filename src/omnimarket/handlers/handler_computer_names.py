# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Which names of a signed-in computer may go up to the cloud (OMN-28737 AC10).

A name must first have the form of a model id or of a computer name, so a quote, a
bracket or a word before it hides nothing. Then nothing in it may be shaped like a
key, an address, a host or a file path. The models of a report check every name with
``only_a_model_name`` or ``only_a_computer_name``; onex takes ``model_to_send``.
``node_computer_providers_publish_effect`` declares the handler.

The rule knows the usual shapes and is no proof. What looks like any other name is
taken: a machine name without a dot, "box. home" with a space, a folder that looks like
a vendor ("alice/house3"), and a key of an unknown form with less than 28 letters or
digits in a row. A model name with such a long run, one with "@" or "#" inside, one
that ends as a host does ("x.llamafile") and "name:2024" are not taken; onex leaves
such a model out.
"""

from __future__ import annotations

import re
import unicodedata

from omnimarket.handlers.provider_secret_scrubbing import scrub_secrets
from omnimarket.models.model_computer_model_name import (
    LONGEST_MODEL_NAME,
    ModelComputerModelName,
    ModelComputerModelNameToSend,
)

_PART = r"\w(?:[\w.+-]*\w)?"
#: "vendor/model:free", "ft:model:team::id". Some catalogues put "~" or "@cf/" first.
_MODEL_ID = re.compile(rf"(?:~|@cf/)?{_PART}(?:(?:/|::?){_PART})*", re.ASCII)
#: "Alice's laptop (2)", in any alphabet.
_COMPUTER_NAME = re.compile(r"\w[\w .,'\u2019()&+#-]*")

#: A scheme, a numeric address, this machine, or a host with a port, also a host
#: without a dot. A model id such as "qwen3:8b" or "vendor/model:free" is none of these.
_ADDRESS = re.compile(
    r"://|^(?:https?|wss?|s?ftp|ssh|file|tcp|unix|grpc):|\blocalhost\b"
    r"|(?<!\d)\d{1,3}(?:\s*\.\s*\d{1,3}){3}|(?<!\d)\d{1,3}(?:-\d{1,3}){3}(?!\d)"
    r"|[\w-]:\d{2,5}(?![\w.-])",
    re.IGNORECASE,
)
#: An IPv6 or a hardware address. "qwen3:8b" has one colon, and "acme::Ab12" more
#: letters than such an address has.
_HEX_ADDRESS = re.compile(
    r"(?<!\w)[0-9a-f]{0,4}(?::[0-9a-f]{0,4}){2,}(?!\w)"
    r"|(?<!\w)[0-9a-f]{2}(?:-[0-9a-f]{2}){5}(?!\w)",
    re.IGNORECASE,
)
#: Where a path starts: at a root, this folder, a home folder or a drive. Or, at any
#: place, a folder that every computer has. "~vendor/model" with one slash is a model id.
_PATH = re.compile(
    r"^(?:[/.\\]|~/|~[^/]+/[^/]+/|[a-z]:[\\/]"
    r")|(?:^|[/:])(?:home|users|root|mnt|srv|tmp|var|opt|volumes)/",
    re.IGNORECASE,
)
#: A model kept as a file. Its name has a dot and letters, as a host has.
_MODEL_FILE = re.compile(r"\.(?:gguf|ggml|safetensors|bin|onnx|pt|pth)$", re.IGNORECASE)
#: Labels with dots that end in letters of any alphabet: "nas.local", not "llama3.3".
_HOST = re.compile(r"^(?:[\w-]+\.)+(?:[^\W\d_]{2,}|xn--[a-z0-9-]+)\.?$", re.IGNORECASE)
#: The public place that a local model came from. It says nothing about the computer.
_PUBLIC_HUB = re.compile(r"^(?:hf|huggingface)\.co/")
#: Keys of services that no provider here is, a word that says "key" before one, equal
#: groups as some keys have, and any long run without a separator. The longest run in a
#: model id that we know has 21 letters.
_OTHER_KEY = re.compile(
    r"\bgh[a-z]_\w{16}|\bgithub_pat_|\bA[KS]IA[0-9A-Z]{12}|\bxox[a-z]-"
    r"|\b(?i:token|secret|password|bearer|api[_-]?key)[:=]"
    r"|\b[0-9A-Za-z]{8}(?:-[0-9A-Za-z]{8}){3}\b|\b[\w-]{16,}(?:\.[\w-]{16,}){2}\b"
    r"|[0-9A-Za-z]{28}"
)


def _is_a_path(text: str) -> bool:
    return bool(
        _PATH.search(text) or "\\" in text or ("/" in text and _MODEL_FILE.search(text))
    )


def _names_a_host(text: str) -> bool:
    return any(
        _HOST.search(part) and not _MODEL_FILE.search(part)
        for part in re.split(r"[^\w.-]+", _PUBLIC_HUB.sub("", text))
    )


def _only_a_name(value: str, form: re.Pattern[str]) -> str:
    """The name without spaces around it. A refusal never repeats the text."""
    text = value.strip()
    plain = unicodedata.normalize("NFKC", text)  # wide letters and digits count too
    if _is_a_path(plain):
        raise ValueError("must be a name, not a file path")
    if any(found(plain) for found in (_ADDRESS.search, _HEX_ADDRESS.search)):
        raise ValueError("must be a name, not an address")
    if _names_a_host(plain):
        raise ValueError("must be a name, not an address")
    if _OTHER_KEY.search(plain) or scrub_secrets(plain) != plain:
        raise ValueError("must be a name, not a key")
    if not form.fullmatch(text):
        raise ValueError("must be a plain name on one line")
    return text


def only_a_model_name(value: str) -> str:
    return _only_a_name(value, _MODEL_ID)


def only_a_computer_name(value: str) -> str:
    return _only_a_name(value, _COMPUTER_NAME)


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
        return only_a_model_name(text)
    except ValueError:
        return None


class HandlerComputerNames:
    """Gives the name to send for one model of the computer."""

    def handle(self, request: ModelComputerModelName) -> ModelComputerModelNameToSend:
        return ModelComputerModelNameToSend(name=model_to_send(request.name))
