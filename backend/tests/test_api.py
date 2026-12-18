from fastapi.testclient import TestClient

from app.api import routes
from app.main import app
from app.parser.synthetic_generator import MismatchType, generate_pair

client = TestClient(app)


class TestHealthCheck:
    def test_health_check_returns_ok(self):
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}


class TestAnalyzeEndpoint:
    def test_clean_logs_return_no_findings(self):
        rtl_text, tlm_text, _ = generate_pair(n_transactions=20, seed=1, inject=None)
        response = client.post(
            "/analyze",
            json={"rtl_log": rtl_text, "tlm_log": tlm_text, "timing_threshold_ns": 100},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total_findings"] == 0
        assert body["first_divergence"] is None
        assert body["timeline"] == []

    def test_state_mismatch_detected_via_api(self):
        rtl_text, tlm_text, injected = generate_pair(
            n_transactions=15, seed=2, inject=MismatchType.STATE_MISMATCH
        )
        response = client.post(
            "/analyze",
            json={"rtl_log": rtl_text, "tlm_log": tlm_text, "timing_threshold_ns": 100},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["total_findings"] == 1
        assert body["first_divergence"]["mismatch_type"] == "STATE_MISMATCH"
        assert body["first_divergence"]["txn_ids"] == [injected.txn_id]

    def test_missing_transaction_detected_via_api(self):
        rtl_text, tlm_text, injected = generate_pair(
            n_transactions=20, seed=7, inject=MismatchType.MISSING_TRANSACTION
        )
        response = client.post(
            "/analyze",
            json={"rtl_log": rtl_text, "tlm_log": tlm_text, "timing_threshold_ns": 100},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["first_divergence"]["mismatch_type"] == "MISSING_TRANSACTION"
        assert body["first_divergence"]["txn_ids"] == [injected.txn_id]

    def test_malformed_log_returns_error_not_crash(self):
        response = client.post(
            "/analyze",
            json={"rtl_log": "not a valid log line", "tlm_log": "", "timing_threshold_ns": 100},
        )
        # We expect this to fail gracefully (4xx/5xx), not silently succeed
        # with garbage data. Exact status code isn't the point here -- the
        # point is the server doesn't crash the whole process.
        assert response.status_code in (400, 422, 500)


class TestExplanationFlag:
    def test_include_explanation_false_by_default(self):
        rtl_text, tlm_text, _ = generate_pair(n_transactions=15, seed=2, inject=MismatchType.STATE_MISMATCH)
        response = client.post(
            "/analyze",
            json={"rtl_log": rtl_text, "tlm_log": tlm_text},
        )
        assert response.status_code == 200
        assert response.json()["explanation"] is None

    def test_include_explanation_true_returns_text(self, monkeypatch):
        """The LLM call is mocked so this runs offline; the real call is in app.llm.explainer."""
        rtl_text, tlm_text, injected = generate_pair(
            n_transactions=15, seed=2, inject=MismatchType.STATE_MISMATCH
        )
        captured = {}

        def fake_explain(first_divergence, timeline):
            captured["first_divergence"] = first_divergence
            captured["timeline"] = timeline
            txn = ", ".join(first_divergence.finding.txn_ids)
            return f"First divergence at {txn}: state differs between RTL and TLM."

        monkeypatch.setattr(routes, "explain", fake_explain)
        response = client.post(
            "/analyze",
            json={
                "rtl_log": rtl_text,
                "tlm_log": tlm_text,
                "include_explanation": True,
            },
        )
        assert response.status_code == 200
        body = response.json()
        assert body["explanation"] is not None
        # The explainer receives the localized first divergence, not raw logs
        assert injected.txn_id in captured["first_divergence"].finding.txn_ids
        assert injected.txn_id in body["explanation"]

    def test_missing_api_key_degrades_gracefully(self, monkeypatch):
        monkeypatch.delenv("OPENAI_API_KEY", raising=False)
        rtl_text, tlm_text, _ = generate_pair(
            n_transactions=15, seed=2, inject=MismatchType.STATE_MISMATCH
        )
        response = client.post(
            "/analyze",
            json={"rtl_log": rtl_text, "tlm_log": tlm_text, "include_explanation": True},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["explanation"].startswith("[Explanation unavailable")
        assert body["total_findings"] == 1


class TestExplanationPrompt:
    def test_prompt_contains_first_divergence_facts(self):
        from app.alignment.aligner import align_events
        from app.detection.detector import detect_mismatches
        from app.llm.explainer import _build_prompt
        from app.localization.localizer import localize
        from app.models import TraceSource
        from app.parser.log_parser import parse_log_text

        rtl_text, tlm_text, injected = generate_pair(
            n_transactions=15, seed=2, inject=MismatchType.STATE_MISMATCH
        )
        alignment = align_events(
            parse_log_text(rtl_text, TraceSource.RTL), parse_log_text(tlm_text, TraceSource.TLM)
        )
        result = localize(alignment, detect_mismatches(alignment))
        prompt = _build_prompt(result.first_divergence, result.timeline)
        assert injected.txn_id in prompt
        assert "STATE_MISMATCH" in prompt
