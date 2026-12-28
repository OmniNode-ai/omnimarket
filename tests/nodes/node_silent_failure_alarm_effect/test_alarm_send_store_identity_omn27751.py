# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The silent-failure alarm sends through ``alert_channel_alarm`` on a store-identity-only host (OMN-27751).

A host's env file keeps only the store identity, so ``alert_channel_send``, which reads the token from the process
environment, exits 2 on every tick. The fake library below keeps that behaviour for ``alert_channel_send`` and lets
``alert_channel_alarm`` deliver only when the env file it is pointed at holds the identity.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_silent_failure_alarm_effect.handlers.handler_silent_failure_alarm import (
    HandlerSilentFailureAlarm,
)
from omnimarket.nodes.node_silent_failure_alarm_effect.models.model_silent_failure_alarm_options import (
    ModelSilentFailureAlarmOptions,
)

pytestmark = pytest.mark.unit

_LIBRARY = """
alert_channel_send() {
  [[ -n "${SLACK_BOT_TOKEN:-}" && -n "${SLACK_CHANNEL_ID:-}" ]] || return 2
}
alert_channel_alarm() {
  grep -q '^INFISICAL_CLIENT_ID=' "${OMNIBASE_OPERATOR_ENV_FILE:?}" || return 1
  printf '%s|%s\\n' "$1" "$2" >> "__SENT__"
}
"""


def test_a_store_identity_only_env_file_delivers_the_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("SLACK_BOT_TOKEN", "SLACK_CHANNEL_ID", "OMNIBASE_OPERATOR_ENV_FILE"):
        monkeypatch.delenv(name, raising=False)
    sent = tmp_path / "sent.txt"
    library = tmp_path / "alert.sh"
    library.write_text(_LIBRARY.replace("__SENT__", str(sent)), encoding="utf-8")
    env_file = tmp_path / "identity.env"
    env_file.write_text("INFISICAL_CLIENT_ID=fake-id\n", encoding="utf-8")
    handler = HandlerSilentFailureAlarm(
        ModelSilentFailureAlarmOptions(
            registry_root=tmp_path, alert_lib=library, alert_env_file=env_file
        )
    )

    delivered, detail, _ = handler._deliver("drainer_dead", "drainer is dead")

    assert (delivered, detail) == (True, "alert channel exit 0")
    assert sent.read_text(encoding="utf-8") == "drainer_dead|drainer is dead\n"
