"""
In-memory store of analyzed scenarios.

The agent tools (app/tools) and, from M3, the MCP server look scenarios up
by `scenario_id` instead of re-sending whole logs on every call. Each entry
holds the full deterministic analysis of one RTL/TLM log pair.
"""

import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, List, Optional

from app.detection.detector import DEFAULT_TIMING_THRESHOLD_NS
from app.pipeline import PipelineResult, run_pipeline


class ScenarioNotFound(KeyError):
    """Raised when a scenario_id is not in the store."""


@dataclass
class Scenario:
    scenario_id: str
    result: PipelineResult
    name: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class ScenarioStore:
    """Thread-safe dict of scenario_id -> Scenario. Oldest entries are evicted past max_items."""

    def __init__(self, max_items: int = 500):
        self._items: Dict[str, Scenario] = {}
        self._lock = threading.Lock()
        self._max_items = max_items

    def add(
        self,
        rtl_log: str,
        tlm_log: str,
        timing_threshold_ns: int = DEFAULT_TIMING_THRESHOLD_NS,
        name: Optional[str] = None,
        scenario_id: Optional[str] = None,
    ) -> Scenario:
        """Analyze a log pair and store it. Raises LogParseError on malformed logs."""
        result = run_pipeline(rtl_log, tlm_log, timing_threshold_ns)
        sid = scenario_id or f"s_{uuid.uuid4().hex[:8]}"
        scenario = Scenario(sid, result, name)
        with self._lock:
            self._items[sid] = scenario
            while len(self._items) > self._max_items:
                self._items.pop(next(iter(self._items)))
        return scenario

    def get(self, scenario_id: str) -> Scenario:
        with self._lock:
            try:
                return self._items[scenario_id]
            except KeyError:
                raise ScenarioNotFound(scenario_id) from None

    def list(self) -> List[Scenario]:
        with self._lock:
            return list(self._items.values())

    def clear(self) -> None:
        with self._lock:
            self._items.clear()


default_store = ScenarioStore()
