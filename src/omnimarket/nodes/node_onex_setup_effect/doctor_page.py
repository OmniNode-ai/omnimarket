# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The /doctor page (OMN-26620).

Reads the `onex doctor --json` output and renders one row per check with a
status mark, its name and a plain sentence. No fault code, credential or
environment name, path, or exception text reaches the screen; the raw JSON is
logged instead.
"""

from __future__ import annotations

import json
import textwrap
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from omnibase_core.enums.enum_health_status_value import EnumHealthStatusValue

from omnimarket.models.model_catalog_entry import ModelCatalogEntry
from omnimarket.nodes.node_onex_setup_effect.cli_config_page import (
    GivenModel,
    provider_state,
)
from omnimarket.nodes.node_onex_setup_effect.cli_shell import say
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    ModelTuiDoctorPage,
    tui_design,
)


def _page() -> ModelTuiDoctorPage:
    return tui_design().doctor_page


def _g(key: str) -> str:
    """One of the page's words from tui_design.yaml (AC8: none is written here)."""
    return str(getattr(_page(), key))


def _coerce(payload: Any) -> Mapping[str, Any] | None:
    if isinstance(payload, Mapping):
        return payload
    if isinstance(payload, str):
        text = payload.strip()
        if not text:
            return None
        try:
            value = json.loads(text)
            if isinstance(value, Mapping):
                return value
        except (ValueError, TypeError):
            # Non-JSON text falls through to the line-by-line loop below.
            pass
        # Last JSON object in mixed output.
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{"):
                try:
                    value = json.loads(line)
                    if isinstance(value, Mapping):
                        return value
                except (ValueError, TypeError):
                    continue
        return None
    return None


def _safe_sentence(message: Any, status: str) -> str:
    text = "" if message is None else str(message).strip()
    lowered = text.lower()
    # Environment names, paths and fault codes never reach the screen.
    unsafe = (
        "/" in text
        or "\\" in text
        or ("_" in text and text.isascii() and any(ch.isupper() for ch in text))
        or (":" in text and any(ch.isdigit() for ch in text))
        or "missing" in lowered
        or ("skipped" in lowered and "_" in text)
    )
    if status == "healthy":
        return text or _g("said_ok")
    if unsafe or not text:
        # the row's mark already says needs attention; do not say it twice
        return "" if status in ("unhealthy", "degraded") else _g("said_not_set_up")
    return text


def _table(key: str) -> Mapping[str, str]:
    """A mapping from the page's design (fixes, codes), or empty."""
    value = getattr(_page(), key, None)
    return value if isinstance(value, Mapping) else {}


def _coded(message: Any) -> str | None:
    """The plain sentence for a message that opens with a "[code]" the page knows."""
    text = "" if message is None else str(message).strip()
    if not text.startswith("["):
        return None
    code = text[1 : text.find("]")] if "]" in text else ""
    return _table("codes").get(code)


def _started(message: Any) -> str | None:
    """The plain sentence for a message that starts the way the page knows."""
    text = "" if message is None else str(message).strip()
    for start, sentence in _table("starts").items():
        if text.startswith(start):
            return sentence
    return None


def _missing(message: Any) -> str | None:
    """ "Missing: A, B" said with each setting's plain name, or None when the
    page knows none of them."""
    text = "" if message is None else str(message).strip()
    if not text.lower().startswith("missing:"):
        return None
    known = _table("settings")
    names = [
        known[name]
        for name in (part.strip() for part in text.split(":", 1)[1].split(","))
        if name in known
    ]
    if not names:
        return None
    template = _g("missing")
    return template.format(names=", ".join(names))


def _reason(message: Any) -> str:
    """The check's reason: its message up to where its own fix wording starts
    (the page names the fix itself, and that wording holds paths and quotes)."""
    text = "" if message is None else str(message).strip()
    head, found, _ = text.partition(f" {_g('fix_marker')}")
    return head.strip() if found else text


def _sentence(message: Any, status: str) -> str:
    """What the row says: a known code, start or setting first, then the
    message itself when it is safe, and never nothing for a row that needs
    attention (verify pass 2026-11-26)."""
    message = _reason(message)
    said = (
        _coded(message)
        or _started(message)
        or _skipped(message)
        or _missing(message)
        or _safe_sentence(message, status)
    )
    if not said and status in ("unhealthy", "degraded"):
        return _g("fallback")
    return said


def _skipped(message: Any) -> str | None:
    """ "Skipped: no Kafka address set" said as "No Kafka address set.": the
    row's mark already says skipped (A23 f3, item 5)."""
    text = "" if message is None else str(message).strip()
    marker = _g("skipped_marker")
    if not text.startswith(marker):
        return None
    rest = text[len(marker) :].strip().rstrip(".")
    if not rest:
        return None
    return f"{rest[0].upper()}{rest[1:]}."


def _own_fix(message: Any) -> str:
    """The check's own fix, when it is plain words a person can follow: no
    path, address, quote, pipe or option (A23 item 25)."""
    text = "" if message is None else str(message).strip()
    _, found, fix = text.partition(f" {_g('fix_marker')}")
    fix = fix.strip().rstrip(".")
    unsafe = ("/", "\\", "`", "|", "<", "--", "_")
    if not found or not fix or any(mark in fix for mark in unsafe):
        return ""
    return fix


#: One row of the page: its status, name, sentence and fix.
_Row = tuple[str, str, str, str]


def provider_rows(
    models: Sequence[ModelCatalogEntry], label: Callable[[str], str] | None = None
) -> list[_Row]:
    """One row per provider, from its models' last tests, with the fix (A23
    item 25): a refused key is changed on Providers, a model that failed or is
    not tested is tested on Models."""
    groups: dict[str, list[GivenModel]] = {}
    labels: dict[str, str] = {}
    for entry in models:
        labels.setdefault(entry.provider, entry.provider_label or entry.provider)
        groups.setdefault(entry.provider, []).append(
            GivenModel(entry.model_id, entry.status, entry.status_reason)
        )
    rows: list[_Row] = []
    for provider, given in groups.items():
        said, role = provider_state(given, say)
        name = label(provider) if label else labels[provider]
        if role == "success":
            rows.append((EnumHealthStatusValue.HEALTHY.value, name, said, ""))
            continue
        refused = said == say("config_key_refused")
        fix = _g("provider_fix_key" if refused else "provider_fix_test")
        rows.append((EnumHealthStatusValue.UNHEALTHY.value, name, said, fix))
    return rows


def _plain_name(raw: str) -> str:
    """A check's name in one style: a first capital, the rest lower case except
    acronyms and product names ("Local model", "Python", "OpenRouter"); a
    name the page lists is said as listed ("Sign-in")."""
    known = _table("names")
    if raw in known:
        return known[raw]
    text = raw
    if text == text.lower() and any(mark in text for mark in "-_"):
        text = text.replace("-", " ").replace("_", " ")
    words = [
        word.lower() if at and word[:1].isupper() and word[1:].islower() else word
        for at, word in enumerate(text.split(" "))
    ]
    said = " ".join(words)
    return said[:1].upper() + said[1:]


#: What a check says once it has looked. Any other word means it had nothing to look at.
_TOLD = ("healthy", "unhealthy", "degraded")


def _rank(status: str) -> int:
    """0 for a row that needs attention, 1 skipped, 2 passed."""
    if status in ("unhealthy", "degraded"):
        return 0
    return 2 if status == "healthy" else 1


def _mark_for(status: str) -> str:
    key = {
        "healthy": "status_ok",
        "unhealthy": "status_attention",
        "degraded": "status_attention",
        "unknown": "status_skipped",
    }.get(status, "status_skipped")
    return _g(key)


def render_doctor_page(
    payload: Any = None,
    *,
    text: str | None = None,
    width: int = 140,
    raw: Any = None,
    models: Sequence[ModelCatalogEntry] | None = None,
    label: Callable[[str], str] | None = None,
) -> list[str]:
    """Return the /doctor page as a list of text lines.

    ``models`` are the models set up, when read: each provider gets a row, and
    the checks that wait for a model are left out while there is none. The
    checks delegation does not need are listed apart and not counted (A23
    item 25, AC137); those of them with nothing to say are one line (AC222)."""
    report = _coerce(payload if payload is not None else text)
    from .plain_messages import plain_message

    title = _g("title")
    if report is None:
        sentence = plain_message(raw, what="read your setup", next_step="Run /doctor.")
        return [f"{title}  {sentence}"]

    fix_prefix = _g("fix_prefix").rstrip()
    fixes = _table("fixes")
    optional = set(_page().optional)
    waiting = (
        set(_page().wait_for_model) if models is not None and not models else set()
    )
    needed: list[_Row] = []
    apart: list[_Row] = []
    for check in report.get("checks", []) or []:
        if not isinstance(check, Mapping):
            continue
        status = str(check.get("status", "")).lower()
        raw_name = str(check.get("name", "")).strip()
        if raw_name in waiting:
            continue
        name = raw_name
        if "_" in name:  # a raw identifier becomes plain words
            name = name.replace("_", " ").capitalize()
        # A fix this page can name (/config cannot start Docker), else the
        # check's own plain one; a problem always has one (AC137).
        fix = ""
        if status != "healthy":
            fix = fixes.get(raw_name, "") or _own_fix(check.get("message"))
            if not fix and status in ("unhealthy", "degraded"):
                fix = _g("fix_unknown")
        sentence = _sentence(check.get("message"), status)
        (apart if raw_name in optional else needed).append(
            (status, name, sentence, fix)
        )
    if models:
        needed.extend(provider_rows(models, label))
    unused = [row for row in apart if row[0] not in _TOLD]
    apart = [row for row in apart if row[0] in _TOLD]
    # What needs attention first, then what was skipped, then what passed, so
    # the first screen holds the problems (A23 f3, item 1).
    needed.sort(key=lambda row: _rank(row[0]))

    attention = sum(status in ("unhealthy", "degraded") for status, *_ in needed)
    passed = sum(status == "healthy" for status, *_ in needed)
    skipped = len(needed) - attention - passed
    key = "summary_all_good"
    if attention:
        key = "summary_attention_one" if attention == 1 else "summary_attention"
    summary = _g(key).format(
        problems=attention,
        passed=passed,
        skipped_note=_g("summary_skipped").format(skipped=skipped) if skipped else "",
        total=len(needed),
    )

    # Pad title and summary apart like the mockup.
    gap = max(1, width - len(title) - len(summary))
    lines: list[str] = [title + (" " * gap) + summary]

    rows = [
        (_mark_for(status), _plain_name(name), sentence, fix)
        for status, name, sentence, fix in [*needed, *apart]
    ]
    optional_from = len(needed)

    # One column each for the mark, the name and the sentence.
    mark_width = max((len(mark) for mark, _, _, _ in rows), default=0)
    name_width = max((len(name) for _, name, _, _ in rows), default=0)
    # A row too long for the width wraps under its own sentence, not under
    # the marks (verify pass 2026-11-26, 80 columns).
    indent = mark_width + 2 + name_width + 2
    room = width - indent
    for at, (mark, name, sentence, fix) in enumerate(rows):
        if at == optional_from:
            lines.extend(["", _g("heading_optional")])
        # A no-break space keeps "fix: /config" in one piece when it wraps.
        fix_said = f"{fix_prefix}\u00a0{fix.rstrip('.')}." if fix else ""
        said = "  ".join(part for part in (sentence, fix_said) if part)
        head = f"{mark:<{mark_width}}  {name:<{name_width}}  "
        if len(head) + len(said) <= width or room < 20:
            lines.append((head + said).replace("\u00a0", " ").rstrip())
            continue
        pieces = [
            piece.replace("\u00a0", " ")
            for piece in textwrap.wrap(said, room, break_on_hyphens=False)
        ] or [""]
        lines.append((head + pieces[0]).rstrip())
        lines.extend(" " * indent + piece for piece in pieces[1:])
    if unused:
        said = _g("unused_one" if len(unused) == 1 else "unused")
        edge = "  "
        lines.append("")
        lines.extend(
            piece.replace("\u00a0", " ")
            for piece in textwrap.wrap(
                said.format(count=len(unused)),
                width,
                initial_indent=edge,
                subsequent_indent=edge,
            )
        )

    return lines


class DoctorPage:
    @staticmethod
    def render(
        payload: Any = None,
        *,
        text: str | None = None,
        width: int = 140,
        raw: Any = None,
    ) -> list[str]:
        return render_doctor_page(payload, text=text, width=width, raw=raw)

    @staticmethod
    def parse(text: str) -> Any:
        return _coerce(text)
