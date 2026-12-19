"""
Structured output of the Investigator agent.

The agent must answer by calling the `submit_report` tool with a
TriageReport. Every hypothesis names the deterministic check that would
confirm it and cites concrete RTL/TLM log lines, so the next step (the
verifier in M5) and the citation checker can test it in code.
"""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

Mechanism = Literal[
    "CONSTANT_TIME_SHIFT",
    "BYTE_SWAP",
    "STALE_REGISTER",
    "STATE_SKIP",
    "DROPPED_RESPONSE",
    "OTHER",
]


class Evidence(BaseModel):
    source: Literal["RTL", "TLM"]
    line_no: int = Field(..., description="Line number in that log, from tool results")
    txn_id: str
    note: str = Field("", description="What this line shows")


class Hypothesis(BaseModel):
    rank: int = Field(..., ge=1, description="1 = most likely")
    cause: str = Field(..., description="Root cause in one or two sentences")
    mechanism: Mechanism
    root_txn_id: Optional[str] = Field(None, description="First transaction the cause affects")
    check: Optional[str] = Field(None, description="Name of the run_check check that tests this")
    check_args: Dict[str, Any] = Field(default_factory=dict)
    check_passed: Optional[bool] = Field(None, description="Result if you ran the check, else null")
    evidence: List[Evidence] = Field(default_factory=list)
    predicted_observation: str = Field(
        "", description="What else must be true in the traces if this hypothesis is right"
    )
    confidence: float = Field(..., ge=0.0, le=1.0)


class TriageReport(BaseModel):
    summary: str = Field(..., description="Two or three sentences for a hardware engineer")
    hypotheses: List[Hypothesis] = Field(..., min_length=1, max_length=3)
    unexplained: str = Field("", description="Findings the top hypothesis does not explain, if any")
    where_to_look: str = Field("", description="Where in the TLM model or RTL to start debugging")


def inline_json_schema(model: type[BaseModel]) -> Dict[str, Any]:
    """Pydantic JSON schema with $refs inlined, which every tool-calling API accepts."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].split("/")[-1]])
            return {k: resolve(v) for k, v in node.items()}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    return resolve(schema)
