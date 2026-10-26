# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Deployment values for placement; no packaged private defaults."""

from __future__ import annotations

import shlex
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from omnimarket.handlers.node_overlay_reader import NodeOverlayError
from omnimarket.handlers.overlay_keys import OVERLAY_KEYS, resolve_overlay_key


def plugin_source() -> str:
    return str(read_key("repos.plugin_source"))


def private_data() -> str:
    return str(read_key("repos.private_data"))


def beside_root_clones() -> frozenset[str]:
    return frozenset(
        str(read_key(f"repos.{role}")) for role in read_key("repos.beside_root")
    )


def registry_roots_sh(environ: Mapping[str, str] | None = None) -> str:
    roots = read_key("lab_hosts.registry_root_candidates", environ=environ)
    # Validated by the shared loader; expand the remote HOME, preserve shell word boundaries.
    return " ".join('"' + root.replace("~/", "$HOME/", 1) + '"' for root in roots)


def hygiene_vocab_lines(exit_absent: int) -> list[str]:
    names = read_key("repos.private_data_home_envs")
    repo = private_data()
    vocab = shlex.quote(str(read_key("hygiene_vocab.vocabulary_rel")))
    lab = shlex.quote(str(read_key("hygiene_vocab.lab_vocabulary_rel")))
    candidates = " ".join('"${' + name + ':-}"' for name in names)
    # The second read uses the host's login profile, matching the pre-move lookup.
    login = " ".join(
        '"$(bash -lc '
        + shlex.quote('printf %s "${' + name + ':-}"')
        + ' 2>/dev/null </dev/null)"'
        for name in names
    )
    sibling = '"${ONEX_REGISTRY_ROOT:+$ONEX_REGISTRY_ROOT/../' + repo + '}"'
    return [
        f'OI=""; for d in {candidates} {login} {sibling}; do '
        '[ -n "$d" ] && [ -d "$d" ] && { OI="$d"; break; }; done',
        f'HV="$OI/"{vocab}; HL="$OI/"{lab}',
        'if [ -n "$OI" ] && [ -r "$HV" ] && [ -r "$HL" ]; then '
        'HD="$C/hygiene-vocab"; mkdir -p "$HD" && '
        'cp "$HV" "$HD/$(basename "$HV")" && cp "$HL" "$HD/$(basename "$HL")" '
        f"|| exit {exit_absent}; "
        'export OMNI_HYGIENE_VOCAB_PATH="$HD/$(basename "$HV")" '
        'OMNI_HYGIENE_LAB_VOCAB_PATH="$HD/$(basename "$HL")"; '
        'echo "REMOTE-LANE-HYGIENE-VOCAB $OI"; '
        'else echo "REMOTE-LANE-HYGIENE-VOCAB-ABSENT repos.private_data_home_envs '
        'hygiene_vocab.vocabulary_rel hygiene_vocab.lab_vocabulary_rel"; '
        f"exit {exit_absent}; fi; unset OI HV HL HD",
    ]


def plugin_file(relative: str) -> Path:
    """Locate an existing plugin asset below the configured source clone."""
    roots = read_key("lab_hosts.registry_root_candidates")
    repo = plugin_source()
    candidates = [
        Path(root.replace("$HOME", str(Path.home()))).expanduser()
        / repo
        / "plugins/omni"
        / relative
        for root in roots
    ]
    return next((path for path in candidates if path.is_file()), candidates[0])


def plugin_data_file(name: str) -> Path:
    relative = (
        "skills/merge-drain/"
        + ("scripts/" if name == "lane_priority_classes.json" else "")
        + name
    )
    return plugin_file(relative)


def read_key(key: str, *, environ: Mapping[str, str] | None = None) -> Any:
    """Keep the full key in refusal messages from document validation as well."""
    try:
        return resolve_overlay_key(key, environ=environ)
    except NodeOverlayError as exc:
        message = str(exc)
        for spec in OVERLAY_KEYS:
            if spec.overlay_id == key.split(".", 1)[0]:
                message = message.replace(repr(spec.field), repr(spec.key))
        raise NodeOverlayError(f"{key}: {message}") from None
