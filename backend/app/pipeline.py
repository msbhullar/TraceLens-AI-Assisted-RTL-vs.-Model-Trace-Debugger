"""
The deterministic TraceLens pipeline in one call:
parse -> align -> detect -> localize.

Used by the API, the scenario store (for the agent tools) and the evals, so
all three always run exactly the same analysis.
"""

from dataclasses import dataclass
from typing import List

from app.alignment.aligner import AlignmentResult, align_events
from app.detection.detector import DEFAULT_TIMING_THRESHOLD_NS, Finding, detect_mismatches
from app.localization.localizer import LocalizationResult, localize
from app.models import TraceEvent, TraceSource
from app.parser.log_parser import parse_log_text


@dataclass
class PipelineResult:
    rtl_events: List[TraceEvent]
    tlm_events: List[TraceEvent]
    alignment: AlignmentResult
    findings: List[Finding]
    localization: LocalizationResult
    timing_threshold_ns: int


def run_pipeline(
    rtl_log: str, tlm_log: str, timing_threshold_ns: int = DEFAULT_TIMING_THRESHOLD_NS
) -> PipelineResult:
    """Run the full deterministic analysis. Raises LogParseError on malformed input."""
    rtl_events = parse_log_text(rtl_log, TraceSource.RTL)
    tlm_events = parse_log_text(tlm_log, TraceSource.TLM)
    alignment = align_events(rtl_events, tlm_events)
    findings = detect_mismatches(alignment, timing_threshold_ns=timing_threshold_ns)
    localization = localize(alignment, findings)
    return PipelineResult(
        rtl_events, tlm_events, alignment, findings, localization, timing_threshold_ns
    )
