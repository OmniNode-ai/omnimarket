"""Model-id matching for inference protocol profiles."""

from __future__ import annotations

import fnmatch
from typing import Protocol


class _ModelPatterns(Protocol):
    @property
    def model_name_patterns(self) -> tuple[str, ...]: ...

    @property
    def exclude_model_name_patterns(self) -> tuple[str, ...]: ...


def _any_match(model: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(model.lower(), p.lower()) for p in patterns)


def model_allowed(profile: _ModelPatterns, model: str) -> bool:
    """True when the model id passes the profile's include and exclude patterns.

    OMN-27898: an id matching any exclude pattern never receives the profile, so
    two profiles can be made mutually exclusive by provider.
    """
    patterns = profile.model_name_patterns
    if patterns and not _any_match(model, patterns):
        return False
    return not _any_match(model, profile.exclude_model_name_patterns)
