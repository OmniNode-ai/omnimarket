# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-25070: the contract binds the criteria its ticket carries, and retires the ones it no longer does.

The live ticket carries AC1 to AC6 and AC14, and an amendment line labelled AC7. The contract
once claimed AC8, AC9, AC12 and AC15, which the ticket no longer carries, and never claimed
AC1, AC6 or AC7, so the criteria-drift check read the first four as deleted and the last
three as added. The contract now retires the four claims by entry (their items still run
their own tests) and pins the three live criteria by hash in an ac_bindings record of its
own item. No criterion line is edited.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    extract_criteria_pins,
)
from omnimarket.occ_contract_pin import criterion_hash

pytestmark = pytest.mark.unit

CONTRACT = Path(__file__).resolve().parents[2] / "contracts" / "OMN-25070.yaml"
GONE = ("AC8", "AC9", "AC12", "AC15")
NEW_ITEM = "dod-omn25070-live-criteria-pinned"

AC1 = (
    "AC1: the guide's install line, run as printed (with its `--no-build`) into an empty HOME with no "
    "`UV_NO_BUILD` in the environment, never calls git, creates no .git directory and gives an onex that "
    "runs, on each launch platform and architecture (macOS arm64 and x86_64, Linux x86_64 and aarch64, "
    "GitHub-hosted runners), so every distribution of the dependency closure installs from a published "
    "wheel; with a build-backend stub that fails the test if invoked and a transitive dependency's newer "
    "release published only as a source distribution after the candidate, the line installs that dependency "
    "from a wheel or exits non-zero naming it, and a control line without `--no-build` invokes the stub and "
    "fails -- falsifier: uv run pytest tests/e2e/test_setup_packaged_journey.py -q -k no_git_install, on each "
    "of those runners"
)
AC6 = (
    "AC6: no workflow, reusable workflow or pre-commit hook in the registry's repositories runs a console "
    "script T1 removes unless its job installs the developer distribution first; on the candidate, core's "
    "`validate-docs.yml` in both modes and `ci.yml`'s demo-path gate pass; a control in which standalone mode "
    "still runs `onex-validate-links` after only `uv tool install omnibase_core` fails -- falsifier: in "
    "omnibase_core, uv run pytest tests -q -k ci_callers_survive_script_cleanup (new), over a checkout of each "
    "registry repository"
)
AC7 = (
    'AC7, 2026-11-19: The onex cli version should be 0.0.1 ("onex cli version should be 0.0.1"). onex '
    "--version prints the omninode-onex version when that package is installed, and the omnibase-core version "
    "otherwise; delivered in omnibase_core#2343."
)
OTHER = {
    "AC2": "AC2: the launchers on PATH after that install are exactly the reviewed allowlist",
    "AC3": "AC3: the customer package one_package_uv_and_pipx",
    "AC4": "AC4: the curl installer curl_installer_same_release",
    "AC5": "AC5: every service command survives script cleanup",
    "AC14": "AC14: the generated relation inventory matches its generator",
}
# AC36 to AC41, as the live ticket carries them (amendment 8, read 2026-12-08).
SIGN_IN_ITEM = "dod-omn25070-a8-sign-in-every-command"
SIGN_IN = {
    "AC36": (
        "AC36: with nobody signed in, every customer command not on the allow list exits "
        'non-zero with "Sign in first: run onex login." and nothing else runs; the test walks'
        " the installed command tree rather than a fixed list, and one case registers a new "
        "dummy command in the group and shows it is refused -- falsifier: pytest over the "
        "installed launcher, red on today's code (69 commands run)"
    ),
    "AC37": (
        "AC37: with nobody signed in, every command on the allow list runs as it does today "
        "-- falsifier: the same pytest, one case per allowed path, plus a case that onex "
        "plugins install is refused while onex plugins uninstall runs"
    ),
    "AC38": (
        "AC38: with a stored test sign-in, every command that AC36 refuses runs past the "
        "check (it may still fail for its own reason, such as no provider set) -- falsifier: "
        "the same pytest with a fixture session in a temp HOME"
    ),
    "AC39": (
        "AC39: when the package metadata is missing or the stored sign-in is unreadable or "
        "expired, commands refuse with the AC36 sentence, and the TUI shows its sign-in "
        "screen -- falsifier: pytest cases for missing metadata, a corrupt session file and "
        "an expired session, red today"
    ),
    "AC40": (
        "AC40: onex secret register-tenant-key with an OpenRouter key and no --model, with "
        "stdin not a terminal, refuses before any network call -- falsifier: pytest with the "
        "gateway client mocked to fail if called, red today"
    ),
    "AC41": (
        "AC41: the customer wheel built from the branch, installed with uv tool install into "
        'an empty HOME, refuses onex delegate "task" signed out and runs it past the check '
        "after a test sign-in; the transcript is kept as the run's artifact -- falsifier: the"
        " Docker full-setup run of amendment 7, extended by these two commands"
    ),
}
TICKET_BODY = (
    "## Acceptance criteria\n\n"
    + f"- [ ] {AC1}\n"
    + "".join(f"- [ ] {text}\n" for text in OTHER.values())
    + "".join(f"- [ ] {text}\n" for text in SIGN_IN.values())
    + f"- [ ] {AC6}\n\n## Amendments\n\n* {AC7}\n"
)


def _contract() -> dict[str, object]:
    loaded = yaml.safe_load(CONTRACT.read_text())
    assert isinstance(loaded, dict)
    return loaded


def _items(contract: dict[str, object]) -> list[dict[str, object]]:
    """The items as the verifier reads them: provenance records rejoin their item.

    The repo bans an ``ac_bindings`` key on a contract item, so the records live
    under ``context.ac_binding_provenance`` and are put back here for the pin reader.
    """
    items = contract["dod_evidence"]
    assert isinstance(items, list)
    context = contract.get("context")
    provenance = context.get("ac_binding_provenance", {}) if context else {}
    return [
        {**item, "ac_bindings": provenance[item["id"]]}
        if item["id"] in provenance
        else item
        for item in items
    ]


def _drift(contract: dict[str, object]) -> list[str]:
    pins = extract_criteria_pins(contract, _items(contract))
    assert pins is not None
    drift, _ = compare_criteria(pins, "OMN-25070", TICKET_BODY)
    return [d.summary() for d in drift]


def test_contract_has_no_drift_from_the_ticket_criteria() -> None:
    assert _drift(_contract()) == []


def test_each_added_label_has_a_record_pinned_to_its_live_text() -> None:
    item = next(i for i in _items(_contract()) if i["id"] == NEW_ITEM)
    records = {r["label"]: r["criterion_hash"] for r in item["ac_bindings"]}
    assert records == {
        "AC1": criterion_hash(AC1),
        "AC6": criterion_hash(AC6),
        "AC7": criterion_hash(AC7),
    }


def test_each_gone_label_is_retired_by_entry_for_its_own_item() -> None:
    entries = [
        e for i in _items(_contract()) for e in i.get("supersedes_ac_binding", [])
    ]
    assert sorted(e["label"] for e in entries) == sorted(GONE)
    for entry in entries:
        assert entry["reason_kind"] == "no_longer_applicable", entry


def test_seeded_control_an_edited_criterion_is_read_as_drift() -> None:
    contract = _contract()
    pins = extract_criteria_pins(contract, _items(contract))
    assert pins is not None
    drift, _ = compare_criteria(
        pins,
        "OMN-25070",
        TICKET_BODY.replace("AC7, 2026-11-19: The", "AC7, 2026-11-19: A"),
    )
    assert any("AC7" in d.summary() for d in drift)


def test_seeded_control_dropping_a_retirement_is_read_as_drift() -> None:
    contract = _contract()
    for item in contract["dod_evidence"]:
        if item["id"] == NEW_ITEM:
            item["supersedes_ac_binding"] = item["supersedes_ac_binding"][1:]
    assert any("deleted" in line for line in _drift(contract))


def test_sign_in_criteria_are_pinned_to_their_live_text() -> None:
    item = next(i for i in _items(_contract()) if i["id"] == SIGN_IN_ITEM)
    records = {r["label"]: r["criterion_hash"] for r in item["ac_bindings"]}
    assert records == {label: criterion_hash(text) for label, text in SIGN_IN.items()}
    assert sorted(item["binds_ac"]) == sorted(SIGN_IN)


def test_seeded_control_an_edited_sign_in_criterion_is_read_as_drift() -> None:
    contract = _contract()
    pins = extract_criteria_pins(contract, _items(contract))
    assert pins is not None
    drift, _ = compare_criteria(
        pins,
        "OMN-25070",
        TICKET_BODY.replace("AC36: with nobody", "AC36: with somebody"),
    )
    assert any("AC36" in d.summary() for d in drift)
