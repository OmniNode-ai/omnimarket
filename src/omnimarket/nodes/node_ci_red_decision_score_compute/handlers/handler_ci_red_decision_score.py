# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Score red-check decision predictions against the controller and the resolved outcome.

Denominators are fixed. Every held-out eligible check is in the coverage denominator, and a refused,
pending or unsent row counts as not confident. Agreement is over the confident rows that carry a
controller label; resolved accuracy over the confident rows that carry a resolved label. Intervals are a
cluster bootstrap that resamples whole PR-and-cause components. The floors, the seed and the threshold
target are ``SCORING_POLICY``.
"""

from __future__ import annotations

import hashlib
import json
import math
import random
from collections import Counter, defaultdict
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict, Field

from omnimarket.enums.enum_ci_red_trial_class import EnumCiRedTrialClass
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_report import (
    EnumCiRedCalibrationRefusal,
    EnumCiRedClassStatus,
    EnumCiRedThresholdSource,
    ModelCiRedBaselineScore,
    ModelCiRedCalibration,
    ModelCiRedChangedCase,
    ModelCiRedClassScore,
    ModelCiRedDecisionScoreReport,
    ModelCiRedRate,
    ModelCiRedReliabilityBin,
)
from omnimarket.nodes.node_ci_red_decision_score_compute.models.model_ci_red_decision_score_request import (
    EnumCiRedPredictionStatus,
    EnumCiRedSplit,
    ModelCiRedDecisionScoreRequest,
    ModelCiRedEligibleCheck,
)

# (top class, its probability) of each predicted key
_Answers = dict[str, tuple[EnumCiRedTrialClass, float]]


class ModelCiRedScoringPolicy(BaseModel):
    """The floors, the bootstrap and the threshold target of a score."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    calibration_minimum_samples: int = Field(..., ge=300)
    reliability_bins: int = Field(..., ge=1, le=100)
    class_minimum_examples: int = Field(..., ge=25)
    bootstrap_resamples: int = Field(..., ge=1)
    bootstrap_seed: int
    calibration_agreement_target: float = Field(..., gt=0.0, le=1.0)


SCORING_POLICY = ModelCiRedScoringPolicy(
    calibration_minimum_samples=300,
    reliability_bins=15,
    class_minimum_examples=25,
    bootstrap_resamples=2000,
    bootstrap_seed=20261222,
    calibration_agreement_target=0.95,
)


class _Tally:
    """Per-component [numerator, denominator] of each named ratio, and their intervals."""

    def __init__(self, components: Sequence[str]) -> None:
        self._components = sorted(set(components))
        self._cells: defaultdict[str, defaultdict[str, list[int]]] = defaultdict(
            lambda: defaultdict(lambda: [0, 0])
        )

    def add(self, name: str, component: str, hit: bool) -> None:
        cell = self._cells[name][component]
        cell[0] += int(hit)
        cell[1] += 1

    def rates(self, resamples: int, seed: int) -> defaultdict[str, ModelCiRedRate]:
        rng = random.Random(seed)
        size = len(self._components)
        samples: dict[str, list[float]] = {name: [] for name in self._cells}
        for _ in range(resamples if size else 0):
            drawn = Counter(rng.choices(range(size), k=size))
            for name, cells in self._cells.items():
                numerator = denominator = 0
                for index, times in drawn.items():
                    cell = cells.get(self._components[index])
                    if cell is not None:
                        numerator += cell[0] * times
                        denominator += cell[1] * times
                if denominator:
                    samples[name].append(numerator / denominator)
        result: defaultdict[str, ModelCiRedRate] = defaultdict(
            lambda: ModelCiRedRate(
                numerator=0, denominator=0, value=None, ci_low=None, ci_high=None
            )
        )
        for name, cells in self._cells.items():
            numerator = sum(cell[0] for cell in cells.values())
            denominator = sum(cell[1] for cell in cells.values())
            ordered = sorted(samples[name])
            result[name] = ModelCiRedRate(
                numerator=numerator,
                denominator=denominator,
                value=numerator / denominator,
                ci_low=_nearest_rank(ordered, 25),
                ci_high=_nearest_rank(ordered, 975),
            )
        return result


def _nearest_rank(ordered: Sequence[float], per_mille: int) -> float | None:
    if not ordered:
        return None
    return ordered[max(math.ceil(per_mille * len(ordered) / 1000) - 1, 0)]


class HandlerCiRedDecisionScore:
    """Pure scoring of one batch of predictions."""

    def handle(
        self, request: ModelCiRedDecisionScoreRequest
    ) -> ModelCiRedDecisionScoreReport:
        rows = sorted(request.eligible, key=lambda row: row.key)
        held_out = [row for row in rows if row.split is EnumCiRedSplit.HELD_OUT]
        status = {row.key: row.status for row in request.predictions}
        answers: _Answers = {}
        for prediction in request.predictions:
            probabilities = prediction.probabilities
            if probabilities is not None:
                top = max(EnumCiRedTrialClass, key=lambda c: probabilities[c])
                answers[prediction.key] = (top, probabilities[top])

        digest: str | None = None
        if request.threshold is not None:
            threshold: float | None = request.threshold
            source = EnumCiRedThresholdSource.SUPPLIED
        else:
            threshold, digest = self._choose_threshold(rows, answers)
            source = (
                EnumCiRedThresholdSource.NONE_QUALIFIES
                if threshold is None
                else EnumCiRedThresholdSource.CALIBRATION_SPLIT
            )
        confident = {
            row.key
            for row in held_out
            if threshold is not None
            and row.key in answers
            and answers[row.key][1] >= threshold
        }

        majority = self._majority_class(held_out)
        baselines: list[
            tuple[str, EnumCiRedTrialClass | None, dict[str, EnumCiRedTrialClass]]
        ] = []
        if majority is not None:
            baselines.append(
                ("majority_class", majority, {row.key: majority for row in held_out})
            )
        for baseline in request.baselines:
            mapped = {
                key: baseline.kind_to_class[kind]
                for key, kind in baseline.answers.items()
                if kind in baseline.kind_to_class
            }
            baselines.append((baseline.name, None, mapped))

        tally = _Tally([row.component_id for row in held_out])
        changed: list[ModelCiRedChangedCase] = []
        for row in held_out:
            component = row.component_id
            is_confident = row.key in confident
            answer = answers.get(row.key)
            controller = row.controller_label
            resolved = row.resolved_label
            tally.add("coverage", component, is_confident)
            if controller is not None:
                tally.add(
                    f"resolution_rate:{controller}", component, resolved is not None
                )
            if answer is not None and controller is not None:
                agrees = answer[0] is controller
                tally.add("agreement", component, agrees)
                tally.add(f"agreement:{controller}", component, agrees)
                if is_confident:
                    tally.add("confident_agreement", component, agrees)
                    tally.add(f"confident_agreement:{controller}", component, agrees)
                if not agrees:
                    changed.append(
                        ModelCiRedChangedCase(
                            key=row.key,
                            controller_label=controller,
                            model_class=answer[0],
                            probability=answer[1],
                            confident=is_confident,
                            resolved_label=resolved,
                        )
                    )
            if answer is not None and is_confident and resolved is not None:
                correct = answer[0] is resolved
                tally.add("resolved_accuracy", component, correct)
                if controller is not None:
                    tally.add(f"resolved_accuracy:{controller}", component, correct)
            for index, (_, _, mapped) in enumerate(baselines):
                guess = mapped.get(row.key)
                if guess is None:
                    continue
                if controller is not None:
                    tally.add(f"b{index}:agreement", component, guess is controller)
                    if is_confident:
                        tally.add(
                            f"b{index}:confident_agreement",
                            component,
                            guess is controller,
                        )
                if resolved is not None:
                    tally.add(f"b{index}:resolved", component, guess is resolved)

        rates = tally.rates(
            SCORING_POLICY.bootstrap_resamples, SCORING_POLICY.bootstrap_seed
        )
        return ModelCiRedDecisionScoreReport(
            threshold=threshold,
            threshold_source=source,
            calibration_predictions_sha256=digest,
            result_defined=bool(confident),
            eligible_count=len(held_out),
            confident_count=len(confident),
            refused_count=sum(
                status.get(row.key) is EnumCiRedPredictionStatus.REFUSED
                for row in held_out
            ),
            # a row with no prediction at all is still waiting for one
            pending_count=sum(
                status.get(row.key, EnumCiRedPredictionStatus.PENDING)
                is EnumCiRedPredictionStatus.PENDING
                for row in held_out
            ),
            coverage=rates["coverage"],
            agreement=rates["agreement"],
            confident_agreement=rates["confident_agreement"],
            resolved_accuracy=rates["resolved_accuracy"],
            by_class=tuple(
                self._class_score(c, held_out, rates, request.class_pass_bar)
                for c in EnumCiRedTrialClass
            ),
            would_have_changed=tuple(changed),
            baselines=tuple(
                ModelCiRedBaselineScore(
                    name=name,
                    predicted_class=predicted_class,
                    agreement=rates[f"b{index}:agreement"],
                    confident_agreement=rates[f"b{index}:confident_agreement"],
                    resolved_accuracy=rates[f"b{index}:resolved"],
                )
                for index, (name, predicted_class, _) in enumerate(baselines)
            ),
            calibration=self._calibrate(request, held_out),
        )

    def _choose_threshold(
        self, rows: Sequence[ModelCiRedEligibleCheck], answers: _Answers
    ) -> tuple[float | None, str]:
        """Lowest probability at which calibration-split agreement reaches the target."""
        keyed = [
            (row.key, answers[row.key][0], answers[row.key][1], row.controller_label)
            for row in rows
            if row.split is EnumCiRedSplit.CALIBRATION
            and row.key in answers
            and row.controller_label is not None
        ]
        digest = hashlib.sha256(json.dumps(keyed).encode()).hexdigest()
        for threshold in sorted({probability for _, _, probability, _ in keyed}):
            above = [(top, label) for _, top, p, label in keyed if p >= threshold]
            agreement = sum(top is label for top, label in above) / len(above)
            if agreement >= SCORING_POLICY.calibration_agreement_target:
                return threshold, digest
        return None, digest

    @staticmethod
    def _majority_class(
        held_out: Sequence[ModelCiRedEligibleCheck],
    ) -> EnumCiRedTrialClass | None:
        counts = Counter(
            row.controller_label for row in held_out if row.controller_label is not None
        )
        if not counts:
            return None
        return max(EnumCiRedTrialClass, key=lambda c: counts[c])

    def _class_score(
        self,
        trial_class: EnumCiRedTrialClass,
        held_out: Sequence[ModelCiRedEligibleCheck],
        rates: defaultdict[str, ModelCiRedRate],
        pass_bar: float,
    ) -> ModelCiRedClassScore:
        examples = sum(row.controller_label is trial_class for row in held_out)
        confident = rates[f"confident_agreement:{trial_class}"]
        resolved = rates[f"resolved_accuracy:{trial_class}"]
        if (
            examples < SCORING_POLICY.class_minimum_examples
            or confident.value is None
            or resolved.value is None
        ):
            verdict = EnumCiRedClassStatus.UNDECIDED
        elif confident.value >= pass_bar and resolved.value >= pass_bar:
            verdict = EnumCiRedClassStatus.PASSED
        else:
            verdict = EnumCiRedClassStatus.NOT_PASSED
        return ModelCiRedClassScore(
            trial_class=trial_class,
            examples=examples,
            status=verdict,
            agreement=rates[f"agreement:{trial_class}"],
            confident_agreement=confident,
            resolved_accuracy=resolved,
            resolution_rate=rates[f"resolution_rate:{trial_class}"],
        )

    def _calibrate(
        self,
        request: ModelCiRedDecisionScoreRequest,
        held_out: Sequence[ModelCiRedEligibleCheck],
    ) -> ModelCiRedCalibration:
        probabilities = {row.key: row.probabilities for row in request.predictions}
        observations = [
            (values, row.resolved_label)
            for row in held_out
            if row.resolved_label is not None
            and (values := probabilities.get(row.key)) is not None
        ]
        count = len(observations)
        floor = SCORING_POLICY.calibration_minimum_samples
        if count < floor:
            return ModelCiRedCalibration(
                sample_count=count,
                minimum_samples=floor,
                refusal=EnumCiRedCalibrationRefusal.BELOW_SAMPLE_FLOOR,
            )
        bins = SCORING_POLICY.reliability_bins
        diagram: dict[EnumCiRedTrialClass, tuple[ModelCiRedReliabilityBin, ...]] = {}
        ece: dict[EnumCiRedTrialClass, float] = {}
        for option in EnumCiRedTrialClass:
            counts = [0] * bins
            sums = [0.0] * bins
            hits = [0] * bins
            for values, label in observations:
                index = min(int(values[option] * bins), bins - 1)
                counts[index] += 1
                sums[index] += values[option]
                hits[index] += int(label is option)
            diagram[option] = tuple(
                ModelCiRedReliabilityBin(
                    lower=i / bins,
                    upper=(i + 1) / bins,
                    count=counts[i],
                    mean_probability=sums[i] / counts[i] if counts[i] else None,
                    observed_frequency=hits[i] / counts[i] if counts[i] else None,
                )
                for i in range(bins)
            )
            ece[option] = sum(abs(sums[i] - hits[i]) for i in range(bins)) / count
        brier = (
            sum(
                (values[option] - int(label is option)) ** 2
                for values, label in observations
                for option in EnumCiRedTrialClass
            )
            / count
        )
        return ModelCiRedCalibration(
            sample_count=count,
            minimum_samples=floor,
            brier_score=brier,
            per_class_ece=ece,
            reliability_diagram=diagram,
        )


__all__: list[str] = ["HandlerCiRedDecisionScore", "ModelCiRedScoringPolicy"]
