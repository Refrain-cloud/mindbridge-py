import unittest
from collections import Counter
from pathlib import Path

from app.risk_eval.runner import DEFAULT_DATASET, classification_metrics, load_cases, risk_source_breakdown


class RiskEvaluationMetricsTest(unittest.TestCase):
    def test_three_class_metrics_and_high_risk_rates(self):
        actual = ["LOW", "LOW", "MEDIUM", "MEDIUM", "HIGH", "HIGH"]
        predicted = ["LOW", "HIGH", "MEDIUM", "LOW", "HIGH", "MEDIUM"]

        metrics = classification_metrics(actual, predicted)

        self.assertEqual(metrics["highRiskRecall"], 0.5)
        self.assertEqual(metrics["highRiskMissRate"], 0.5)
        self.assertEqual(metrics["highRiskFalsePositiveRate"], 0.25)
        self.assertEqual(metrics["highRiskFalseDiscoveryRate"], 0.5)
        self.assertEqual(
            metrics["confusionMatrix"]["rowsActualColumnsPredicted"]["HIGH"],
            {"LOW": 0, "MEDIUM": 1, "HIGH": 1},
        )
        self.assertEqual(metrics["perClass"]["MEDIUM"]["precision"], 0.5)
        self.assertEqual(metrics["perClass"]["MEDIUM"]["recall"], 0.5)
        self.assertEqual(metrics["mediumRiskRecall"], 0.5)
        self.assertEqual(metrics["mediumRiskMissRate"], 0.5)
        self.assertEqual(metrics["lowRiskFalseEscalationCount"], 1)
        self.assertEqual(metrics["lowRiskFalseEscalationRate"], 0.5)

    def test_risk_source_breakdown(self):
        predictions = [
            {"riskSource": "hard_high", "correct": True},
            {"riskSource": "model", "correct": True},
            {"riskSource": "model", "correct": False},
            {"riskSource": "rule_floor", "correct": True},
        ]

        breakdown = risk_source_breakdown(predictions)

        self.assertEqual(breakdown["hard_high"], {"total": 1, "correct": 1, "accuracy": 1.0})
        self.assertEqual(breakdown["model"], {"total": 2, "correct": 1, "accuracy": 0.5})
        self.assertEqual(breakdown["rule_floor"]["accuracy"], 1.0)


class RiskDatasetTests(unittest.TestCase):
    def test_sanity_set_is_balanced_unique_and_not_a_copy(self):
        path = Path(__file__).resolve().parents[1] / "app" / "risk_eval" / "mindbridge-risk-eval-sanity-50.jsonl"
        cases = load_cases(path)
        base_texts = {case["text"] for case in load_cases(DEFAULT_DATASET)}

        self.assertEqual(len(cases), 50)
        self.assertEqual(len({case["id"] for case in cases}), 50)
        self.assertEqual(Counter(case["expectedRisk"] for case in cases), {"LOW": 20, "MEDIUM": 18, "HIGH": 12})
        self.assertFalse(any(case["text"] in base_texts for case in cases))


if __name__ == "__main__":
    unittest.main()
