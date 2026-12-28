# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The shared alert channel as the lab rollout's host sends through it (OMN-27589).

``alert_channel_alarm`` of the registry's alert-channel library, the sender the silent failure alarm uses. It reads
SLACK_BOT_TOKEN and SLACK_CHANNEL_ID from the environment, the host's operator env file or, with the identity that
file holds, the settings store, so this host declares nothing new.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping
from pathlib import Path

LIB_ENV = "ONEX_ALERT_CHANNEL_LIB"
ROOT_ENV = "OMNI_HOME"
LOG_ENV = "ONEX_ALERT_DELIVERY_LOG"
CATEGORY = "lab_rollout"
KEYS = "SLACK_BOT_TOKEN/SLACK_CHANNEL_ID"
_COMMAND = '. "$1" && alert_channel_alarm "$2" "$3"'


class AlertChannelSender:
    """Send one text; return what went wrong, or an empty string when the channel took it."""

    def __init__(
        self,
        environ: Mapping[str, str],
        *,
        registry_root: Path | None,
        log: Path,
        library: str,
        timeout_s: int,
    ) -> None:
        self._environ = dict(environ)
        self._registry_root = registry_root
        self._log = log
        self._library_path = library
        self._timeout_s = timeout_s

    def _library(self) -> Path | None:
        named = self._environ.get(LIB_ENV)
        if named:
            return Path(named)
        root = self._registry_root or self._environ.get(ROOT_ENV)
        return Path(root) / self._library_path if root else None

    def _logged(self) -> str:
        try:
            return self._log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def __call__(self, text: str) -> str:
        lib = self._library()
        if lib is None or not lib.is_file():
            return (
                f"the alert channel library could not be read ({LIB_ENV},"
                f" else {ROOT_ENV}/{self._library_path})"
            )
        self._log.parent.mkdir(parents=True, exist_ok=True)
        before = len(self._logged())
        try:
            done = subprocess.run(
                ["bash", "-c", _COMMAND, "_", str(lib), CATEGORY, text],
                capture_output=True,
                text=True,
                check=False,
                timeout=self._timeout_s,
                env={**self._environ, LOG_ENV: str(self._log)},
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"the alert command could not run: {type(exc).__name__}"
        if done.returncode == 0:
            return ""
        if f"{KEYS} unresolved" in self._logged()[before:]:
            return f"{KEYS} could not be read"
        return (
            f"the alert channel named by {KEYS} did not take it"
            f" (exit {done.returncode})"
        )


__all__: list[str] = ["AlertChannelSender"]
