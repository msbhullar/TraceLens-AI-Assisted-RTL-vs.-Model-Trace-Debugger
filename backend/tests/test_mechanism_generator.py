import pytest

from app.parser.mechanism_generator import (
    BugMechanism,
    byte_swap_hex,
    generate_mechanism_pair,
)
from app.pipeline import run_pipeline


def test_clean_pair_has_no_findings():
    rtl, tlm, labels = generate_mechanism_pair([], seed=1)
    assert labels == []
    assert rtl == tlm
    assert run_pipeline(rtl, tlm).findings == []


@pytest.mark.parametrize("mech", list(BugMechanism))
def test_each_mechanism_is_labelled_and_first_divergence_hits_root(mech):
    rtl, tlm, labels = generate_mechanism_pair([mech], seed=3)
    assert len(labels) == 1
    label = labels[0]
    assert label.mechanism == mech
    assert label.root_txn_id == label.affected_txn_ids[0]
    result = run_pipeline(rtl, tlm)
    assert result.findings, "a mechanism must produce at least one finding"
    assert label.root_txn_id in result.localization.first_divergence.finding.txn_ids


def test_generation_is_deterministic_per_seed():
    a = generate_mechanism_pair([BugMechanism.BYTE_SWAP], seed=7)
    b = generate_mechanism_pair([BugMechanism.BYTE_SWAP], seed=7)
    assert a[0] == b[0] and a[1] == b[1]


def test_two_mechanisms_produce_two_labels_in_time_order():
    rtl, tlm, labels = generate_mechanism_pair(
        [BugMechanism.STATE_SKIP, BugMechanism.CONSTANT_TIME_SHIFT], seed=2
    )
    assert {l.mechanism for l in labels} == {BugMechanism.STATE_SKIP, BugMechanism.CONSTANT_TIME_SHIFT}
    ts = {line.split("|")[1].strip(): int(line.split("|")[0]) for line in rtl.splitlines()}
    assert ts[labels[0].root_txn_id] <= ts[labels[1].root_txn_id]


def test_one_root_cause_produces_many_symptoms():
    rtl, tlm, labels = generate_mechanism_pair([BugMechanism.CONSTANT_TIME_SHIFT], seed=4)
    assert len(run_pipeline(rtl, tlm).findings) == len(labels[0].affected_txn_ids) > 5


def test_byte_swap_hex():
    assert byte_swap_hex("0x11223344") == "0x44332211"
