"""Risk scoring tests: thresholds, confidence and explainability."""

from __future__ import annotations

import unittest
from dataclasses import replace
from decimal import Decimal

from ton_zero.market.models import ContractInfo, HolderDistribution
from ton_zero.risk.engine import BASE_SCORE, RiskEngine

from .helpers import make_snapshot

NOW = 1_700_000_000


class RiskScoreTests(unittest.TestCase):
    def setUp(self):
        self.engine = RiskEngine()

    def evaluate(self, snapshot, **kwargs):
        return self.engine.evaluate(snapshot, now=NOW, **kwargs)

    def test_score_is_base_plus_findings_and_clamped(self):
        snapshot = make_snapshot(observed_at=NOW)
        assessment = self.evaluate(snapshot)
        total = BASE_SCORE + sum(finding.points for finding in assessment.findings)
        self.assertEqual(assessment.score, max(0, min(100, total)))
        self.assertGreaterEqual(assessment.score, 0)
        self.assertLessEqual(assessment.score, 100)

    def test_thin_liquidity_is_high_risk(self):
        snapshot = make_snapshot(observed_at=NOW, liquidity="800", volume_h24="50", buys=2, sells=1)
        assessment = self.evaluate(snapshot)
        self.assertEqual(assessment.status, "HIGH_RISK")
        codes = {finding.code for finding in assessment.risks}
        self.assertIn("liquidity", codes)

    def test_healthy_pair_is_not_high_risk(self):
        snapshot = make_snapshot(
            observed_at=NOW, liquidity="250000", volume_h24="90000", volume_h1="5000",
            change_h24="12", buys=120, sells=70,
        )
        assessment = self.evaluate(snapshot)
        self.assertIn(assessment.status, {"NEUTRAL", "POSITIVE_SETUP"})
        self.assertTrue(assessment.positives)

    def test_stale_data_forces_low_confidence(self):
        snapshot = make_snapshot(observed_at=NOW - 600)
        assessment = self.evaluate(snapshot)
        self.assertTrue(assessment.stale)
        self.assertEqual(assessment.status, "LOW_CONFIDENCE")
        self.assertIn("stale_data", {finding.code for finding in assessment.findings})

    def test_incomplete_data_lowers_confidence_and_is_listed(self):
        snapshot = make_snapshot(observed_at=NOW)
        stripped = replace(
            snapshot,
            price_usd=None,
            liquidity_usd=None,
            volume_usd={},
            buys={},
            sells={},
            pair_created_at=None,
        )
        assessment = self.evaluate(stripped)
        self.assertEqual(assessment.confidence, "LOW")
        self.assertEqual(assessment.status, "LOW_CONFIDENCE")
        self.assertIn("data_gaps", {finding.code for finding in assessment.findings})

    def test_unverifiable_checks_are_always_declared_missing(self):
        assessment = self.evaluate(make_snapshot(observed_at=NOW))
        for code in ("holder_concentration", "contract_ownership", "lp_lock_burn",
                     "honeypot_sellability", "transfer_taxes"):
            self.assertIn(code, assessment.missing_checks)

    def test_supplied_holder_and_contract_data_change_the_score(self):
        snapshot = make_snapshot(observed_at=NOW)
        baseline = self.evaluate(snapshot).score
        concentrated = self.evaluate(
            snapshot, holder=HolderDistribution(top10_share=Decimal("0.95"), source="test")
        )
        self.assertLess(concentrated.score, baseline)
        self.assertIn("holders", {finding.code for finding in concentrated.risks})

        risky_contract = self.evaluate(
            snapshot,
            contract=ContractInfo(ownership_revoked=False, lp_locked=False, lp_burned=False,
                                  source="test"),
        )
        self.assertLess(risky_contract.score, baseline)
        self.assertIn("ownership", {finding.code for finding in risky_contract.risks})
        self.assertEqual(risky_contract.missing_checks.count("contract_ownership"), 0)

    def test_findings_carry_evidence_for_audit(self):
        assessment = self.evaluate(make_snapshot(observed_at=NOW, liquidity="900"))
        liquidity = next(item for item in assessment.findings if item.code == "liquidity")
        self.assertTrue(liquidity.evidence)
        self.assertEqual(liquidity.evidence["liquidity_usd"], "900")

    def test_serialised_payload_is_json_safe(self):
        import json

        payload = self.evaluate(make_snapshot(observed_at=NOW)).as_dict()
        encoded = json.dumps(payload, allow_nan=False)
        self.assertIn("disclaimer", payload)
        self.assertEqual(payload["score_scale"].split()[0], "0-100")
        self.assertIn("missing_checks", payload)
        self.assertTrue(encoded)

    def test_monitoring_status_mapping(self):
        assessment = self.evaluate(make_snapshot(observed_at=NOW, liquidity="500", volume_h24="10"))
        self.assertEqual(assessment.monitoring_status, "AVOID")


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
