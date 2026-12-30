"""The Docker tab is listed by tui_design.yaml and no other code (OMN-26689 AC1).

Failure modes, from a 2026-12-15 review:
  tab_list_in_code   code lists the tab by its bare id ("docker") beside other tab ids, as the
                     shell's tab order once did, or as a palette string ("/docker  Start the
                     stack"), so the design is not the only list ("with no other code listing it")
  scan_too_wide      the scan flags a Docker command line or the page's own id, and is switched off
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design

pytestmark = pytest.mark.unit

_NODE = (
    Path(__file__).resolve().parents[4] / "src/omnimarket/nodes/node_onex_setup_effect"
)
_PALETTE_ENTRY = re.compile(r"^/docker(\s|$)")
#: onex setup's components, not tabs: `onex setup --path docker` adds the "docker"
#: component beside "delegation" (cli.py). They share two tab ids' names. Each is
#: allowed exactly once, so a new copy, or a stale entry, fails the scan.
_NOT_TABS = frozenset({("cli.py", "delegation,docker"), ("cli.py", "docker")})


def _tab_ids() -> frozenset[str]:
    return frozenset(spec.id for spec in tui_design().tabs)


def _code_listing_the_tab(source: str, ids: frozenset[str]) -> list[tuple[int, str]]:
    """Where code lists the Docker tab: a list, tuple or set literal, or a dict's
    keys, holding "docker" alone or beside another tab id (whatever else it holds,
    such as "settings"); or a string that is a /docker palette entry. A Docker
    command line (["docker", "compose", ...]), the page's own id (TAB = "docker"),
    a lookup (states["docker"]) and a Literal[...] type are not lists."""
    found: list[tuple[int, str]] = []
    tree = ast.parse(source)
    #: A Literal[...] type names the actions the code implements, which the
    #: design's rows must name (model_tui_design.EnumTuiAction); it lists no tab.
    types = {
        id(node.slice)
        for node in ast.walk(tree)
        if isinstance(node, ast.Subscript)
        and isinstance(node.value, ast.Name)
        and node.value.id == "Literal"
    }
    for node in ast.walk(tree):
        if id(node) in types:
            continue
        if isinstance(node, ast.List | ast.Tuple | ast.Set):
            items: list[ast.expr | None] = list(node.elts)
        elif isinstance(node, ast.Dict):
            items = list(node.keys)
        else:
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and _PALETTE_ENTRY.match(node.value)
                and node.value != "/docker"
            ):
                found.append((node.lineno, node.value))
            continue
        strings = [
            item.value
            for item in items
            if isinstance(item, ast.Constant) and isinstance(item.value, str)
        ]
        if "docker" in strings and (
            strings == ["docker"] or len(ids & set(strings)) >= 2
        ):
            found.append((node.lineno, ",".join(strings)))
    return found


def test_ac1_no_code_lists_the_docker_tab_by_its_id() -> None:
    """AC1: '... with no other code listing it'. The design's tabs are the list."""
    ids = _tab_ids()
    assert "docker" in ids
    found = [
        (str(path.relative_to(_NODE)), line, value)
        for path in sorted(_NODE.rglob("*.py"))
        for line, value in _code_listing_the_tab(path.read_text(encoding="utf-8"), ids)
    ]
    allowed = [hit for hit in found if (hit[0], hit[2]) in _NOT_TABS]
    assert sorted((name, value) for name, _, value in allowed) == sorted(_NOT_TABS), (
        allowed
    )
    offenders = [hit for hit in found if (hit[0], hit[2]) not in _NOT_TABS]
    assert not offenders, offenders


def test_ac1_the_id_scan_finds_a_tab_list_and_leaves_command_lines() -> None:
    """Positive and negative control for the scan above."""
    planted = "\n".join(
        [
            'TABS = ("config", "model", "docker")',
            'EXTRA = ["docker"]',
            'SEEN = {"dashboard": 1, "docker": 2}',
            'PALETTE = "/docker  Start the stack"',
            'MENU = ("config", "model", "settings", "docker")',
            'Action = Literal["config", "model", "docker"]',
            'ARGV = ["docker", "compose", "up", "-d"]',
            'TAB = "docker"',
            'states = {}; states["docker"] = 1',
            'ok = name == "docker"',
            'PAGE = {"stop-yes": "stop", "stop-docker": "docker"}',
        ]
    )
    hits = [line for line, _ in _code_listing_the_tab(planted, _tab_ids())]
    assert hits == [1, 2, 3, 4, 5], hits
