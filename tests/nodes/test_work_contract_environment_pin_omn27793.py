"""OMN-27793: a uv.lock change touches no work contract.

The 70 contracts that pinned the uv.lock hash made every pull request that
changed the lock conflict in 70 files. The environment pin now names a file
that no dependency change moves, and the pyasn1 floor is read from uv.lock
itself (tests/test_omn16375_pyasn1_floor.py), not through the contracts.
"""

from pathlib import Path

from omnimarket.handlers.work_contracts.loader import load_corpus, pin_digest

ROOT = Path(__file__).parents[2]
CORPUS = ROOT / "src/omnimarket/configs/work_contracts"
MOVES_WITH_DEPENDENCIES = {"uv.lock", "pyproject.toml"}


def _environment_pins() -> dict[str, dict[str, str]]:
    """Each command contract's environment pin, read through the corpus loader."""
    pins = {}
    for contract in load_corpus(CORPUS, input_root=ROOT):
        if contract.acceptance.kind != "schema":
            pin = contract.acceptance.spec.environment
            pins[contract.contract_id] = {"path": pin.path, "sha256": pin.sha256}
    return pins


def test_no_contract_environment_pin_follows_the_dependency_files() -> None:
    pins = _environment_pins()
    assert len(pins) >= 70, f"expected the 70 command contracts, found {len(pins)}"
    following = sorted(
        name for name, pin in pins.items() if pin["path"] in MOVES_WITH_DEPENDENCIES
    )
    assert not following, (
        f"{len(following)} contracts pin a dependency file: {following[:5]}"
    )


def test_environment_pins_hold_the_digest_of_their_file() -> None:
    for name, pin in _environment_pins().items():
        assert pin["sha256"] == pin_digest(ROOT / pin["path"]), name


def test_corpus_loads_with_no_pin_on_the_lock() -> None:
    for contract in load_corpus(CORPUS, input_root=ROOT):
        pins = (*contract.inputs, *contract.evaluators)
        if contract.acceptance.kind != "schema":
            pins += (contract.acceptance.spec.environment,)
        assert "uv.lock" not in {pin.path for pin in pins}, contract.contract_id


def test_pyasn1_floor_is_checked_against_the_lock_not_the_contracts() -> None:
    source = (ROOT / "tests/test_omn16375_pyasn1_floor.py").read_text()
    assert "work_contracts" not in source
    assert "pin_digest" not in source
    assert '"uv.lock"' in source
