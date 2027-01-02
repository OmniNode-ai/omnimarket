# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-17427: omnimarket's omnibase-core pin is the one its omnibase_infra pin names.

omnibase_infra reads omnibase-core from a dev merge tag in its own
``[tool.uv.sources]``, and uv honours a git dependency's sources. When
omnimarket moves its core tag and leaves infra on a commit that names another
core tag, the two sources disagree and the Sibling Release Compatibility Gate
(OMN-20381) refuses the head with "Requirements contain conflicting URLs for
package omnibase-core". Eight core-only bump PRs (omnimarket#4588 to #4624)
stalled on exactly that.

``INFRA_CORE_TAGS`` records, oldest first, each omnibase_infra commit this
repository has pinned and the core dev merge tag that commit's pyproject.toml
pins, spelled here so the test runs without reading another clone. The order
that works is: omnibase_infra moves its core tag, then one omnimarket change
moves both tags, relocks and adds the row below.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]

# omnibase_infra commit (sha12) -> the omnibase_core dev merge tag its
# pyproject.toml [tool.uv.sources] pins at that commit.
# 091013fd7adb: omnibase_infra dev at omnimarket#4598's pin.
# 4284f5bf5587: omnibase_infra#5483, which moves infra to core fc6159b98026.
# 3f93a2cc6f6c: omnibase_infra#5536, which moves infra to core 5bb91ae7e720.
# 858c2c689461: omnibase_infra dev at the core 2080333acfaf pin (OMN-21826).
# beb08a83c93e: omnibase_infra#5602 (OMN-19986, OMN-19991), same core pin.
# 33b470fda2b8: omnibase_infra#5768 (OMN-22899, vendors view_seam_readings and its grant), core b002ec3ceab1.
# 8b4382a1606d: omnibase_infra#5818 vendors node_projection_delegation 0068; core pin unchanged.
# 0ddea3131fd0: omnibase_infra#5833 vendors the gate store migrations (OMN-23055); core is unchanged.
# 25ae57b628a4: omnibase_infra#5890 (OMN-23705) vendors the work ledger latest-state migrations 0011 and 0012 and the runtime grant; core is unchanged.
# 440ae9e031dc: omnibase_infra#5815 (OMN-18595, OMN-23424) moves infra to core cd128b790ec6, which carries the ticket validator (omnibase_core#2281).
# 6e29faa59eeb: omnibase_infra#5883 adds tenant_id to ModelCiBusLane; core is unchanged.
# a349fbf4478e: omnibase_infra#5894 (OMN-23838) moves infra to core 6cbe67b216fe, which carries the delegation routing order models (omnibase_core#2309).
# df3f14f5e6b9: omnibase_infra#5896 (OMN-23858) grants the runtime account the four merge override tables; core is unchanged.
# aa87c2dd6abe: omnibase_infra#5901 (OMN-23896) grants the runtime account the two host disk tables; core is unchanged.
# b0b00a52dd57: omnibase_infra#5906 (OMN-23932) moves infra to core a85cb916d4c1, which carries ModelDevTagLineageFacts.version_derived the moved dev-tag lineage handler fills.
# 2b0c3eacdf4d: omnibase_infra#5924 (OMN-24048) adds failed_phase to the dev roll incident; core is unchanged.
# 6cea249fb8cf: omnibase_infra#5925 (OMN-24063) moves infra to core a09066caf945, which carries the task_type field of the inference intent (omnibase_core#2316).
# b6f27747506c: omnibase_infra#6063 (OMN-25545) moves infra to core e9f061dc9b4c, which carries omnibase_core#2335 (ModelRunNodeHosted.run replaces the removed in-process hosting function of cli_run_node, OMN-26115).
# 0f7f2b730399: omnibase_infra dev after #6129 (OMN-25103), which grants the runtime account the floor_integration_pass marker; core is unchanged.
# 0ecba67c8fee: omnibase_infra#6201 (OMN-26495) vendors the overlay store migration 0002_add_operator_paths.sql; core is unchanged.
# 277c1f2fe0b2: omnibase_infra dev 20261128050503 (OMN-26706 moves omnimarket here) locks core 94ed7507315d, which carries the lane work types (omnibase_core#2381).
# 5e0a666bc857: omnibase_infra 0.38.88 locks core 6b3bad5d9476 (0.47.82), which carries the onex.cli.help entry-point metadata reader (OMN-26615).
# 306a044050b5: omnibase_infra dev 20261130193341 (OMN-26781 moves omnimarket here) carries the MCP mount and tool adapter (omnibase_infra#6323) and locks core 6b3bad5d9476.
# e216c16caf18: omnibase_infra 0.38.95 locks core 2c741fd4bdc5 (0.47.90), which carries the optional delivers list of ModelTicketContract (OMN-26961, omnibase_core#2428).
# 080d82bc03ca: omnibase_infra#6635 (OMN-26658) vendors node_projection_claude_hook_events migration 0009_add_actor.sql; core is unchanged.
# babd0f1c186e: omnibase_infra 0.38.102 (OMN-27064) vendors the delegation migrations; core is unchanged.
# cb6212b42602: omnibase_infra 0.38.105 (OMN-26992) vendors the tenant credentials key slot migration 0011 and locks core 8dc4baccc994 (0.47.93).
# 18a0111798ee: omnibase_infra 0.38.107 (OMN-27474) vendors the savings free-runs-zero migration 103; core is unchanged.
# 26a61e838e29: omnibase_infra#6813 (OMN-27896) vendors the work_ledger_state inbox and claim index migration 0016; core is unchanged.
# 3048c8e13eb0: omnibase_infra#6822 (OMN-21161) vendors the usage_by_model_day route-key migration 0005; core is unchanged.
# daeca78e01ac: omnibase_infra dev 20261220125704 (OMN-27474) locks core 18a7f14ef3f6, which carries the run-facts and provider_reported_cost_usd wire fields (omnibase_core#2451).
INFRA_CORE_TAGS: tuple[tuple[str, str], ...] = (
    ("091013fd7adb", "dev-20261030152335-66d35d2283c3"),
    ("4284f5bf5587", "dev-20261031000524-fc6159b98026"),
    ("3f93a2cc6f6c", "dev-20261031202655-5bb91ae7e720"),
    ("858c2c689461", "dev-20261101203942-2080333acfaf"),
    ("beb08a83c93e", "dev-20261101203942-2080333acfaf"),
    ("33b470fda2b8", "dev-20261104102410-b002ec3ceab1"),
    ("e64fe3502b45", "dev-20261108014124-2fe30fd9dc47"),
    ("8b4382a1606d", "dev-20261108014124-2fe30fd9dc47"),
    ("440ae9e031dc", "dev-20261109065232-cd128b790ec6"),
    ("0ddea3131fd0", "dev-20261109065232-cd128b790ec6"),
    ("6e29faa59eeb", "dev-20261109065232-cd128b790ec6"),
    ("25ae57b628a4", "dev-20261109065232-cd128b790ec6"),
    ("a349fbf4478e", "dev-20261111160725-6cbe67b216fe"),
    ("df3f14f5e6b9", "dev-20261111160725-6cbe67b216fe"),
    ("aa87c2dd6abe", "dev-20261111160725-6cbe67b216fe"),
    ("b0b00a52dd57", "dev-20261111183916-a85cb916d4c1"),
    ("2b0c3eacdf4d", "dev-20261111183916-a85cb916d4c1"),
    ("6cea249fb8cf", "dev-20261113013358-a09066caf945"),
    ("a679b44e2cfe", "dev-20261113013358-a09066caf945"),
    ("b6f27747506c", "dev-20261118065911-e9f061dc9b4c"),
    ("e1c7b1f075d2", "dev-20261120075721-2a9efbda3548"),
    ("0f7f2b730399", "dev-20261120075721-2a9efbda3548"),
    ("0ecba67c8fee", "dev-20261120075721-2a9efbda3548"),
    ("c2bc2ccf8f10", "dev-20261120075721-2a9efbda3548"),
    ("277c1f2fe0b2", "dev-20261127051535-94ed7507315d"),
    ("5e0a666bc857", "dev-20261129034636-6b3bad5d9476"),
    ("306a044050b5", "dev-20261129034636-6b3bad5d9476"),
    ("e216c16caf18", "dev-20261206152635-2c741fd4bdc5"),
    ("0f9a35bea049", "dev-20261208172827-e5ce777be567"),
    ("080d82bc03ca", "dev-20261208172827-e5ce777be567"),
    ("babd0f1c186e", "dev-20261208172827-e5ce777be567"),
    ("cb6212b42602", "dev-20261213081718-8dc4baccc994"),
    ("18a0111798ee", "dev-20261213081718-8dc4baccc994"),
    ("26a61e838e29", "dev-20261213081718-8dc4baccc994"),
    ("3048c8e13eb0", "dev-20261213081718-8dc4baccc994"),
    ("daeca78e01ac", "dev-20261219161842-18a7f14ef3f6"),
    # 6f6169c605df: omnibase_infra dev 20261222013442 (OMN-28020) locks core c0b38edbe005, which reads a help entry value as a reference to the help string.
    ("6f6169c605df", "dev-20261221092308-c0b38edbe005"),
    # 18ad09860e08: omnibase_infra dev 20261224180037 (OMN-28271) vendors the per-criterion verdict migration; core is unchanged.
    ("18ad09860e08", "dev-20261221092308-c0b38edbe005"),
    # f9ad345e92bd: omnibase_infra dev 20261224212633 (OMN-26056) vendors usage_by_model_day 0006; core pin unchanged.
    ("f9ad345e92bd", "dev-20261221092308-c0b38edbe005"),
    ("e46fce70489f", "dev-20261225082526-7225d4e68f40"),
    # 1f372ed47b46: omnibase_infra dev 20261225222702 (OMN-28293) vendors delegation 0074; it locks core 7225d4e68f40.
    ("1f372ed47b46", "dev-20261225082526-7225d4e68f40"),
    # 3fa514d844e8: omnibase_infra dev 20261226090758 (OMN-27099) vendors the Claude budget counter migrations; core is unchanged.
    ("3fa514d844e8", "dev-20261225082526-7225d4e68f40"),
    # dae0c131db9f: omnibase_infra dev 20261226165203 (OMN-28369) vendors the required_contexts create migration; core is unchanged.
    ("dae0c131db9f", "dev-20261225082526-7225d4e68f40"),
    # c6ca0d719568: omnibase_infra dev 20261226212622 (OMN-28338) vendors the applied-places migration; core is unchanged.
    ("c6ca0d719568", "dev-20261225082526-7225d4e68f40"),
    # 89c03f54d43b: omnibase_infra#7043 (OMN-28279) vendors the code job count table migrations; core is unchanged.
    ("89c03f54d43b", "dev-20261225082526-7225d4e68f40"),
    # 01a30fb7009c: omnibase_infra dev 20261230061308; omnibase_infra#7111 (OMN-18925) moved infra to core 4deb63acedea.
    ("01a30fb7009c", "dev-20261229235805-4deb63acedea"),
    ("faaa9e6e0e11", "dev-20261229235805-4deb63acedea"),
    # c1a3fe20eeff: omnibase_infra#7140 (OMN-26688) vendors the provider_price_lists migrations; core is unchanged.
    ("c1a3fe20eeff", "dev-20261229235805-4deb63acedea"),
)

_GIT_SOURCE = re.compile(
    r"^https://github\.com/OmniNode-ai/(?P<repo>[a-z_]+)\.git"
    r"\?tag=(?P<tag>dev-[0-9]{14}-(?P<sha12>[0-9a-f]{12}))#(?P<sha>[0-9a-f]{40})$"
)


def _locked_dev_tag(name: str) -> tuple[str, str]:
    """``(tag, full sha)`` of the one ``name`` entry in uv.lock, a dev-merge-tag git source."""
    lock = tomllib.loads((REPO_ROOT / "uv.lock").read_text(encoding="utf-8"))
    entries = [pkg for pkg in lock["package"] if pkg["name"] == name]
    assert len(entries) == 1, f"{name}: expected one uv.lock entry, got {len(entries)}"
    match = _GIT_SOURCE.match(entries[0]["source"].get("git", ""))
    assert match is not None, (
        f"{name}: not a dev-merge-tag git source: {entries[0]['source']}"
    )
    assert match["sha"].startswith(match["sha12"]), f"{name}: tag names another commit"
    return match["tag"], match["sha"]


def _pyproject_tag(name: str) -> str:
    pyproject = tomllib.loads(
        (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    )
    return str(pyproject["tool"]["uv"]["sources"][name]["tag"])


def core_tag_conflict(infra_sha: str, core_tag: str) -> str | None:
    """Why ``core_tag`` cannot resolve beside omnibase_infra at ``infra_sha``, or None."""
    recorded = dict(INFRA_CORE_TAGS)
    infra_core = recorded.get(infra_sha[:12])
    if infra_core is None:
        return (
            f"omnibase_infra {infra_sha[:12]} has no recorded core tag; add its "
            "pyproject.toml omnibase-core tag to INFRA_CORE_TAGS"
        )
    if infra_core != core_tag:
        return (
            f"omnibase_infra {infra_sha[:12]} pins omnibase-core {infra_core}, "
            f"omnimarket pins {core_tag}; move both pins in one change"
        )
    return None


def test_a_core_only_bump_is_named_as_the_conflict() -> None:
    """Positive control: core fc6159b98026 beside infra 091013fd7adb is refused."""
    assert core_tag_conflict(
        "091013fd7adbba907d4df57b007ca58ae0b2b660", "dev-20261031000524-fc6159b98026"
    ) == (
        "omnibase_infra 091013fd7adb pins omnibase-core "
        "dev-20261030152335-66d35d2283c3, omnimarket pins "
        "dev-20261031000524-fc6159b98026; move both pins in one change"
    )
    assert "no recorded core tag" in (core_tag_conflict("0" * 40, "x") or "")


def test_pyproject_and_lock_name_the_same_infra_and_core_tags() -> None:
    for name in ("omnibase-infra", "omnibase-core"):
        assert _locked_dev_tag(name)[0] == _pyproject_tag(name)


def test_the_core_pin_is_the_one_the_infra_pin_names() -> None:
    _, infra_sha = _locked_dev_tag("omnibase-infra")
    core_tag, _ = _locked_dev_tag("omnibase-core")
    assert core_tag_conflict(infra_sha, core_tag) is None


def test_omnimarket_pins_the_newest_recorded_infra_and_core_pair() -> None:
    """The lock moves with the newest recorded row: infra c1a3fe20eeff and core 4deb63acedea."""
    infra_tag, infra_sha = _locked_dev_tag("omnibase-infra")
    core_tag, _ = _locked_dev_tag("omnibase-core")
    assert (infra_sha[:12], core_tag) == INFRA_CORE_TAGS[-1]
    assert infra_tag == "dev-20261231132355-c1a3fe20eeff"
