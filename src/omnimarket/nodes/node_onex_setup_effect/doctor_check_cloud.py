# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""The `onex doctor` rows for environments and cloud work (OMN-27629 AC8).

Four rows: the environment this run uses, the sign-in there, whether that
environment's cloud gateway answers, and whether a cloud key is saved for it.
Local work needs none of them, so a missing sign-in or key is said, never failed;
only a saved cloud set-up whose gateway does not answer is a fault. Each row reads
the same functions the onex TUI's /settings reads, and says the next step in onex
TUI words, never a command.
"""

from __future__ import annotations

import logging
from typing import ClassVar

from omnibase_core.doctor.doctor_check_base import DoctorCheckBase
from omnibase_core.enums.enum_doctor_category import EnumDoctorCategory
from omnibase_core.enums.enum_health_status_value import EnumHealthStatusValue
from omnibase_core.models.doctor.model_doctor_check_result import (
    ModelDoctorCheckResult,
)

_LOG = logging.getLogger(__name__)

#: Seconds to wait for a gateway's health answer; prod took up to 4s on 2026-12-15.
_GATEWAY_WAIT = 8.0

_SIGN_IN_NEXT = "To use the cloud, open onex and type /login."
_SET_UP_NEXT = "To use the cloud, open onex, type /settings and choose Set up cloud."


def _view() -> dict[str, object] | None:
    """What /settings shows (account, environment), or None when unreadable."""
    from omnimarket.nodes.node_onex_sign_in_effect.cli import settings_view

    try:
        return settings_view(say=lambda _line: None)
    except Exception as error:  # a read that failed is said, not raised
        _LOG.warning("the sign-in settings could not be read: %r", error)
        return None


def _saved_gateway() -> str | None:
    """The gateway the saved cloud key belongs to; None when none is saved."""
    from pathlib import Path

    from omnibase_infra.gateway.client.store_gateway_credential import (
        StoreGatewayCredential,
    )

    try:
        saved = StoreGatewayCredential(
            onex_home=Path.home() / ".onex"
        ).load_read_credential()
    except Exception:  # nothing saved, or unreadable
        return None
    base = str(getattr(saved, "base_url", "") or "").rstrip("/")
    return base or None


def gateway_answers(gateway: str) -> bool:
    """Whether ``gateway``'s health address answers 200; any failure is False."""
    import httpx

    try:
        response = httpx.get(
            f"{gateway.rstrip('/')}/health",
            timeout=_GATEWAY_WAIT,
            follow_redirects=False,
        )
    except Exception as error:
        _LOG.info("the cloud gateway did not answer: %r", error)
        return False
    return response.status_code == 200


class _Row(DoctorCheckBase):
    def _result(
        self, status: EnumHealthStatusValue, message: str
    ) -> ModelDoctorCheckResult:
        return ModelDoctorCheckResult(
            name=self.check_name, category=self.category, status=status, message=message
        )


class CheckOnexEnvironment(_Row):
    """Which environment this run of onex uses."""

    check_id: ClassVar[str] = "onex_environment"
    check_name: ClassVar[str] = "onex environment"
    category: ClassVar[EnumDoctorCategory] = EnumDoctorCategory.ENVIRONMENT

    def run(self) -> ModelDoctorCheckResult:
        view = _view()
        if view is None:
            return self._result(
                EnumHealthStatusValue.UNKNOWN, "Could not read which one onex uses."
            )
        label = view.get("environment_label")
        meaning = f" ({label})" if label else ""
        return self._result(
            EnumHealthStatusValue.HEALTHY, f"{view.get('environment')}{meaning}"
        )


class CheckOnexSignIn(_Row):
    """Whether someone is signed in to this environment."""

    check_id: ClassVar[str] = "onex_sign_in"
    check_name: ClassVar[str] = "Sign-in"
    category: ClassVar[EnumDoctorCategory] = EnumDoctorCategory.SERVICES

    def run(self) -> ModelDoctorCheckResult:
        view = _view()
        if view is None:
            return self._result(
                EnumHealthStatusValue.UNKNOWN, "Could not read your sign-in."
            )
        if view.get("signed_in"):
            return self._result(
                EnumHealthStatusValue.HEALTHY, f"Signed in as {view.get('account')}."
            )
        return self._result(
            EnumHealthStatusValue.UNKNOWN,
            f"Not signed in. Work on this computer needs no account. {_SIGN_IN_NEXT}",
        )


class CheckCloudGateway(_Row):
    """Whether this environment's cloud gateway answers."""

    check_id: ClassVar[str] = "cloud_gateway"
    check_name: ClassVar[str] = "Cloud gateway"
    category: ClassVar[EnumDoctorCategory] = EnumDoctorCategory.SERVICES

    def run(self) -> ModelDoctorCheckResult:
        from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
            cloud_ready,
            run_gateway,
        )

        gateway = run_gateway()
        if not gateway:
            return self._result(
                EnumHealthStatusValue.UNKNOWN, "Not known for this environment."
            )
        if gateway_answers(gateway):
            return self._result(
                EnumHealthStatusValue.HEALTHY, f"Answering at {gateway}."
            )
        # Only someone set up for the cloud here is stopped by it.
        return self._result(
            EnumHealthStatusValue.UNHEALTHY
            if cloud_ready()
            else EnumHealthStatusValue.UNKNOWN,
            f"Not answering at {gateway}. Check your internet connection, then try again.",
        )


class CheckCloudKey(_Row):
    """Whether a cloud key is saved for this environment."""

    check_id: ClassVar[str] = "cloud_key"
    check_name: ClassVar[str] = "Cloud key"
    category: ClassVar[EnumDoctorCategory] = EnumDoctorCategory.SERVICES

    def run(self) -> ModelDoctorCheckResult:
        from omnimarket.nodes.node_onex_setup_effect.cli_cloud_mode import (
            cloud_ready,
            run_gateway,
        )

        if cloud_ready():
            return self._result(
                EnumHealthStatusValue.HEALTHY, "Saved for this environment."
            )
        saved = _saved_gateway()
        gateway = (run_gateway() or "").rstrip("/")
        if saved and saved != gateway:
            return self._result(
                EnumHealthStatusValue.UNKNOWN,
                f"The saved key is for another environment. {_SET_UP_NEXT}",
            )
        return self._result(
            EnumHealthStatusValue.UNKNOWN, f"Not set up. {_SET_UP_NEXT}"
        )
