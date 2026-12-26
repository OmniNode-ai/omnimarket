# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Write the performance-review command's local JSONL export."""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TextIO

import click

from omnimarket.models.agent_performance_review.model_agent_performance_review_error import (
    AgentPerformanceReviewError,
    EnumAgentPerformanceReviewErrorCode,
    ModelAgentPerformanceReviewError,
)
from omnimarket.models.agent_performance_review.model_agent_performance_review_store_entry import (
    ModelAgentPerformanceReviewStoreExportRequest,
    ModelAgentPerformanceReviewStoreExportResult,
    ModelAgentPerformanceReviewStoreRequest,
)
from omnimarket.protocols.protocol_agent_performance_review_store import (
    ProtocolAgentPerformanceReviewStore,
)


def _export_lines(
    store: ProtocolAgentPerformanceReviewStore, page_size: int
) -> Iterator[str]:
    cursor: str | None = None
    while True:
        request = ModelAgentPerformanceReviewStoreExportRequest(
            after_task_id=cursor, limit=page_size
        )
        page = store.handle(ModelAgentPerformanceReviewStoreRequest(body=request)).body
        if not isinstance(page, ModelAgentPerformanceReviewStoreExportResult) or (
            cursor is not None
            and page.next_after_task_id is not None
            and page.next_after_task_id <= cursor
        ):
            raise AgentPerformanceReviewError(
                ModelAgentPerformanceReviewError(
                    code=EnumAgentPerformanceReviewErrorCode.STORE_UNAVAILABLE
                )
            )
        for line in page.lines:
            yield line.model_dump_json() + "\n"
        cursor = page.next_after_task_id
        if cursor is None:
            return


def export_reviews(
    store: ProtocolAgentPerformanceReviewStore,
    *,
    out: Path | None = None,
    stdout: TextIO | None = None,
    page_size: int = 100,
) -> None:
    """Export all pages to a new owner-only file, or to stdout after the last page."""
    with NamedTemporaryFile(
        mode="w+",
        encoding="utf-8",
        newline="\n",
        dir=out.parent if out is not None else None,
        prefix=".apr-export-",
        delete_on_close=False,
    ) as staged:
        os.fchmod(staged.fileno(), 0o600)
        staged.writelines(_export_lines(store, page_size))
        if out is None:
            staged.seek(0)
            shutil.copyfileobj(staged, stdout if stdout is not None else sys.stdout)
        else:
            staged.flush()
            os.fsync(staged.fileno())
            staged.close()
            # Publish the completed inode only if the requested name is still free.
            os.link(staged.name, out)


@click.group("performance-review")
@click.option(
    "--settings",
    "--overlay",
    "settings_path",
    type=click.Path(path_type=Path),
    default=None,
)
@click.pass_context
def performance_review_group(ctx: click.Context, settings_path: Path | None) -> None:
    """Manage local performance-review settings and the review service."""
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        default_settings_path,
    )

    ctx.ensure_object(dict)
    ctx.obj["settings_path"] = (
        (settings_path or default_settings_path()).expanduser().absolute()
    )


def _run[T](action: Callable[[], T]) -> T:
    try:
        return action()
    except (AgentPerformanceReviewError, OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from None


@performance_review_group.command("init")
@click.option("--data-dir", type=click.Path(path_type=Path), default=None)
@click.option(
    "--delegation-state-root",
    type=click.Path(path_type=Path, resolve_path=True),
    default=None,
    help="State root onex delegate writes receipts under.",
)
@click.pass_context
def init_command(
    ctx: click.Context,
    data_dir: Path | None,
    delegation_state_root: Path | None,
) -> None:
    """Initialize private settings and local data directory."""
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        initialize,
    )

    click.echo(
        _run(
            lambda: initialize(
                ctx.obj["settings_path"],
                data_dir=data_dir,
                delegation_state_root=delegation_state_root,
            )
        )
    )


@performance_review_group.command("start")
@click.pass_context
def start_command(ctx: click.Context) -> None:
    """Start or reuse the local review form."""
    from omnimarket.models.agent_performance_review.model_agent_performance_review_form_entry import (
        ModelAgentPerformanceReviewFormRequest,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        LocalFormHost,
        load_settings,
    )

    path = ctx.obj["settings_path"]
    result = _run(
        lambda: LocalFormHost(load_settings(path), path).handle(
            ModelAgentPerformanceReviewFormRequest(operation="start")
        )
    )
    if result.address is None:
        raise click.ClickException("The review form is unavailable.")
    click.echo(result.address.base_url)


@performance_review_group.command("status")
@click.pass_context
def status_command(ctx: click.Context) -> None:
    """Check whether the authenticated local form is running."""
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        _probe,
        load_settings_if_present,
    )

    settings = _run(lambda: load_settings_if_present(ctx.obj["settings_path"]))
    click.echo(
        "running"
        if settings is not None and _run(lambda: _probe(settings))
        else "not running"
    )


@performance_review_group.command("stop")
@click.pass_context
def stop_command(ctx: click.Context) -> None:
    """Stop the authenticated local form."""
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        load_settings_if_present,
        stop,
    )

    settings = _run(lambda: load_settings_if_present(ctx.obj["settings_path"]))
    click.echo(
        "stopped"
        if settings is not None and _run(lambda: stop(settings))
        else "not running"
    )


@performance_review_group.command("export")
@click.option("--out", type=click.Path(path_type=Path), default=None)
@click.pass_context
def export_command(ctx: click.Context, out: Path | None) -> None:
    """Export reviews to stdout or a new owner-only JSONL file."""
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        LocalStore,
        load_settings,
    )

    _run(
        lambda: export_reviews(
            LocalStore(load_settings(ctx.obj["settings_path"])), out=out
        )
    )


@performance_review_group.command("serve")
@click.pass_context
def serve_command(ctx: click.Context) -> None:
    """Launch the local form under the local-only network guard."""
    from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.control import (
        control_socket_path,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        load_settings,
    )
    from omnimarket.nodes.node_mcp_server_effect.runtime_local_network_guard import (
        exec_guarded,
    )

    path = ctx.obj["settings_path"]
    settings = _run(lambda: load_settings(path))
    exec_guarded(
        [
            sys.executable,
            "-m",
            "omnimarket.nodes.node_agent_performance_review_form_effect.cli",
            "--settings",
            str(path),
            "serve-guarded",
        ],
        unix_socket=control_socket_path(settings),
    )


@performance_review_group.command("serve-guarded", hidden=True)
@click.pass_context
def serve_guarded_command(ctx: click.Context) -> None:
    """Serve the local form in the foreground."""
    import threading

    import uvicorn
    from fastapi import Request
    from fastapi.responses import Response
    from omnibase_infra.models.dispatch.model_system_clock import SYSTEM_CLOCK
    from starlette.middleware.base import RequestResponseEndpoint

    from omnimarket.nodes.node_agent_performance_review_form_effect.form_host.control import (
        prepare_control,
        start_control,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect.form_http.app import (
        create_app,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_agent_performance_review_local import (
        LocalStore,
        identity_key,
        load_settings,
    )

    settings = _run(lambda: load_settings(ctx.obj["settings_path"]))
    key = _run(lambda: identity_key(settings))
    _run(lambda: prepare_control(settings))
    app = create_app(
        store=LocalStore(settings),
        clock=SYSTEM_CLOCK,
        settings=settings.form,
        facts=settings.facts,
        identity_key=key,
    )
    ready = threading.Event()

    @app.middleware("http")
    async def reject_before_guard_check(
        request: Request, call_next: RequestResponseEndpoint
    ) -> Response:
        if not ready.is_set():
            return Response(status_code=503)
        return await call_next(request)

    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host=settings.form.bind_host,
            port=settings.form.port,
            access_log=False,
            log_level="error",
        )
    )
    control_stop, thread = start_control(server, settings, key, ready)
    try:
        server.run()
        if not ready.is_set():
            raise click.ClickException("The local network guard is required.")
    finally:
        control_stop.set()
        thread.join(timeout=2)


@performance_review_group.command("install-skill")
@click.option("--host", type=click.Choice(["codex", "claude-code"]), required=True)
@click.option("--project", type=click.Path(path_type=Path), required=True)
def install_skill_command(host: str, project: Path) -> None:
    """Install the APR skill into one selected host project."""
    from omnimarket.models.agent_performance_review.model_install_host_skill_request import (
        ModelInstallHostSkillRequest,
    )
    from omnimarket.nodes.node_agent_performance_review_form_effect.runtime_install_host_skill import (
        InstallHostSkill,
    )

    request = ModelInstallHostSkillRequest(host=host, project=project)
    click.echo(_run(lambda: InstallHostSkill().handle(request).path))


if __name__ == "__main__":
    performance_review_group()
