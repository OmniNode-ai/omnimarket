# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""``onex settings``: the account view, and ``set|get|list|bootstrap-file|seed`` over the central settings store.

Run alone, ``onex settings`` is the customer's account view: the signed-in account, the environment and the dashboard
address, from node_onex_sign_in_effect (OMN-25070). The five subcommands are operator-only; omnibase_core's command surface
keeps them out of a customer's help and refuses them without the operator switch.


A shim over ``node_overlay_setting_set_effect`` (the set), the table (get, list and the seed's agreement check) and
``render_bootstrap_file`` (the host's bootstrap file); it holds no store address, kind or setting of its own. The table is
the settings store of record: the database the projection writes, read through the snapshot topic the projection publishes
after it commits (nothing but a runtime connects to a database). A set publishes the declared loaded event and the store's
reply names the committed row; a get or list reads the table, never a cache (OMN-24028), and reads the snapshot topic to its
end, so every read answers with the newest revision. ``get --with-revision`` names that revision and ``set --expect-revision``
refuses a value read from an older one.

A set that succeeded in the store also rewrites that overlay's local file (``<root>/<overlay>/overlay.yaml`` under
``ONEX_SKILL_OVERLAY_ROOTS``) with the new value and a ``# settings-set:`` provenance line (path, actor, time and the value's
digest, never the value), so the next bootstrap seeds the latest value.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import sys
from collections.abc import Coroutine, Iterator, Mapping
from contextlib import contextmanager, redirect_stderr
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path
from typing import Any, NamedTuple, cast

import click
import yaml
from omnibase_spi.protocols.storage import ProtocolOverlayStore
from pydantic import JsonValue

from omnimarket.handlers.cli_failure import fail, log_detail, say
from omnimarket.handlers.node_overlay_reader import (
    OVERLAY_ROOTS_ENV,
    find_node_overlay,
)
from omnimarket.handlers.overlay_store.bootstrap_file import (
    BOOTSTRAP_BINDINGS,
    BootstrapInputMissingError,
    parse_bootstrap_file,
    render_bootstrap_file,
)
from omnimarket.handlers.overlay_store.setting_paths import (
    MISSING,
    get_at,
    set_at,
    value_digest,
)
from omnimarket.handlers.overlay_store.settings_seed import seed_defaults
from omnimarket.nodes.node_onex_sign_in_effect.cli import settings_command
from omnimarket.nodes.node_overlay_setting_set_effect.handlers.handler_overlay_setting_set import (
    load_settable_settings,
)
from omnimarket.nodes.node_overlay_setting_set_effect.models.model_settable_setting import (
    ModelSettableSetting,
)
from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
    _contract,
)
from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
    main as _set_main,
)

BOOTSTRAP_FILE_ENV = "ONEX_BOOTSTRAP_FILE"
ACTOR_ENV = "ONEX_ACTOR"
PROVENANCE_PREFIX = "# settings-set:"
UNSET = "<unset>"
_SET_NODE = "node_overlay_setting_set_effect"
PROVISION_NODE = "node_settings_store_provision_effect"
PROVISION_BOOTSTRAP_KEY = "bootstrap_file"
SEED_ACTOR = "onex-settings-seed"


def _declared() -> tuple[ModelSettableSetting, ...]:
    text = (
        resources.files(f"omnimarket.nodes.{_SET_NODE}")
        .joinpath("contract.yaml")
        .read_text(encoding="utf-8")
    )
    return load_settable_settings(yaml.safe_load(text))


def _resolve(overlay: str, key: str) -> tuple[ModelSettableSetting, str]:
    for setting in _declared():
        if setting.overlay_id == overlay:
            path = setting.resolve(key)
            if path is not None:
                return setting, path
    raise click.ClickException(say("settings_unknown_key", key=key, overlay=overlay))


@contextmanager
def _plain_failure(command: str, name: str) -> Iterator[None]:
    """Turn any failure inside the block into the onex sentence ``name``; the raw text goes to the log."""
    try:
        yield
    except (click.ClickException, click.Abort, click.exceptions.Exit, SystemExit):
        raise
    except Exception as exc:
        fail(name, command=command, detail=f"{type(exc).__name__}: {exc}")


def _env_secrets(names: tuple[str, ...]) -> Mapping[str, str]:
    return {name: os.environ.get(name, "") for name in names}


_LOOP: asyncio.AbstractEventLoop | None = None


def _run_on_one_loop[T](coro: Coroutine[Any, Any, T]) -> T:
    """Run ``coro`` on this process's one event loop: a Valkey client belongs to the loop that first used it, so a
    new loop per read made every read after the first fail (measured on the dev store, OMN-24052)."""
    global _LOOP
    if _LOOP is None or _LOOP.is_closed():
        _LOOP = asyncio.new_event_loop()
    return _LOOP.run_until_complete(coro)


async def _read(store: ProtocolOverlayStore, overlay: str) -> Mapping[str, Any] | None:
    return await store.read_current(overlay)


def _current_with_revision(
    store: ProtocolOverlayStore, path: str, overlay: str
) -> tuple[JsonValue | None, int]:
    """The stored value at ``path`` (``None`` when the store holds no record or the path holds nothing) and the revision
    of the record it was read from (0 when there is none)."""
    record = _run_on_one_loop(_read(store, overlay))
    if record is None:
        return None, 0
    revision = int(cast(int, record.get("revision") or 0))
    document = record.get("document")
    if not isinstance(document, dict):
        return None, revision
    found = get_at(document, path)
    return (None if found is MISSING else cast(JsonValue, found)), revision


def _current(store: ProtocolOverlayStore, path: str, overlay: str) -> JsonValue | None:
    """The stored value at ``path``, or ``None`` when the store holds no record or the path holds nothing."""
    return _current_with_revision(store, path, overlay)[0]


bootstrap_option = click.option(
    "--bootstrap-file",
    type=click.Path(
        path_type=Path
    ),  # a file onex cannot use is said in onex words, not click's
    default=None,
    help=f"the host's bootstrap file (default: {BOOTSTRAP_FILE_ENV})",
)


@click.group(
    "settings",
    invoke_without_command=True,
    params=list(settings_command.params),
    help=settings_command.help,
)
@click.pass_context
def settings_group(ctx: click.Context, /, **account_view: Any) -> None:
    """Alone: the account view. With a subcommand: the operator's settings store."""
    ctx.ensure_object(dict)
    if ctx.invoked_subcommand is None:
        ctx.invoke(settings_command, **account_view)
        return
    for param in settings_command.params:
        # They belong to the account view; a subcommand would quietly ignore them.
        if param.name and account_view.get(param.name):
            raise click.UsageError(
                f"{param.opts[0]} cannot be used with "
                f"`settings {ctx.invoked_subcommand}`"
            )


@settings_group.command("get")
@click.argument("overlay")
@click.argument("key")
@click.option(
    "--with-revision",
    is_flag=True,
    help='print {"revision": N, "value": ...}; pass N to `settings set --expect-revision`',
)
@click.pass_context
def get_command(
    ctx: click.Context, overlay: str, key: str, with_revision: bool
) -> None:
    """Print one declared setting's stored value as JSON."""
    _setting, path = _resolve(overlay, key)
    with _plain_failure("onex settings get", "settings_store_unreachable"):
        value, revision = _current_with_revision(_live_table(ctx)[0], path, overlay)
    if value is None:
        raise click.ClickException(say("settings_no_value", key=key, overlay=overlay))
    click.echo(
        json.dumps({"revision": revision, "value": value})
        if with_revision
        else json.dumps(value)
    )


@settings_group.command("list")
@click.option("--overlay", default=None, help="only this overlay's declared settings")
@click.pass_context
def list_command(ctx: click.Context, overlay: str | None) -> None:
    """List each declared setting, tab-separated: overlay, key, current value (or <unset>)."""
    rows: list[str] = []
    with _plain_failure("onex settings list", "settings_store_unreachable"):
        table = _live_table(ctx)[0]
        for setting in _declared():
            if overlay is not None and setting.overlay_id != overlay:
                continue
            value: JsonValue | None = None
            if "{" not in setting.path:  # a placeholder key has no one value to show
                value = _current(table, setting.path, setting.overlay_id)
            shown = UNSET if value is None else json.dumps(value)
            rows.append(f"{setting.overlay_id}\t{setting.key}\t{shown}")
    for row in rows:
        click.echo(row)


@settings_group.command("set")
@click.argument("overlay")
@click.argument("key")
@click.argument("value_json")
@click.option(
    "--actor",
    envvar=ACTOR_ENV,
    required=True,
    help="who sets it: the audit row names it",
)
@click.option(
    "--expect-revision",
    type=click.IntRange(min=0),
    default=None,
    help="the revision the value was read from (`settings get --with-revision`); refused when the store holds another",
)
def set_command(
    overlay: str, key: str, value_json: str, actor: str, expect_revision: int | None
) -> None:
    """Set one declared setting in the store, with an audit row, then rewrite the overlay's local file."""
    setting, path = _resolve(overlay, key)
    try:
        value = json.loads(value_json)
    except json.JSONDecodeError as exc:
        fail(
            "settings_value_not_json",
            command="onex settings set",
            detail=f"{type(exc).__name__}: {exc}",
        )
    # The setter writes its own failure line to stderr (class name and text); it is kept for support,
    # not shown. Its exit code is the command's exit code.
    setter_stderr = io.StringIO()
    try:
        with redirect_stderr(setter_stderr):
            code = _set_main(
                [
                    "--overlay",
                    overlay,
                    "--key",
                    key,
                    "--actor",
                    actor,
                    "--value-json",
                    value_json,
                    *(
                        []
                        if expect_revision is None
                        else ["--expect-revision", str(expect_revision)]
                    ),
                ]
            )
    except Exception as exc:
        log_detail("onex settings set", f"{type(exc).__name__}: {exc}")
        code = 1
    if code != 0:
        log_detail("onex settings set", setter_stderr.getvalue().strip())
        click.echo(say("settings_setter_failed"), err=True)
        sys.exit(code)
    sys.stderr.write(setter_stderr.getvalue())
    with _plain_failure("onex settings set", "settings_overlay_file_unusable"):
        rewritten = write_back_overlay_file(
            setting, path, value, actor, datetime.now(UTC), os.environ
        )
    if rewritten is None:
        click.echo(
            f"no local overlay file for {overlay} under {OVERLAY_ROOTS_ENV}; "
            "the store holds the new value, nothing was rewritten"
        )
    else:
        click.echo(f"rewrote {rewritten}")


class _OverlayRef(NamedTuple):
    """The one field of a setting the overlay lookup reads, so every lookup shares one resolution site."""

    overlay_id: str


def _local_overlay_file(
    setting: _OverlayRef | ModelSettableSetting, environ: Mapping[str, str]
) -> Path | None:
    """The local overlay file an overlay id names under the roots, or ``None``."""
    return find_node_overlay(setting.overlay_id, environ)


def write_back_overlay_file(
    setting: ModelSettableSetting,
    path: str,
    value: JsonValue,
    actor: str,
    now: datetime,
    environ: Mapping[str, str],
) -> Path | None:
    """Put ``value`` into the overlay's local file with one more provenance line; ``None`` when no file is under the roots."""
    file = _local_overlay_file(setting, environ)
    if file is None:
        return None
    text = file.read_text(
        encoding="utf-8"
    )  # an unreadable file is the caller's plain failure
    provenance = [
        line for line in text.splitlines() if line.startswith(PROVENANCE_PREFIX)
    ]
    document = yaml.safe_load(text)
    if not isinstance(document, dict):
        raise click.ClickException(
            say("settings_overlay_file_shape", overlay=setting.overlay_id)
        )
    if setting.whole_document:
        if not isinstance(value, dict):
            raise click.ClickException(
                say("settings_value_not_mapping", key=setting.key)
            )
        document.update(value)
        marked = ",".join(sorted(value))
    else:
        set_at(document, path, value)
        marked = path
    provenance.append(
        f"{PROVENANCE_PREFIX} path={marked} actor={actor} at={now.isoformat()} digest={value_digest(value)}"
    )
    body = yaml.safe_dump(document, sort_keys=False)
    file.write_text("\n".join(provenance) + "\n" + body, encoding="utf-8")
    return file


def _declared_bootstrap_path(environ: Mapping[str, str]) -> Path | None:
    """The bootstrap file path the store provision node's overlay declares (``bootstrap_file``), never a built-in path."""
    file = _local_overlay_file(_OverlayRef(PROVISION_NODE), environ)
    if file is None:
        return None
    document = yaml.safe_load(file.read_text(encoding="utf-8"))
    declared = (
        document.get(PROVISION_BOOTSTRAP_KEY) if isinstance(document, dict) else None
    )
    if not isinstance(declared, str) or not declared.strip():
        return None
    return Path(declared).expanduser()


def _overlay_defaults(
    overlay_ids: list[str], environ: Mapping[str, str]
) -> dict[str, dict[str, JsonValue]]:
    """Each declared overlay's local file as its default document; an overlay with no file is left out."""
    defaults: dict[str, dict[str, JsonValue]] = {}
    for overlay_id in overlay_ids:
        file = _local_overlay_file(_OverlayRef(overlay_id), environ)
        if file is None:
            continue
        document = yaml.safe_load(file.read_text(encoding="utf-8"))
        if isinstance(document, dict) and document:
            defaults[overlay_id] = document
    return defaults


async def _refresh(table: Any) -> None:
    refresh = getattr(table, "refresh", None)
    if refresh is not None:
        await refresh()


def _live_table(ctx: click.Context) -> tuple[ProtocolOverlayStore, Any]:
    """The table reader and its bus opener: injected for a test, the loader's bus and snapshot topic otherwise."""
    injected = (ctx.obj or {}).get("table")
    if injected is not None:
        table: ProtocolOverlayStore = injected
        return table, None
    from omnimarket.handlers.node_overlay_reader import load_structured_overlay
    from omnimarket.handlers.overlay_store.bus_opener import (
        open_lane_bus,
        workspace_root,
    )
    from omnimarket.handlers.overlay_store.store_bus_snapshot import (
        BusSnapshotOverlayStore,
    )
    from omnimarket.models.overlay_store import ModelOverlayStoreLoadOverlay
    from omnimarket.nodes.node_overlay_setting_set_effect.runtime_overlay_setting_set import (
        LOADER_NODE,
        _contract,
    )

    contract = _contract()
    # The loader's overlay is the bootstrap pointer to the store's bus: read from the file only.
    overlay = load_structured_overlay(
        LOADER_NODE, ModelOverlayStoreLoadOverlay, os.environ, store=None
    )

    def open_bus() -> Any:
        return open_lane_bus(
            bus=overlay.bus,
            lane=None
            if overlay.kafka_bootstrap or overlay.bus == "inmemory"
            else overlay.bus_lane,
            kafka_bootstrap=overlay.kafka_bootstrap,
            root=workspace_root(os.environ),
        )

    return (
        BusSnapshotOverlayStore(
            open_bus=open_bus,
            topic=contract["snapshot_read"]["topic"],
            group_prefix=contract["config"]["group_prefix"],
            window_s=float(contract["config"]["read_window_s"]),
            # A fresh group replays the snapshot topic from its earliest offset and an overlay's newest record comes last:
            # a fixed window ended part way and each read answered with whichever older revision it had reached
            # (revisions 38, 45, 52 and 56 in four reads, measured 2026-12-15, OMN-24028). Read to the end, as the set does.
            idle_stop_s=float(contract["config"]["read_idle_stop_s"]),
            max_window_s=float(contract["config"]["read_max_window_s"]),
            tail_max_age_s=float(contract["config"]["read_tail_max_age_s"]),
        ),
        (open_bus, contract["event_bus"]["publish_topics"][0]),
    )


def _live_seed_write(
    ctx: click.Context, table: ProtocolOverlayStore, wiring: Any
) -> Any:
    """The write path of a seed: injected for a test, the loaded event on the loader's bus otherwise, then wait for the
    table to show the record (the projection commits it and publishes the snapshot)."""
    injected = (ctx.obj or {}).get("seed_write")
    if injected is not None:
        return injected
    open_bus, loaded_topic = wiring
    # The ceiling and the poll are the node contract's own settings, never a constant here.
    config = _contract()["config"]
    agree_wait_s = float(config["write_agree_wait_s"])
    agree_poll_s = float(config["write_agree_poll_s"])

    async def write(record: Mapping[str, JsonValue]) -> None:
        async with open_bus() as bus:
            await bus.publish(
                loaded_topic,
                str(record["overlay_id"]).encode("utf-8"),
                json.dumps(record).encode("utf-8"),
            )
        loop = asyncio.get_running_loop()
        deadline = loop.time() + agree_wait_s
        while True:
            await _refresh(table)
            current = await table.read_current(str(record["overlay_id"]))
            if current is not None and current.get("digest") == record["digest"]:
                return
            if loop.time() >= deadline:
                overlay = record["overlay_id"]
                seconds = round(agree_wait_s)
                unconfirmed = say(
                    "settings_seed_write_unconfirmed", overlay=overlay, seconds=seconds
                )
                raise click.ClickException(unconfirmed)
            await asyncio.sleep(agree_poll_s)

    return write


@settings_group.command("seed")
@click.option(
    "--overlay",
    default=None,
    help="seed only this overlay's default (default: every declared overlay)",
)
@bootstrap_option
@click.pass_context
def seed_command(
    ctx: click.Context, overlay: str | None, bootstrap_file: Path | None
) -> None:
    """Load each declared overlay's default into the store through the seed, never over a live value.

    An overlay the store already holds is kept as it is and reported; a second run writes nothing. The bootstrap file is
    ``--bootstrap-file``, ``ONEX_BOOTSTRAP_FILE`` or the path the store provision node's overlay declares.
    """
    command = "onex settings seed"
    path = bootstrap_file
    with _plain_failure(command, "settings_bootstrap_unreadable"):
        if path is None and os.environ.get(BOOTSTRAP_FILE_ENV):
            path = Path(os.environ[BOOTSTRAP_FILE_ENV])
        if path is None:
            path = _declared_bootstrap_path(os.environ)
    if path is None:
        raise click.ClickException(say("settings_bootstrap_unnamed"))
    try:
        intake = parse_bootstrap_file(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        # The file's own text (a name it holds, an OS error with its path) is for support only.
        fail(
            "settings_bootstrap_unreadable",
            command=command,
            detail=f"{type(exc).__name__}: {exc}",
        )
    with _plain_failure(command, "settings_seed_failed"):
        table, wiring = _live_table(ctx)
        ids = sorted(
            {s.overlay_id for s in _declared() if overlay in (None, s.overlay_id)}
        )
        defaults = _overlay_defaults(ids, os.environ)
        kept: list[str] = []
        to_seed: dict[str, dict[str, JsonValue]] = {}
        for overlay_id, document in defaults.items():
            if _run_on_one_loop(_read(table, overlay_id)) is not None:
                kept.append(overlay_id)  # a live value is never overwritten
            else:
                to_seed[overlay_id] = document
        write = _live_seed_write(ctx, table, wiring)
        result = _run_on_one_loop(
            seed_defaults(
                intake,
                to_seed,
                table=table,
                write=write,
                source_ref="onex-settings-seed",
                loaded_by=os.environ.get(ACTOR_ENV, SEED_ACTOR),
                now=datetime.now(UTC),
            )
        )
    for overlay_id in result.written:
        click.echo(f"seeded\t{overlay_id}")
    for overlay_id in sorted([*result.unchanged, *kept]):
        click.echo(f"kept\t{overlay_id}")
    for overlay_id in ids:
        if overlay_id not in defaults:
            click.echo(f"no-default\t{overlay_id}")


@settings_group.command("bootstrap-file")
@click.option("--intake", required=True, type=click.Path(path_type=Path))
@click.option("--out", required=True, type=click.Path(path_type=Path))
def bootstrap_file_command(intake: Path, out: Path) -> None:
    """Render a host's bootstrap file from the intake file: the binding names only, never a setting."""
    command = "onex settings bootstrap-file"
    values: dict[str, str] = {}
    with _plain_failure(command, "settings_intake_unreadable"):
        for raw in intake.read_text(encoding="utf-8").splitlines():
            name, separator, value = raw.partition("=")
            if separator and not raw.lstrip().startswith("#"):
                values[name.strip()] = value.strip()
    try:
        rendered = render_bootstrap_file(values)
    except BootstrapInputMissingError:
        # The first binding the intake leaves empty is the one the renderer refuses by name.
        missing = next(n for n in BOOTSTRAP_BINDINGS if not values.get(n, "").strip())
        raise click.ClickException(
            say("settings_intake_missing", binding=missing)
        ) from None
    with _plain_failure(command, "settings_file_not_written"):
        out.write_text(rendered, encoding="utf-8")
    click.echo(f"wrote {out}")


__all__ = ["settings_group", "write_back_overlay_file"]
