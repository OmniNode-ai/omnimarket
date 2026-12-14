"""OMN-26620: the Today panel's unmeasured saving and spending read alike.

Seen on a test Mac 2026-12-05 13:56: "saved: Not measured · Spent: Not measured".
Failure mode: one half starts lower case and the other upper case, so the pair
reads as two different kinds of label.
"""

from __future__ import annotations

from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design


def test_unmeasured_saved_and_spent_start_the_same_way() -> None:
    words = tui_design().words
    saved, spent = words["deleg_saved_unknown"], words["delegation_spent_unknown"]
    assert saved == "Saved: Not measured"
    assert saved.split(":")[0][0].isupper() == spent.split(":")[0][0].isupper()
    assert saved.split(":", 1)[1] == spent.split(":", 1)[1]
