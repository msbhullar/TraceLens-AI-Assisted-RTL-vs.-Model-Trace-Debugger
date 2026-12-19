from app.parser.synthetic_generator import MismatchType

from evals.dataset import apply_timing_jitter, build_dataset
from evals.run_eval import run, to_markdown


class TestDataset:
    def test_dataset_size_and_labels(self):
        scenarios = build_dataset(seeds_per_type=3, clean_scenarios=2, n_transactions=15)
        assert len(scenarios) == 3 * len(MismatchType) + 2
        assert sum(s.injected is None for s in scenarios) == 2
        assert len({s.scenario_id for s in scenarios}) == len(scenarios)

    def test_jitter_only_moves_timestamps_forward_and_keeps_order(self):
        tlm = "100 | T1 | REG_WRITE | addr=0x1 data=0x2\n200 | T2 | REG_READ | addr=0x1 data=0x2"
        jittered = apply_timing_jitter(tlm, 30, seed=1).splitlines()
        assert [line.split("|")[1] for line in jittered] == [" T1 ", " T2 "]
        assert 100 <= int(jittered[0].split("|")[0]) <= 130
        assert 200 <= int(jittered[1].split("|")[0]) <= 230

    def test_zero_jitter_is_identity(self):
        tlm = "100 | T1 | REG_WRITE | addr=0x1 data=0x2"
        assert apply_timing_jitter(tlm, 0, seed=1) == tlm


class TestRunEval:
    def test_exact_timestamps_are_fully_detected_and_localized(self):
        summary = run(seeds=3, clean=3, n_transactions=20, timing_threshold_ns=100)
        overall = summary["overall"]
        assert overall["detection_rate"] == 1.0
        assert overall["type_accuracy"] == 1.0
        assert overall["localization_accuracy"] == 1.0
        assert overall["false_positive_rate"] == 0.0
        assert summary["config"]["parse_failures"] == 0

    def test_markdown_report_has_one_column_per_profile(self):
        summaries = [
            run(seeds=1, clean=1, n_transactions=15, timing_threshold_ns=100, tlm_jitter_ns=j)
            for j in (0, 150)
        ]
        md = to_markdown(summaries)
        assert "Exact TLM timestamps" in md
        assert "TLM jitter 0-150 ns" in md


class TestMechanismEval:
    def test_smoke_run_exact_timestamps(self):
        from evals.mechanism_eval import run as run_mech, to_markdown as mech_md

        summary = run_mech(seeds=2, two_bug_seeds=1, clean=2, n_frames=12, jitter_ns=0)
        assert summary["overall"]["mechanism_confirmed"] == 1.0
        assert summary["overall"]["false_confirmations_per_scenario"] == 0.0
        assert "CONSTANT_TIME_SHIFT" in mech_md([summary])


class TestAgentEval:
    def test_reference_methods_smoke(self):
        import anyio

        from evals.agent_eval import build_cases, run_profile

        cases = build_cases(seeds=1, two_bug_seeds=0, clean=1, jitter_ns=0)
        policy = anyio.run(run_profile, "rule-policy", None, None, cases, 2, 8)
        fd = anyio.run(run_profile, "fd-rule", None, None, cases, 2, 8)
        assert policy["top1"] == 1.0 and policy["citation_validity"] == 1.0
        assert policy["clean_false_alarm"] == 0.0
        assert fd["report_rate"] == 1.0

    def test_verifier_removes_confident_errors_under_jitter(self):
        import anyio

        from evals.agent_eval import build_cases, run_profile

        cases = build_cases(seeds=1, two_bug_seeds=0, clean=1, jitter_ns=150)
        fd = anyio.run(run_profile, "fd-rule", None, None, cases, 2, 8)
        fdv = anyio.run(run_profile, "fd-rule", None, None, cases, 2, 8, True)
        policy = anyio.run(run_profile, "rule-policy", None, None, cases, 2, 8, True)
        assert fd["confidently_wrong"] > 0.5
        assert fdv["confidently_wrong"] == 0.0 and fdv["clean_false_alarm"] == 0.0
        assert fdv["sent_to_human"] > 0.5
        assert policy["top1_verified"] == 1.0 and policy["mean_rounds"] == 1.0
