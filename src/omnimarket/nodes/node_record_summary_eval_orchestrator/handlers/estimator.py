# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Cluster bootstrap of the weighted mean of paired differences.

The estimator consumes cluster-level aggregates of paired-difference
records: one ``(weighted_sum, weight)`` pair per cluster, where
``weighted_sum`` is ``sum(w * d)`` over the cluster's records and
``weight`` is ``sum(w)`` over the same records, ``weight >= 1``.

The point estimate is ``sum(weighted_sum) / sum(weight)``. The bootstrap
resamples clusters (never records) with replacement, ``len(clusters)``
draws per resample, and the statistic of one resample is the same ratio
computed over the drawn clusters.

The distribution is computed exactly by dynamic programming over states
``(total weighted_sum, total weight) -> probability`` whenever the state
space stays small; the moment it outgrows ``_MAX_EXACT_STATES`` at any
convolution step the exact method is abandoned for a seeded Monte Carlo
over the same resampling scheme.
"""

from __future__ import annotations

import random
from typing import Final

# The DP state is one entry per distinct (total weighted_sum, total weight)
# reached; past this many states the exact convolution is dropped for Monte Carlo.
_MAX_EXACT_STATES: Final[int] = 20000

# Fractional digits a bootstrap value is rounded to before equal values merge.
_VALUE_DECIMALS: Final[int] = 12

# Slack on the requested level: a cumulative probability counts as reached once it
# is within this much of the level.
_QUANTILE_TOLERANCE: Final[float] = 1e-12


def weighted_estimate(clusters: list[tuple[int, int]]) -> float:
    """The weighted mean of paired differences over cluster aggregates.

    Args:
        clusters: One ``(weighted_sum, weight)`` pair per cluster, where
            ``weighted_sum`` is ``sum(w * d)`` over the cluster's records and
            ``weight`` is ``sum(w)`` with ``weight >= 1``.

    Returns:
        ``sum(weighted_sum) / sum(weight)`` over all clusters.

    Raises:
        ValueError: If ``clusters`` is empty.
    """
    if not clusters:
        raise ValueError("clusters must not be empty")
    total_weighted_sum = sum(weighted_sum for weighted_sum, _ in clusters)
    total_weight = sum(weight for _, weight in clusters)
    return total_weighted_sum / total_weight


def bootstrap_distribution(
    clusters: list[tuple[int, int]], *, resamples: int, seed: int
) -> list[tuple[float, float]]:
    """The cluster bootstrap distribution of the weighted mean.

    One resample draws ``len(clusters)`` clusters with replacement; its
    statistic is ``sum(weighted_sum) / sum(weight)`` over the drawn clusters.

    The exact path convolves the per-draw distribution of the distinct cluster
    tuples (probability ``multiplicity / len(clusters)``) through the state
    ``(total weighted_sum, total weight) -> probability``, starting from
    ``{(0, 0): 1.0}``, once per draw for ``len(clusters)`` draws. If any step
    leaves more than ``_MAX_EXACT_STATES`` states, the exact method is
    abandoned for a ``random.Random(seed)`` Monte Carlo of ``resamples``
    resamples. Either way equal values (rounded to 12 decimals) are merged and
    the pairs are sorted by value with probabilities summing to 1.

    Args:
        clusters: One ``(weighted_sum, weight)`` pair per cluster with
            ``weight >= 1``.
        resamples: Resample count of the Monte Carlo fallback (ignored by the
            exact path).
        seed: Seed of the Monte Carlo fallback's ``random.Random``.

    Returns:
        Sorted ``(value, probability)`` pairs whose probabilities sum to 1.

    Raises:
        ValueError: If ``clusters`` is empty or ``resamples`` is below 1.
    """
    if not clusters:
        raise ValueError("clusters must not be empty")
    if resamples < 1:
        raise ValueError("resamples must be at least 1")

    exact = _exact_bootstrap_distribution(clusters)
    if exact is not None:
        return exact
    return _monte_carlo_bootstrap_distribution(clusters, resamples=resamples, seed=seed)


def _exact_bootstrap_distribution(
    clusters: list[tuple[int, int]],
) -> list[tuple[float, float]] | None:
    """The exact bootstrap distribution by dynamic programming, or ``None``.

    Probabilities are carried as integer sequence counts whose total is
    ``len(clusters) ** len(clusters)``, so nothing rounds before the one final
    division per state.

    Returns:
        The sorted merged distribution, or ``None`` when a convolution step
        leaves more than ``_MAX_EXACT_STATES`` states.
    """
    draw_count = len(clusters)
    multiplicities: dict[tuple[int, int], int] = {}
    for cluster in clusters:
        multiplicities[cluster] = multiplicities.get(cluster, 0) + 1

    states: dict[tuple[int, int], int] = {(0, 0): 1}
    for _ in range(draw_count):
        next_states: dict[tuple[int, int], int] = {}
        for (state_sum, state_weight), state_count in states.items():
            for (drawn_sum, drawn_weight), multiplicity in multiplicities.items():
                key = (state_sum + drawn_sum, state_weight + drawn_weight)
                next_states[key] = next_states.get(key, 0) + state_count * multiplicity
        if len(next_states) > _MAX_EXACT_STATES:
            return None
        states = next_states

    total_sequences = draw_count**draw_count
    merged_counts: dict[float, int] = {}
    for (state_sum, state_weight), state_count in states.items():
        value = round(state_sum / state_weight, _VALUE_DECIMALS)
        merged_counts[value] = merged_counts.get(value, 0) + state_count
    return sorted(
        (value, count / total_sequences) for value, count in merged_counts.items()
    )


def _monte_carlo_bootstrap_distribution(
    clusters: list[tuple[int, int]], *, resamples: int, seed: int
) -> list[tuple[float, float]]:
    """The bootstrap distribution by seeded Monte Carlo.

    Each of ``resamples`` resamples draws ``len(clusters)`` clusters with
    replacement and contributes probability ``1 / resamples``.
    """
    rng = random.Random(seed)
    draw_count = len(clusters)
    merged_counts: dict[float, int] = {}
    for _ in range(resamples):
        sample = rng.choices(clusters, k=draw_count)
        total_weighted_sum = 0
        total_weight = 0
        for weighted_sum, weight in sample:
            total_weighted_sum += weighted_sum
            total_weight += weight
        value = round(total_weighted_sum / total_weight, _VALUE_DECIMALS)
        merged_counts[value] = merged_counts.get(value, 0) + 1
    return sorted((value, count / resamples) for value, count in merged_counts.items())


def lower_quantile(distribution: list[tuple[float, float]], level: float) -> float:
    """The smallest value whose cumulative probability reaches the level.

    Args:
        distribution: Sorted ``(value, probability)`` pairs whose
            probabilities sum to 1.
        level: Quantile level in ``[0, 1]``; the comparison is
            ``cumulative >= level - 1e-12``.

    Returns:
        The smallest qualifying value, or the largest value when float
        accumulation falls just short of the level.

    Raises:
        ValueError: If ``distribution`` is empty.
    """
    if not distribution:
        raise ValueError("distribution must not be empty")
    cumulative = 0.0
    for value, probability in distribution:
        cumulative += probability
        if cumulative >= level - _QUANTILE_TOLERANCE:
            return value
    return distribution[-1][0]


def upper_quantile(distribution: list[tuple[float, float]], level: float) -> float:
    """The upper quantile of a sorted bootstrap distribution.

    The same rule as :func:`lower_quantile`: the smallest value whose
    cumulative probability is ``>= level - 1e-12``. Callers pass ``0.975``.

    Args:
        distribution: Sorted ``(value, probability)`` pairs whose
            probabilities sum to 1.
        level: Quantile level in ``[0, 1]``.

    Returns:
        The smallest qualifying value.

    Raises:
        ValueError: If ``distribution`` is empty.
    """
    return lower_quantile(distribution, level)


__all__: list[str] = [
    "bootstrap_distribution",
    "lower_quantile",
    "upper_quantile",
    "weighted_estimate",
]
