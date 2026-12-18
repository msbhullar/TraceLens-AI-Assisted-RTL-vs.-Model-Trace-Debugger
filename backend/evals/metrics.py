"""
Scores one pipeline run against its ground-truth label, and aggregates
scores into a per-type report.
"""

from collections import defaultdict
from dataclasses import dataclass
from typing import Dict, List, Optional

from app.localization.localizer import LocalizationResult

from evals.dataset import Scenario

CLEAN = "CLEAN"


@dataclass
class ScenarioScore:
    scenario_id: str
    label: str  # injected MismatchType value, or CLEAN
    total_findings: int
    detected: bool  # any finding reported
    type_correct: Optional[bool]  # first divergence has the injected type (None for clean)
    localized: Optional[bool]  # injected txn_id is in the first divergence (None for clean)
    first_divergence_type: Optional[str]


def _type_value(mismatch_type) -> str:
    return mismatch_type.value if hasattr(mismatch_type, "value") else str(mismatch_type)


def score_scenario(scenario: Scenario, result: LocalizationResult) -> ScenarioScore:
    fd = result.first_divergence
    fd_type = _type_value(fd.finding.mismatch_type) if fd else None
    total = len(result.timeline)

    if scenario.injected is None:
        return ScenarioScore(scenario.scenario_id, CLEAN, total, total > 0, None, None, fd_type)

    injected = scenario.injected
    expected_type = _type_value(injected.mismatch_type)
    type_correct = fd_type == expected_type
    localized = fd is not None and injected.txn_id in fd.finding.txn_ids
    return ScenarioScore(
        scenario.scenario_id, expected_type, total, total > 0, type_correct, localized, fd_type
    )


@dataclass
class TypeSummary:
    label: str
    scenarios: int
    detection_rate: float  # for CLEAN this is the false-positive rate
    type_accuracy: Optional[float]
    localization_accuracy: Optional[float]
    mean_findings: float


def _rate(values: List[bool]) -> float:
    return sum(values) / len(values) if values else 0.0


def summarize(scores: List[ScenarioScore]) -> Dict[str, object]:
    by_label: Dict[str, List[ScenarioScore]] = defaultdict(list)
    for s in scores:
        by_label[s.label].append(s)

    per_type: List[TypeSummary] = []
    for label in sorted(by_label, key=lambda l: (l == CLEAN, l)):
        group = by_label[label]
        is_clean = label == CLEAN
        per_type.append(
            TypeSummary(
                label=label,
                scenarios=len(group),
                detection_rate=_rate([s.detected for s in group]),
                type_accuracy=None if is_clean else _rate([s.type_correct for s in group]),
                localization_accuracy=None if is_clean else _rate([s.localized for s in group]),
                mean_findings=sum(s.total_findings for s in group) / len(group),
            )
        )

    buggy = [s for s in scores if s.label != CLEAN]
    clean = [s for s in scores if s.label == CLEAN]
    overall = {
        "buggy_scenarios": len(buggy),
        "clean_scenarios": len(clean),
        "detection_rate": _rate([s.detected for s in buggy]),
        "type_accuracy": _rate([s.type_correct for s in buggy]),
        "localization_accuracy": _rate([s.localized for s in buggy]),
        "false_positive_rate": _rate([s.detected for s in clean]),
    }
    return {"overall": overall, "per_type": per_type}
