"""omnibase_infra 0.38.91 no longer exports the multi-event publish seam switch."""

from __future__ import annotations

from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_REMOVED = (
    "ENV_MULTI_EVENT_PUBLISH_SEAM",
    "handler_wiring.multi_event_seam_enabled",
)


def test_no_source_or_test_reads_the_removed_seam_switch() -> None:
    this_file = Path(__file__).resolve()
    offenders = [
        f"{path.relative_to(_ROOT)}: {name}"
        for root in ("src", "tests")
        for path in (_ROOT / root).rglob("*.py")
        if path.resolve() != this_file
        for name in _REMOVED
        if name in path.read_text(encoding="utf-8", errors="ignore")
    ]
    assert not offenders


def test_lock_resolves_infra_without_the_seam_switch() -> None:
    import tomllib

    lock = tomllib.loads((_ROOT / "uv.lock").read_text(encoding="utf-8"))
    versions = [
        tuple(int(part) for part in pkg["version"].split("."))
        for pkg in lock["package"]
        if pkg["name"] == "omnibase-infra"
    ]
    assert versions == [(0, 38, 91)] or all(v >= (0, 38, 91) for v in versions)
    assert versions
