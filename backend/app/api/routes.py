"""
FastAPI routes for TraceLens.

Wires together the full pipeline (parse -> align -> detect -> localize ->
optional LLM explanation) behind a single POST /analyze endpoint.
"""

from fastapi import APIRouter, HTTPException

from app.api.schemas import AnalyzeRequest, AnalyzeResponse, FindingResponse
from app.llm.explainer import explain
from app.parser.log_parser import LogParseError
from app.pipeline import run_pipeline

router = APIRouter()


@router.post("/analyze", response_model=AnalyzeResponse)
def analyze(request: AnalyzeRequest) -> AnalyzeResponse:
    """
    Run the full TraceLens pipeline on a pair of RTL/TLM logs and return
    every detected mismatch, localized to the first point of divergence.
    Optionally includes an LLM-generated plain-English debug summary.
    """
    try:
        result = run_pipeline(
            request.rtl_log, request.tlm_log, timing_threshold_ns=request.timing_threshold_ns
        )
    except LogParseError as e:
        raise HTTPException(status_code=422, detail=f"Failed to parse log: {e}")

    findings = result.findings
    localization_result = result.localization

    timestamp_by_finding_id = {
        id(tf.finding): tf.timestamp_ns for tf in localization_result.timeline
    }

    def _to_response(finding) -> FindingResponse:
        return FindingResponse(
            mismatch_type=finding.mismatch_type.value
            if hasattr(finding.mismatch_type, "value")
            else str(finding.mismatch_type),
            txn_ids=finding.txn_ids,
            description=finding.description,
            timestamp_ns=timestamp_by_finding_id.get(id(finding)),
        )

    timeline_response = [_to_response(tf.finding) for tf in localization_result.timeline]

    first_divergence_response = None
    if localization_result.first_divergence is not None:
        first_divergence_response = _to_response(localization_result.first_divergence.finding)

    explanation = None
    if request.include_explanation:
        try:
            explanation = explain(localization_result.first_divergence, localization_result.timeline)
        except RuntimeError as e:
            # Missing API key or similar config issue -- don't fail the whole
            # request, just omit the explanation and surface why.
            explanation = f"[Explanation unavailable: {e}]"

    return AnalyzeResponse(
        total_findings=len(findings),
        first_divergence=first_divergence_response,
        timeline=timeline_response,
        explanation=explanation,
    )
