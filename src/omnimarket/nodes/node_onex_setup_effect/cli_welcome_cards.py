# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The welcome's Setup guide cards and its How it works flow (OMN-26620,
operator design 2026-12-06).

Under the logo: a rule line naming the Setup guide, then four cards joined by
arrows, each with its number, icon, title, command and state mark; then a rule
line naming How it works and the flow from your task through onex to three
outcomes. A narrower or shorter terminal gets two rows of two cards, then one
line a step, and the flow on one line. Every word, glyph and colour comes from
tui_design.yaml.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from rich.cells import cell_len
from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect.cli_theme import style
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)

if TYPE_CHECKING:
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_status import (
        ModelTuiStatus,
    )

#: The rows each form of the guide takes, and each form of the flow.
GUIDE_ROWS = {"row": 4, "grid": 8, "list": 4}
#: "line" is the one line without its heading, where only two rows are left.
FLOW_ROWS = {"full": 9, "compact": 1, "line": 0}
#: The guide forms, widest first.
FORMS = ("row", "grid", "list")
#: The rows the conversation keeps under the welcome: the next-step line and
#: its margin, which sit at its top (screen review R1-10).
MIN_CONVERSATION = 2
#: Rows the rest of the home takes: in a roomy terminal the logo (with its
#: margin), the two margins over the rule lines, the boxed prompt and the
#: status bar; in a small one the header, the summary, the guide's margin, the
#: prompt with its margin and the status bar.
ROOMY_FIXED = 17
COMPACT_FIXED = 10
#: The small one with the big logo in place of the header and the summary (AC217).
LOGO_FIXED = 15
SPACE = " "
NEWLINE = "\n"
#: The delegation state that reads as on.
DELEGATION_ON = "hook"


@dataclass(frozen=True)
class HomePlan:
    """Which form of the guide and of the flow the home draws; None: not drawn."""

    guide: str | None
    flow: str | None
    #: Spare rows put above the Setup guide and above How it works each, so
    #: no empty band pools under the flow (operator review 2026-12-06, E1).
    gap: int = 0
    #: No spare row at all in a roomy terminal: the next-step line then sits
    #: directly under the flow, without the blank row above it.
    tight: bool = False


@dataclass(frozen=True)
class _Card:
    head: Text
    #: The command and the mark, without the indent that puts it under the title.
    foot: Text
    indent: int
    role: str


def _icon(design: Any, name: str) -> str:
    """An icon in the form the design's icon mode picks (AC6)."""
    spec = design.icons.glyphs.get(name)
    return spec.shown(design.icons.mode) if spec is not None else ""


def step_done(status: ModelTuiStatus) -> dict[str, bool]:
    """Each step that can be done here, and whether it is: the state the
    status read already holds. A model is chosen once any is set up, Auto
    included: the count the status bar shows (operator review 2026-12-06, E2)."""
    return {
        "config": bool(status.models),
        "model": bool(status.models),
        "delegation": status.delegation == DELEGATION_ON,
    }


def _cards(status: ModelTuiStatus) -> list[_Card]:
    """The cards, one layout for all (E1): the number, a space, the icon in a
    slot as wide as the widest, two spaces, the bold title in the card's
    colour (E6); under the title, the command in muted and the state mark."""
    design = tui_design()
    guide = design.welcome.guide
    done = step_done(status)
    slot = max(
        cell_len(_icon(design, name))
        for step in guide.steps
        for name in (step.icon, step.icon_off)
        if name
    )
    made: list[_Card] = []
    for at, step in enumerate(guide.steps):
        ok = done.get(step.id)
        off = bool(step.icon_off) and not ok
        mark = _icon(design, step.icon_off if off else step.icon)
        number = guide.numbers[at]
        head = Text(no_wrap=True)
        head.append(number, style(step.role, "bold"))
        head.append(SPACE)
        head.append(mark, style("muted" if off else step.role, "bold"))
        head.append(SPACE * (slot - cell_len(mark) + 2))
        head.append(step.title, style(step.role, "bold"))
        foot = Text(no_wrap=True)
        foot.append(step.text, style("muted"))
        if ok is not None:
            foot.append(SPACE * 2)
            foot.append(
                design.glyphs.done if ok else design.glyphs.dot_off,
                style("success" if ok else "muted"),
            )
        indent = cell_len(number) + 1 + slot + 2
        made.append(_Card(head, foot, indent, step.role))
    return made


def _inner(cards: list[_Card]) -> int:
    """The inside width every card shares: its widest line and a space each side."""
    return max(_own(card) for card in cards)


def _own(card: _Card) -> int:
    """A card's own inside width: its widest line and a space each side."""
    return max(card.head.cell_len, card.indent + card.foot.cell_len) + 2


def _boxed(card: _Card, inner: int) -> list[Text]:
    tl, tr, bl, br, across, down = list(tui_design().drawing.box_round)
    edge = style(card.role)
    rows = [Text(tl + across * inner + tr, style=edge, no_wrap=True)]
    foot = Text(SPACE * card.indent, no_wrap=True)
    foot.append_text(card.foot)
    for line in (card.head, foot):
        row = Text(down, style=edge, no_wrap=True)
        row.append(SPACE)
        row.append_text(line)
        row.append(SPACE * (inner - 1 - line.cell_len))
        row.append(down, style=edge)
        rows.append(row)
    rows.append(Text(bl + across * inner + br, style=edge, no_wrap=True))
    return rows


def _side_by_side(boxes: list[list[Text]]) -> list[Text]:
    """Boxes in one row, an arrow between two on their title line."""
    arrow = SPACE + tui_design().drawing.flow_arrow + SPACE
    blank = SPACE * cell_len(arrow)
    lines: list[Text] = []
    for at in range(len(boxes[0])):
        line = Text(no_wrap=True)
        for index, box in enumerate(boxes):
            if index:
                line.append(arrow if at == 1 else blank, style("muted"))
            line.append_text(box[at])
        lines.append(line)
    return lines


def guide_form(status: ModelTuiStatus, width: int) -> str:
    """The widest form of the guide that fits ``width``: one row, each card as
    wide as its own words; two rows of two, all as wide as the widest; a list."""
    cards = _cards(status)
    gap = cell_len(tui_design().drawing.flow_arrow) + 2
    if sum(_own(card) + 2 for card in cards) + 3 * gap <= width:
        return "row"
    if 2 * (_inner(cards) + 2) + gap <= width:
        return "grid"
    return "list"


def _guide_lines(status: ModelTuiStatus, form: str) -> list[Text]:
    """The guide in ``form``: one row, two rows of two, or one line a step."""
    cards = _cards(status)
    if form == "list":
        lines = []
        for card in cards:
            line = card.head.copy()
            line.append(SPACE * 2)
            line.append_text(card.foot)
            lines.append(line)
        return lines
    inner = _inner(cards)
    boxes = [_boxed(card, _own(card) if form == "row" else inner) for card in cards]
    if form == "row":
        return _side_by_side(boxes)
    return _side_by_side(boxes[:2]) + _side_by_side(boxes[2:])


def _centred(lines: list[Text], width: int) -> Text:
    """``lines`` as one block in the middle of ``width``, each padded to the
    block's width so the boxes stay lined up."""
    block = max((line.cell_len for line in lines), default=0)
    left = SPACE * max((width - block) // 2, 0)
    out: list[Text] = []
    for line in lines:
        row = Text(left, no_wrap=True)
        row.append_text(line)
        row.append(SPACE * (block - line.cell_len))
        out.append(row)
    return Text(NEWLINE, no_wrap=True).join(out)


def setup_cards(status: ModelTuiStatus, width: int, form: str | None = None) -> Text:
    """The Setup guide's cards in ``form`` (the widest that fits by default),
    centred in ``width``."""
    return _centred(_guide_lines(status, form or guide_form(status, width)), width)


def _rule(label: str, span: int) -> Text:
    """A rule line ``span`` wide with ``label`` in its middle."""
    line = tui_design().drawing.line
    side = max((span - cell_len(label) - 2) // 2, 2)
    rest = max(span - side - cell_len(label) - 2, 2)
    text = Text(line * side + SPACE, style=style("muted"), no_wrap=True)
    text.append(label, style("primary", "bold"))
    text.append(SPACE + line * rest, style("muted"))
    return text


def flow_diagram(design: Any, tick: int = 0) -> Text:
    """Your task, into onex, out along a branch to three outcome cards.

    While pulsing, a dot travels from the task into onex, on to the branch
    and along it to one outcome, whose words then light up in the brand
    colour; the next cycle goes to the next outcome."""
    words = design.welcome.diagram
    draw = design.drawing
    dot = design.glyphs.dot_on
    icons = [_icon(design, name) for name in words.outcome_icons]
    icon_w = max(cell_len(i) for i in icons)
    task = _icon(design, words.task_icon)
    task_w = cell_len(task) + 2 + cell_len(words.task) + 4
    hub_w = (
        max(
            cell_len(w)
            for w in (words.hub_title, words.hub_subtitle, words.hub_tagline)
        )
        + 4
    )
    out_w = icon_w + 2 + max(cell_len(o) for o in words.outcomes) + 4
    x_lead = task_w
    x_hub = x_lead + 6
    x_on = x_hub + hub_w
    x_join = x_on + 3
    x_out = x_join + 5
    width, height, middle = x_out + out_w, 9, 4
    grid: list[list[tuple[str, str]]] = [[(SPACE, "")] * width for _ in range(height)]

    def put(x: int, y: int, char: str, role: str) -> None:
        grid[y][x] = (char, role)

    def text_at(x: int, y: int, value: str, role: str) -> None:
        for offset, char in enumerate(value):
            put(x + offset, y, char, role)

    def box(x: int, y: int, w: int, h: int, role: str, chars: str) -> None:
        tl, tr, bl, br, across, down = list(chars)
        for i in range(1, w - 1):
            put(x + i, y, across, role)
            put(x + i, y + h - 1, across, role)
        for j in range(1, h - 1):
            put(x, y + j, down, role)
            put(x + w - 1, y + j, down, role)
        put(x, y, tl, role)
        put(x + w - 1, y, tr, role)
        put(x, y + h - 1, bl, role)
        put(x + w - 1, y + h - 1, br, role)

    def centred(x: int, y: int, w: int, value: str, role: str) -> None:
        text_at(x + (w - cell_len(value)) // 2, y, value, role)

    lead = [(x_lead + i, middle) for i in (1, 2, 3)]
    onward = [(x_on + 1, middle), (x_on + 2, middle)]

    def branch(index: int) -> list[tuple[int, int]]:
        row = 1 + 3 * index
        step = -1 if row < middle else 1
        down = (
            [(x_join, y) for y in range(middle + step, row, step)]
            if row != middle
            else []
        )
        return [*down, (x_join + 1, row), (x_join + 2, row)]

    junction = [(x_join, middle)]

    lit_steps = 4
    cycle = len(lead) + len(onward) + len(junction) + 4 + lit_steps
    local = tick % cycle
    target = (tick // cycle) % 3
    lit = target if words.pulse and local >= cycle - lit_steps else None

    box(0, middle - 1, task_w, 3, "border", draw.box_round)
    text_at(2, middle, task, "primary")
    text_at(2 + cell_len(task) + 2, middle, words.task, "foreground")
    for x, _ in lead:
        put(x, middle, draw.line, "muted")
    put(x_lead + 4, middle, draw.flow_arrow, "muted")
    box(x_hub, middle - 2, hub_w, 5, "primary", draw.box_heavy)
    centred(x_hub, middle - 1, hub_w, words.hub_title, "primary")
    centred(x_hub, middle, hub_w, words.hub_subtitle, "foreground")
    centred(x_hub, middle + 1, hub_w, words.hub_tagline, "muted")
    for x, _ in onward:
        put(x, middle, draw.line, "muted")
    for y in range(1, 2 + 3 * 2):
        put(x_join, y, draw.branch, "muted")
    put(x_join, 1, draw.branch_top, "muted")
    put(x_join, middle, draw.junction, "muted")
    put(x_join, 7, draw.branch_bottom, "muted")
    for index, outcome in enumerate(words.outcomes):
        row = 1 + 3 * index
        role = words.outcome_roles[index]
        put(x_join + 1, row, draw.line, "muted")
        put(x_join + 2, row, draw.line, "muted")
        put(x_join + 3, row, draw.flow_arrow, "muted")
        box(x_out, row - 1, out_w, 3, role, draw.box_round)
        text_at(x_out + 2, row, icons[index], role)
        text_at(
            x_out + 2 + icon_w + 2,
            row,
            outcome,
            "lit" if lit == index else "foreground",
        )
    if words.pulse:
        path = [*lead, *onward, *junction, *branch(target)]
        if local < cycle - lit_steps:
            x, y = path[min(local, len(path) - 1)]
            put(x, y, dot, "lit")
    else:  # still: the dot sits where the branch splits (E4)
        put(x_join, middle, dot, "lit")
    bold = {"primary", "foreground", "lit"}
    text = Text(no_wrap=True)
    for row_cells in grid:
        for char, role in row_cells:
            if not role:
                text.append(char)
                continue
            name = "primary" if role == "lit" else role
            text.append(char, style(name, "bold") if role in bold else style(name))
        text.append(NEWLINE)
    text.rstrip()
    return text


def flow_width(design: Any) -> int:
    """How wide the drawn flow is."""
    return max(len(line) for line in flow_diagram(design).plain.split(NEWLINE))


def flow_compact(design: Any) -> Text:
    """The flow on one line: your task, onex, then the three outcomes."""
    words = design.welcome.diagram
    arrow = SPACE + design.drawing.flow_arrow + SPACE
    separator = SPACE + design.glyphs.unchanged + SPACE
    text = Text(words.compact_task, style("foreground"), no_wrap=True)
    text.append(arrow, style("muted"))
    text.append(words.hub_title, style("primary", "bold"))
    text.append(arrow, style("muted"))
    for index, outcome in enumerate(words.compact_outcomes):
        if index:
            text.append(separator, style("muted"))
        text.append(outcome, style(words.outcome_roles[index]))
    return text


def home_plan(
    status: ModelTuiStatus,
    width: int,
    height: int,
    *,
    roomy: bool,
    logo: bool = False,
    printed: int = 0,
) -> HomePlan:
    """The richest guide and flow that fit, leaving the conversation its rows and
    those of what is ``printed`` there already.

    The widest guide that fits the width comes first, with the drawn flow when
    it fits too, then the one-line flow; then each narrower guide with the
    one-line flow; then the list alone."""
    design = tui_design()
    fixed = ROOMY_FIXED if roomy else LOGO_FIXED if logo else COMPACT_FIXED
    rows = height - fixed - MIN_CONVERSATION - printed
    widest = guide_form(status, width)
    options: list[tuple[str, str | None]] = []
    for form in FORMS[FORMS.index(widest) :]:
        if form == widest and flow_width(design) <= width:
            options.append((form, "full"))
        options.append((form, "compact"))
    if not roomy:
        options.append((FORMS[-1], "line"))
    options.append((FORMS[-1], None))
    for form, flow in options:
        need = GUIDE_ROWS[form] + 1 + (FLOW_ROWS[flow] + 1 if flow else 0)
        if flow and not roomy:  # a blank row over How it works, as over the guide
            need += 1
        if need <= rows:
            return HomePlan(
                form, flow, (rows - need) // 3 if roomy else 0, roomy and rows == need
            )
    return HomePlan(None, None)


def home_parts(
    status: ModelTuiStatus,
    plan: HomePlan,
    width: int,
    tick: int = 0,
) -> dict[str, Text]:
    """What each part of the home shows, by widget id: the rule lines, the
    cards and the flow for a roomy terminal, and all of them in one block for
    a small one."""
    design = tui_design()
    welcome = design.welcome
    if plan.guide is None:
        return {}
    cards = _guide_lines(status, plan.guide)
    span = max(line.cell_len for line in cards)
    flow: list[Text] = []
    if plan.flow == "full":
        flow = list(flow_diagram(design, tick).split(NEWLINE))
    elif plan.flow:
        flow = [flow_compact(design)]
    title = _rule(welcome.guide.title, span)
    heading = _rule(welcome.diagram.heading, span)
    small = [title, *cards]
    if flow:  # R1-12: the same blank row over How it works as over Setup guide
        small += [Text(), *([] if plan.flow == "line" else [heading]), *flow]
    return {
        "guide-title": _centred([title], width),
        "guide": _centred(cards, width),
        "diagram-title": _centred([heading], width),
        "diagram": _centred(flow, width) if flow else Text(),
        "guide-compact": _centred_parts(small, len(cards) + 1, width),
    }


def _sign_in_required() -> bool:
    """Whether onex still asks for a sign-in; unreadable reads as yes."""
    try:
        from omnimarket.nodes.node_onex_sign_in_effect.cli import sign_in_required

        return bool(sign_in_required())
    except Exception:  # the rule cannot be read: ask for a sign-in, never skip it
        return True


def next_step(status: ModelTuiStatus) -> Text:
    """The one line that says what to do next (screen review R1-10, R1-11): in
    the foreground, with each command in the accent colour; nothing until the
    setup is read. A signed-out person with nothing set up adds a provider
    first; with one set up, is told local work runs and sign-in adds cloud
    (OMN-27629); then the first step not done: a provider, a model,
    delegation; all done says so."""
    words = tui_design().words
    nothing_set_up = status.models == 0 and not status.providers
    if status.signed_in is False and not nothing_set_up and _sign_in_required():
        key = "next_signed_out"
    elif status.models is None:
        return Text()
    elif not status.models:
        key = "next_provider" if status.providers else "next_none"
    elif status.delegation == DELEGATION_ON:
        key = "next_ready"
    else:
        key = "next_models"
    said = words[key]
    text = Text(said, style=style("foreground"), no_wrap=True, justify="center")
    for found in re.finditer(r"/\w+", said):
        text.stylize(style("accent", "bold"), found.start(), found.end())
    return text


def _centred_parts(lines: list[Text], split: int, width: int) -> Text:
    """The guide (its rule and cards) and the flow (its rule and drawing), each
    a block centred on its own."""
    first = _centred(lines[:split], width)
    rest = lines[split:]
    if not rest:
        return first
    return Text(NEWLINE, no_wrap=True).join([first, _centred(rest, width)])
