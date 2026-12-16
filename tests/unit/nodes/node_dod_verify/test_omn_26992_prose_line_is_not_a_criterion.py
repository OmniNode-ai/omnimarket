# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT

"""A prose line that opens with a criterion label is not a second criterion (OMN-26992).

The recorded OMN-26992 description carries, between its criteria, two amendment
sentences that open with a label: ``AC10 is added. ...`` and ``AC12 narrows AC4. ...``.
The reader took each as a second text under AC10 and AC12, so criteria-reaccept
reported both UNRESOLVED as duplicate labels. Only a list item, or a line that
labels itself as a criterion (``AC10: ...``, ``**AC10** -- ...``), is a criterion.
"""

from __future__ import annotations

from omnimarket.enums.enum_criteria_drift_kind import EnumCriteriaDriftKind
from omnimarket.models.model_criteria_pins import ModelCriteriaPins
from omnimarket.nodes.node_dod_verify.services.criteria_drift import (
    compare_criteria,
    criteria_revision,
)

AC10 = (
    "AC10: the customer-pass test installs the client a customer installs, "
    "omninode-onex at an exact version, together with omnimarket pinned to the exact "
    "version that install uses -- falsifier: a vitest test over the workflow fails "
    "if the install step does not install omninode-onex at an exact version"
)
AC12 = (
    "AC12: a company holds one active provider key per provider -- falsifier: an "
    "onex-api test saves two OpenRouter keys for one company and fails if both are "
    "active afterwards"
)

RECORDED = f"""## Acceptance criteria

- [ ] AC9: Each key in the Provider Keys list can be told apart.
  Amended 2026-12-07 (in chat): each row displays the key's name.

Amended 2026-12-07 (in chat). The runtime owner asked us
to look into two failing dashboard steps.

AC10 is added. The test it fixes is the one that produces AC6's run.

- [ ] {AC10}

Amended 2026-12-07 (in chat). He asked to remove the
sample profile block and show the real plan.

AC12 narrows AC4. A save for a provider that already has an active key now replaces
that key. It is not refused for a matching name.

- [ ] AC11: the in-app Profile page shows only real account data.
- [ ] {AC12}
- [ ] AC13: the key pages are named "OmniNode keys" and "Model provider keys".
"""


def _pins() -> ModelCriteriaPins:
    return ModelCriteriaPins(
        bindings=(), known_labels=("AC9", "AC10", "AC11", "AC12", "AC13")
    )


def test_a_prose_line_opening_with_a_label_is_not_a_duplicate_label() -> None:
    drift, _ = compare_criteria(_pins(), "OMN-26992", RECORDED)
    assert [
        d.label for d in drift if d.kind is EnumCriteriaDriftKind.DUPLICATE_LABEL
    ] == []


def test_two_listed_texts_under_one_label_are_still_a_duplicate() -> None:
    body = RECORDED + "- [ ] AC10: a different second criterion\n"
    drift, _ = compare_criteria(_pins(), "OMN-26992", body)
    assert [
        d.label for d in drift if d.kind is EnumCriteriaDriftKind.DUPLICATE_LABEL
    ] == ["AC10"]


def test_a_second_self_labelled_line_is_still_a_duplicate() -> None:
    body = RECORDED + "\n**AC12** -- a second text for the same label\n"
    drift, _ = compare_criteria(_pins(), "OMN-26992", body)
    assert [
        d.label for d in drift if d.kind is EnumCriteriaDriftKind.DUPLICATE_LABEL
    ] == ["AC12"]


def test_the_revision_ignores_the_prose_lines() -> None:
    without = RECORDED.replace(
        "AC10 is added. The test it fixes is the one that produces AC6's run.\n", ""
    ).replace(
        "AC12 narrows AC4. A save for a provider that already has an active key now replaces\n"
        "that key. It is not refused for a matching name.\n",
        "",
    )
    assert criteria_revision(RECORDED) == criteria_revision(without)
