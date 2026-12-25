# SPDX-FileCopyrightText: 2025 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 Amendment 23: a key added with no model chosen is told so in plain words.

A provider whose catalogue row says the customer chooses the model refuses a
``models add`` with no ``--model`` when it cannot ask. The line a person reads
names the provider by its label, says nothing was saved and gives the command;
it never starts with the internal code ``BYOK_MODEL_NOT_CHOSEN``.
"""

from __future__ import annotations

import pytest

from omnimarket.handlers import handler_model_keys as model_keys
from omnimarket.handlers.model_provider_labels import MODEL_LABELS


@pytest.mark.parametrize("provider", ["openrouter", "openai_compatible"])
def test_the_line_is_plain_and_names_the_way_out(provider: str) -> None:
    line = model_keys.model_not_chosen_line(provider)
    assert "BYOK_MODEL_NOT_CHOSEN" not in line
    assert "_NOT_" not in line
    assert line.startswith(MODEL_LABELS[provider])
    assert "Nothing was saved." in line
    assert f"onex models add {provider} --model <model id>" in line


def test_a_caller_that_cannot_ask_is_refused_in_plain_words() -> None:
    refusal = model_keys.ModelKeyRefusedError
    with pytest.raises(refusal) as caught:
        model_keys.resolve_model(
            "openrouter",
            None,
            "sk-or-test-0000",
            None,
            None,
            ask_model=None,
        )
    text = str(caught.value)
    assert "BYOK_MODEL_NOT_CHOSEN" not in text
    assert text == model_keys.model_not_chosen_line("openrouter")
