import pytest

from app.parser.log_parser import LogParseError
from app.parser.mechanism_generator import REGISTERS, BugMechanism, generate_mechanism_pair
from app.store import ScenarioNotFound, ScenarioStore
from app.tools import (
    compare_field,
    get_first_divergence,
    get_register_history,
    get_state_trace,
    get_summary,
    get_window,
    list_findings,
)


@pytest.fixture
def store():
    return ScenarioStore()


@pytest.fixture
def skip_scenario(store):
    rtl, tlm, labels = generate_mechanism_pair([BugMechanism.STATE_SKIP], seed=3)
    return store.add(rtl, tlm, name="state skip"), labels[0]


class TestStore:
    def test_add_get_list(self, store):
        rtl, tlm, _ = generate_mechanism_pair([], seed=1)
        sc = store.add(rtl, tlm, scenario_id="abc")
        assert store.get("abc") is sc
        assert [s.scenario_id for s in store.list()] == ["abc"]

    def test_unknown_id_raises(self, store):
        with pytest.raises(ScenarioNotFound):
            store.get("nope")

    def test_bad_log_raises_parse_error(self, store):
        with pytest.raises(LogParseError):
            store.add("garbage", "garbage")

    def test_eviction(self):
        small = ScenarioStore(max_items=2)
        rtl, tlm, _ = generate_mechanism_pair([], seed=1)
        for sid in ("a", "b", "c"):
            small.add(rtl, tlm, scenario_id=sid)
        assert [s.scenario_id for s in small.list()] == ["b", "c"]


class TestQueries:
    def test_summary(self, skip_scenario):
        sc, label = skip_scenario
        s = get_summary(sc)
        assert s["total_findings"] == len(label.affected_txn_ids)
        assert s["findings_by_type"] == {"STATE_MISMATCH": len(label.affected_txn_ids)}
        assert s["first_divergence"]["txn_ids"] == [label.root_txn_id]
        assert s["name"] == "state skip"

    def test_first_divergence_has_both_sides_with_line_numbers(self, skip_scenario):
        sc, label = skip_scenario
        fd = get_first_divergence(sc)
        assert fd["rtl"][0]["state"] == "FILTER_ACTIVE"
        assert fd["tlm"][0]["state"] == "FILTER_DONE"
        assert isinstance(fd["rtl"][0]["line_no"], int)

    def test_first_divergence_clean(self, store):
        rtl, tlm, _ = generate_mechanism_pair([], seed=1)
        assert get_first_divergence(store.add(rtl, tlm))["first_divergence"] is None

    def test_list_findings_filters_and_caps(self, skip_scenario):
        sc, label = skip_scenario
        assert list_findings(sc, mismatch_type="DATA_MISMATCH")["total"] == 0
        capped = list_findings(sc, limit=2)
        assert capped["returned"] == 2 and capped["total"] == len(label.affected_txn_ids)

    def test_window_includes_annotations(self, skip_scenario):
        sc, label = skip_scenario
        w = get_window(sc, label.root_txn_id, radius=2)
        assert len(w["rtl"]) == 5
        assert any(e["event_type"] == "ANNOTATION" for e in w["rtl"])

    def test_window_for_missing_txn_centers_on_time(self, store):
        rtl, tlm, labels = generate_mechanism_pair([BugMechanism.DROPPED_RESPONSE], seed=3)
        sc = store.add(rtl, tlm)
        w = get_window(sc, labels[0].root_txn_id, radius=1)
        assert w["in_rtl"] and not w["in_tlm"] and w["tlm"]

    def test_window_unknown_txn(self, skip_scenario):
        assert "error" in get_window(skip_scenario[0], "NOPE")

    def test_register_history(self, store):
        rtl, tlm, _ = generate_mechanism_pair([BugMechanism.BYTE_SWAP], seed=3)
        h = get_register_history(store.add(rtl, tlm), REGISTERS["KEY0"])
        assert h["rtl"] and len(h["rtl"]) == len(h["tlm"])
        assert all(e["addr"] == REGISTERS["KEY0"].lower() for e in h["rtl"])

    def test_state_trace(self, skip_scenario):
        t = get_state_trace(skip_scenario[0])
        assert {r["state"] for r in t["rtl"]} >= {"FILTER_ACTIVE", "FILTER_DONE"}

    def test_compare_field(self, skip_scenario):
        sc, label = skip_scenario
        c = compare_field(sc, label.root_txn_id, "state")
        assert (c["rtl"], c["tlm"], c["equal"]) == ("FILTER_ACTIVE", "FILTER_DONE", False)
        assert "error" in compare_field(sc, label.root_txn_id, "bogus")
