# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Click pieces shared by ``onex secret`` and ``onex models`` (OMN-26620 Amendment 23)."""

from __future__ import annotations

import click

from omnimarket.handlers.local_settings_file import LocalSettingsUnreadableError

model_verbose = click.option(
    "--verbose", is_flag=True, help="Also show the raw cause of a failed test."
)


class SecretGroup(click.Group):
    """``onex secret`` group: a damaged settings file is one sentence, exit 1
    (OMN-26620 Amendment 23 item 1), as ``onex models`` already does."""

    def invoke(self, ctx: click.Context) -> object:
        try:
            return super().invoke(ctx)
        except LocalSettingsUnreadableError as error:
            click.echo(str(error), err=True)
            ctx.exit(1)
