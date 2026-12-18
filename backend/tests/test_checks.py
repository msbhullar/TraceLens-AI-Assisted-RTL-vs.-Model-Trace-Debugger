import pytest

from app.parser.mechanism_generator import BugMechanism, generate_mechanism_pair
from app.store import ScenarioStore
from app.tools.checks import CHECKS, run_check

from evals.dataset import apply_timing_jitter
from evals.mechanism_eval import CHECK_FOR

store = ScenarioStore()


def _scenario(mechs, seed=11, jitter=0):
    rtl, tlm, labels = generate_mechanism_pair(mechs, seed=seed)
    return store.add(rtl, apply_timing_jitter(tlm, jitter, seed)), labels


@pytest.mark.parametrize("mech", list(BugMechanism))
@pytest.mark.parametrize("jitter", [0, 150])
def test_matching_check_passes_and_others_fail(mech, jitter):
    sc, labels = _scenario([mech], jitter=jitter)
    for name in CHECKS:
        result = run_check(sc, name)
        assert result["passed"] == (name == CHECK_FOR[mech]), (name, result["summary"])


@pytest.mark.parametrize("name", list(CHECKS))
def test_no_check_passes_on_clean_trace(name):
    sc, _ = _scenario([], jitter=150)
    assert run_check(sc, name)["passed"] is False


def test_time_shift_recovers_start_and_delta():
    sc, labels = _scenario([BugMechanism.CONSTANT_TIME_SHIFT])
    r = run_check(sc, "constant_time_shift")
    assert r["details"]["start_txn_id"] == labels[0].root_txn_id
    assert r["details"]["delta_ns"] == labels[0].params["delta_ns"]
    assert set(r["explains"]) == set(labels[0].affected_txn_ids)


def test_state_skip_names_skipped_state():
    sc, _ = _scenario([BugMechanism.STATE_SKIP])
    assert run_check(sc, "state_skip")["details"]["skipped_states"] == ["FILTER_ACTIVE"]


def test_missing_after_annotation_names_annotation():
    sc, _ = _scenario([BugMechanism.DROPPED_RESPONSE])
    assert run_check(sc, "missing_after_annotation")["details"]["annotation"] == "CRC_ERROR"


def test_stale_register_reports_depth():
    sc, _ = _scenario([BugMechanism.STALE_REGISTER])
    assert run_check(sc, "stale_register")["details"]["writes_back"] == 1


def test_two_bugs_both_confirmed():
    sc, labels = _scenario([BugMechanism.STATE_SKIP, BugMechanism.CONSTANT_TIME_SHIFT])
    assert run_check(sc, "state_skip")["passed"]
    assert run_check(sc, "constant_time_shift")["passed"]


def test_evidence_is_capped():
    sc, _ = _scenario([BugMechanism.CONSTANT_TIME_SHIFT])
    assert len(run_check(sc, "constant_time_shift")["evidence"]) <= 5


def test_unknown_check_and_bad_args_return_errors():
    sc, _ = _scenario([])
    assert "error" in run_check(sc, "nope")
    assert "error" in run_check(sc, "byte_swap", bogus=1)
