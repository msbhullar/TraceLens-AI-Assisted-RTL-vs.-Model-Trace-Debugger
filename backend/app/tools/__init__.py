"""Read-only tools over analyzed scenarios: queries and deterministic checks."""

from .checks import CHECKS, run_check
from .queries import (
    compare_field,
    get_first_divergence,
    get_register_history,
    get_state_trace,
    get_summary,
    get_window,
    list_findings,
)

__all__ = [
    "CHECKS",
    "run_check",
    "compare_field",
    "get_first_divergence",
    "get_register_history",
    "get_state_trace",
    "get_summary",
    "get_window",
    "list_findings",
]
