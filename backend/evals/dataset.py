"""
Builds a labelled evaluation dataset from the synthetic generator.

Every mismatch type is injected across many seeds, plus clean (no-bug) pairs
to measure false positives. Each scenario keeps its ground-truth label so the
pipeline's output can be scored against it.
"""

import random
from dataclasses import dataclass
from typing import List, Optional

from app.parser.synthetic_generator import InjectedMismatch, MismatchType, generate_pair


@dataclass
class Scenario:
    scenario_id: str
    rtl_log: str
    tlm_log: str
    injected: Optional[InjectedMismatch]  # None for clean scenarios


def apply_timing_jitter(tlm_log: str, max_jitter_ns: int, seed: int) -> str:
    """
    Add 0..max_jitter_ns of random delay to every TLM timestamp.

    A loosely-timed TLM model never matches RTL cycle-for-cycle, so a perfect
    timestamp copy is unrealistically easy. Line order is kept unchanged.
    """
    if max_jitter_ns <= 0:
        return tlm_log
    rng = random.Random(seed)
    out = []
    for line in tlm_log.splitlines():
        ts, rest = line.split("|", 1)
        out.append(f"{int(ts.strip()) + rng.randint(0, max_jitter_ns)} |{rest}")
    return "\n".join(out)


def build_dataset(
    seeds_per_type: int = 50,
    clean_scenarios: int = 50,
    n_transactions: int = 40,
    base_seed: int = 1000,
    tlm_jitter_ns: int = 0,
) -> List[Scenario]:
    """Return (len(MismatchType) * seeds_per_type + clean_scenarios) scenarios.

    tlm_jitter_ns > 0 adds random timing noise to the TLM side (see
    apply_timing_jitter) to mimic a loosely-timed model.
    """
    scenarios: List[Scenario] = []

    for mismatch in MismatchType:
        for i in range(seeds_per_type):
            seed = base_seed + i
            rtl, tlm, injected = generate_pair(
                n_transactions=n_transactions, seed=seed, inject=mismatch
            )
            tlm = apply_timing_jitter(tlm, tlm_jitter_ns, seed)
            scenarios.append(Scenario(f"{mismatch.value.lower()}_{seed}", rtl, tlm, injected))

    for i in range(clean_scenarios):
        seed = base_seed + i
        rtl, tlm, _ = generate_pair(n_transactions=n_transactions, seed=seed, inject=None)
        tlm = apply_timing_jitter(tlm, tlm_jitter_ns, seed)
        scenarios.append(Scenario(f"clean_{seed}", rtl, tlm, None))

    return scenarios
