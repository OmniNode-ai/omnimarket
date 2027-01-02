# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Read the settings in front of one test command, and compare what was asked with what ran (OMN-28224).

The two bodies were each written by a lab model through the function generation loop. The rules they are held to are
in ``sprint_closer_falsifier``.
"""

from __future__ import annotations

import re

from omnimarket.nodes.node_sprint_closer_effect.models.model_prefix import (
    EnumComparison,
    ModelPrefix,
)


def read_prefix(prefix: str, *, ran: bool) -> ModelPrefix | None:
    words = prefix.split()
    if not words:
        return ModelPrefix(set={}, unset=frozenset(), time_limit=None)
    time_limit = None
    if ran and len(words) >= 2 and (words[-2] == "timeout"):
        t = words[-1]
        if not (t.isdigit() and t.isascii()):
            return None
        time_limit = int(t)
        words = words[:-2]
    if not words:
        return ModelPrefix(set={}, unset=frozenset(), time_limit=time_limit)
    settings = {}
    unset = set()
    if words[0] == "env":
        words = words[1:]
        i = 0
        while i < len(words) and words[i] == "-u":
            if i + 1 >= len(words):
                return None
            name = words[i + 1]
            if not re.fullmatch("[A-Z_][A-Z0-9_]*", name):
                return None
            if name in settings or name in unset:
                return None
            unset.add(name)
            i += 2
        for word in words[i:]:
            if "=" not in word:
                return None
            name, val = word.split("=", 1)
            if not re.fullmatch("[A-Z_][A-Z0-9_]*", name):
                return None
            if not re.fullmatch("[A-Za-z0-9_./:,=@+-]*", val):
                return None
            if name in settings or name in unset:
                return None
            settings[name] = val
    else:
        for word in words:
            if "=" not in word:
                return None
            name, val = word.split("=", 1)
            if not re.fullmatch("[A-Z_][A-Z0-9_]*", name):
                return None
            if not re.fullmatch("[A-Za-z0-9_./:,=@+-]*", val):
                return None
            if name in settings or name in unset:
                return None
            settings[name] = val
    return ModelPrefix(set=settings, unset=frozenset(unset), time_limit=time_limit)


def compare(
    asked: ModelPrefix | None, ran: ModelPrefix | None, ignored: frozenset[str]
) -> EnumComparison:
    if asked is None:
        return EnumComparison.ASKED_NOT_UNDERSTOOD
    if ran is None:
        return EnumComparison.RAN_NOT_UNDERSTOOD
    asked_set = asked.set.keys() - ignored
    ran_set = ran.set.keys() - ignored
    asked_unset = asked.unset - ignored
    ran_unset = ran.unset - ignored
    asked_names = asked_set | asked_unset
    ran_names = ran_set | ran_unset
    missing = asked_names - ran_names
    if missing:
        return EnumComparison.SETTING_MISSING
    extra = ran_names - asked_names
    if extra:
        return EnumComparison.SETTING_EXTRA
    for name in asked_names:
        if name in asked_set and name in ran_set:
            if asked.set[name] != ran.set[name]:
                return EnumComparison.SETTING_DIFFERS
        elif (name in asked_set and name in ran_unset) or (
            name in asked_unset and name in ran_set
        ):
            return EnumComparison.SETTING_DIFFERS
    return EnumComparison.SAME


__all__ = ["compare", "read_prefix"]
